"""Shared records carrying data and its lineage through the analysis."""

from dataclasses import dataclass
from decimal import Decimal

STATEMENT_LABELS = {
    "balance": "资产负债表",
    "income": "利润表",
    "cashflow": "现金流量表",
}

FIELD_LABELS = {
    "total_assets": "资产总计",
    "total_liabilities": "负债合计",
    "total_equity": "所有者权益合计",
    "parent_equity": "归母股东权益",
    "current_assets": "流动资产合计",
    "current_liabilities": "流动负债合计",
    "revenue": "营业收入",
    "operating_cost": "营业成本",
    "net_profit": "净利润（合并）",
    "parent_net_profit": "归母净利润",
    "operating_cash_flow": "经营活动产生的现金流量净额",
}

METRIC_LABELS = {
    "gross_margin": "毛利率",
    "net_margin": "净利率",
    "roe": "ROE",
    "debt_to_assets": "资产负债率",
    "current_ratio": "流动比率",
    "revenue_yoy": "营业收入同比增长率",
    "parent_profit_yoy": "归母净利润同比增长率",
    "ocf_to_net_profit": "经营现金流／净利润",
}

MULTIPLE_METRICS = frozenset({"current_ratio", "ocf_to_net_profit"})
PDF_MONEY_FACTORS = {
    "元": Decimal(1), "千元": Decimal(1_000), "万元": Decimal(10_000),
    "十万元": Decimal(100_000), "百万元": Decimal(1_000_000), "千万元": Decimal(10_000_000),
    "亿元": Decimal(100_000_000), "十亿元": Decimal(10_000_000_000),
}


@dataclass(frozen=True, slots=True)
class Company:
    ticker: str
    name: str


@dataclass(frozen=True, slots=True)
class SourceRef:
    data_source: str
    statement: str
    row_label: str
    raw_value: str
    raw_unit: str
    location: str


@dataclass(frozen=True, slots=True)
class FieldValue:
    value: Decimal | None
    source: SourceRef


@dataclass(frozen=True, slots=True)
class AnnualStatements:
    company: Company
    year: int
    fields: dict[str, FieldValue]


@dataclass(frozen=True, slots=True)
class PDFCell:
    field: str | None
    year: int
    value: Decimal | None
    unit: str
    rounding: Decimal
    pdf_file: str
    page_num: int
    table_index: int
    row_label: str
    raw_cell_text: str
    row_index: int
    column_index: int

    @property
    def value_unit(self) -> str:
        return "元" if self.unit in PDF_MONEY_FACTORS else self.unit


@dataclass(frozen=True, slots=True)
class TextSection:
    title: str
    page_num: int
    text: str


@dataclass(frozen=True, slots=True)
class ParsedReport:
    pdf_file: str
    pages: dict[int, str]
    cells: tuple[PDFCell, ...]
    sections: tuple[TextSection, ...]


@dataclass(frozen=True, slots=True)
class MetricInput:
    ticker: str
    year: int
    field: str
    value: Decimal | None
    source: SourceRef | None


@dataclass(frozen=True, slots=True)
class MetricValue:
    value: Decimal | None
    numerator: Decimal | None
    denominator: Decimal | None
    inputs: tuple[MetricInput, ...]
    reason: str = ""


@dataclass(frozen=True, slots=True)
class MetricRow:
    company: Company | None
    year: int
    metrics: dict[str, MetricValue]


@dataclass(frozen=True, slots=True)
class ValidationResult:
    ticker: str
    year: int
    rule: str
    subject: str
    calculated: Decimal | None
    reported: Decimal | None
    difference: Decimal | None
    tolerance: Decimal | None
    status: str
    detail: str = ""
    inputs: tuple[MetricInput, ...] = ()
    pdf_cell: PDFCell | None = None
    pdf_file: str | None = None


@dataclass(frozen=True, slots=True)
class Anomaly:
    ticker: str
    year: int
    metric: str
    tag: str
    detail: str
    value: Decimal | None = None
    previous_value: Decimal | None = None
    change: Decimal | None = None


@dataclass(frozen=True, slots=True)
class RiskItem:
    company: str
    risk_category: str
    summary: str
    evidence_quote: str
    page_num: int
    pdf_file: str
    section: str


@dataclass(frozen=True, slots=True)
class RiskResult:
    items: tuple[RiskItem, ...]
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReportRisk:
    company: Company
    year: int
    item: RiskItem


@dataclass(frozen=True, slots=True)
class AnalysisFact:
    fact_id: str
    text: str
    kind: str
    values: tuple[tuple[str, str], ...] = ()
