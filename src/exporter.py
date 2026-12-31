"""Chinese Excel workpaper and Markdown brief exporters.
The exporter is a formatting layer only: it writes supplied values and lineage
without calculating financial metrics or evaluating financial thresholds.
"""
from __future__ import annotations
from collections import Counter
from decimal import Decimal
import math
import re
from pathlib import Path
from typing import Mapping, Sequence
from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference, Series
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from .models import (
    AnalysisFact, AnnualStatements, Anomaly, FIELD_LABELS, METRIC_LABELS,
    MetricInput, MetricRow, MULTIPLE_METRICS, PDFCell, ReportRisk, STATEMENT_LABELS, ValidationResult,
)
WORKPAPER_FILENAME = "financial_comparison_workpaper.xlsx"
BRIEF_FILENAME = "financial_analysis_brief.md"
METRICS = tuple(METRIC_LABELS)
S_SUMMARY, S_ANNUAL = "核心指标横向对比", "原始财务数据底稿"
S_CHECKS, S_RISKS = "字段校验与原表溯源", "年报风险条款汇总"
S_TRACE, S_PDF = "指标计算溯源", "PDF原表摘录"
_FONT_NAME = "Microsoft YaHei"
_NAVY, _TEXT, _BORDER = "1F4E78", "1F2937", "D0D7E5"
_BAND, _MEAN, _MISSING, _OFFLINE, _OFFLINE_TXT = "F2F6FA", "E2EFDA", "F2F2F2", "FFF2CC", "7F6000"
_RED, _RED_TXT = "FFC7CE", "9C0006"
_AMBER, _AMBER_TXT = "FFEB9C", "9C6500"
_ORANGE, _ORANGE_TXT = "FCE4D6", "9C5700"
_BLUE, _BLUE_TXT = "BDD7EE", "1F4E79"
_PURPLE, _PURPLE_TXT = "E4DFEC", "5B2C6F"
_NUM_FMT = "#,##0.00"
_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_WS_RE = re.compile(r"\s+")
_FILLS: dict[str, PatternFill] = {}
_FONTS: dict[tuple[str, bool, int], Font] = {}
_ALIGNS = {"l": Alignment(horizontal="left", vertical="center"), "r": Alignment(horizontal="right", vertical="center"),
           "c": Alignment(horizontal="center", vertical="center", wrap_text=True),
           "lw": Alignment(horizontal="left", vertical="top", wrap_text=True)}
_BORDER = Border(bottom=Side(style="hair", color=_BORDER))
_HEAD_BORDER = Border(*[Side(style="thin", color="FFFFFF")] * 4)
def _fill(color: str) -> PatternFill:
    _FILLS.setdefault(color, PatternFill(fill_type="solid", start_color=color, end_color=color))
    return _FILLS[color]
def _font(color: str = _TEXT, bold: bool = False, size: int = 10) -> Font:
    return _FONTS.setdefault((color, bold, size), Font(name=_FONT_NAME, size=size, bold=bold, color=color))
_FONT, _BOLD, _HEAD_FONT = _font(), _font(bold=True), _font("FFFFFF", True)
def _clean(value: object, limit: int | None = 32767) -> str:
    text = _ILLEGAL.sub("", "" if value is None else str(value)).replace("\r\n", "\n").replace("\r", "\n")
    return text[:limit] if limit is not None and len(text) > limit else text
def _put(ws, row: int, values: Sequence[object], aligns: str, fill=None, bold=False, fmts=None) -> None:
    for col, value in enumerate(values, 1):
        cell = ws.cell(row, col)
        if value is None:
            cell.value = None
        elif isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
            cell.value = int(value) if isinstance(value, int) else float(value)
        else:
            text = _clean(value)
            cell.value = text or None
            if text:
                cell.data_type = "s"
                cell.number_format = "@"
        cell.font, cell.alignment, cell.border = _BOLD if bold else _FONT, _ALIGNS[aligns[col - 1]], _BORDER
        if fill is not None:
            cell.fill = fill
        if fmts and fmts[col - 1]:
            cell.number_format = fmts[col - 1]
def _header(ws, headers: Sequence[str]) -> None:
    _put(ws, 1, headers, "c" * len(headers))
    for col in range(1, len(headers) + 1):
        cell = ws.cell(1, col)
        cell.font, cell.fill, cell.border = _HEAD_FONT, _fill(_NAVY), _HEAD_BORDER
    ws.row_dimensions[1].height = 32
def _finish(ws, widths: Sequence[float], last_row: int, wrapped: Sequence[int], tab_color: str) -> None:
    for col, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(widths))}{max(1, last_row)}"
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation, ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = "landscape", 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage, ws.print_title_rows = True, "1:1"
    ws.sheet_properties.tabColor = tab_color
    for row in range(2, last_row + 1):
        lines = 1
        for col in wrapped:
            cell = ws.cell(row, col)
            value = cell.value
            if value is None:
                continue
            cell.alignment = _ALIGNS["lw"]
            usable = max(4.0, widths[col - 1] - 1.0)
            wrapped_lines = sum(
                max(1, math.ceil(sum(2.0 if ord(ch) > 127 else 1.0 for ch in para) / usable))
                for para in str(value).split("\n")
            )
            lines = max(lines, wrapped_lines)
        ws.row_dimensions[row].height = min(160.0, max(19.0, lines * 14.0 + 4.0))
def _cf(ws, cell_range: str, formula: str, fill_color: str, font_color: str, stop: bool = True) -> None:
    rule = FormulaRule(formula=[formula], fill=_fill(fill_color),
                       font=Font(name=_FONT_NAME, size=10, bold=True, color=font_color), stopIfTrue=stop)
    ws.conditional_formatting.add(cell_range, rule)
def _metric_fmt(metric: str) -> str:
    return '0.00"x"' if metric in MULTIPLE_METRICS else "0.00%"
def _fmt_metric(metric: str, value: Decimal | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}x" if metric in MULTIPLE_METRICS else f"{value:.2%}"
def _fmt_plain(value: object) -> str:
    if value is None:
        return "—"
    return format(Decimal(0) if value == 0 else value, "f") if isinstance(value, Decimal) else _clean(value)
def _md(value: object) -> str:
    text = _WS_RE.sub(" ", _clean(value, None)).strip()
    specials = set("\\" + chr(96) + "*_{}[]<>|~")
    out: list[str] = []
    for i, ch in enumerate(text):
        prev, nxt = text[i - 1] if i else "", text[i + 1] if i + 1 < len(text) else ""
        if ch == "\\":
            out.append("\\\\" if not nxt or nxt in specials else "\\")
        elif ch in chr(96) + "*[]<>|~":
            out.append("\\" + ch)
        elif ch == "_":
            out.append("_" if prev.isalnum() and nxt.isalnum() else "\\_")
        elif ch in "#+-" and i == 0 and (not nxt or nxt.isspace()):
            out.append("\\" + ch)
        else:
            out.append(ch)
    return re.sub(r"^(\d+)\.(\s)", r"\1\.\2", "".join(out))
def _tag_style(tag: str) -> tuple[int, str, str]:
    low = tag.lower()
    for keys, rank, fill_color, font_color in (
        (("debt", "leverage", "负债", "杠杆", "偿债"), 50, _RED, _RED_TXT),
        (("drop", "negative", "loss", "亏损", "下降", "下滑"), 40, _ORANGE, _ORANGE_TXT),
        (("liquid", "current", "流动", "短期"), 35, _AMBER, _AMBER_TXT),
        (("swing", "volatil", "波动", "变动"), 30, _PURPLE, _PURPLE_TXT),
        (("cash", "ocf", "现金流"), 20, _BLUE, _BLUE_TXT),
    ):
        if any(key in low for key in keys):
            return rank, fill_color, font_color
    return 10, _OFFLINE, _OFFLINE_TXT
def _hits_style(hits: Sequence[Anomaly]) -> tuple[str, str]:
    best = max((_tag_style(a.tag) for a in hits), key=lambda item: item[0])
    return best[1], best[2]
def _summary_cf(ws, rows: Sequence[MetricRow], anomalies: Sequence[Anomaly]) -> None:
    if not rows or not anomalies:
        return
    groups: dict[tuple[str, str, str], list[tuple[str, int]]] = {}
    for a in anomalies:
        if a.metric in METRICS:
            _, fill_color, font_color = _tag_style(a.tag)
            pairs = groups.setdefault((a.metric, fill_color, font_color), [])
            if (a.ticker, a.year) not in pairs:
                pairs.append((a.ticker, a.year))
    last = len(rows) + 1
    for (metric, fill_color, font_color), pairs in groups.items():
        cond = ",".join(f'AND($A2="{t.replace(chr(34), chr(34) * 2)}",$C2={y})' for t, y in pairs)
        if len(cond) <= 3500:
            col = get_column_letter(4 + METRICS.index(metric))
            _cf(ws, f"{col}2:{col}{last}", f"OR({cond})", fill_color, font_color)
def _summary_charts(ws, rows: Sequence[MetricRow]) -> None:
    if not rows:
        return
    cols = {metric: 4 + i for i, metric in enumerate(METRICS)}
    years = [row.year for row in rows]
    latest = max(years)
    idx = [i for i, year in enumerate(years) if year == latest]
    first, end = idx[0] + 2, idx[-1] + 2
    bar = BarChart()
    bar.type, bar.grouping, bar.style = "col", "clustered", 10
    bar.title, bar.y_axis.title, bar.x_axis.title, bar.legend.position = f"最新年度（{latest}）盈利能力对比", "比率", "公司", "b"
    bar.y_axis.delete = bar.x_axis.delete = False
    bar.y_axis.numFmt, bar.width, bar.height = "0%", 15.5, 8.3
    for metric, color in (("gross_margin", _NAVY), ("net_margin", "ED7D31")):
        series = Series(Reference(ws, min_col=cols[metric], min_row=first, max_row=end), title=METRIC_LABELS[metric])
        series.graphicalProperties.solidFill = series.graphicalProperties.line.solidFill = color
        bar.series.append(series)
    bar.set_categories(Reference(ws, min_col=2, min_row=first, max_row=end))
    first_chart_row = len(rows) + 4
    ws.add_chart(bar, f"A{first_chart_row}")

    mean_rows = [row for row in rows if row.company is None]
    if not mean_rows:
        return
    for column, header in enumerate(("行业均值年度", "毛利率", "净利率"), start=14):
        cell = ws.cell(1, column, header)
        cell.font, cell.fill, cell.alignment = _HEAD_FONT, _fill(_NAVY), _ALIGNS["c"]
        ws.column_dimensions[get_column_letter(column)].width = 16
    for index, row in enumerate(mean_rows, start=2):
        ws.cell(index, 14, row.year).number_format = "0"
        for column, metric in enumerate(("gross_margin", "net_margin"), start=15):
            value = row.metrics[metric].value
            cell = ws.cell(index, column, float(value) if value is not None else None)
            cell.font, cell.number_format = _FONT, "0.00%"

    line = LineChart()
    line.style, line.title = 12, "行业样本均值走势"
    line.y_axis.title, line.x_axis.title, line.legend.position = "比率", "年度", "b"
    line.y_axis.delete = line.x_axis.delete = False
    line.y_axis.numFmt, line.width, line.height = "0%", 15.5, 8.3
    last_mean = len(mean_rows) + 1
    for column, metric, color in ((15, "gross_margin", _NAVY), (16, "net_margin", "ED7D31")):
        series = Series(Reference(ws, min_col=column, min_row=2, max_row=last_mean), title=METRIC_LABELS[metric])
        series.graphicalProperties.line.solidFill = color
        series.graphicalProperties.line.width = 25400
        series.marker.symbol = "circle"
        series.smooth = False
        line.series.append(series)
    line.set_categories(Reference(ws, min_col=14, min_row=2, max_row=last_mean))
    ws.add_chart(line, f"H{first_chart_row}")
def _write_summary(ws, rows: Sequence[MetricRow], anomalies: Sequence[Anomaly], offline: bool) -> None:
    headers = ["公司代码", "公司", "年度", *[METRIC_LABELS[m] for m in METRICS], "数据模式"]
    widths = [12.0, 18.0, 8.0] + [13.5] * len(METRICS) + [18.0]
    _header(ws, headers)
    mode = "离线模拟数据" if offline else "在线披露数据"
    by_cell: dict[tuple[str, int, str], list[Anomaly]] = {}
    for a in anomalies:
        by_cell.setdefault((a.ticker, a.year, a.metric), []).append(a)
    fmts = ["", "", "0", *[_metric_fmt(m) for m in METRICS], ""]
    for row_idx, row in enumerate(rows, 2):
        mean = row.company is None
        ticker, name = ("", "行业均值") if mean else (row.company.ticker, row.company.name)
        values: list[object] = [ticker, name, row.year]
        values += [row.metrics[m].value if row.metrics.get(m) else None for m in METRICS]
        values.append(mode)
        fill = _fill(_MEAN) if mean else (_fill(_BAND) if row_idx % 2 else None)
        _put(ws, row_idx, values, "llr" + "r" * len(METRICS) + "l", fill, mean, fmts)
        for offset, metric in enumerate(METRICS):
            cell = ws.cell(row_idx, 4 + offset)
            if values[3 + offset] is None:
                cell.fill = _fill(_MISSING)
            hits = by_cell.get((ticker, row.year, metric), [])
            if hits:
                fill_color, font_color = _hits_style(hits)
                cell.fill, cell.font = _fill(fill_color), _font(font_color, bold=True)
        if offline:
            ws.cell(row_idx, 12).fill, ws.cell(row_idx, 12).font = _fill(_OFFLINE), _font(_OFFLINE_TXT, size=9)
    _finish(ws, widths, len(rows) + 1, (2, 12), _NAVY)
    _summary_cf(ws, rows, anomalies)
    _summary_charts(ws, rows)
def _write_annual(ws, rows: Sequence[MetricRow], annual: Sequence[AnnualStatements], risks: Sequence[ReportRisk]) -> None:
    headers = ["公司代码", "公司名称", "年度", "报表类型", "原表报表", "字段代码", "字段名称", "数值（元）", "数据来源", "原表行项目", "原始值", "原始单位", "来源位置", "记录类型"]
    widths = [12.0, 20.0, 8.0, 14.0, 14.0, 20.0, 24.0, 16.0, 20.0, 30.0, 18.0, 12.0, 30.0, 22.0]
    _header(ws, headers)
    names: dict[str, str] = {}
    for company in [r.company for r in rows if r.company] + [s.company for s in annual] + [r.company for r in risks]:
        names.setdefault(company.ticker, company.name)
    stmt_rank = {"balance": 0, "income": 1, "cashflow": 2}
    field_rank = {key: i for i, key in enumerate(FIELD_LABELS)}
    records, seen = [], set()
    for st in annual:
        for field, fv in st.fields.items():
            src = fv.source
            records.append((st.company.ticker, st.company.name, st.year,
                            STATEMENT_LABELS.get(src.statement, src.statement), src.statement,
                            field, FIELD_LABELS.get(field, field), fv.value, src.data_source,
                            src.row_label, src.raw_value, src.raw_unit, src.location, "年报底稿"))
            seen.add((st.company.ticker, st.year, field))
    for row in rows:
        for inp in [i for m in METRICS if row.metrics.get(m) for i in row.metrics[m].inputs]:
            key = (inp.ticker, inp.year, inp.field)
            if key in seen:
                continue
            seen.add(key)
            src = inp.source
            stmt = src.statement if src else ""
            records.append((inp.ticker, names.get(inp.ticker, inp.ticker), inp.year,
                            STATEMENT_LABELS.get(stmt, stmt), stmt, inp.field,
                            FIELD_LABELS.get(inp.field, inp.field), inp.value,
                            src.data_source if src else "", src.row_label if src else "",
                            src.raw_value if src else "", src.raw_unit if src else "",
                            src.location if src else "", "指标计算输入（含上年）"))
    records.sort(key=lambda r: (str(r[0]), int(r[2]), stmt_rank.get(str(r[4]), 9), field_rank.get(str(r[5]), 99), str(r[5])))
    aligns = "llrllllrllllll"
    fmts = ["", "", "0", "", "", "", "", _NUM_FMT] + [""] * 6
    for idx, record in enumerate(records, 2):
        _put(ws, idx, record, aligns, _fill(_BAND) if idx % 2 else None, False, fmts)
    _finish(ws, widths, len(records) + 1, (2, 7, 9, 10, 11, 13, 14), "2E75B6")
def _input_trace(inp: MetricInput) -> str:
    label = FIELD_LABELS.get(inp.field, inp.field)
    field = f"{label}（{inp.field}）" if label != inp.field else inp.field
    text = f"{inp.ticker}/{inp.year}/{field}={_fmt_plain(inp.value)}"
    src = inp.source
    if src:
        parts = [f"{k}：{v}" for k, v in (
            ("数据来源", src.data_source), ("报表", src.statement), ("行项目", src.row_label),
            ("原始值", src.raw_value), ("原始单位", src.raw_unit), ("位置", src.location)) if v]
        if parts:
            text += "（" + "；".join(parts) + "）"
    return text
def _inputs_text(inputs: Sequence[MetricInput]) -> str:
    return "\n".join(_input_trace(inp) for inp in inputs)
def _status_kind(status: str) -> str:
    if status in {"MISMATCH", "INVALID_AMOUNT", "UNIT_MISMATCH", "PDF_AMBIGUOUS"}:
        return "fail"
    if status in {"PASS", "MATCH"}:
        return "pass"
    return "review"
def _write_checks(ws, checks: Sequence[ValidationResult]) -> None:
    headers = ["公司代码", "年度", "校验规则", "校验对象", "计算值", "报告值", "差异", "容差", "状态", "详情", "输入溯源", "PDF文件", "PDF页码", "PDF表格序号", "原表行号", "原表列号", "原表行项目", "原表单元格文本", "换算金额（元）", "原表单位", "对应字段", "舍入容差（元）"]
    widths = [12.0, 8.0, 22.0, 22.0, 17.0, 17.0, 14.0, 12.0, 19.0, 36.0, 52.0, 26.0, 9.0, 11.0, 9.0, 9.0, 24.0, 32.0, 18.0, 10.0, 16.0, 13.0]
    _header(ws, headers)
    aligns = "".join("r" if c in (2, 5, 6, 7, 8, 13, 14, 15, 16, 19, 22) else "l" for c in range(1, 23))
    fmts = ["", "0", "", "", _NUM_FMT, _NUM_FMT, _NUM_FMT, _NUM_FMT, "", "", "", "", "0", "0", "0", "0", "", "", _NUM_FMT, "", "", "0.######"]
    for idx, c in enumerate(checks, 2):
        p = c.pdf_cell
        values = [c.ticker, c.year, c.rule, METRIC_LABELS.get(c.subject, c.subject), c.calculated, c.reported, c.difference,
                  c.tolerance, c.status, c.detail, _inputs_text(c.inputs),
                  c.pdf_file or (p.pdf_file if p else ""),
                  p.page_num if p else None, p.table_index if p else None,
                  p.row_index if p else None, p.column_index if p else None,
                  p.row_label if p else "", p.raw_cell_text if p else "", p.value if p else None,
                  p.unit if p else "", (p.field or "") if p else "", p.rounding if p else None]
        _put(ws, idx, values, aligns, _fill(_BAND) if idx % 2 else None, False, fmts)
        if c.rule == "比率公式":
            for column in (5, 6, 7):
                ws.cell(idx, column).number_format = _metric_fmt(c.subject)
            ws.cell(idx, 8).number_format = "0.00E+00"
    last = len(checks) + 1
    _finish(ws, widths, last, (3, 4, 9, 10, 11, 12, 17, 18), "BF8F00")
    if checks:
        rng = f"I2:I{last}"
        fail = ('OR(LOWER($I2)="mismatch",LOWER($I2)="unit_mismatch",LOWER($I2)="invalid_amount",'
                'LOWER($I2)="pdf_ambiguous",LOWER($I2)="fail",LOWER($I2)="error",$I2="失败",$I2="错误",$I2="不通过",$I2="异常")')
        warn = ('OR(LOWER($I2)="missing_input",LOWER($I2)="field_missing",LOWER($I2)="pdf_not_provided",'
                'LOWER($I2)="pdf_field_not_found",LOWER($I2)="zero_denominator",LOWER($I2)="risk_review",'
                'LOWER($I2)="warn",$I2="警告",$I2="待核")')
        _cf(ws, rng, fail, _RED, _RED_TXT)
        _cf(ws, rng, warn, _AMBER, _AMBER_TXT, stop=False)
def _write_risks(ws, risks: Sequence[ReportRisk]) -> None:
    headers = ["公司代码", "公司名称", "年度", "风险类别", "风险摘要", "证据原文", "页码", "章节", "PDF文件", "披露主体"]
    widths = [12.0, 20.0, 8.0, 16.0, 40.0, 60.0, 8.0, 20.0, 24.0, 18.0]
    _header(ws, headers)
    fmts = ["", "", "0", "", "", "", "0", "", "", ""]
    for idx, rr in enumerate(risks, 2):
        item = rr.item
        _put(ws, idx, [rr.company.ticker, rr.company.name, rr.year, item.risk_category, item.summary,
                       item.evidence_quote, item.page_num, item.section, item.pdf_file, item.company],
             "llrllllrll", _fill(_BAND) if idx % 2 else None, False, fmts)
    _finish(ws, widths, len(risks) + 1, (2, 4, 5, 6, 8, 9, 10), "C00000")
def _trace_rows(row: MetricRow, by_cell: dict[tuple[str, int, str], list[Anomaly]]) -> list[list[object]]:
    mean = row.company is None
    ticker, name = ("行业均值", "行业均值") if mean else (row.company.ticker, row.company.name)
    out: list[list[object]] = []
    for metric in METRICS:
        mv = row.metrics.get(metric)
        if mv is None:
            continue
        inputs = mv.inputs
        hits = by_cell.get((ticker, row.year, metric), [])
        tags = "；".join(dict.fromkeys(a.tag for a in hits if a.tag))
        details = "；".join(dict.fromkeys(a.detail for a in hits if a.detail))
        exact = str(mv.value) if mv.value is not None else ""
        base: list[object] = [ticker, name, row.year, metric, METRIC_LABELS[metric], mv.value,
                              mv.numerator, mv.denominator, mv.reason]
        if not inputs:
            out.append(base + [None] * 11 + ["是" if mean else "否", tags, details, exact])
            continue
        for inp in inputs:
            src = inp.source
            stmt = src.statement if src else ""
            stmt_text = f"{STATEMENT_LABELS.get(stmt, stmt)}（{stmt}）" if stmt else ""
            out.append(base + [inp.ticker, inp.year, inp.field, FIELD_LABELS.get(inp.field, inp.field), inp.value,
                               src.data_source if src else "", stmt_text, src.row_label if src else "", src.raw_value if src else "",
                               src.raw_unit if src else "", src.location if src else "", "是" if mean else "否",
                               tags, details, exact])
    return out
def _write_trace(ws, rows: Sequence[MetricRow], anomalies: Sequence[Anomaly]) -> None:
    headers = ["公司代码", "公司名称", "年度", "指标代码", "指标名称", "指标值", "分子", "分母", "计算说明", "输入公司代码", "输入年度", "输入字段代码", "输入字段名称", "输入数值", "输入数据来源", "输入来源报表", "输入原表行项目", "输入原始值", "输入原始单位", "输入位置", "是否行业均值", "异常标签", "异常说明", "指标原值（Decimal）"]
    widths = [12.0, 20.0, 8.0, 20.0, 20.0, 12.0, 14.0, 14.0, 32.0, 14.0, 9.0, 18.0, 20.0, 14.0, 20.0, 22.0, 26.0, 16.0, 12.0, 28.0, 10.0, 20.0, 36.0, 37.0]
    _header(ws, headers)
    aligns = "".join("r" if c in (3, 6, 7, 8, 11, 14) else "l" for c in range(1, 25))
    by_cell: dict[tuple[str, int, str], list[Anomaly]] = {}
    for a in anomalies:
        by_cell.setdefault((a.ticker, a.year, a.metric), []).append(a)
    records: list[list[object]] = []
    for row in rows:
        records.extend(_trace_rows(row, by_cell))
    fmts = ["", "", "0", "", "", "", _NUM_FMT, _NUM_FMT, "", "", "0", "", "", _NUM_FMT] + [""] * 10
    for idx, record in enumerate(records, 2):
        _put(ws, idx, record, aligns, _fill(_BAND) if idx % 2 else None, False, fmts)
        ws.cell(idx, 6).number_format = _metric_fmt(str(record[3]))
    _finish(ws, widths, len(records) + 1, (2, 5, 9, 13, 16, 17, 20, 22, 23), "548235")
def _write_pdf(ws, pdf_cells: Sequence[PDFCell]) -> None:
    headers = ["字段代码", "字段名称", "年度", "换算值", "换算单位", "舍入容差", "PDF文件", "页码", "表格序号", "原表行项目", "原表单元格文本", "行号", "列号", "原表单位"]
    widths = [18.0, 22.0, 8.0, 18.0, 10.0, 12.0, 28.0, 8.0, 10.0, 30.0, 36.0, 8.0, 8.0, 12.0]
    _header(ws, headers)
    aligns = "".join("r" if c in (3, 4, 6, 8, 9, 12, 13) else "l" for c in range(1, 15))
    fmts = ["", "", "0", _NUM_FMT, "", "0.######", "", "0", "0", "", "", "0", "0", ""]
    for idx, cell in enumerate(pdf_cells, 2):
        _put(ws, idx, [cell.field or "", FIELD_LABELS.get(cell.field or "", cell.field or ""),
                       cell.year, cell.value, cell.value_unit, cell.rounding, cell.pdf_file, cell.page_num,
                       cell.table_index, cell.row_label, cell.raw_cell_text,
                       cell.row_index, cell.column_index, cell.unit],
             aligns, _fill(_BAND) if idx % 2 else None, False, fmts)
    _finish(ws, widths, len(pdf_cells) + 1, (2, 7, 10, 11, 14), "7F7F7F")
def export_workpaper(
    output_dir: Path, *, rows: Sequence[MetricRow], annual: Sequence[AnnualStatements],
    checks: Sequence[ValidationResult], anomalies: Sequence[Anomaly],
    risks: Sequence[ReportRisk], pdf_cells: Sequence[PDFCell], years: Sequence[int], offline: bool,
) -> Path:
    """Create the six-sheet Chinese Excel workpaper and return its path."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / WORKPAPER_FILENAME
    workbook = Workbook()
    ws = workbook.active
    ws.title = S_SUMMARY
    _write_summary(ws, rows, anomalies, bool(offline))
    _write_annual(workbook.create_sheet(S_ANNUAL), rows, annual, risks)
    _write_checks(workbook.create_sheet(S_CHECKS), checks)
    _write_risks(workbook.create_sheet(S_RISKS), risks)
    _write_trace(workbook.create_sheet(S_TRACE), rows, anomalies)
    _write_pdf(workbook.create_sheet(S_PDF), pdf_cells)
    workbook.properties.title = "财务对比分析工作底稿"
    workbook.properties.creator, workbook.properties.language = "财务分析导出器", "zh-CN"
    workbook.properties.subject = "报告年度：" + ("、".join(map(str, years)) or "未指定")
    workbook.properties.description = (
        "离线模拟示例数据（样例，非真实披露），仅用于演示与质量核验。"
        if offline else "在线公开披露数据工作底稿。"
    )
    workbook.save(target)
    return target
def _check_pdf_trace(check: ValidationResult) -> str:
    pdf = check.pdf_cell
    pdf_file = check.pdf_file or (pdf.pdf_file if pdf else "")
    parts = [pdf_file] if pdf_file else []
    if pdf:
        parts += [f"第{pdf.page_num}页", f"表{pdf.table_index}", f"行{pdf.row_index}", f"列{pdf.column_index}"]
        parts += ([f"原表文本：{pdf.raw_cell_text}"] if pdf.raw_cell_text else []) + ([f"单位：{pdf.unit}"] if pdf.unit else [])
    return "，".join(parts)
def _brief_markdown(
    rows: Sequence[MetricRow], checks: Sequence[ValidationResult], anomalies: Sequence[Anomaly],
    risks: Sequence[ReportRisk], facts: Sequence[AnalysisFact],
    annotations: Mapping[str, str], years: Sequence[int], offline: bool,
) -> str:
    lines = ["# 上市公司财务对比分析简报", ""]
    if offline:
        lines += ["> 离线演示。表中金额、指标和经营叙述均由模拟样例生成。", ""]
    else:
        lines += ["> 数据来自 AKShare 的东方财富年度报表，并与所提供的年报摘要表核对。", ""]
    report_years = "、".join(map(str, years))
    companies = {row.company.ticker for row in rows if row.company}
    lines += [
        f"比较 {len(companies)} 家公司，报告年度为 {report_years} 年。",
        "", "## 核心指标横向对比", "",
        "“行业均值”按有效样本等权计算。“—”表示指标缺失或分母为零。",
        "",
        "| 公司代码 | 公司 | 年度 | " + " | ".join(METRIC_LABELS.values()) + " |",
        "| --- | --- | ---: | " + " | ".join(["---:"] * len(METRICS)) + " |",
    ]
    for row in rows:
        ticker = row.company.ticker if row.company else "—"
        name = row.company.name if row.company else "行业均值"
        cells = [_md(ticker), _md(name), str(row.year)]
        cells.extend(_fmt_metric(metric, row.metrics[metric].value) for metric in METRICS)
        lines.append("| " + " | ".join(cells) + " |")

    for kind, heading, empty in (
        ("comparison", "横向对比结论", "当前样本缺少可用于横向比较的指标。"),
        ("alert", "异常指标预警", "当前可核验指标未触发预警规则。"),
    ):
        lines.extend(["", f"## {heading}", ""])
        block = [fact for fact in facts if fact.kind == kind]
        if not block:
            lines.append(empty)
        for fact in block:
            lines.append(f"- {_md(fact.text)}")
            if annotation := _md(annotations.get(fact.fact_id)):
                lines.append(f"  - 模型补充解读 {annotation}")

    counts = Counter(_status_kind(check.status) for check in checks)
    lines += [
        "", "## 数据质量", "",
        f"共执行 {len(checks)} 项核对。通过 {counts['pass']} 项，"
        f"不一致或无效 {counts['fail']} 项，缺失或待核 {counts['review']} 项。"
        f"规则预警 {len(anomalies)} 项，已确认原文的风险条款 {len(risks)} 条。",
        "",
    ]
    exceptions = [
        check for check in checks if _status_kind(check.status) == "fail" or check.status == "RISK_REVIEW"
    ]
    for check in exceptions[:20]:
        subject = METRIC_LABELS.get(check.subject, check.subject)
        label = f"{check.ticker} · {check.year} 年 · {subject}"
        detail = _check_pdf_trace(check) or check.detail
        if check.difference is not None:
            unit = "" if check.rule == "比率公式" else " 元"
            detail += f"。差额 {_fmt_plain(check.difference)}{unit}。"
        lines.append(f"- **{_md(label)}** `{_md(check.status)}`。{_md(detail)}")
    if exceptions:
        lines.append("")
    lines.append("完整校验记录与原始输入见 [Excel 工作底稿](financial_comparison_workpaper.xlsx)。")

    lines += ["", "## 年报风险条款汇总", ""]
    if not risks:
        lines.append("当前报告中暂无可核验的风险条款。")
    else:
        lines += ["| 公司与年度 | 风险类别 | 摘要 | 原文摘录 | 年报位置 |",
                  "| --- | --- | --- | --- | --- |"]
        for risk in risks:
            item = risk.item
            values = (
                f"{risk.company.name}（{risk.company.ticker}）{risk.year} 年",
                item.risk_category, item.summary, item.evidence_quote,
                f"{item.pdf_file} 第 {item.page_num} 页 · {item.section}",
            )
            lines.append("| " + " | ".join(map(_md, values)) + " |")
    return "\n".join(lines) + "\n"
def export_brief(
    output_dir: Path, *, rows: Sequence[MetricRow], checks: Sequence[ValidationResult],
    anomalies: Sequence[Anomaly], risks: Sequence[ReportRisk], facts: Sequence[AnalysisFact],
    annotations: Mapping[str, str], years: Sequence[int], offline: bool,
) -> Path:
    """Create the Chinese Markdown brief and return its path."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / BRIEF_FILENAME
    text = _brief_markdown(list(rows), list(checks), list(anomalies), list(risks),
                           list(facts), dict(annotations), list(years), bool(offline))
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return target
