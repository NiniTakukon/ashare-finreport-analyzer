"""Reconcile structured statements, ratio components and PDF source cells."""

from collections.abc import Mapping, Sequence
from decimal import Decimal, localcontext

from .data_fetcher import is_missing_amount, parse_amount
from .metrics import FINANCIAL_CONTEXT, field_input, metric_inputs, ratio_components
from .models import (
    AnnualStatements,
    FIELD_LABELS,
    MetricInput,
    MetricRow,
    MetricValue,
    ParsedReport,
    PDFCell,
    ValidationResult,
)

_BALANCE_FIELDS = ("total_assets", "total_liabilities", "total_equity")
_RATIO_TOLERANCE = Decimal("1e-30")
_PDF_TOLERANCE_FLOOR = Decimal("0.01")


def validate_accounting_equation(statement: AnnualStatements) -> ValidationResult:
    ticker, year = statement.company.ticker, statement.year
    inputs = tuple(field_input(statement, ticker, year, field) for field in _BALANCE_FIELDS)
    assets, liabilities, equity = (item.value for item in inputs)
    rule = "会计恒等式"
    subject = "资产总计 = 负债合计 + 所有者权益合计"
    if assets is None or liabilities is None or equity is None:
        return ValidationResult(
            ticker, year, rule, subject, None, assets, None, None, "MISSING_INPUT",
            "勾稽所需科目缺失。", inputs,
        )

    with localcontext(FINANCIAL_CONTEXT):
        expected = liabilities + equity
        difference = expected - assets
        tolerance = max(Decimal(1), abs(assets) * Decimal("1e-10"))
    return ValidationResult(
        ticker, year, rule, subject, expected, assets, difference, tolerance,
        "PASS" if difference.copy_abs() <= tolerance else "MISMATCH",
        "差额 = 负债与权益之和 − 资产总计。", inputs,
    )


def validate_fields(statement: AnnualStatements) -> list[ValidationResult]:
    checks = []
    ticker, year = statement.company.ticker, statement.year
    for field, label in FIELD_LABELS.items():
        item = field_input(statement, ticker, year, field)
        raw = item.source.raw_value if item.source is not None else ""
        parsed = parse_amount(raw)
        if item.source is not None and item.source.raw_unit != "元":
            status, detail = "UNIT_MISMATCH", "源数据金额单位应为人民币元。"
        elif is_missing_amount(raw) and item.value is None:
            status, detail = "FIELD_MISSING", "源表字段或数值缺失，计算保留为空。"
        elif parsed is None:
            status, detail = "INVALID_AMOUNT", "原始单元格无法解析为人民币金额。"
        elif parsed != item.value:
            status, detail = "MISMATCH", "标准值与原始单元格解析结果不一致。"
        else:
            status, detail = "PASS", "标准值与原始单元格解析结果一致。"
        checks.append(ValidationResult(
            ticker, year, "字段校验", label, item.value, parsed, None, None, status, detail, (item,),
        ))
    return checks


def _formula_check(
    ticker: str, year: int, metric: str, actual: MetricValue, inputs: tuple[MetricInput, ...],
    numerator: Decimal | None, denominator: Decimal | None,
) -> ValidationResult:
    with localcontext(FINANCIAL_CONTEXT):
        if numerator is None or denominator is None:
            expected, reason = None, "MISSING_INPUT"
        elif denominator == 0:
            expected, reason = None, "ZERO_DENOMINATOR"
        else:
            expected, reason = numerator / denominator, ""

        difference = (
            actual.value - expected if actual.value is not None and expected is not None else None
        )
        tolerance = _RATIO_TOLERANCE * max(abs(expected), Decimal(1)) if expected is not None else None
        value_ok = (
            abs(difference) <= tolerance
            if difference is not None and tolerance is not None
            else actual.value is None and expected is None
        )
    records_ok = (actual.numerator, actual.denominator, actual.inputs, actual.reason) == (
        numerator, denominator, inputs, reason
    )
    status = (reason or "PASS") if records_ok and value_ok else "MISMATCH"
    detail = {
        "PASS": "分子、分母、来源和比率一致。",
        "MISSING_INPUT": "公式输入缺失，指标保留为空。",
        "ZERO_DENOMINATOR": "分母为零，指标保留为空。",
        "MISMATCH": "指标、公式分量或输入来源与源报表复算不一致。",
    }[status]
    return ValidationResult(
        ticker, year, "比率公式", metric, actual.value, expected, difference, tolerance,
        status, detail, inputs,
    )


def validate_formulas(
    rows: Sequence[MetricRow], annual: Sequence[AnnualStatements]
) -> list[ValidationResult]:
    statements = {(record.company.ticker, record.year): record for record in annual}
    checks = []
    peers_by_year: dict[int, list[MetricRow]] = {}
    for row in rows:
        if row.company is not None:
            peers_by_year.setdefault(row.year, []).append(row)
    for row in rows:
        for metric, value in row.metrics.items():
            if row.company is None:
                ticker = "行业均值"
                peers = [peer.metrics[metric] for peer in peers_by_year.get(row.year, ())
                         if peer.metrics[metric].value is not None]
                inputs = tuple(item for peer in peers for item in peer.inputs)
                with localcontext(FINANCIAL_CONTEXT):
                    numerator = sum((peer.value for peer in peers), start=Decimal(0)) if peers else None
                denominator = Decimal(len(peers))
            else:
                ticker = row.company.ticker
                inputs = metric_inputs(
                    metric, statements[ticker, row.year], statements.get((ticker, row.year - 1))
                )
                numerator, denominator = ratio_components(metric, inputs)
            checks.append(_formula_check(ticker, row.year, metric, value, inputs, numerator, denominator))
    return checks


def _cell_location(cell: PDFCell) -> str:
    return f"第 {cell.page_num} 页第 {cell.table_index} 表 ({cell.row_index}, {cell.column_index})"


def cross_check_pdf(
    statement: AnnualStatements, field: str, report: ParsedReport | None
) -> ValidationResult:
    """Compare a single yuan amount and keep the exact rendered PDF cell."""
    ticker, year = statement.company.ticker, statement.year
    item = field_input(statement, ticker, year, field)
    rule, subject = "PDF 原表交叉比对", FIELD_LABELS[field]
    if report is None:
        return ValidationResult(
            ticker, year, rule, subject, item.value, None, None, None, "PDF_NOT_PROVIDED",
            "该年度没有可用于比对的年报 PDF。", (item,),
        )

    candidates = [cell for cell in report.cells if cell.field == field and cell.year == year]
    cells = [cell for cell in candidates if cell.value is not None and cell.value_unit == "元"]
    if not cells:
        return ValidationResult(
            ticker, year, rule, subject, item.value, None, None, None, "PDF_FIELD_NOT_FOUND",
            "PDF 摘要表未找到该年度可识别的人民币原值。", (item,),
            candidates[0] if candidates else None, report.pdf_file,
        )

    cell = min(cells, key=lambda candidate: candidate.rounding)
    if any(other.value != cell.value for other in cells):
        locations = "、".join(_cell_location(candidate) for candidate in cells)
        return ValidationResult(
            ticker, year, rule, subject, item.value, None, None, None, "PDF_AMBIGUOUS",
            f"同年度同科目存在不一致的 PDF 候选值。候选位置为 {locations}。", (item,), cell, report.pdf_file,
        )

    if item.value is None:
        return ValidationResult(
            ticker, year, rule, subject, None, cell.value, None, None, "MISSING_INPUT",
            "三大报表该科目缺值，已留存 PDF 证据。", (item,), cell, report.pdf_file,
        )
    with localcontext(FINANCIAL_CONTEXT):
        tolerance = max(_PDF_TOLERANCE_FLOOR, cell.rounding)
        difference = item.value - cell.value
    return ValidationResult(
        ticker, year, rule, subject, item.value, cell.value, difference, tolerance,
        "MATCH" if difference.copy_abs() <= tolerance else "MISMATCH",
        f"源报表值减 PDF 值。PDF 原表单位为 {cell.unit}。", (item,), cell, report.pdf_file,
    )


def validate_all(
    annual: Sequence[AnnualStatements], rows: Sequence[MetricRow], years: Sequence[int],
    reports: Mapping[tuple[str, int], ParsedReport],
) -> list[ValidationResult]:
    checks = []
    for statement in annual:
        ticker, year = statement.company.ticker, statement.year
        checks.extend(validate_fields(statement))
        checks.append(validate_accounting_equation(statement))
        if year not in years:
            continue
        report = reports.get((ticker, year))
        if report is None:
            for (code, period), newer in sorted(reports.items()):
                if code == ticker and period > year and any(cell.year == year for cell in newer.cells):
                    report = newer
                    break
        checks.extend(cross_check_pdf(statement, field, report) for field in FIELD_LABELS)
    checks.extend(validate_formulas(rows, annual))
    return checks
