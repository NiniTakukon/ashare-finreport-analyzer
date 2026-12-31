"""Small exact statement fixtures shared by the financial engine tests."""

from decimal import Decimal

import pytest

from src.data_fetcher import STATEMENT_FIELDS
from src.models import AnnualStatements, Company, FieldValue, SourceRef


@pytest.fixture
def snapshot():
    def build(year: int, amounts: dict[str, str | None], ticker: str = "601006") -> AnnualStatements:
        fields = {}
        for statement, entries in STATEMENT_FIELDS.items():
            for key, (_, label) in entries.items():
                value = amounts.get(key)
                fields[key] = FieldValue(
                    Decimal(value) if value is not None else None,
                    SourceRef("单测原表", statement, label, value or "", "元", f"R{year}!{key}"),
                )
        return AnnualStatements(Company(ticker, "测试公司"), year, fields)
    return build
