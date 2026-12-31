"""Extract main financial-summary tables and narrative sections from Chinese annual reports.

Uses PyMuPDF (pymupdf >= 1.24.10) text only, without OCR. Tables are limited to
main accounting-data sections (主要会计数据和财务指标 / 主要财务指标), excluding
parent-only and unrelated tables. All coordinates are 1-based: physical
page_num, page-local table_index, row_index including header rows (first data
row after a one-row header is 2), and column_index including the row-label
column (first year column is normally 2). pdf_file is exactly str(path).

pages stores page.get_text("text", sort=True) unchanged. TextSection.text is an
exact substring of its page text, raw_cell_text is PyMuPDF's extracted cell,
and row_label is only outer-stripped. Ruled tables use find_tables("lines");
borderless tables use strategy="text" plus a clipped header-down retry.
Two-line headers are combined, merged year cells propagate across covered
columns, and explicit years or 本年/上年/前年 variants are recognized while
change/percentage columns are excluded. Duplicate same-year columns prefer
plain, then 调整后/重述后, then 调整前/重述前. Canonical labels use exact
normalized Chinese labels plus controlled variants. Monetary values convert to
yuan while PDFCell.unit keeps the original amount unit (for example 万元) and
rounding equals half the last displayed digit after conversion. Dash/missing
cells get value None and rounding 0; missing units leave value and unit empty;
%/元/股/股/倍/次 rows keep scale and unit. Multi-page tables without repeated
headers are not stitched. TOC pages are skipped; cross-page sections emit one exact page-local TextSection per page with the same title.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Sequence

import pymupdf

from .models import PDFCell, PDF_MONEY_FACTORS, ParsedReport, TextSection

_Box = tuple[float, float, float, float]
_UNIT_ALT = "十亿元|亿元|百万元|千万元|十万元|万元|千元|元"
_FOREIGN_CURRENCY_RE = re.compile(
    r"币种[:：](美元|港币|港元|欧元|英镑|日元|澳元|新加坡元|加元|USD|HKD|EUR|GBP|JPY|AUD|SGD|CAD)",
    re.IGNORECASE,
)
_CANONICAL_LABELS = {
    "资产总计": "total_assets", "资产合计": "total_assets", "总资产": "total_assets",
    "负债合计": "total_liabilities", "负债总计": "total_liabilities", "总负债": "total_liabilities",
    "所有者权益(或股东权益)合计": "total_equity", "所有者权益合计": "total_equity", "股东权益合计": "total_equity",
    "归属于母公司所有者权益(或股东权益)合计": "parent_equity",
    "归属于母公司所有者权益合计": "parent_equity", "归属于母公司股东权益合计": "parent_equity",
    "归属于上市公司股东的净资产": "parent_equity", "归属于母公司股东的净资产": "parent_equity",
    "流动资产合计": "current_assets", "流动负债合计": "current_liabilities",
    "营业收入": "revenue", "营业成本": "operating_cost", "净利润": "net_profit",
    "归属于母公司所有者的净利润": "parent_net_profit", "归属于母公司股东的净利润": "parent_net_profit",
    "归属于上市公司股东的净利润": "parent_net_profit",
    "经营活动产生的现金流量净额": "operating_cash_flow",
    "经营活动现金流量净额": "operating_cash_flow",
}
_PLACEHOLDER_RE = re.compile(r"^(?:-+|—+|–+|−+|/|无|不适用(?:于)?|n/?a|n\.?a\.?|nil|null|空)$", re.I)
_HEADER_REJECT_RE = re.compile(
    r"比上年|增减|变动|增幅|同比|占比|比例|百分比|差额|差异|幅度|[%％]|"
    r"年度报告|半年度报告|季度报告|主要财务数据|主要会计数据|经营情况|公司简介|报告期内"
)
_YEAR_DATE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*年(?:度|末|底|期末|期初|年初|半年度|第[一二三四1-4]季度|[1-4]季度)?"
    r"(?:\s*1\s*[-—~至]\s*12\s*月|\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?"
)
_BARE_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_RELATIVE_RE = re.compile(r"本年度|本年末|本报告期|本年|本期|上年度|上年同期|上年末|上年|上期|前年度|前年同期|前年末|前年")
_HEADER_ALLOWED_RE = re.compile(
    r"追溯调整后|追溯调整前|追溯重述后|追溯重述前|调整后|调整前|重述后|重述前|已重述|经重述|"
    r"追溯调整|追溯重述|经审计|未经审计|已审计|未审计|审计|审阅|调整|重述|"
    rf"(?:人民币)?(?:{_UNIT_ALT})(?:/股)?|"
    r"年末余额|期末余额|年度|年末|年底|期末|期初|年初|余额|发生额|金额|累计|本年|上年|前年|数|年|末|度"
)
_HEADER_PUNCT_RE = re.compile(r"[()（）\[\]【】、,，:：\-—–/|]+")
_TOC_LEADER_RE = re.compile(r"(?:\.{2,}|…{2,}|·{2,}|_{3,}|-{3,}|\s{2,})\s*\d{1,3}\s*$")
_TOC_TRAILING_PAGE_RE = re.compile(r"^[^\d]{2,38}\s+\d{1,3}\s*$")
_PAGE_NUMBER_RE = re.compile(r"^(?:第?\s*\d+\s*页?|\d+\s*/\s*\d+|-\s*\d+\s*-)$")
_MAIN_SECTION_RE = re.compile(
    r"主要会计数据和财务指标|近三年主要会计数据和财务指标|主要会计数据|主要财务数据|"
    r"主要财务指标|近三年主要会计数据|近三年主要财务指标"
)
_KNOWN_SECTION_RE = re.compile(
    r"^(?:主要会计数据和财务指标|主要会计数据|主要财务数据|主要财务指标|管理层讨论与分析|"
    r"经营情况讨论与分析|董事会报告|监事会报告|公司治理|环境和社会责任|环境、社会及治理|"
    r"社会责任|重要事项|股份变动及股东情况|优先股相关情况|债券相关情况|财务报告|审计报告|"
    r"可能面对的风险|可能面临的风险|风险因素|重大风险提示|公司面临的风险和应对措施|"
    r"公司未来发展的展望|未来发展展望|未来展望|经营计划|主要业务|主营业务|"
    r"核心竞争力分析|投资状况分析|主要控股参股公司分析|非经常性损益项目及金额|其他重要事项|"
    r"合并资产负债表|合并利润表|合并现金流量表|母公司资产负债表|母公司利润表|"
    r"母公司现金流量表|致股东的信|董事长致辞|总裁致辞|经营情况分析|财务状况分析|风险分析|风险管理|内部控制)$"
)
_PAREN_PREFIX_RE = re.compile(r"^[（(][一二三四五六七八九十百零〇\d]+[）)]\s*")
_SECTION_PREFIX_RE = re.compile(r"^第[一二三四五六七八九十百零〇\d]+[节章]\s*")
_LIST_PREFIX_RE = re.compile(r"^(?:[一二三四五六七八九十百]+[、.]|[A-Za-z][.、．)]|\d+[、.])")
_FOOTER_RE = re.compile(r"^(?:注[:：]|资料来源|数据来源|单位[:：]|第?\d+页$|\d+/\d+$)|模拟样例|模拟年报|年报摘录|年度报告|半年度报告|虚构|样例")
_GENERIC_SUFFIX_RE = re.compile(r"(?:分析|讨论|展望|风险|治理|报告|事项|情况|计划|业务|能力|措施|结构|说明|摘要|规划|目标|战略|回顾|总结|概述|概况|其他)$")

def parse_pdf(path: Path, report_year: int) -> ParsedReport:
    """Parse a PDF into raw page text, main-table cells and narrative sections."""
    pdf_file = str(path)
    document = pymupdf.open(pdf_file)
    try:
        if document.needs_pass:
            raise ValueError("encrypted PDF requires a password")
        pages: dict[int, str] = {}
        cells: list[PDFCell] = []
        sections: list[TextSection] = []
        current_title: str | None = None
        for index in range(len(document)):
            page_num = index + 1
            page = document.load_page(index)
            page_text = page.get_text("text", sort=True)
            pages[page_num] = page_text
            lines = _layout_lines(page)
            cells.extend(_extract_page_cells(page, page_text, lines, pdf_file, page_num, report_year))
            page_sections, current_title = _extract_page_sections(page_num, page_text, lines, current_title)
            sections.extend(page_sections)
        return ParsedReport(pdf_file, pages, tuple(cells), tuple(sections))
    finally:
        document.close()

def _compact(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))

def _canonical_field(row_label: str) -> str | None:
    label = re.sub(r"^(?:其中|减|加)[:：]|^[一二三四五六七八九十百]+[、.]|^\d+[、.]", "", _compact(row_label).strip("*※"))
    if label in _CANONICAL_LABELS:
        return _CANONICAL_LABELS[label]
    stripped = re.sub(rf"[（(](?:人民币)?(?:{_UNIT_ALT})[）)]$", "", label)
    return _CANONICAL_LABELS.get(stripped) if stripped != label else None

def _unit_from(text: str, *, table_line: bool) -> str | None:
    prefix = r"(?:金额|货币)?单位[:：]?(?:人民币)?" if table_line else r"[（(]?(?:人民币)?"
    match = re.search(rf"{prefix}({_UNIT_ALT})(?![/／股次倍])", _compact(text))
    return match.group(1) if match else None

def _row_units(row_label: str) -> tuple[str | None, str | None]:
    label = _compact(row_label)
    for pattern, unit in ((r"元/股", "元/股"), (r"%|(?:收益率|比率|比例|占比)$", "%"), (r"万股", "万股"), (r"\(股\)|股数|总股本", "股"), (r"\(倍\)|倍数", "倍"), (r"\(次\)", "次")):
        if re.search(pattern, label):
            return unit, None
    match = re.search(rf"[（(](?:人民币)?({_UNIT_ALT})[）)]", label)
    return None, (match.group(1) if match else None)

def _is_placeholder(raw: str) -> bool:
    text = _compact(raw)
    return bool(text) and bool(_PLACEHOLDER_RE.fullmatch(text))

def _parse_numeric(raw: str, *, allow_percent: bool = False) -> tuple[Decimal, int, bool] | None:
    text = _compact(raw)
    if not text or _PLACEHOLDER_RE.fullmatch(text):
        return None
    negative = len(text) >= 2 and text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    percent = text.endswith("%")
    if percent:
        if not allow_percent:
            return None
        text = text[:-1]
    text = re.sub(r"CN¥|RMB|¥|￥", "", text, flags=re.I)
    if text[:1] in ("+", "-", "−", "－"):
        negative = negative or text[0] != "+"
        text = text[1:]
    if text[-1:] in ("-", "−", "－"):
        negative, text = True, text[:-1]
    match = re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.([0-9]+))?", text)
    if not match:
        return None
    value = Decimal(text.replace(",", ""))
    return (value.copy_negate() if negative else value), len(match.group(1) or ""), percent

def _half_step(places: int, factor: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 50
        return Decimal(1).scaleb(-places) * factor / Decimal("2")

def _cell_value(raw: str, row_label: str, table_unit: str | None, column_unit: str | None, field: str | None) -> tuple[Decimal | None, str, Decimal]:
    non_monetary, row_monetary = _row_units(row_label)
    if field is None and non_monetary is not None:
        parsed = _parse_numeric(raw, allow_percent=non_monetary == "%")
        return (parsed[0], non_monetary, _half_step(parsed[1], Decimal(1))) if parsed else (None, non_monetary, Decimal(0))
    unit = column_unit or row_monetary or table_unit
    if unit not in PDF_MONEY_FACTORS:
        return None, "", Decimal(0)
    parsed = _parse_numeric(raw)
    if not parsed:
        return None, unit, Decimal(0)
    factor = PDF_MONEY_FACTORS[unit]
    with localcontext() as context:
        context.prec = 50
        return parsed[0] * factor, unit, _half_step(parsed[1], factor)

@dataclass(frozen=True, slots=True)
class _YearSpec:
    year: int
    variant: str

def _header_variant(text: str) -> str:
    after = any(k in text for k in ("调整后", "重述后", "追溯调整后", "追溯重述后", "已重述", "经重述"))
    before = any(k in text for k in ("调整前", "重述前", "追溯调整前", "追溯重述前"))
    return "ambiguous" if after and before else "before" if before else "adjusted" if after or "调整" in text or "重述" in text else "plain"

def _header_residual(residual: str) -> str:
    while True:
        updated = _HEADER_ALLOWED_RE.sub("", _HEADER_PUNCT_RE.sub("", residual))
        if updated == residual:
            return residual
        residual = updated

def _parse_header(raw: str, report_year: int) -> _YearSpec | None:
    text = re.sub(r"^注\d+|^[\u2460-\u2473]|注\d+$|[\u2460-\u2473]$", "", _compact(raw))
    if not text or len(text) > 32 or re.search(r"[。！？!?；;，,]", text) or _HEADER_REJECT_RE.search(text):
        return None
    variant = _header_variant(text)
    dated = _YEAR_DATE_RE.findall(text)
    if dated:
        return _YearSpec(int(dated[0]), variant) if len(set(dated)) == 1 and not _header_residual(_YEAR_DATE_RE.sub("", text)) else None
    bare = _BARE_YEAR_RE.findall(text)
    if bare:
        residual = re.sub(r"(?:[./-]\d{1,2}){1,2}", "", _BARE_YEAR_RE.sub("", text))
        return _YearSpec(int(bare[0]), variant) if len(set(bare)) == 1 and not _header_residual(residual) else None
    relative = _RELATIVE_RE.findall(text)
    if not relative or len(set(relative)) != 1 or "年初" in text or "期初" in text or _header_residual(_RELATIVE_RE.sub("", text)):
        return None
    token = relative[0]
    return _YearSpec(report_year if token.startswith("本") else report_year - 1 if token.startswith("上") else report_year - 2, variant)

def _is_toc_entry(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and bool(_TOC_LEADER_RE.search(stripped) or _TOC_TRAILING_PAGE_RE.match(stripped))

def _is_toc_page(page_text: str) -> bool:
    lines = [line.strip() for line in page_text.splitlines() if line.strip()]
    if not lines:
        return False
    entries = sum(_is_toc_entry(line) for line in lines)
    return entries >= 3 or (any(line in {"目录", "目 录"} for line in lines[:12]) and (entries >= 2 or len(lines) <= 4))

def _is_main_financial_page(page_text: str) -> bool:
    if not page_text.strip() or _is_toc_page(page_text):
        return False
    for line in page_text.splitlines():
        stripped = line.strip()
        if not stripped or _is_toc_entry(stripped):
            continue
        compact = re.sub(r"^[一二三四五六七八九十]+[、.]", "", _SECTION_PREFIX_RE.sub("", _PAREN_PREFIX_RE.sub("", _compact(stripped))))
        if len(compact) <= 30 and _MAIN_SECTION_RE.fullmatch(compact):
            return True
    return False

@dataclass(frozen=True, slots=True)
class _Line:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    size: float
    bold: bool

@dataclass(frozen=True, slots=True)
class _RawTable:
    bbox: _Box
    rows: list[list[str]]
    boxes: list[list[_Box | None]] | None
    priority: int

@dataclass(slots=True)
class _ParsedTable:
    bbox: _Box
    priority: int
    year_columns: int
    data_rows: int
    cells: list[PDFCell]

def _layout_lines(page: pymupdf.Page) -> list[_Line]:
    lines: list[_Line] = []
    for block in page.get_text("dict", sort=True).get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            text = "".join(str(span.get("text", "")) for span in spans)
            if not text.strip():
                continue
            bbox = line.get("bbox") or (0.0, 0.0, 0.0, 0.0)
            sizes = [float(span.get("size", 0.0)) for span in spans if span.get("text")]
            bold = any((int(s.get("flags", 0)) & 16) or any(n in str(s.get("font", "")).lower() for n in ("bold", "black", "heavy", "simhei")) for s in spans)
            lines.append(_Line(*(float(v) for v in bbox), text, max(sizes) if sizes else 0.0, bold))
    return lines

_HEADER_LABELS = {"项目", "项目名称", "会计科目", "会计项目", "科目", "指标", "名称", "报表项目", "财务指标"}

def _header_label_token(text: str) -> bool:
    compact = _compact(text)
    return compact in _HEADER_LABELS or bool(re.fullmatch(r"(?:项目|科目|指标|名称)(?:名称)?", compact))

def _continuation_row(row: Sequence[str]) -> bool:
    cells = [cell.strip() for cell in row if cell and cell.strip()]
    if not cells or any(len(c) > 24 or re.search(r"[。！？!?；;，,]", c) for c in cells):
        return False
    if any(_parse_numeric(c) is not None or _is_placeholder(c) for c in cells):
        return False
    return any(re.search(r"调整|重述|年末|年度|金额|余额|发生额|累计|附注|比例|审计|审阅|数$", c) for c in cells)

def _find_pymupdf_tables(page: pymupdf.Page, spec: dict[str, object], priority: int, clip: pymupdf.Rect | None = None) -> list[_RawTable]:
    kwargs = dict(spec, **({} if clip is None else {"clip": clip}))
    try:
        finder = page.find_tables(**kwargs)
    except (TypeError, ValueError, RuntimeError):
        return []
    tables: list[_RawTable] = []
    for table in finder.tables:
        try:
            extracted = table.extract()
        except Exception:
            continue
        if not extracted:
            continue
        rows = [["" if cell is None else str(cell) for cell in row] for row in extracted]
        columns = max((len(row) for row in rows), default=0)
        if not columns:
            continue
        for row in rows:
            row.extend([""] * (columns - len(row)))
        try:
            boxes = [[tuple(box) if box is not None else None for box in row.cells] for row in table.rows]
        except (AttributeError, TypeError):
            boxes = None
        if boxes is not None:
            if len(boxes) != len(rows):
                boxes = None
            else:
                for row_boxes in boxes:
                    row_boxes.extend([None] * (columns - len(row_boxes)))
        raw_bbox = tuple(float(v) for v in table.bbox)
        tables.append(_RawTable(raw_bbox if len(raw_bbox) == 4 else (0.0, 0.0, 0.0, 0.0), rows, boxes, priority))
    return tables

def _header_clip(page: pymupdf.Page, report_year: int) -> pymupdf.Rect | None:
    words = [(float(x0), float(y0), float(x1), float(y1), str(word)) for x0, y0, x1, y1, word, *_ in page.get_text("words", sort=True) if str(word).strip()]
    if not words:
        return None
    words.sort(key=lambda item: ((item[1] + item[3]) / 2.0, item[0]))
    groups: list[tuple[float, list[tuple[float, float, float, float, str]]]] = []
    for word in words:
        center = (word[1] + word[3]) / 2.0
        if groups and abs(center - groups[-1][0]) <= max(2.5, 0.45 * max(1.0, word[3] - word[1])):
            groups[-1][1].append(word)
        else:
            groups.append((center, [word]))
    fallback = None
    for _center, group in groups:
        tokens = [word[4] for word in group]
        years = [token for token in tokens if _parse_header(token, report_year) is not None]
        top = min(word[1] for word in group)
        if years and any(_header_label_token(token) for token in tokens):
            return pymupdf.Rect(0, max(0.0, top - 6.0), page.rect.width, page.rect.height)
        if len(years) >= 2 and fallback is None:
            fallback = top
    return pymupdf.Rect(0, max(0.0, fallback - 6.0), page.rect.width, page.rect.height) if fallback is not None else None

def _unit_near_table(bbox: _Box, lines: Sequence[_Line], page_text: str) -> str | None:
    top, bottom = bbox[1], bbox[3]
    above: list[tuple[float, str]] = []
    below: list[tuple[float, str]] = []
    inside: list[str] = []
    for line in lines:
        unit = _unit_from(line.text, table_line=True)
        if unit is None:
            continue
        if line.y1 <= top + 4.0 and top - line.y1 <= 140.0:
            above.append((top - line.y1, unit))
        elif line.y0 >= bottom - 4.0 and line.y0 - bottom <= 90.0:
            below.append((line.y0 - bottom, unit))
        elif line.y1 > top and line.y0 < bottom:
            inside.append(unit)
    if inside:
        return inside[-1]
    if above:
        return min(above)[1]
    if below:
        return min(below)[1]
    units = {m.group(1) for m in re.finditer(rf"(?:金额|货币)?单位[:：]?(?:人民币)?({_UNIT_ALT})(?![/／股次倍])", _compact(page_text))}
    return next(iter(units)) if len(units) == 1 else None

def _parse_table(raw: _RawTable, report_year: int, lines: Sequence[_Line], page_text: str, pdf_file: str, page_num: int) -> _ParsedTable | None:
    rows = [list(row) for row in raw.rows]
    if not rows:
        return None
    columns = max(len(row) for row in rows)
    for row in rows:
        row.extend([""] * (columns - len(row)))
    logical: list[list[str]] = []
    logical_boxes: list[list[_Box | None] | None] = []
    for index, row in enumerate(rows):
        if any(cell.strip() for cell in row):
            logical.append(row)
            boxes = raw.boxes[index] if raw.boxes is not None and index < len(raw.boxes) else None
            logical_boxes.append(list(boxes) if boxes is not None else None)
    if not logical:
        return None
    anchor = None
    for row_index, row in enumerate(logical[:10]):
        specs = [spec for cell in row if (spec := _parse_header(cell, report_year)) is not None]
        if not specs or any(len(c) > 32 or re.search(r"[。！？!?；;，,]", c) for c in row if c.strip()):
            continue
        has_label = any(_header_label_token(c) for c in row if _parse_header(c, report_year) is None)
        next_data = row_index + 1 < len(logical) and any(_parse_numeric(c) is not None or _is_placeholder(c) for c in logical[row_index + 1])
        if len(specs) >= 2 or has_label or (row_index <= 5 and next_data):
            anchor = row_index
            break
    if anchor is None:
        return None
    header_end = anchor
    while header_end + 1 < len(logical) and header_end - anchor < 2 and (any(_parse_header(c, report_year) is not None for c in logical[header_end + 1]) or _continuation_row(logical[header_end + 1])):
        header_end += 1
    header_rows = logical[anchor : header_end + 1]
    header_boxes = logical_boxes[anchor : header_end + 1]
    header_count = len(header_rows)
    table_unit = next((unit for row in logical[: header_end + 1] for cell in row if (unit := _unit_from(cell, table_line=True))), None)
    table_unit = table_unit or _unit_near_table(raw.bbox, lines, page_text)
    foreign_currency = _FOREIGN_CURRENCY_RE.search(_compact(page_text))
    allow_canonical = not any("母公司" in cell for row in logical[: header_end + 1] for cell in row)
    col_ranges: list[tuple[float, float]] = []
    for col in range(columns):
        xs0, xs1 = [], []
        for row_boxes in logical_boxes:
            if row_boxes is not None and col < len(row_boxes) and row_boxes[col] is not None:
                box = row_boxes[col]
                assert box is not None
                xs0.append(box[0]); xs1.append(box[2])
        col_ranges.append((min(xs0), max(xs1)) if xs0 else (0.0, 0.0))
    effective = [list(row) for row in header_rows]
    for hrow in range(header_count):
        boxes = header_boxes[hrow]
        for col in range(columns):
            text = effective[hrow][col]
            if not text.strip() or _parse_header(text, report_year) is None:
                continue
            if boxes is not None and col < len(boxes) and boxes[col] is not None:
                box = boxes[col]
                assert box is not None
                for target in range(col + 1, columns):
                    x0, x1 = col_ranges[target]
                    if not effective[hrow][target].strip() and x0 != 0.0 and box[2] > x0 + 1.0 and box[0] < x1 - 1.0:
                        effective[hrow][target] = text
            elif hrow + 1 < header_count:
                for target in range(col + 1, columns):
                    if effective[hrow][target].strip():
                        break
                    lower = effective[hrow + 1][target]
                    if lower.strip() and _header_variant(lower) in {"adjusted", "before", "ambiguous"}:
                        effective[hrow][target] = text
                        break
    combined = ["".join(effective[h][c].strip() for h in range(header_count) if effective[h][c].strip()) for c in range(columns)]
    year_columns = [(col, spec, header) for col, header in enumerate(combined) if (spec := _parse_header(header, report_year)) is not None]
    if not year_columns:
        return None
    min_year = min(col for col, _, _ in year_columns)
    data_rows = logical[anchor + header_count :]
    label_col = None
    if min_year > 0:
        scores = []
        for col in range(min_year):
            count = sum(1 for row in data_rows if col < len(row) and row[col].strip() and _parse_numeric(row[col]) is None and not _is_placeholder(row[col]))
            scores.append((count, -col))
        best_count, neg_col = max(scores, default=(0, 0))
        label_col = -neg_col if best_count > 0 else (0 if any(c.strip() for c in header_rows[0][:min_year]) else None)
    rank = {"plain": 0, "adjusted": 1, "before": 2, "ambiguous": 3}
    by_year: dict[int, list[tuple[int, _YearSpec]]] = {}
    for col, spec, _ in year_columns:
        by_year.setdefault(spec.year, []).append((col, spec))
    selected: dict[int, int | None] = {}
    for year, entries in by_year.items():
        best = min(rank.get(spec.variant, 9) for _, spec in entries)
        cols = [col for col, spec in entries if rank.get(spec.variant, 9) == best]
        selected[year] = cols[0] if len(cols) == 1 and best < 3 else None
    column_units = {col: _unit_from(header, table_line=False) for col, _, header in year_columns}
    cells: list[PDFCell] = []
    data_count = 0
    for offset, row in enumerate(data_rows, start=1):
        raw_label = row[label_col] if label_col is not None and label_col < len(row) else ""
        if not raw_label.strip():
            continue
        row_label = raw_label.strip()
        if _FOOTER_RE.search(_compact(row_label)):
            continue
        values = [(col, spec, row[col] if col < len(row) else "") for col, spec, _ in year_columns]
        nonempty = [(col, spec, raw, raw.strip()) for col, spec, raw in values if raw.strip()]
        if not nonempty or all(_parse_header(text, report_year) is not None for _, _, _, text in nonempty):
            continue
        if all(len(text) > 35 and _parse_numeric(text) is None for _, _, _, text in nonempty):
            continue
        mapped = _canonical_field(row_label) if allow_canonical else None
        for col, spec, raw_text in values:
            field = mapped if mapped and selected.get(spec.year) == col else None
            value, unit, rounding = _cell_value(raw_text, row_label, table_unit, column_units.get(col), field)
            if foreign_currency is not None and unit in PDF_MONEY_FACTORS:
                value, unit, rounding = None, f"{unit}（{foreign_currency[1]}）", Decimal(0)
            cells.append(PDFCell(field, spec.year, value, unit, rounding, pdf_file, page_num, 0, row_label, raw_text, header_count + offset, col + 1))
        data_count += 1
    return _ParsedTable(raw.bbox, raw.priority, len(year_columns), data_count, cells) if cells else None

def _bbox_overlap(a: _Box, b: _Box) -> float:
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    smaller = min(max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1]), max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1]))
    return (x1 - x0) * (y1 - y0) / smaller if smaller > 0 else 0.0

def _deduplicate_tables(candidates: Sequence[_ParsedTable]) -> list[_ParsedTable]:
    clusters: list[list[_ParsedTable]] = []
    for candidate in candidates:
        for cluster in clusters:
            if any(_bbox_overlap(candidate.bbox, other.bbox) >= 0.5 for other in cluster):
                cluster.append(candidate)
                break
        else:
            clusters.append([candidate])
    selected = []
    for cluster in clusters:
        cluster.sort(key=lambda t: (-t.year_columns, t.priority, -t.data_rows, (t.bbox[2] - t.bbox[0]) * (t.bbox[3] - t.bbox[1])))
        selected.append(cluster[0])
    return selected

def _extract_page_cells(page: pymupdf.Page, page_text: str, lines: Sequence[_Line], pdf_file: str, page_num: int, report_year: int) -> list[PDFCell]:
    if not _is_main_financial_page(page_text):
        return []
    raw_tables = _find_pymupdf_tables(page, {"strategy": "lines"}, 0)
    raw_tables.extend(_find_pymupdf_tables(page, {"strategy": "text"}, 1))
    clip = _header_clip(page, report_year)
    if clip is not None:
        raw_tables.extend(_find_pymupdf_tables(page, {"strategy": "text"}, 1, clip))
        raw_tables.extend(_find_pymupdf_tables(page, {"vertical_strategy": "text", "horizontal_strategy": "lines"}, 1, clip))
    parsed = [table for raw in raw_tables if (table := _parse_table(raw, report_year, lines, page_text, pdf_file, page_num)) is not None]
    cells: list[PDFCell] = []
    for table_index, table in enumerate(sorted(_deduplicate_tables(parsed), key=lambda t: (t.bbox[1], t.bbox[0])), start=1):
        cells.extend(replace(cell, table_index=table_index) for cell in table.cells)
    return cells

def _style_map(lines: Sequence[_Line]) -> tuple[dict[str, tuple[float, bool]], float]:
    styles: dict[str, tuple[float, bool]] = {}
    sizes: list[float] = []
    for line in lines:
        key = re.sub(r"\s+", "", line.text)
        if not key:
            continue
        old_size, old_bold = styles.get(key, (0.0, False))
        styles[key] = (max(old_size, line.size), old_bold or line.bold)
        if line.size > 0:
            sizes.append(line.size)
    return styles, (statistics.median(sizes) if sizes else 0.0)

def _looks_nonprose_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or re.match(r"^(?:金额|货币)?单位\s*[:：]", stripped) or _PAGE_NUMBER_RE.fullmatch(stripped):
        return True
    if re.match(r"^(?:注\s*[:：]|资料来源|数据来源|来源\s*[:：])", stripped):
        return True
    compact = _compact(stripped)
    if len(compact) <= 40 and any(w in compact for w in ("模拟样例", "模拟年报", "年报摘录", "年度报告", "虚构")) and "。" not in stripped:
        return True
    if len(re.findall(r"\s{2,}", stripped)) >= 2 and re.search(r"\d|—|−", stripped):
        return True
    if _canonical_field(stripped) is not None and re.search(r"\d|—|−|不适用", stripped):
        return True
    return len(re.findall(r"\s{2,}", stripped)) >= 2

def _has_prose_body(text: str) -> bool:
    prose_chars = prose_lines = 0
    for line in text.splitlines():
        if _looks_nonprose_line(line):
            continue
        chars = len(re.findall(r"[\u3400-\u9fffA-Za-z]", line.strip()))
        if not chars:
            continue
        prose_chars += chars
        prose_lines += 1
        if chars >= 4 and re.search(r"[。！？!?]", line):
            return True
    return prose_chars >= 24 or (prose_lines >= 2 and prose_chars >= 8)

def _detect_heading(line: str, *, blank_before: bool, blank_after: bool, next_nonempty: str, styles: dict[str, tuple[float, bool]], body_size: float) -> str | None:
    stripped = line.strip()
    if not stripped or len(stripped) > 45 or _is_toc_entry(stripped) or _looks_nonprose_line(stripped) or re.search(r"[。！？!?；;，,]", stripped):
        return None
    section = _SECTION_PREFIX_RE.match(stripped)
    if section:
        return stripped[section.end() :].strip() or None
    paren = _PAREN_PREFIX_RE.match(stripped)
    if paren:
        core = re.sub(r"[:：]+$", "", stripped[paren.end() :].strip()).strip()
        return core if _KNOWN_SECTION_RE.fullmatch(core) or len(core) <= 4 or _GENERIC_SUFFIX_RE.search(core) else None
    core = re.sub(r"[:：]+$", "", stripped).strip()
    if _KNOWN_SECTION_RE.fullmatch(core):
        return core
    if _LIST_PREFIX_RE.match(stripped):
        return None
    isolated = blank_before or blank_after
    style = styles.get(re.sub(r"\s+", "", stripped))
    styled = bool(style) and ((body_size > 0 and style[0] >= body_size + 1.2) or (style[1] and style[0] >= body_size))
    if styled and isolated and next_nonempty.strip() and len(core) <= 35:
        return core
    generic = 2 <= len(core) <= 24 and bool(re.search(r"[\u3400-\u9fff]", core)) and not re.search(r"\d", core) and not core.endswith(("的", "了", "和", "与", "及", "：", ":")) and bool(_GENERIC_SUFFIX_RE.search(core))
    next_prose = len(next_nonempty.strip()) >= 12 or bool(re.search(r"[。！？!?]", next_nonempty))
    return core if generic and isolated and next_nonempty.strip() and next_prose else None

def _extract_page_sections(page_num: int, page_text: str, lines: Sequence[_Line], previous_title: str | None) -> tuple[list[TextSection], str | None]:
    if not page_text.strip() or _is_toc_page(page_text):
        return [], previous_title
    raw_lines = page_text.splitlines(keepends=True)
    stripped = [line.rstrip("\r\n") for line in raw_lines]
    offsets = [0]
    for raw in raw_lines:
        offsets.append(offsets[-1] + len(raw))
    styles, body_size = _style_map(lines)
    headings: dict[int, str] = {}
    for index, line in enumerate(stripped):
        if not line.strip():
            continue
        next_nonempty = next((stripped[pos] for pos in range(index + 1, len(stripped)) if stripped[pos].strip()), "")
        title = _detect_heading(line, blank_before=index == 0 or not stripped[index - 1].strip(), blank_after=index + 1 >= len(stripped) or not stripped[index + 1].strip(), next_nonempty=next_nonempty, styles=styles, body_size=body_size)
        if title is not None:
            headings[index] = title
    sections: list[TextSection] = []
    current_title = previous_title

    def append_body(title: str, start: int, end: int) -> None:
        body = page_text[start:end].strip() if end > start else ""
        if body and _has_prose_body(body):
            sections.append(TextSection(title, page_num, body))

    heading_indices = sorted(headings)
    first_content = next((i for i, line in enumerate(stripped) if line.strip()), None)
    if heading_indices:
        first_heading = heading_indices[0]
        if current_title is not None and first_content is not None and first_content < first_heading:
            append_body(current_title, offsets[first_content], offsets[first_heading])
        for position, heading_index in enumerate(heading_indices):
            title = headings[heading_index]
            end = offsets[heading_indices[position + 1]] if position + 1 < len(heading_indices) else offsets[-1]
            append_body(title, offsets[heading_index + 1], end)
            current_title = title
    elif current_title is not None and first_content is not None:
        append_body(current_title, offsets[first_content], offsets[-1])
    return sections, current_title
