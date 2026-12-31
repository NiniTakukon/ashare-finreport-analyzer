from dataclasses import replace
from decimal import Decimal

import pytest

from src.data_fetcher import SAMPLE_DIR
from src.metrics import calculate_rows
from src.models import ParsedReport
from src.pdf_parser import parse_pdf
from src.validator import (
    cross_check_pdf,
    validate_accounting_equation,
    validate_fields,
    validate_formulas,
)


@pytest.mark.parametrize(("equity", "status", "difference"), [
    ("589.40", "PASS", Decimal("-0.60")),
    ("585", "MISMATCH", Decimal("-5")),
    (None, "MISSING_INPUT", None),
])
def test_balance_sheet_equation_reports_cents_and_tolerance(snapshot, equity, status, difference):
    row = snapshot(2025, {"total_assets": "1000", "total_liabilities": "410", "total_equity": equity})
    check = validate_accounting_equation(row)
    assert check.status == status
    assert check.difference == difference
    assert len(check.inputs) == 3


def test_field_checks_catch_malformed_and_changed_amounts(snapshot):
    row = snapshot(2025, {"revenue": "100", "operating_cost": "50", "net_profit": "12"})
    revenue = row.fields["revenue"]
    row.fields["revenue"] = replace(revenue, value=Decimal("99"))
    cost = row.fields["operating_cost"]
    row.fields["operating_cost"] = replace(cost, value=None, source=replace(cost.source, raw_value="1,00"))
    profit = row.fields["net_profit"]
    row.fields["net_profit"] = replace(profit, source=replace(profit.source, raw_unit="万元"))
    checks = {check.inputs[0].field: check for check in validate_fields(row)}
    assert checks["revenue"].status == "MISMATCH"
    assert checks["operating_cost"].status == "INVALID_AMOUNT"
    assert checks["current_assets"].status == "FIELD_MISSING"
    assert checks["net_profit"].status == "UNIT_MISMATCH"


def test_formula_check_detects_tampered_value_and_approves_null_guards(snapshot):
    current = snapshot(2025, {"revenue": "100", "net_profit": "30",
                              "current_assets": "50", "current_liabilities": "0"})
    rows = calculate_rows([current], [2025])
    rows[0].metrics["net_margin"] = replace(rows[0].metrics["net_margin"], value=Decimal("0.10"))
    audit = {
        record.subject: record for record in validate_formulas(rows, [current]) if record.ticker == "601006"
    }
    assert audit["net_margin"].status == "MISMATCH"
    assert audit["net_margin"].reported == Decimal("0.3")
    assert audit["current_ratio"].status == "ZERO_DENOMINATOR"
    assert audit["revenue_yoy"].status == "MISSING_INPUT"


def test_pdf_cross_check_units_tolerance_and_exact_location(snapshot):
    path = SAMPLE_DIR / "reports" / "601333_2025.pdf"
    report = parse_pdf(path, 2025)
    annual = snapshot(2025, {"revenue": "20850010049"})
    checked = cross_check_pdf(annual, "revenue", report)
    assert checked.status == "MATCH"
    assert checked.reported == Decimal("20850010000")
    assert checked.tolerance == Decimal("50")
    assert checked.difference == Decimal("49")
    assert checked.pdf_cell.page_num == 1
    assert checked.pdf_cell.table_index >= 1
    assert checked.pdf_cell.row_label == "营业收入"
    assert checked.pdf_cell.raw_cell_text == "2,085,001.00"
    assert checked.pdf_cell.pdf_file == str(path)
    assert checked.inputs[0].source.raw_value == "20850010049"

    mismatch = cross_check_pdf(snapshot(2025, {"revenue": "20850000000"}), "revenue", report)
    assert mismatch.status == "MISMATCH"
    assert mismatch.difference == Decimal("-10000")
    assert cross_check_pdf(annual, "revenue", None).status == "PDF_NOT_PROVIDED"
    assert cross_check_pdf(annual, "total_liabilities", report).status == "PDF_FIELD_NOT_FOUND"
    assert cross_check_pdf(snapshot(2025, {}), "revenue", report).status == "MISSING_INPUT"


def test_pdf_disagreeing_candidates_receive_ambiguous_status(snapshot):
    pdf = parse_pdf(SAMPLE_DIR / "reports" / "601333_2025.pdf", 2025)
    original = next(cell for cell in pdf.cells if cell.field == "revenue" and cell.year == 2025)
    other = replace(original, value=Decimal("20850000000"), page_num=2, raw_cell_text="2,085,000.00")
    report = ParsedReport(pdf.pdf_file, pdf.pages, (original, other), ())
    result = cross_check_pdf(snapshot(2025, {"revenue": "20850000000"}), "revenue", report)
    assert result.status == "PDF_AMBIGUOUS"
    assert result.reported is None
    assert "第 2 页" in result.detail
