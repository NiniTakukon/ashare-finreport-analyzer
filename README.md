# 上市公司财报智能解析与财务指标对比工具

`ashare-finreport-analyzer` 将 A 股同行财报整理成可复核的 Excel 底稿与中文简报。默认比较大秦铁路（`601006`）、京沪高铁（`601816`）、广深铁路（`601333`）、铁龙物流（`600125`）和中铁特货（`001213`）最近三个完整会计年度的八项核心指标。

每个结果都能沿着底稿追到科目原值、报表年度与数据位置。提供年报 PDF 后，系统会核对财务摘要表，并将风险原文及页码带入报告。

## 快速开始

从仓库根目录运行。使用 Python 3.11 或更高版本，交付在 Python 3.12 上验证。

```powershell
# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe cli.py --offline-demo
```

```bash
# macOS / Linux
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python cli.py --offline-demo
```

安装完成后，离线 Demo 使用仓库自带的三张 CSV 和五份模拟年报 PDF。展示期为 2023–2025 年，另有 2022 年作为同比和平均权益基期。该模式强制调用本地规则，预设 API Key 时也能全程离线。

### 拉取真实财报

以下命令使用已激活的虚拟环境。在线模式通过 AKShare 读取东方财富三大表。最近三个完整年度按北京时间的年末截点选取。已结束但尚未披露的年度会标为缺失，可用 `--end-year` 选择比较区间。

```bash
python cli.py --mock-llm
python cli.py --tickers 601006,601816,001213 --end-year 2025 --mock-llm
python cli.py --config peers.json --pdf-dir data/reports --output-dir output --mock-llm
```

`peers.json` 的 `companies` 列表使用字符串保留证券代码的前导零。命令行 `--tickers` 优先决定本次样本，可用逗号或空格分隔。

```json
{
  "companies": [
    { "ticker": "601006", "name": "大秦铁路" },
    { "ticker": "001213", "name": "中铁特货" }
  ]
}
```

年报文件按 `证券代码_会计年度.pdf` 命名，例如 `data/reports/601006_2025.pdf`。支持在同一目录放入多个公司、多个年度的文本型 PDF。未指定在线 PDF 目录时，三大表分析仍可运行。

在线原始响应按公司和报表缓存于 `data/cache/`，默认复用七天，`--refresh-cache` 可立即重新请求。缓存保留 AKShare 返回的原始字段名、单元格文本和记录顺序。项目将报告日筛选到当年 12 月 31 日，版本明确时使用最新记录。部分金融行业的报表科目与一般企业不同，对应指标在底稿中保留缺失状态。[AKShare 年度报表文档](https://akshare.akfamily.xyz/data/stock/stock_finance.html)

### 启用可选的 LLM

将 [.env.example](.env.example) 复制为 `.env`，填入匹配的 `LLM_API_KEY`、`LLM_BASE_URL` 和 `LLM_MODEL`。然后运行 `python cli.py --pdf-dir data/reports`。配置 API Key 后，选中的年报章节和 Python 生成的指标事实会提交到指定接口。未配置 Key 或传入 `--mock-llm` 时，风险按关键词提取，简报由本地规则生成。

接口优先使用严格 JSON Schema，兼容接口明确拒绝该响应格式时回退到 JSON 对象模式，仍按同一套本地 Schema 验收。引用必须是对应页码和目标章节中的连续原文。模型只能为已有事实补充定性文字，金额、比率和预警标签直接使用 Python 的结果。[OpenAI 结构化输出](https://developers.openai.com/api/docs/guides/structured-outputs) · [DeepSeek JSON 模式](https://api-docs.deepseek.com/zh-cn/guides/json_mode/)

## 防幻觉架构

```mermaid
flowchart LR
    R["AKShare 三大表<br/>或离线 CSV"] --> S["年末合并报表<br/>原始科目、金额、位置"]
    S --> M["Python Decimal<br/>比率、均值、预警"]
    S --> V["字段校验、会计勾稽<br/>PDF 原表核对"]
    P["本地年报 PDF"] --> T["会计数据表<br/>页码、表、行、列、原值"]
    P --> E["风险与管理层章节<br/>按物理页保留原文"]
    T --> V
    E --> X["LLM 或本地关键词<br/>风险结构化"]
    X --> Q["JSON Schema 和引用校验"]
    E --> Q
    M --> F["已核验的指标事实"]
    F --> N["可选 LLM 定性注释"]
    M --> O["Excel 底稿与 Markdown 简报"]
    V --> O
    Q --> O
    F --> O
    N --> O
```

### 指标口径

金额统一为人民币元。在 Python 中以 34 位精度进行 Decimal 运算。行业均值按每年每项指标的有效公司值等权计算，保留参与公司的输入溯源。

| 指标 | 计算公式 | 相关口径 |
| --- | --- | --- |
| 毛利率 | （营业收入 − 营业成本）÷ 营业收入 | 营业成本取利润表相应科目 |
| 净利率 | 合并净利润 ÷ 营业收入 | 净利润包含少数股东损益 |
| ROE | 归母净利润 ÷ 年初年末归母权益的算术平均 | 上年末与本年末归母权益的简单平均 |
| 资产负债率 | 负债合计 ÷ 资产总计 | 年末余额 |
| 流动比率 | 流动资产合计 ÷ 流动负债合计 | 年末余额，以倍显示 |
| 营业收入同比增长率 | （本年营业收入 − 上年营业收入）÷ 上年营业收入绝对值 | 按相邻会计年度比较 |
| 归母净利润同比增长率 | （本年归母净利润 − 上年归母净利润）÷ 上年归母净利润绝对值 | 亏损基期下，减亏呈正增长 |
| 经营现金流／净利润 | 经营活动现金流量净额 ÷ 合并净利润 | 以倍显示，保留净利润的符号 |

字段缺失或分母为零时留空，并记录失败原因。会计恒等式按 `max(1 元, |资产总计| × 10⁻¹⁰)` 核对。毛利率同比绝对变动超过 3 个百分点、资产负债率高于 60%、净利率同比下滑超过 3 个百分点时触发预警。

### 回溯 PDF 原表

PDF 交叉核对优先采用同年度文件。缺少当年 PDF 时，使用含该年度比较列的最近后续年报。金额按原表单位换算，容差取 0.01 元和原单元格末位半个显示单位的较大值。差额按「源报表金额减 PDF 金额」记录。

| 交叉比对状态 | 含义 |
| --- | --- |
| `MATCH` | 差额处于容差内 |
| `MISMATCH` | 差额超出容差 |
| `PDF_NOT_PROVIDED` | 缺少该年度可用年报 |
| `PDF_FIELD_NOT_FOUND` | 年报摘要表缺少可识别的年度、金额或单位 |
| `PDF_AMBIGUOUS` | 同一科目与年度存在不一致的可用候选值 |
| `MISSING_INPUT` | 结构化报表该科目缺值 |

页码从 PDF 文件第一页起计数。表序号按页内识别到的摘要表顺序计数，行列号从表内首行、首列起计数。扫描件需要先补充文字层。复杂合并表头与跨页表格的可提取程度取决于 PDF 版式，底稿保留待核对状态。

## 输出样例

生成的文件位于 `output/financial_comparison_workpaper.xlsx` 和 `output/financial_analysis_brief.md`。

| Excel 工作表 | 内容 |
| --- | --- |
| 核心指标横向对比 | 公司和年度明细、样本均值、异常高亮、柱状图和趋势折线图 |
| 原始财务数据底稿 | 三大表核心科目、原字段、报告期、金额、单位和来源位置，含基期 |
| 字段校验与原表溯源 | 字段、恒等式、公式、PDF 和风险引用检查，以及差额、容差、状态与定位信息 |
| 年报风险条款汇总 | 条款归类、摘要、逐字证据、章节和页码 |
| 指标计算溯源 | 每项指标的分子、分母与原始输入，含均值样本来源和完整 Decimal 文本 |
| PDF原表摘录 | 财务摘要单元格、原始文本、原表单位、物理页码与表内行列 |

**2025 年离线样例节选**（数值为虚构）

| 公司 | 毛利率 | ROE | 资产负债率 |
| --- | ---: | ---: | ---: |
| 大秦铁路 | 27.11% | 10.45% | 38.06% |
| 京沪高铁 | 35.58% | 5.64% | 32.84% |
| 广深铁路 | 4.27% | 0.47% | **62.83%** |
| 铁龙物流 | 18.69% | 11.63% | 47.29% |
| 中铁特货 | 6.51% | -1.23% | **62.23%** |
| 行业均值 | 18.43% | 5.39% | 48.65% |

模拟广深铁路年报第 1 页的营业收入单元格写入了 `2,085,001.00` 万元。交叉校验记录人民币 **−10,000 元**差额与 **50 元**容差，并标记 `MISMATCH`。这条记录适合用来检查从简报定位原表的流程。[模拟年报 PDF](data/sample/reports/601333_2025.pdf)

## 开发与测试

```bash
pytest -v
python -m data.sample.generate_samples
```

测试包含财务精度、零分母和缺失值、缓存命中、报告期过滤、勾稽差额、PDF 单元格定位、引用拦截、兼容客户端替身和离线 CLI 回归。使用随仓库发布的样例即可运行。样例生成器可复现 CSV 和 PDF，样例中的金额和经营叙述均为虚构。

```text
.
├── cli.py                     命令行入口
├── src/                       数据、PDF、指标、校验、LLM 和导出
├── tests/                     pytest 单元与集成测试
├── data/sample/               三张 CSV、五份 PDF 与可复现脚本
├── output/                    默认生成目录
├── requirements.txt
├── .env.example
├── .gitignore
├── pyproject.toml
└── LICENSE
```

项目源码和自制模拟样例采用 [MIT 许可证](LICENSE)。第三方依赖适用各自的许可条款。[PyMuPDF 许可说明](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)
