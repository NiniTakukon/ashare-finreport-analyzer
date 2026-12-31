"""Fetch Eastmoney annual statements via AKShare and preserve raw cells."""

from collections import defaultdict
from collections.abc import Sequence
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import unicodedata

from .models import AnnualStatements, Company, FieldValue, SourceRef

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = PROJECT_ROOT / "data" / "sample"
SAMPLE_YEARS = (2023, 2024, 2025)
DEFAULT_COMPANIES = (
    Company("601006", "大秦铁路"),
    Company("601816", "京沪高铁"),
    Company("601333", "广深铁路"),
    Company("600125", "铁龙物流"),
    Company("001213", "中铁特货"),
)

ENDPOINTS = {
    "balance": "stock_balance_sheet_by_yearly_em",
    "income": "stock_profit_sheet_by_yearly_em",
    "cashflow": "stock_cash_flow_sheet_by_yearly_em",
}

# Every pair names the same line item in the provider payload and demo CSV.
STATEMENT_FIELDS = {
    "balance": {
        "total_assets": ("TOTAL_ASSETS", "资产总计"),
        "total_liabilities": ("TOTAL_LIABILITIES", "负债合计"),
        "total_equity": ("TOTAL_EQUITY", "所有者权益合计"),
        "parent_equity": ("TOTAL_PARENT_EQUITY", "归属于母公司股东权益合计"),
        "current_assets": ("TOTAL_CURRENT_ASSETS", "流动资产合计"),
        "current_liabilities": ("TOTAL_CURRENT_LIAB", "流动负债合计"),
    },
    "income": {
        "revenue": ("OPERATE_INCOME", "营业收入"),
        "operating_cost": ("OPERATE_COST", "营业成本"),
        "net_profit": ("NETPROFIT", "净利润"),
        "parent_net_profit": ("PARENT_NETPROFIT", "归属于母公司股东的净利润"),
    },
    "cashflow": {
        "operating_cash_flow": ("NETCASH_OPERATE", "经营活动产生的现金流量净额"),
    },
}

CACHE_MAX_AGE = timedelta(days=7)
_CACHE_VERSION = 1
_EMPTY_VALUES = frozenset({"", "-", "--", "–", "—", "不适用", "n/a", "none", "null", "nan"})
_AMOUNT = re.compile(
    r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
)


class DataFetchError(RuntimeError):
    """A statement source could not be read with its expected structure."""


def market_symbol(ticker: str) -> str:
    """Validate a six-digit A-share code and add the AKShare market prefix."""
    if re.fullmatch(r"[0-9]{6}", ticker) is None:
        raise ValueError(f"证券代码须为六位数字：{ticker!r}")
    if ticker.startswith(("60", "68")):
        return f"SH{ticker}"
    if ticker.startswith(("00", "30")):
        return f"SZ{ticker}"
    if ticker.startswith(("920", "43", "83", "87")):
        return f"BJ{ticker}"
    raise ValueError(f"无法识别 A 股交易所前缀：{ticker}")


def display_path(path: Path) -> str:
    """Prefer a repository-relative trace path when possible."""
    resolved = path.resolve()
    if resolved.is_relative_to(PROJECT_ROOT):
        return resolved.relative_to(PROJECT_ROOT).as_posix()
    return resolved.as_posix()


def _amount_text(raw: str) -> str:
    return unicodedata.normalize("NFKC", raw).strip().replace("−", "-")


def is_missing_amount(raw: str) -> bool:
    return _amount_text(raw).casefold() in _EMPTY_VALUES


def parse_amount(raw: str) -> Decimal | None:
    """Parse a known yuan-denominated source cell without imputation."""
    candidate = _amount_text(raw)
    if _AMOUNT.fullmatch(candidate) is None:
        return None
    try:
        value = Decimal(candidate.replace(",", ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _read_cache(path: Path, endpoint: str, symbol: str) -> list[dict[str, str]] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        if (payload.get("version"), payload.get("endpoint"), payload.get("symbol")) != (
            _CACHE_VERSION, endpoint, symbol
        ):
            return None
        retrieved = datetime.fromisoformat(payload["retrieved_at"])
        if not timedelta() <= datetime.now(timezone.utc) - retrieved < CACHE_MAX_AGE:
            return None
        records = payload["records"]
        if isinstance(records, list) and records and all(
            isinstance(row, dict) and "REPORT_DATE" in row
            and all(isinstance(value, str) for value in row.values())
            for row in records
        ):
            return records
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def _write_cache(
    path: Path, records: list[dict[str, str]], endpoint: str, symbol: str
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": _CACHE_VERSION,
        "endpoint": endpoint,
        "symbol": symbol,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "records": records,
    }
    pending: Path | None = None
    try:
        with NamedTemporaryFile(
            dir=path.parent, mode="w", encoding="utf-8", suffix=".tmp", delete=False
        ) as stream:
            pending = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _fetch_cached(
    path: Path, ticker: str, statement: str, refresh: bool,
) -> list[dict[str, str]]:
    endpoint = ENDPOINTS[statement]
    symbol = market_symbol(ticker)
    if not refresh:
        cached = _read_cache(path, endpoint, symbol)
        if cached is not None:
            return cached

    try:
        import akshare
        import pandas as pd

        frame = getattr(akshare, endpoint)(symbol=symbol)
    except Exception as exc:
        raise DataFetchError(
            f"{symbol} {endpoint} 请求失败（{type(exc).__name__}）。"
            "请检查网络和上游服务，可用 --offline-demo 运行模拟样例。"
        ) from exc
    if not isinstance(frame, pd.DataFrame) or frame.empty or "REPORT_DATE" not in frame:
        raise DataFetchError(f"{symbol} {endpoint} 未返回带 REPORT_DATE 的有效报表。")
    if not frame.columns.is_unique:
        raise DataFetchError(f"{symbol} {endpoint} 返回了重复字段。")
    if "CURRENCY" in frame and any(
        value.strip() not in {"", "CNY", "RMB", "人民币", "元", "人民币元"}
        for value in frame["CURRENCY"].dropna().astype(str)
    ):
        raise DataFetchError(f"{symbol} {endpoint} 返回了非人民币报表。")
    records = [
        {str(label): "" if pd.isna(cell) else str(cell) for label, cell in zip(frame.columns, row)}
        for row in frame.itertuples(index=False, name=None)
    ]
    if any(row.get("SECURITY_CODE", ticker) != ticker for row in records):
        raise DataFetchError(f"{symbol} {endpoint} 的证券代码与请求不一致。")
    if not any(_annual_year(row["REPORT_DATE"]) for row in records):
        raise DataFetchError(f"{symbol} {endpoint} 未返回可识别的年末报告日期。")
    _write_cache(path, records, endpoint, symbol)
    return records


def _annual_year(report_date: str) -> int | None:
    match = re.fullmatch(r"([0-9]{4})-12-31(?:[ T].*)?", report_date.strip())
    return int(match[1]) if match else None


def _publication_date(row: dict[str, str]) -> date:
    dates = []
    for column in ("UPDATE_DATE", "NOTICE_DATE"):
        try:
            dates.append(date.fromisoformat(row.get(column, "")[:10]))
        except ValueError:
            continue
    return max(dates, default=date.min)


def _select_annual_rows(
    records: list[dict[str, str]], columns: Sequence[str], *, offline: bool, location: str,
) -> dict[int, tuple[int, dict[str, str]]]:
    date_column = "报告期" if offline else "REPORT_DATE"
    periods: dict[int, list[tuple[int, dict[str, str]]]] = defaultdict(list)
    for index, row in enumerate(records, start=2 if offline else 1):
        year = _annual_year(row[date_column])
        if year is not None:
            periods[year].append((index, row))
    selected = {}
    for year, candidates in periods.items():
        newest = max(_publication_date(row) for _, row in candidates)
        latest = [(position, row) for position, row in candidates if _publication_date(row) == newest]
        signatures = {tuple(row.get(column) for column in columns) for _, row in latest}
        if len(signatures) != 1:
            raise DataFetchError(f"{location} {year} 年存在无法区分版本的重复报表记录。")
        selected[year] = latest[0]
    return selected


def load_statements(
    companies: Sequence[Company],
    years: Sequence[int],
    *,
    offline: bool = False,
    cache_dir: Path = PROJECT_ROOT / "data" / "cache",
    refresh: bool = False,
) -> list[AnnualStatements]:
    """Return one record per requested company and year, including missing fields."""
    demo_records: dict[str, list[dict[str, str]]] = {}
    if offline:
        known_tickers = {company.ticker for company in DEFAULT_COMPANIES}
        unknown = {company.ticker for company in companies} - known_tickers
        if unknown:
            raise ValueError(f"离线样例未收录证券代码：{', '.join(sorted(unknown))}")
        for statement in ENDPOINTS:
            path = SAMPLE_DIR / f"{statement}.csv"
            with path.open(encoding="utf-8-sig", newline="") as stream:
                demo_records[statement] = list(csv.DictReader(stream))

    annual = []
    for company in companies:
        market_symbol(company.ticker)
        fields_by_year: dict[int, dict[str, FieldValue]] = {year: {} for year in years}
        source_name = company.name
        for statement, fields in STATEMENT_FIELDS.items():
            if offline:
                path = SAMPLE_DIR / f"{statement}.csv"
                # Select from the full CSV to retain physical CSV row numbers.
                records = [
                    row if row["证券代码"] == company.ticker else {**row, "报告期": ""}
                    for row in demo_records[statement]
                ]
                source = "离线模拟三大报表"
            else:
                path = cache_dir / company.ticker / f"{statement}.json"
                records = _fetch_cached(path, company.ticker, statement, refresh)
                source = f"AKShare / 东方财富 / {ENDPOINTS[statement]}"
                if source_name == company.ticker:
                    source_name = next(
                        (row["SECURITY_NAME_ABBR"] for row in records if row.get("SECURITY_NAME_ABBR")),
                        company.ticker,
                    )

            field_index = int(offline)
            location = display_path(path)
            chosen = _select_annual_rows(
                records, [aliases[field_index] for aliases in fields.values()],
                offline=offline, location=location,
            )
            for year, result in fields_by_year.items():
                position = chosen.get(year)
                row = position[1] if position is not None else {}
                unit = row.get("金额单位", "元")
                if unit != "元":
                    raise DataFetchError(f"{location} {year} 年的单位 {unit!r} 有误，应为人民币元。")
                for field, aliases in fields.items():
                    label = aliases[field_index]
                    raw = row.get(label, "")
                    row_location = (
                        f"{location} · 第 {position[0]} 行 · {year}-12-31 · {label}"
                        if position is not None
                        else f"{location} · {company.ticker} · {year}-12-31 无记录"
                    )
                    if position is not None and label not in row:
                        row_location += "（源表无该列）"
                    result[field] = FieldValue(
                        value=parse_amount(raw),
                        source=SourceRef(source, statement, label, raw, unit, row_location),
                    )
        resolved = Company(company.ticker, source_name)
        annual.extend(AnnualStatements(resolved, year, fields) for year, fields in fields_by_year.items())
    return annual
