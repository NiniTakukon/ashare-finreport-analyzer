import json
import sys
from decimal import Decimal
from types import SimpleNamespace

import pandas as pd
import pytest

from src.data_fetcher import (
    DEFAULT_COMPANIES,
    ENDPOINTS,
    STATEMENT_FIELDS,
    DataFetchError,
    load_statements,
    market_symbol,
    parse_amount,
)
from src.models import Company


@pytest.mark.parametrize(("ticker", "symbol"), [
    ("601006", "SH601006"), ("001213", "SZ001213"), ("920002", "BJ920002"),
])
def test_exchange_symbols_preserve_zeros(ticker, symbol):
    assert market_symbol(ticker) == symbol


@pytest.mark.parametrize("ticker", ["1213", "900901", "../foo", "６０１００６"])
def test_invalid_tickers_are_rejected(ticker):
    with pytest.raises(ValueError):
        market_symbol(ticker)


@pytest.mark.parametrize(("raw", "expected"), [
    (" １２,３４５.６７ ", Decimal("12345.67")), ("−0.01", Decimal("-0.01")),
    ("0", Decimal(0)), ("1.2e3", Decimal("1200")), ("1,00", None),
    ("--", None), ("NaN", None), ("Infinity", None),
])
def test_source_amount_normalization(raw, expected):
    assert parse_amount(raw) == expected


def _install_provider(monkeypatch, ticker):
    calls = []
    provider = SimpleNamespace()
    for statement, endpoint in ENDPOINTS.items():
        provider_fields = [upstream for upstream, _ in STATEMENT_FIELDS[statement].values()]

        def endpoint_stub(symbol, keys=provider_fields, source=endpoint):
            calls.append((symbol, source))
            return pd.DataFrame([
                {"REPORT_DATE": "2025-09-30", "SECURITY_CODE": ticker,
                 **dict.fromkeys(keys, "999999")},
                {"REPORT_DATE": "2024-12-31", "SECURITY_CODE": ticker,
                 "SECURITY_NAME_ABBR": "缓存测试", "UPDATE_DATE": "2025-04-29",
                 **dict.fromkeys(keys, "1234.50")},
                {"REPORT_DATE": "2024-12-31", "SECURITY_CODE": ticker,
                 "SECURITY_NAME_ABBR": "缓存测试", "UPDATE_DATE": "2025-05-02",
                 **dict.fromkeys(keys, "1234.56")},
            ])

        setattr(provider, endpoint, endpoint_stub)
    monkeypatch.setitem(sys.modules, "akshare", provider)
    return calls


def test_cache_reuses_exact_payload_and_filters_quarters(tmp_path, monkeypatch):
    ticker = "001213"
    calls = _install_provider(monkeypatch, ticker)
    company = Company(ticker, ticker)
    all_years = [2024, 2025]
    statements = load_statements([company], all_years, cache_dir=tmp_path)
    assert len(calls) == 3
    assert {symbol for symbol, _ in calls} == {"SZ001213"}
    assert statements[0].company.name == "缓存测试"
    assert statements[1].fields["revenue"].value is None
    field = statements[0].fields["revenue"]
    assert field.value == Decimal("1234.56")
    assert field.source.row_label == "OPERATE_INCOME"
    assert field.source.raw_unit == "元"
    assert field.source.raw_value == "1234.56"
    assert "第 3 行" in field.source.location

    cache_file = tmp_path / ticker / "income.json"
    cached = json.loads(cache_file.read_text(encoding="utf-8"))
    assert cached["symbol"] == "SZ001213"
    assert cached["records"][2]["OPERATE_INCOME"] == "1234.56"
    assert load_statements([company], all_years, cache_dir=tmp_path) == statements
    assert len(calls) == 3
    load_statements([company], all_years, cache_dir=tmp_path, refresh=True)
    assert len(calls) == 6

    cache_file.write_text("{broken", encoding="utf-8")
    assert load_statements([company], all_years, cache_dir=tmp_path) == statements
    assert calls[-1] == ("SZ001213", ENDPOINTS["income"])


def test_provider_failure_is_visible(tmp_path, monkeypatch):
    def fail(symbol):
        raise ConnectionError(symbol)

    fake = SimpleNamespace(**{ENDPOINTS["balance"]: fail})
    monkeypatch.setitem(sys.modules, "akshare", fake)
    with pytest.raises(DataFetchError, match="请求失败"):
        load_statements(DEFAULT_COMPANIES[:1], [2025], cache_dir=tmp_path)
    assert not list(tmp_path.rglob("*.json"))


def test_demo_has_three_statements_and_four_years_without_online_provider(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "akshare", None)
    annual = load_statements(
        DEFAULT_COMPANIES, [2022, 2023, 2024, 2025], offline=True, cache_dir=tmp_path,
    )
    assert len(annual) == 20
    assert {entry.source.statement for entry in annual[0].fields.values()} == {
        "income", "balance", "cashflow",
    }
    assert all(entry.value is not None for row in annual for entry in row.fields.values())
    assert all("离线" in entry.source.data_source for row in annual for entry in row.fields.values())
    assert not list(tmp_path.iterdir())
