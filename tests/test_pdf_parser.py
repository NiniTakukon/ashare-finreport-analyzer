"""Standalone synthetic tests for src.pdf_parser (no fixture files required)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import pymupdf

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.pdf_parser import parse_pdf


FONT = "china-s"


def _text(page: pymupdf.Page, x: float, y: float, value: str, size: float = 10) -> None:
    page.insert_text((x, y), value, fontname=FONT, fontsize=size)


def _grid(page: pymupdf.Page, xs: list[float], ys: list[float], *, gap_vertical: tuple[float, float, float] | None = None) -> None:
    shape = page.new_shape()
    for y in ys:
        shape.draw_line((xs[0], y), (xs[-1], y))
    for x in xs:
        if gap_vertical and x == gap_vertical[0]:
            if gap_vertical[1] > ys[0]:
                shape.draw_line((x, ys[0]), (x, gap_vertical[1]))
            if ys[-1] > gap_vertical[2]:
                shape.draw_line((x, gap_vertical[2]), (x, ys[-1]))
        else:
            shape.draw_line((x, ys[0]), (x, ys[-1]))
    shape.finish(color=(0, 0, 0), width=0.6)
    shape.commit()


def _ruled_table(page: pymupdf.Page, x0: float, y0: float, widths: list[float], rows: list[list[str]], row_height: float = 24, font_size: float = 9) -> None:
    xs = [x0]
    for width in widths:
        xs.append(xs[-1] + width)
    ys = [y0 + index * row_height for index in range(len(rows) + 1)]
    _grid(page, xs, ys)
    for row_index, row in enumerate(rows):
        for col_index, value in enumerate(row):
            _text(page, xs[col_index] + 4, ys[row_index] + 16, value, font_size)


class PDFParserTests(unittest.TestCase):
    def _save(self, document: pymupdf.Document, directory: str, name: str) -> Path:
        path = Path(directory) / name
        document.save(str(path))
        document.close()
        return path

    def test_ruled_summary_units_indices_aliases_and_relative_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            doc = pymupdf.open()
            page = doc.new_page(width=842, height=595)
            _text(page, 45, 50, "主要会计数据和财务指标", 18)
            _text(page, 45, 76, "单位：万元 币种：人民币", 10)
            rows = [
                ["会计科目", "2025年末", "2024年末", "2023年末"],
                ["总资产", "1,234.56", "1,100.10", "900.00"],
                ["负债合计", "800.00", "700.00", "600.00"],
                ["所有者权益（或股东权益）合计", "434.56", "400.10", "300.00"],
                ["归属于上市公司股东的净资产", "400.00", "370.00", "270.00"],
                ["流动资产合计", "500.00", "450.00", "400.00"],
                ["流动负债合计", "300.00", "280.00", "250.00"],
                ["营业收入", "2,000.50", "1,800.25", "(100.00)"],
                ["营业成本", "1,200.00", "1,100.00", "1,000.00"],
                ["净利润", "300.00", "280.00", "260.00"],
                ["归属于上市公司股东的净利润", "280.00", "260.00", "240.00"],
                ["经营活动产生的现金流量净额", "350.00", "330.00", "310.00"],
                ["少数股东权益", "34.56", "30.10", "30.00"],
                ["营业总收入", "2,100.00", "1,900.00", "1,700.00"],
                ["加权平均净资产收益率（%）", "12.34", "11.50", "10.00"],
                ["研发投入", "—", "50.00", "40.00"],
            ]
            _ruled_table(page, 45, 95, [245, 150, 150, 150], rows, 23, 8.5)
            path = self._save(doc, directory, "summary.pdf")
            check = pymupdf.open(str(path))
            expected_text = check[0].get_text("text", sort=True)
            check.close()

            old_cwd = os.getcwd()
            os.chdir(directory)
            try:
                report = parse_pdf(Path("summary.pdf"), 2025)
            finally:
                os.chdir(old_cwd)

            self.assertEqual(report.pdf_file, "summary.pdf")
            self.assertEqual(report.pages[1], expected_text)
            self.assertTrue(all(cell.pdf_file == "summary.pdf" for cell in report.cells))

            assets = next(cell for cell in report.cells if cell.field == "total_assets" and cell.year == 2025)
            self.assertEqual(assets.value, Decimal("12345600.00"))
            self.assertEqual(assets.unit, "万元")
            self.assertEqual(assets.rounding, Decimal("50.00"))
            self.assertEqual((assets.page_num, assets.table_index, assets.row_index, assets.column_index), (1, 1, 2, 2))
            self.assertEqual(assets.row_label, "总资产")
            self.assertEqual(assets.raw_cell_text, "1,234.56")

            last_year_assets = next(cell for cell in report.cells if cell.field == "total_assets" and cell.year == 2023)
            self.assertEqual(last_year_assets.column_index, 4)
            self.assertEqual(last_year_assets.value, Decimal("9000000.00"))

            negative = next(cell for cell in report.cells if cell.field == "revenue" and cell.year == 2023)
            self.assertEqual(negative.value, Decimal("-1000000.00"))
            self.assertEqual(negative.raw_cell_text, "(100.00)")
            self.assertEqual(negative.rounding, Decimal("50.00"))

            canonical_keys = {cell.field for cell in report.cells if cell.field}
            self.assertEqual(canonical_keys, {
                "total_assets", "total_liabilities", "total_equity", "parent_equity",
                "current_assets", "current_liabilities", "revenue", "operating_cost",
                "net_profit", "parent_net_profit", "operating_cash_flow",
            })
            self.assertEqual(sum(1 for cell in report.cells if cell.field), 33)

            for alias in ("少数股东权益", "营业总收入", "研发投入"):
                alias_cells = [cell for cell in report.cells if cell.row_label == alias]
                self.assertEqual(len(alias_cells), 3)
                self.assertTrue(all(cell.field is None for cell in alias_cells))

            ratio = next(cell for cell in report.cells if cell.row_label == "加权平均净资产收益率（%）" and cell.year == 2025)
            self.assertIsNone(ratio.field)
            self.assertEqual((ratio.value, ratio.unit, ratio.rounding), (Decimal("12.34"), "%", Decimal("0.005")))

            dash = next(cell for cell in report.cells if cell.row_label == "研发投入" and cell.year == 2025)
            self.assertEqual((dash.value, dash.raw_cell_text, dash.rounding), (None, "—", Decimal("0")))

    def test_merged_two_line_header_adjusted_columns_and_section_gate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            doc = pymupdf.open()
            page = doc.new_page(width=842, height=595)
            _text(page, 45, 50, "主要会计数据和财务指标", 18)
            _text(page, 45, 76, "单位：万元 币种：人民币", 10)
            xs = [45, 250, 350, 450, 550, 710]
            ys = [100, 126, 152, 178, 204, 230, 256]
            _grid(page, xs, ys, gap_vertical=(450, 100, 126))
            _text(page, 55, 119, "会计科目", 9)
            _text(page, 270, 119, "2025年", 9)
            _text(page, 425, 119, "2024年", 9)
            _text(page, 560, 119, "本期比上年同期增减（%）", 8)
            for col, label in ((1, "金额"), (2, "调整前"), (3, "调整后"), (4, "比例")):
                _text(page, xs[col] + 8, 145, label, 9)
            data = [
                ["总资产", "1,200.00", "1,000.00", "1,050.00", "12.5"],
                ["营业总收入", "2,000.00", "1,800.00", "1,900.00", "5.5"],
                ["归属于上市公司股东的净资产", "400.00", "380.00", "390.00", "2.6"],
                ["少数股东权益", "30.00", "28.00", "29.00", "3.6"],
            ]
            for row_index, row in enumerate(data):
                y = ys[2 + row_index] + 17
                for col_index, value in enumerate(row):
                    _text(page, xs[col_index] + 5, y, value, 9)

            second = doc.new_page(width=595, height=842)
            _text(second, 45, 50, "母公司资产负债表", 16)
            _text(second, 45, 76, "单位：万元", 10)
            _ruled_table(second, 45, 95, [180, 110, 110], [
                ["项目", "2025年", "2024年"],
                ["资产总计", "900.00", "800.00"],
                ["营业收入", "500.00", "400.00"],
            ])
            path = self._save(doc, directory, "adjusted.pdf")
            report = parse_pdf(path, 2025)

            self.assertEqual(len(report.pages), 2)
            self.assertTrue(all(cell.page_num == 1 for cell in report.cells))
            self.assertFalse(any(cell.field and cell.page_num == 2 for cell in report.cells))
            self.assertIn("母公司资产负债表", report.pages[2])

            assets_2025 = next(cell for cell in report.cells if cell.field == "total_assets" and cell.year == 2025)
            self.assertEqual((assets_2025.row_index, assets_2025.column_index), (3, 2))
            self.assertEqual(assets_2025.value, Decimal("12000000.00"))

            assets_2024 = [cell for cell in report.cells if cell.row_label == "总资产" and cell.year == 2024]
            self.assertEqual(len(assets_2024), 2)
            preferred = next(cell for cell in assets_2024 if cell.field == "total_assets")
            duplicate = next(cell for cell in assets_2024 if cell.field is None)
            self.assertEqual(preferred.column_index, 4)
            self.assertEqual(preferred.raw_cell_text, "1,050.00")
            self.assertEqual(preferred.value, Decimal("10500000.00"))
            self.assertEqual(duplicate.column_index, 3)
            self.assertEqual(duplicate.raw_cell_text, "1,000.00")
            self.assertFalse(any(cell.column_index == 5 for cell in report.cells))

            equity_2025 = next(cell for cell in report.cells if cell.field == "parent_equity" and cell.year == 2025)
            self.assertEqual(equity_2025.value, Decimal("4000000.00"))
            self.assertTrue(all(cell.field is None for cell in report.cells if cell.row_label in {"营业总收入", "少数股东权益"}))

    def test_borderless_relative_periods_and_missing_unit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            doc = pymupdf.open()
            page = doc.new_page(width=760, height=595)
            _text(page, 45, 56, "近三年主要会计数据和财务指标", 20)
            _text(page, 45, 84, "单位：千元 币种：人民币", 10)
            xs = [45, 300, 430, 560]
            header = ["会计科目", "本年末", "上年末", "前年末"]
            rows = [
                ["资产总计", "1,234.5", "(2,000)", "—"],
                ["营业收入", "2,000.50", "1,800.25", "1,600.00"],
                ["归属于母公司所有者的净利润", "100.00", "90.00", "80.00"],
                ["加权平均净资产收益率（%）", "12.34", "11.50", "10.00"],
            ]
            for col, value in enumerate(header):
                _text(page, xs[col], 125, value, 10)
            for row_index, row in enumerate(rows):
                for col, value in enumerate(row):
                    _text(page, xs[col], 158 + row_index * 28, value, 10)
            path = self._save(doc, directory, "borderless.pdf")
            report = parse_pdf(path, 2025)

            assets = {cell.year: cell for cell in report.cells if cell.field == "total_assets"}
            self.assertEqual(set(assets), {2025, 2024, 2023})
            self.assertEqual(assets[2025].column_index, 2)
            self.assertEqual(assets[2024].column_index, 3)
            self.assertEqual(assets[2023].column_index, 4)
            self.assertEqual(assets[2025].value, Decimal("1234500.0"))
            self.assertEqual(assets[2025].unit, "千元")
            self.assertEqual(assets[2025].rounding, Decimal("50.0"))
            self.assertEqual(assets[2024].value, Decimal("-2000000"))
            self.assertEqual(assets[2024].rounding, Decimal("500"))
            self.assertIsNone(assets[2023].value)
            self.assertEqual(assets[2023].raw_cell_text, "—")
            self.assertEqual(assets[2023].unit, "千元")
            self.assertEqual(assets[2023].rounding, Decimal("0"))
            self.assertEqual(assets[2025].raw_cell_text, "1,234.5")

            ratio = next(cell for cell in report.cells if cell.row_label == "加权平均净资产收益率（%）" and cell.year == 2025)
            self.assertIsNone(ratio.field)
            self.assertEqual((ratio.value, ratio.unit, ratio.rounding), (Decimal("12.34"), "%", Decimal("0.005")))

            second_doc = pymupdf.open()
            no_unit_page = second_doc.new_page(width=595, height=842)
            _text(no_unit_page, 45, 50, "主要会计数据和财务指标", 16)
            _ruled_table(no_unit_page, 45, 80, [180, 120, 120], [
                ["会计科目", "2025年", "2024年"],
                ["总资产", "100.00", "200.00"],
            ])
            no_unit_path = self._save(second_doc, directory, "no_unit.pdf")
            no_unit = parse_pdf(no_unit_path, 2025)
            cell = next(cell for cell in no_unit.cells if cell.field == "total_assets" and cell.year == 2025)
            self.assertIsNone(cell.value)
            self.assertEqual(cell.unit, "")
            self.assertEqual(cell.rounding, Decimal("0"))
            self.assertEqual(cell.raw_cell_text, "100.00")

    def test_toc_exclusion_and_exact_cross_page_sections(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            doc = pymupdf.open()
            toc = doc.new_page(width=595, height=842)
            _text(toc, 45, 55, "目录", 18)
            _text(toc, 45, 105, "第一节 主要会计数据和财务指标 ................ 2", 11)
            _text(toc, 45, 135, "第二节 管理层讨论与分析 .................... 3", 11)
            _text(toc, 45, 165, "第三节 可能面对的风险 ...................... 4", 11)

            p2 = doc.new_page(width=595, height=842)
            _text(p2, 45, 55, "第二节 管理层讨论与分析", 16)
            _text(p2, 45, 105, "第一段：公司主营业务保持稳定，收入结构持续优化。", 11)
            _text(p2, 45, 130, "第二段：公司持续加强成本管控和研发投入。", 11)

            p3 = doc.new_page(width=595, height=842)
            _text(p3, 45, 55, "承接上页：公司现金流状况保持稳健。", 11)
            _text(p3, 45, 100, "(四)可能面对的风险", 16)
            _text(p3, 45, 145, "风险一：原材料价格波动可能影响经营成本。", 11)
            _text(p3, 45, 170, "风险二：汇率变化可能影响出口业务收益。", 11)
            _text(p3, 45, 215, "其他重要事项", 16)
            _text(p3, 45, 260, "其他事项：报告期内不存在重大未决诉讼。", 11)

            p4 = doc.new_page(width=595, height=842)
            _text(p4, 45, 55, "承接上页：公司将继续跟进相关事项进展。", 11)
            _text(p4, 45, 100, "公司未来发展的展望", 16)
            _text(p4, 45, 145, "展望内容：公司计划提升核心竞争力并优化运力配置。", 11)
            toc_text = doc.load_page(0).get_text("text", sort=True)
            path = self._save(doc, directory, "sections.pdf")
            report = parse_pdf(path, 2025)

            self.assertEqual(report.pages[1], toc_text)
            self.assertFalse(any(section.page_num == 1 for section in report.sections))
            for section in report.sections:
                self.assertIn(section.text, report.pages[section.page_num])

            mdna = [section for section in report.sections if section.title == "管理层讨论与分析"]
            self.assertEqual([section.page_num for section in mdna], [2, 3])
            self.assertIn("第一段", mdna[0].text)
            self.assertIn("第二段", mdna[0].text)
            self.assertIn("承接上页：公司现金流状况保持稳健。", mdna[1].text)

            risk = [section for section in report.sections if section.title == "可能面对的风险"]
            self.assertEqual([section.page_num for section in risk], [3])
            self.assertIn("风险一", risk[0].text)
            self.assertNotIn("其他重要事项", risk[0].text)
            self.assertNotIn("其他事项：", risk[0].text)

            other = [section for section in report.sections if section.title == "其他重要事项"]
            self.assertEqual([section.page_num for section in other], [3, 4])
            self.assertIn("其他事项：", other[0].text)
            self.assertIn("承接上页：公司将继续跟进", other[1].text)

            outlook = [section for section in report.sections if section.title == "公司未来发展的展望"]
            self.assertEqual(len(outlook), 1)
            self.assertEqual(outlook[0].page_num, 4)
            self.assertIn("展望内容", outlook[0].text)
            self.assertNotIn("承接上页", outlook[0].text)


def test_foreign_currency_retains_raw_cell_without_claiming_yuan(tmp_path):
    path = tmp_path / "foreign.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=640, height=480)
        _text(page, 45, 50, "主要会计数据和财务指标", 16)
        _text(page, 45, 76, "单位：万元 币种：美元")
        _ruled_table(page, 45, 95, [200, 120, 120], [
            ["主要会计数据", "2025年", "2024年"],
            ["营业收入", "312,438.00", "285,128.00"],
            ["总资产", "818,244.00", "709,128.00"],
        ])
        document.save(path)
    cells = parse_pdf(path, 2025).cells
    revenue = next(cell for cell in cells if cell.field == "revenue" and cell.year == 2025)
    assert revenue.value is None
    assert revenue.unit == "万元（美元）"
    assert revenue.raw_cell_text == "312,438.00"


if __name__ == "__main__":
    unittest.main()
