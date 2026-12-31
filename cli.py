"""Command-line entry point for annual A-share peer analysis."""

import argparse
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import load_dotenv

from src.data_fetcher import (
    DEFAULT_COMPANIES,
    PROJECT_ROOT,
    SAMPLE_DIR,
    SAMPLE_YEARS,
    DataFetchError,
    load_statements,
    market_symbol,
)
from src.exporter import export_brief, export_workpaper
from src.llm_extractor import create_extractor
from src.metrics import analysis_facts, calculate_rows, detect_anomalies
from src.models import Company, ParsedReport, ReportRisk, ValidationResult
from src.pdf_parser import parse_pdf
from src.validator import validate_all

_LOG = logging.getLogger(__name__)


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="上市公司财报智能解析与财务指标对比工具")
    parser.add_argument("--offline-demo", action="store_true", help="使用内置模拟数据，全程离线")
    parser.add_argument("--mock-llm", action="store_true", help="使用本地关键词和文字规则")
    parser.add_argument("--tickers", nargs="+", help="六位证券代码，可用空格或逗号分隔")
    parser.add_argument("--config", type=Path, help="包含 companies 列表的 UTF-8 JSON 配置")
    parser.add_argument("--end-year", type=int, help="最后一个报告年度，向前展示三个完整年度")
    parser.add_argument("--pdf-dir", type=Path, help="可选本地年报目录，文件名为 证券代码_年度.pdf")
    parser.add_argument("--output-dir", type=Path, default=Path("output"), help="输出目录（默认 output）")
    parser.add_argument("--cache-dir", type=Path, default=PROJECT_ROOT / "data" / "cache", help="在线报表缓存目录")
    parser.add_argument("--refresh-cache", action="store_true", help="重新请求在线报表并更新缓存")
    return parser.parse_args(argv)


def _configured_companies(path: Path) -> list[Company]:
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    entries = config.get("companies") if isinstance(config, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("配置文件须包含非空的 companies 列表。")
    companies = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("ticker"), str):
            raise ValueError("companies 的每一项须有字符串 ticker，以保留前导零。")
        ticker = entry["ticker"].strip()
        name = entry.get("name", ticker)
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{ticker} 的 name 须为非空字符串。")
        companies.append(Company(ticker, name.strip()))
    return companies


def _companies(args: argparse.Namespace) -> list[Company]:
    configured = _configured_companies(args.config) if args.config else list(DEFAULT_COMPANIES)
    names = {company.ticker: company.name for company in (*DEFAULT_COMPANIES, *configured)}
    if args.tickers:
        tickers = [ticker.strip() for text in args.tickers for ticker in text.replace("，", ",").split(",")]
        companies = [Company(ticker, names.get(ticker, ticker)) for ticker in tickers]
    else:
        companies = configured
    seen = set()
    for company in companies:
        market_symbol(company.ticker)
        if company.ticker in seen:
            raise ValueError(f"证券代码重复：{company.ticker}")
        seen.add(company.ticker)
    return companies


def _report_years(args: argparse.Namespace) -> tuple[int, ...]:
    if args.offline_demo:
        if args.end_year not in {None, SAMPLE_YEARS[-1]}:
            raise ValueError("离线样例的展示年度固定为 2023 至 2025 年。")
        return SAMPLE_YEARS
    last_completed = datetime.now(timezone(timedelta(hours=8))).year - 1
    end_year = last_completed if args.end_year is None else args.end_year
    if not 4 <= end_year <= last_completed:
        raise ValueError(f"结束年度须属于已结束的会计年度（最晚 {last_completed} 年）。")
    return tuple(range(end_year - 2, end_year + 1))


def _read_reports(
    directory: Path | None, companies: Sequence[Company], years: Sequence[int]
) -> dict[tuple[str, int], ParsedReport]:
    reports = {}
    if directory is None:
        return reports
    if not directory.is_dir():
        raise ValueError(f"年报目录不存在或无法读取：{directory}")
    for company in companies:
        for year in years:
            path = directory / f"{company.ticker}_{year}.pdf"
            if path.is_file():
                try:
                    resolved = path.resolve()
                    working_dir = Path.cwd()
                    source_path = resolved.relative_to(working_dir) if resolved.is_relative_to(working_dir) else resolved
                    reports[company.ticker, year] = parse_pdf(source_path, year)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise ValueError(f"无法解析年报 {path}（{type(exc).__name__}）。") from exc
    if not reports:
        _LOG.warning("年报目录中未找到所选公司和年度的 PDF。")
    return reports


def _run(args: argparse.Namespace) -> tuple[Path, Path]:
    companies = _companies(args)
    years = _report_years(args)
    annual = load_statements(
        companies, (years[0] - 1, *years), offline=args.offline_demo,
        cache_dir=args.cache_dir, refresh=args.refresh_cache,
    )
    report_dir = args.pdf_dir
    if report_dir is None and args.offline_demo:
        report_dir = SAMPLE_DIR / "reports"
    company_by_ticker = {record.company.ticker: record.company for record in annual}
    reports = _read_reports(report_dir, tuple(company_by_ticker.values()), years)

    # The numeric engine and its checks finish before the narrative adapter runs.
    rows = calculate_rows(annual, years)
    checks = validate_all(annual, rows, years, reports)
    anomalies = detect_anomalies(rows, annual)
    facts = analysis_facts(rows, anomalies)

    mock = args.offline_demo or args.mock_llm
    if not mock:
        load_dotenv(PROJECT_ROOT / ".env")
    extractor = create_extractor(mock=mock)
    risks = []
    for (ticker, year), report in reports.items():
        company = company_by_ticker[ticker]
        result = extractor.extract_risks(company, report)
        risks.extend(ReportRisk(company, year, item) for item in result.items)
        checks.extend(
            ValidationResult(
                ticker, year, "风险提取与引用校验", "风险条款",
                None, None, None, None, "RISK_REVIEW", issue, pdf_file=report.pdf_file,
            )
            for issue in result.issues
        )
    annotations = extractor.summarize(facts)

    # Stage both files before replacing existing deliverables.
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output_dir, prefix=".build-") as staged:
        workpaper = export_workpaper(
            Path(staged), rows=rows, annual=annual, checks=checks, anomalies=anomalies,
            risks=risks, pdf_cells=[cell for report in reports.values() for cell in report.cells],
            years=years, offline=args.offline_demo,
        )
        brief = export_brief(
            Path(staged), rows=rows, checks=checks, anomalies=anomalies, risks=risks,
            facts=facts, annotations=annotations, years=years, offline=args.offline_demo,
        )
        final_workpaper = workpaper.replace(args.output_dir / workpaper.name)
        final_brief = brief.replace(args.output_dir / brief.name)
    return final_workpaper, final_brief


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    args = _arguments(argv)
    try:
        files = _run(args)
    except (DataFetchError, ValueError, OSError) as exc:
        _LOG.error("%s", exc)
        return 1
    for path in files:
        print(f"已生成 {path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
