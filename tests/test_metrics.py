from decimal import Context, Decimal, localcontext

import pytest

from src.metrics import calculate_metrics, calculate_rows, detect_anomalies


def test_eight_ratios_use_exact_statement_inputs(snapshot):
    prior = snapshot(2024, {"revenue": "800", "parent_net_profit": "-40", "parent_equity": "500"})
    current = snapshot(2025, {
        "revenue": "1000", "operating_cost": "750", "net_profit": "150",
        "parent_net_profit": "120", "parent_equity": "700", "total_assets": "1200",
        "total_liabilities": "420", "total_equity": "780", "current_assets": "495",
        "current_liabilities": "225", "operating_cash_flow": "180",
    })

    result = calculate_metrics(current, prior)
    assert {key: metric.value for key, metric in result.items()} == {
        "gross_margin": Decimal("0.25"), "net_margin": Decimal("0.15"),
        "roe": Decimal("0.20"), "debt_to_assets": Decimal("0.35"),
        "current_ratio": Decimal("2.2"), "revenue_yoy": Decimal("0.25"),
        "parent_profit_yoy": Decimal("4"), "ocf_to_net_profit": Decimal("1.2"),
    }
    assert result["roe"].denominator == Decimal("600")
    assert [(item.year, item.source.raw_value) for item in result["roe"].inputs] == [
        (2025, "120"), (2025, "700"), (2024, "500"),
    ]


@pytest.mark.parametrize(("amounts", "prior", "metric", "reason"), [
    ({"revenue": "0", "operating_cost": "0"}, {}, "gross_margin", "ZERO_DENOMINATOR"),
    ({"revenue": "500"}, {}, "gross_margin", "MISSING_INPUT"),
    ({"revenue": "100"}, {"revenue": "0"}, "revenue_yoy", "ZERO_DENOMINATOR"),
    ({"parent_net_profit": "50", "parent_equity": "300"}, {}, "roe", "MISSING_INPUT"),
    ({"parent_net_profit": "50", "parent_equity": "300"}, {"parent_equity": "-300"}, "roe", "ZERO_DENOMINATOR"),
    ({"current_assets": "150", "current_liabilities": "0"}, {}, "current_ratio", "ZERO_DENOMINATOR"),
    ({"operating_cash_flow": "40", "net_profit": "0"}, {}, "ocf_to_net_profit", "ZERO_DENOMINATOR"),
])
def test_missing_and_zero_inputs_stay_null(snapshot, amounts, prior, metric, reason):
    result = calculate_metrics(snapshot(2025, amounts), snapshot(2024, prior))[metric]
    assert result.value is None
    assert result.reason == reason


def test_decimal_precision_is_independent_of_caller_context(snapshot):
    current = snapshot(2025, {"net_profit": "1", "revenue": "3"})
    with localcontext(Context(prec=4)):
        ratio = calculate_metrics(current)["net_margin"]
    assert ratio.value == Decimal("0.3333333333333333333333333333333333")
    with pytest.raises(ValueError, match="上年报表"):
        calculate_metrics(current, snapshot(2023, {}))
    with pytest.raises(ValueError, match="上年报表"):
        calculate_metrics(current, snapshot(2024, {}, ticker="601816"))


def test_peer_mean_ignores_missing_but_includes_zero(snapshot):
    cases = [
        snapshot(2025, {"revenue": "100", "net_profit": "30"}),
        snapshot(2025, {"revenue": "900", "net_profit": "0"}, "601816"),
        snapshot(2025, {"revenue": "700"}, "601333"),
    ]
    mean = calculate_rows(cases, [2025])[-1]
    assert mean.company is None
    assert mean.metrics["net_margin"].value == Decimal("0.15")
    assert mean.metrics["net_margin"].denominator == Decimal("2")
    assert {item.ticker for item in mean.metrics["net_margin"].inputs} == {"601006", "601816"}


def test_alert_rules_use_adjacent_period_and_strict_thresholds(snapshot):
    baseline = snapshot(2022, {"revenue": "100", "operating_cost": "70", "net_profit": "15"})
    at_limit = snapshot(2023, {
        "revenue": "100", "operating_cost": "73", "net_profit": "12",
        "total_assets": "1000", "total_liabilities": "600",
    })
    beyond = snapshot(2024, {
        "revenue": "100", "operating_cost": "77", "net_profit": "8",
        "total_assets": "1000", "total_liabilities": "601",
    })
    annual = [baseline, at_limit, beyond]
    alerts = detect_anomalies(calculate_rows(annual, [2023, 2024]), annual)
    assert {item.tag for item in alerts} == {
        "GROSS_MARGIN_SWING", "NET_MARGIN_DROP", "HIGH_LEVERAGE",
    }
    assert {item.year for item in alerts} == {2024}
    assert next(item for item in alerts if item.tag == "NET_MARGIN_DROP").change == Decimal("-0.04")
