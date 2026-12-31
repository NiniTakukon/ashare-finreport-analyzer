"""Compute ratios, peer means and alert facts using Decimal arithmetic."""

from collections.abc import Sequence
from decimal import Context, Decimal, localcontext

from .models import (
    AnalysisFact,
    AnnualStatements,
    Anomaly,
    METRIC_LABELS,
    MetricInput,
    MetricRow,
    MetricValue,
)

FINANCIAL_CONTEXT = Context(prec=34)
GROSS_MARGIN_CHANGE = Decimal("0.03")
NET_MARGIN_DROP = Decimal("0.03")
HIGH_LEVERAGE = Decimal("0.60")

# Input order is part of the auditable formula. Offsets refer to fiscal years.
METRIC_INPUTS = {
    "gross_margin": (("revenue", 0), ("operating_cost", 0)),
    "net_margin": (("net_profit", 0), ("revenue", 0)),
    "roe": (("parent_net_profit", 0), ("parent_equity", 0), ("parent_equity", -1)),
    "debt_to_assets": (("total_liabilities", 0), ("total_assets", 0)),
    "current_ratio": (("current_assets", 0), ("current_liabilities", 0)),
    "revenue_yoy": (("revenue", 0), ("revenue", -1)),
    "parent_profit_yoy": (("parent_net_profit", 0), ("parent_net_profit", -1)),
    "ocf_to_net_profit": (("operating_cash_flow", 0), ("net_profit", 0)),
}


def field_input(
    statement: AnnualStatements | None, ticker: str, year: int, field: str
) -> MetricInput:
    item = statement.fields.get(field) if statement is not None else None
    return MetricInput(
        ticker, year, field, item.value if item else None, item.source if item else None
    )


def metric_inputs(
    metric: str, current: AnnualStatements, prior: AnnualStatements | None
) -> tuple[MetricInput, ...]:
    return tuple(
        field_input(current if offset == 0 else prior, current.company.ticker, current.year + offset, field)
        for field, offset in METRIC_INPUTS[metric]
    )


def _difference(value: Decimal | None, base: Decimal | None) -> Decimal | None:
    return value - base if value is not None and base is not None else None


def ratio_components(
    metric: str, inputs: tuple[MetricInput, ...]
) -> tuple[Decimal | None, Decimal | None]:
    primary, secondary, *remaining = (item.value for item in inputs)
    with localcontext(FINANCIAL_CONTEXT):
        if metric == "gross_margin":
            return _difference(primary, secondary), primary
        if metric == "roe":
            previous_equity = remaining[0]
            mean_equity = (
                (secondary + previous_equity) / 2
                if secondary is not None and previous_equity is not None else None
            )
            return primary, mean_equity
        if metric in {"revenue_yoy", "parent_profit_yoy"}:
            return _difference(primary, secondary), abs(secondary) if secondary is not None else None
        return primary, secondary


def _divide(
    numerator: Decimal | None, denominator: Decimal | None, inputs: tuple[MetricInput, ...]
) -> MetricValue:
    with localcontext(FINANCIAL_CONTEXT):
        if numerator is None or denominator is None:
            return MetricValue(None, numerator, denominator, inputs, "MISSING_INPUT")
        if denominator == 0:
            return MetricValue(None, numerator, denominator, inputs, "ZERO_DENOMINATOR")
        return MetricValue(numerator / denominator, numerator, denominator, inputs)


def calculate_metrics(
    current: AnnualStatements, prior: AnnualStatements | None = None
) -> dict[str, MetricValue]:
    """Calculate one company's ratios from matching consolidated annual inputs."""
    if prior is not None and (
        prior.company.ticker != current.company.ticker or prior.year != current.year - 1
    ):
        raise ValueError("上年报表须为同一证券代码的上一会计年度。")
    metrics = {}
    for metric in METRIC_LABELS:
        inputs = metric_inputs(metric, current, prior)
        numerator, denominator = ratio_components(metric, inputs)
        metrics[metric] = _divide(numerator, denominator, inputs)
    return metrics


def _peer_mean(rows: Sequence[MetricRow], metric: str) -> MetricValue:
    values = [row.metrics[metric] for row in rows if row.metrics[metric].value is not None]
    with localcontext(FINANCIAL_CONTEXT):
        total = sum((item.value for item in values), start=Decimal(0))
    return _divide(
        total if values else None,
        Decimal(len(values)),
        tuple(source for item in values for source in item.inputs),
    )


def calculate_rows(annual: Sequence[AnnualStatements], years: Sequence[int]) -> list[MetricRow]:
    by_period = {(record.company.ticker, record.year): record for record in annual}
    if len(by_period) != len(annual):
        raise ValueError("公司和年度组合存在重复报表。")
    rows = []
    for year in years:
        peers = [
            MetricRow(record.company, year, calculate_metrics(record, by_period.get((ticker, year - 1))))
            for (ticker, period), record in by_period.items() if period == year
        ]
        if peers:
            rows.extend(peers)
            rows.append(MetricRow(None, year, {metric: _peer_mean(peers, metric) for metric in METRIC_LABELS}))
    return rows


def detect_anomalies(
    rows: Sequence[MetricRow], annual: Sequence[AnnualStatements]
) -> list[Anomaly]:
    """Use adjacent periods only and compare unrounded ratios to fixed thresholds."""
    historical = {(record.company.ticker, record.year): record for record in annual}
    indexed = {(row.company.ticker, row.year): row.metrics for row in rows if row.company is not None}
    anomalies = []
    with localcontext(FINANCIAL_CONTEXT):
        for (ticker, year), metrics in indexed.items():
            leverage = metrics["debt_to_assets"].value
            if leverage is not None and leverage > HIGH_LEVERAGE:
                anomalies.append(Anomaly(
                    ticker, year, "debt_to_assets", "HIGH_LEVERAGE",
                    f"资产负债率为 {leverage:.2%}，高于 {HIGH_LEVERAGE:.0%} 阈值。", leverage,
                ))

            prior = indexed.get((ticker, year - 1))
            if prior is None and (ticker, year - 1) in historical:
                prior = calculate_metrics(
                    historical[ticker, year - 1], historical.get((ticker, year - 2))
                )
            if prior is None:
                continue

            gross = metrics["gross_margin"].value
            prior_gross = prior["gross_margin"].value
            gross_change = _difference(gross, prior_gross)
            if gross_change is not None and abs(gross_change) > GROSS_MARGIN_CHANGE:
                anomalies.append(Anomaly(
                    ticker, year, "gross_margin", "GROSS_MARGIN_SWING",
                    f"毛利率同比变动 {gross_change * 100:+.2f} 个百分点，"
                    f"绝对变动超过 {GROSS_MARGIN_CHANGE * 100:.0f} 个百分点。",
                    gross, prior_gross, gross_change,
                ))

            net = metrics["net_margin"].value
            prior_net = prior["net_margin"].value
            net_change = _difference(net, prior_net)
            if net_change is not None and net_change < -NET_MARGIN_DROP:
                anomalies.append(Anomaly(
                    ticker, year, "net_margin", "NET_MARGIN_DROP",
                    f"净利率同比下降 {-net_change * 100:.2f} 个百分点，"
                    f"降幅超过 {NET_MARGIN_DROP * 100:.0f} 个百分点。",
                    net, prior_net, net_change,
                ))
    return anomalies


def analysis_facts(rows: Sequence[MetricRow], anomalies: Sequence[Anomaly]) -> list[AnalysisFact]:
    """Prepare verified Chinese facts and exact decimal strings for the optional LLM."""
    peers = [row for row in rows if row.company is not None]
    if not peers:
        return []
    latest = max(row.year for row in peers)
    recent = [row for row in peers if row.year == latest]
    mean = next(row for row in rows if row.company is None and row.year == latest)
    facts = []
    for metric in ("gross_margin", "net_margin", "roe", "debt_to_assets", "revenue_yoy"):
        comparable = [(row.company.name, row.metrics[metric].value) for row in recent
                      if row.metrics[metric].value is not None]
        if not comparable:
            continue
        high = max(value for _, value in comparable)
        low = min(value for _, value in comparable)
        leaders = "、".join(name for name, value in comparable if value == high)
        average = mean.metrics[metric].value
        facts.append(AnalysisFact(
            f"comparison_{metric}",
            f"{latest} 年{METRIC_LABELS[metric]}可比样本 {len(comparable)} 家，"
            f"均值 {average:.2%}，区间 {low:.2%} 至 {high:.2%}，最高值来自{leaders}。",
            "comparison",
            (("minimum", str(low)), ("maximum", str(high)), ("mean", str(average))),
        ))

    by_ticker = {row.company.ticker: row.company.name for row in peers}
    for alert in anomalies:
        exact = tuple(
            (name, str(value))
            for name, value in (("value", alert.value), ("prior", alert.previous_value), ("delta", alert.change))
            if value is not None
        )
        facts.append(AnalysisFact(
            f"alert_{alert.ticker}_{alert.year}_{alert.tag}",
            f"{by_ticker[alert.ticker]}（{alert.ticker}）{alert.year} 年。{alert.detail}",
            "alert",
            exact,
        ))
    return facts
