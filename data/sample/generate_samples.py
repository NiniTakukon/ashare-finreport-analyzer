"""Regenerate the committed synthetic fixtures with python -m data.sample.generate_samples."""

import csv
from dataclasses import dataclass
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Table, TableStyle

from src.data_fetcher import DEFAULT_COMPANIES, SAMPLE_YEARS, STATEMENT_FIELDS
from src.models import Company

SAMPLE_DIR = Path(__file__).resolve().parent
FONT = "STSong-Light"
NAVY = colors.HexColor("#102B43")
TEAL = colors.HexColor("#127467")
GREY = colors.HexColor("#4D6174")


@dataclass(frozen=True)
class Scenario:
    """Inputs in millions of yuan for one fictitious year."""

    assets: int
    liabilities: int
    parent_equity: int
    current_assets: int
    current_liabilities: int
    revenue: int
    cost: int
    net_profit: int
    parent_profit: int
    operating_cash: int

    def amounts(self) -> dict[str, int]:
        millions = {
            "total_assets": self.assets,
            "total_liabilities": self.liabilities,
            "total_equity": self.assets - self.liabilities,
            "parent_equity": self.parent_equity,
            "current_assets": self.current_assets,
            "current_liabilities": self.current_liabilities,
            "revenue": self.revenue,
            "operating_cost": self.cost,
            "net_profit": self.net_profit,
            "parent_net_profit": self.parent_profit,
            "operating_cash_flow": self.operating_cash,
        }
        return {field: value * 1_000_000 for field, value in millions.items()}


# Values and risk text are fictional. Company names and tickers are labels only.
# Each tuple begins with the prior-year baseline for the first displayed year.
SCENARIOS = {
    "601006": (
        Scenario(193400, 78900, 105200, 36200, 25100, 70100, 52200, 11860, 11100, 17900),
        Scenario(200100, 79500, 111100, 39500, 27300, 73000, 54050, 12100, 11300, 18750),
        Scenario(211000, 84300, 117400, 41300, 27900, 76500, 56750, 13000, 12240, 20350),
        Scenario(217800, 82900, 124800, 42500, 28100, 79850, 58200, 13650, 12650, 21000),
    ),
    "601816": (
        Scenario(265000, 95100, 148000, 18500, 22200, 28400, 20100, 4590, 4110, 10430),
        Scenario(279400, 97700, 157700, 21900, 23500, 32100, 21400, 7140, 6530, 13520),
        Scenario(287300, 96700, 167000, 23400, 22900, 34950, 22900, 9020, 8320, 16620),
        Scenario(298400, 98000, 175400, 25700, 22300, 37100, 23900, 10470, 9650, 17700),
    ),
    "601333": (
        Scenario(39950, 19500, 19400, 5110, 6070, 18200, 16250, 645, 601, 2210),
        Scenario(41500, 20800, 19560, 5380, 6250, 19300, 17150, 702, 645, 2470),
        Scenario(43600, 23000, 19500, 5500, 7900, 20100, 17950, 690, 628, 2390),
        Scenario(46000, 28900, 16100, 5430, 9250, 20850, 19960, 122, 83, 1370),
    ),
    "600125": (
        Scenario(15590, 7510, 7340, 5200, 3440, 13900, 12200, 780, 704, 1110),
        Scenario(16700, 8550, 7375, 5480, 3890, 14900, 12930, 822, 743, 1200),
        Scenario(18300, 9170, 8300, 6030, 4110, 15900, 13000, 1010, 918, 1540),
        Scenario(19010, 8990, 9010, 6110, 4120, 16750, 13620, 1121, 1007, 1670),
    ),
    "001213": (
        Scenario(11550, 5080, 6000, 2810, 2360, 7940, 6850, 487, 455, 641),
        Scenario(12200, 5780, 5940, 2980, 2610, 8410, 7160, 510, 468, 750),
        Scenario(12830, 6890, 5500, 3100, 2790, 8780, 7790, 323, 278, 612),
        Scenario(13740, 8550, 4760, 3010, 3420, 8450, 7900, -44, -63, 411),
    ),
}

RISK_TEXT = {
    "601006": (
        "货运需求受下游生产节奏影响，运量波动可能影响线路利用率与运输收入。",
        "极端天气与线路设备故障可能导致运输中断并抬升维修支出。",
    ),
    "601816": (
        "客运需求在淡旺季之间存在波动，旅客出行结构变化可能影响客座率。",
        "线路设施集中检修可能影响阶段性运力，需持续保障运行安全。",
    ),
    "601333": (
        "跨区域客流波动可能压低运量，短期运力调整无法及时覆盖固定成本。",
        "电力和车辆检修成本上升可能压缩盈利空间。",
    ),
    "600125": (
        "燃料价格波动可能推升集疏运成本，客户报价调整存在时间差。",
        "部分客户结算周期延长可能增加应收账款回收和信用风险。",
    ),
    "001213": (
        "特种车辆周转受货源结构影响，大客户需求下降可能导致利用率下滑。",
        "公铁联运交接环节存在操作风险，设备故障可能造成交付延误。",
    ),
}

SUMMARY_ROWS = (
    ("revenue", "营业收入"),
    ("net_profit", "净利润"),
    ("parent_net_profit", "归属于上市公司股东的净利润"),
    ("operating_cash_flow", "经营活动产生的现金流量净额"),
    ("total_assets", "总资产"),
    ("parent_equity", "归属于上市公司股东的净资产"),
)


def _write_csv(directory: Path) -> None:
    for statement, fields in STATEMENT_FIELDS.items():
        header = ["证券代码", "证券简称", "报告期", "金额单位"]
        header.extend(label for _, label in fields.values())
        with (directory / f"{statement}.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(header)
            for company in DEFAULT_COMPANIES:
                for year, scenario in zip((SAMPLE_YEARS[0] - 1, *SAMPLE_YEARS), SCENARIOS[company.ticker]):
                    values = scenario.amounts()
                    writer.writerow([
                        company.ticker, company.name, f"{year}-12-31", "元",
                        *(values[field] for field in fields),
                    ])


def _page_header(canvas: Canvas, company: Company, title: str, page: int) -> None:
    width, height = A4
    canvas.setFillColor(NAVY)
    canvas.rect(0, height - 96, width, 96, fill=1, stroke=0)
    canvas.setFillColor(colors.white)
    canvas.setFont(FONT, 12)
    canvas.drawString(52, height - 38, f"{company.name}  /  {company.ticker}")
    canvas.setFont(FONT, 20)
    canvas.drawString(52, height - 71, f"{SAMPLE_YEARS[-1]} 年模拟年报摘录")
    canvas.setFillColor(TEAL)
    canvas.setFont(FONT, 17)
    canvas.drawString(52, height - 135, title)
    canvas.setStrokeColor(colors.HexColor("#CCD9E2"))
    canvas.line(52, 62, width - 52, 62)
    canvas.setFont(FONT, 10)
    canvas.setFillColor(GREY)
    canvas.drawString(52, 43, "模拟样例 · 金额和经营叙述均为虚构")
    canvas.drawRightString(width - 52, 43, f"{page} / 3")


def _write_report(path: Path, company: Company) -> None:
    canvas = Canvas(str(path), pagesize=A4, invariant=1)
    canvas.setTitle(f"{company.name} 模拟年报摘录")
    _, height = A4
    _page_header(canvas, company, "主要会计数据和财务指标", 1)
    canvas.setFont(FONT, 10)
    canvas.setFillColor(GREY)
    canvas.drawString(52, height - 163, "单位：万元  币种：人民币")

    periods = list(reversed(SAMPLE_YEARS))
    scenarios = list(reversed(SCENARIOS[company.ticker][1:]))
    matrix = [["会计科目", *(f"{year}年" for year in periods)]]
    for field, label in SUMMARY_ROWS:
        values = [scenario.amounts()[field] for scenario in scenarios]
        if company.ticker == "601333" and field == "revenue":
            values[0] += 10_000  # One deliberate cross-check discrepancy.
        matrix.append([label, *(f"{value // 10_000:,}.00" for value in values)])
    table = Table(matrix, colWidths=[196, 98, 98, 98], rowHeights=[32] * len(matrix))
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), FONT),
        ("FONTSIZE", (0, 0), (-1, -1), 11),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 0), (-1, 0), "CENTER"),
        ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DDEFEA")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F7FA")]),
        ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#B7C7D4")),
    ]))
    _, table_height = table.wrap(490, height)
    table.drawOn(canvas, 52, height - 180 - table_height)
    canvas.showPage()

    _page_header(canvas, company, "管理层讨论与分析", 2)
    _paragraphs(canvas, (
        "本节为虚构的管理层讨论，用于演示年报文字定位与跨页证据提取。",
        "本期经营计划以稳定运力供给为主，并关注需求波动与设施维护对运营节奏的影响。",
    ))
    canvas.showPage()

    _page_header(canvas, company, "可能面对的风险", 3)
    _paragraphs(canvas, RISK_TEXT[company.ticker])
    canvas.showPage()
    canvas.save()


def _paragraphs(canvas: Canvas, paragraphs: tuple[str, ...]) -> None:
    text = canvas.beginText(52, A4[1] - 177)
    text.setFont(FONT, 12)
    text.setFillColor(NAVY)
    text.setLeading(22)
    for paragraph in paragraphs:
        for line in simpleSplit(paragraph, FONT, 12, 490):
            text.textLine(line)
        text.textLine("")
    canvas.drawText(text)


def main() -> None:
    _write_csv(SAMPLE_DIR)
    reports = SAMPLE_DIR / "reports"
    reports.mkdir(exist_ok=True)
    pdfmetrics.registerFont(UnicodeCIDFont(FONT))
    for company in DEFAULT_COMPANIES:
        _write_report(reports / f"{company.ticker}_{SAMPLE_YEARS[-1]}.pdf", company)


if __name__ == "__main__":
    main()
