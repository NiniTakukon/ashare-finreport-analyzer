from collections import Counter
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys

from openpyxl import load_workbook
import pytest

from src.data_fetcher import PROJECT_ROOT


def _offline_command(output: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-X", "utf8", "cli.py", "--offline-demo", "--output-dir", str(output), *args],
        cwd=PROJECT_ROOT,
        env={
            **os.environ,
            "LLM_API_KEY": "offline-demo-must-ignore-this-key",
            "LLM_BASE_URL": "http://127.0.0.1:1/v1",
        },
        capture_output=True, encoding="utf-8", check=True, timeout=60,
    )


def _records(sheet):
    columns, *rows = sheet.values
    return [dict(zip(columns, row)) for row in rows]


def test_offline_cli_creates_numeric_auditable_workpaper_and_chinese_brief(tmp_path):
    output = tmp_path / "离线结果"
    completed = _offline_command(output)
    assert "已生成" in completed.stdout
    workbook = load_workbook(output / "financial_comparison_workpaper.xlsx", data_only=False)
    try:
        assert workbook.sheetnames == [
            "核心指标横向对比", "原始财务数据底稿", "字段校验与原表溯源",
            "年报风险条款汇总", "指标计算溯源", "PDF原表摘录",
        ]
        summary = workbook.worksheets[0]
        assert summary.freeze_panes == "A2"
        assert summary.max_row == 19
        assert len(summary._charts) == 2
        assert len(summary.conditional_formatting) > 0
        assert summary["D2"].number_format == "0.00%"
        assert "%" not in summary["H2"].number_format
        for row in summary.iter_rows(min_row=2, min_col=4, max_col=11):
            assert all(cell.data_type == "n" and isinstance(cell.value, (int, float)) for cell in row)
        assert summary["D2"].value == pytest.approx((73_000 - 54_050) / 73_000)
        assert summary["F2"].value == pytest.approx(float(Decimal(11_300) / Decimal("108150")))
        assert sum(row[1] == "行业均值" for row in summary.iter_rows(values_only=True)) == 3
        assert sum(row[0] == "001213" for row in summary.iter_rows(values_only=True)) == 3

        raw = workbook.worksheets[1]
        assert raw.max_row == 1 + 5 * 4 * 11
        assert any("第 2 行" in str(value) for row in raw.iter_rows(values_only=True) for value in row)
        assert workbook["PDF原表摘录"].max_row == 91
        assert workbook["指标计算溯源"].max_row == 511
        checks = _records(workbook["字段校验与原表溯源"])
        states = Counter(row["状态"] for row in checks)
        assert states["MATCH"] == 89
        assert states["MISMATCH"] == 1
        assert states["RISK_REVIEW"] == 0
        flagged = next(row for row in checks if row["状态"] == "MISMATCH")
        assert flagged["公司代码"] == "601333"
        assert flagged["年度"] == 2025
        assert 1 in flagged.values()
        assert "2,085,001.00" in flagged.values()

        risks = workbook["年报风险条款汇总"]
        assert risks.max_row >= 11
        assert any("极端天气与线路设备故障" in str(value)
                   for row in risks.iter_rows(values_only=True) for value in row)
        assert not any(cell.data_type == "f" for sheet in workbook for row in sheet for cell in row)
    finally:
        workbook.close()

    brief = (output / "financial_analysis_brief.md").read_text(encoding="utf-8")
    assert len(brief) > 1000
    assert "模拟" in brief and "行业均值" in brief and "异常" in brief and "风险" in brief
    assert "MISMATCH" in brief and "2,085,001.00" in brief


def test_cli_ticker_override_and_company_name_remain_plain_text(tmp_path):
    config = tmp_path / "peers.json"
    formula_like_name = '=HYPERLINK("https://example.com","测试")'
    config.write_text(json.dumps({
        "companies": [
            {"ticker": "601006", "name": formula_like_name},
            {"ticker": "001213", "name": "中铁特货"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "one"
    _offline_command(output, "--config", str(config), "--tickers", "601006")
    workbook = load_workbook(output / "financial_comparison_workpaper.xlsx")
    try:
        summary = workbook["核心指标横向对比"]
        assert summary.max_row == 7
        assert summary["B2"].data_type == "s"
        assert summary["B2"].value == formula_like_name
        assert not any(cell.value == "001213" for row in summary for cell in row)
    finally:
        workbook.close()
