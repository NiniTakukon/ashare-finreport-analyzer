import json
import logging
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from src.llm_extractor import (
    DATA_MARKER,
    DeterministicRiskExtractor,
    LLMRiskExtractor,
    _ANNOTATION_ITEM_SCHEMA,
    _RISK_FIELDS,
    _RISK_ITEM_SCHEMA,
    _RISK_SCHEMA,
    _SUMMARY_SCHEMA,
    create_extractor,
)
from src.models import AnalysisFact, Company, ParsedReport, TextSection


COMPANY = Company("600000", "浦发银行")
SAMPLE_RISK_SENTENCES = (
    "货运需求受下游生产节奏影响，运量波动可能影响线路利用率与运输收入。",
    "极端天气与线路设备故障可能导致运输中断并抬升维修支出。",
    "客运需求在淡旺季之间存在波动，旅客出行结构变化可能影响客座率。",
    "线路设施集中检修可能影响阶段性运力，需持续保障运行安全。",
    "跨区域客流波动可能压低运量，短期运力调整无法及时覆盖固定成本。",
    "电力和车辆检修成本上升可能压缩盈利空间。",
    "燃料价格波动可能推升集疏运成本，客户报价调整存在时间差。",
    "部分客户结算周期延长可能增加应收账款回收和信用风险。",
    "特种车辆周转受货源结构影响，大客户需求下降可能导致利用率下滑。",
    "公铁联运交接环节存在操作风险，设备故障可能造成交付延误。",
)


def make_report() -> ParsedReport:
    text = "报告期内，公司出现亏损。"
    return ParsedReport(
        pdf_file="reports/600000_2024.pdf",
        pages={1: text},
        cells=(),
        sections=(TextSection("风险因素", 1, text),),
    )


def risk_row(
    *,
    quote: str = "公司出现亏损",
    page_num: int = 1,
    company: str = COMPANY.ticker,
    **overrides,
) -> dict:
    row = {
        "company": company,
        "risk_category": "财务风险",
        "summary": "报告披露了相关不利因素。",
        "evidence_quote": quote,
        "page_num": page_num,
    }
    row.update(overrides)
    return row


class FakeCompletions:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        content = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


class FakeClient:
    def __init__(self, *results):
        self.chat = SimpleNamespace(completions=FakeCompletions(*results))

    @property
    def calls(self):
        return self.chat.completions.calls


def test_offline_extracts_one_grounded_item_per_sample_risk_sentence():
    risk_text = "\n".join(SAMPLE_RISK_SENTENCES)
    management = "本期经营计划以稳定运力供给为主，并关注需求波动与设施维护对运营节奏的影响。"
    report = ParsedReport(
        pdf_file="reports/sample.pdf",
        pages={3: "可能面对的风险\n" + risk_text, 2: management},
        cells=(),
        sections=(
            TextSection("可能面对的风险", 3, risk_text),
            TextSection("管理层讨论与分析", 2, management),
        ),
    )
    extractor = create_extractor(mock=True)

    result = extractor.extract_risks(COMPANY, report)

    assert result.issues == ()
    assert len(result.items) == 10
    assert [item.evidence_quote for item in result.items] == list(SAMPLE_RISK_SENTENCES)
    by_quote = {item.evidence_quote: item.risk_category for item in result.items}
    assert by_quote[SAMPLE_RISK_SENTENCES[3]] == "安全合规风险"
    assert by_quote[SAMPLE_RISK_SENTENCES[7]] == "信用财务风险"
    for item in result.items:
        assert item.company == COMPANY.name
        assert item.page_num == 3
        assert item.section == "可能面对的风险"
        assert item.pdf_file == report.pdf_file
        assert item.evidence_quote in report.pages[3]
        assert item.evidence_quote in report.sections[0].text
    assert extractor.summarize(
        [AnalysisFact("comparison_margin", "对比事实", "comparison", (("mean", "0.10"),))]
    ) == {}


def test_wrapped_risk_sentence_keeps_exact_contiguous_quote():
    sentence = "客流波动可能压低\n运量并压缩盈利空间。"
    page_text = "可能面对的风险\n" + sentence
    report = ParsedReport(
        pdf_file="reports/wrapped.pdf",
        pages={1: page_text},
        cells=(),
        sections=(TextSection("可能面对的风险", 1, sentence),),
    )

    result = create_extractor(mock=True).extract_risks(COMPANY, report)

    assert len(result.items) == 1
    assert result.items[0].evidence_quote == sentence
    assert result.items[0].evidence_quote in report.pages[1]


def test_no_api_key_and_explicit_mock_are_offline(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    called = []
    monkeypatch.setattr("src.llm_extractor.OpenAI", lambda **kwargs: called.append(kwargs))
    report = make_report()
    fact = AnalysisFact("alert_x", "已核验事实", "alert", (("value", "1.23"),))

    extractor = create_extractor()
    assert isinstance(extractor, DeterministicRiskExtractor)
    result = extractor.extract_risks(COMPANY, report)
    assert len(result.items) == 1
    assert result.issues == ()
    assert extractor.summarize([fact]) == {}

    monkeypatch.setenv("LLM_API_KEY", "present")
    mock_extractor = create_extractor(mock=True)
    assert isinstance(mock_extractor, DeterministicRiskExtractor)
    assert mock_extractor.summarize([fact]) == {}
    assert called == []


def test_optional_client_stub_uses_strict_json_schema_request(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("LLM_MODEL", "stub-model")
    report = make_report()
    client = FakeClient({"risks": [risk_row()]})

    extractor = create_extractor(client=client)
    result = extractor.extract_risks(COMPANY, report)

    assert isinstance(extractor, LLMRiskExtractor)
    assert len(result.items) == 1
    assert result.items[0].evidence_quote == "公司出现亏损"
    assert result.issues == ()
    call = client.calls[0]
    assert call["model"] == "stub-model"
    response_format = call["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    wire_schema = response_format["json_schema"]["schema"]
    assert "$schema" not in wire_schema
    assert wire_schema["additionalProperties"] is False
    assert set(wire_schema["properties"]["risks"]["items"]["required"]) == set(_RISK_FIELDS)


def test_invented_wrong_page_and_outside_section_quotes_are_rejected_individually(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    page_one = "风险因素正文：公司出现亏损。\n补充说明：重大诉讼尚未结案。"
    page_two = "市场竞争加剧。"
    report = ParsedReport(
        pdf_file="reports/grounding.pdf",
        pages={1: page_one, 2: page_two},
        cells=(),
        sections=(
            TextSection("风险因素", 1, "风险因素正文：公司出现亏损。"),
            TextSection("经营风险", 2, page_two),
        ),
    )
    client = FakeClient({
        "risks": [
            risk_row(quote="公司出现亏损"),
            risk_row(quote="公司即将破产清算"),
            risk_row(quote="市场竞争加剧", page_num=1),
            risk_row(quote="重大诉讼尚未结案", page_num=1),
        ]
    })

    result = create_extractor(client=client).extract_risks(COMPANY, report)

    assert len(result.items) == 1
    assert result.items[0].evidence_quote == "公司出现亏损"
    assert len(result.issues) == 3
    joined = "\n".join(result.issues)
    for issue in result.issues:
        assert report.pdf_file in issue
        assert "page 1" in issue
        assert COMPANY.ticker in issue
        assert "row=" in issue
    assert "not an exact contiguous substring of the claimed page" in result.issues[1]
    assert "not an exact contiguous substring of the included section" in result.issues[2]
    for raw in ("公司即将破产清算", "市场竞争加剧", "重大诉讼尚未结案"):
        assert raw not in joined


def test_strict_schema_rejects_bad_rows_and_never_echoes_raw_response(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    assert _RISK_SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert _SUMMARY_SCHEMA["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    for schema in (_RISK_SCHEMA, _RISK_ITEM_SCHEMA, _SUMMARY_SCHEMA, _ANNOTATION_ITEM_SCHEMA):
        assert schema["additionalProperties"] is False
        if "required" in schema:
            assert set(schema["required"]) == set(schema["properties"])
    validator = Draft202012Validator(_RISK_SCHEMA)
    assert validator.is_valid({"risks": [risk_row()]})
    assert not validator.is_valid({"risks": [risk_row(page_num="1")]})
    assert not validator.is_valid({"risks": [risk_row(extra="x")]})

    report = make_report()
    top_extra = FakeClient({"risks": [risk_row()], "raw_untrusted": "SECRET_TOP_VALUE"})
    top_result = create_extractor(client=top_extra).extract_risks(COMPANY, report)
    assert top_result.items == ()
    assert len(top_result.issues) == 1
    assert "SECRET_TOP_VALUE" not in top_result.issues[0]
    assert "raw_untrusted" not in top_result.issues[0]

    missing = risk_row()
    del missing["summary"]
    row_extra = risk_row(untrusted="SECRET_ROW_VALUE")
    client = FakeClient({"risks": [risk_row(), missing, row_extra]})
    result = create_extractor(client=client).extract_risks(COMPANY, report)
    assert len(result.items) == 1
    assert len(result.issues) == 2
    joined = "\n".join(result.issues)
    assert "missing required field summary" in joined
    assert "unexpected additional field" in joined
    assert "SECRET_ROW_VALUE" not in joined
    assert "untrusted" not in joined
    for issue in result.issues:
        assert report.pdf_file in issue
        assert "page 1" in issue


def test_json_schema_unsupported_retries_with_json_object(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    client = FakeClient(
        ValueError("response_format json_schema is not supported"),
        {"risks": [risk_row()]},
    )

    result = create_extractor(client=client).extract_risks(COMPANY, make_report())

    assert len(result.items) == 1
    assert result.issues == ()
    assert len(client.calls) == 2
    assert client.calls[0]["response_format"]["type"] == "json_schema"
    assert client.calls[1]["response_format"] == {"type": "json_object"}
    assert 'evidence_quote' in client.calls[1]["messages"][0]["content"]


def test_api_error_falls_back_to_mock_without_leaking_details(monkeypatch, caplog):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    secret = "sk-live-secret-123"
    payload = "untrusted-provider-payload"
    client = FakeClient(RuntimeError(f"{secret} {payload}"))

    with caplog.at_level(logging.DEBUG):
        result = create_extractor(client=client).extract_risks(COMPANY, make_report())

    assert len(result.items) == 1
    assert len(client.calls) == 1
    assert len(result.issues) == 1
    assert "本地关键词提取" in result.issues[0]
    assert "reports/600000_2024.pdf" in result.issues[0]
    assert secret not in result.issues[0]
    assert payload not in result.issues[0]
    assert secret not in caplog.text
    assert payload not in caplog.text


def test_summary_passes_values_and_admits_only_known_qualitative_annotations(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    facts = [
        AnalysisFact(
            "comparison_margin",
            "毛利率均值与区间已由确定性计算得到。",
            "comparison",
            (
                ("minimum", "0.1234567890123456789012345678901234"),
                ("maximum", "-1.2300"),
                ("mean", "0.2500"),
            ),
        ),
        AnalysisFact("comparison_chinese", "收入比较。", "comparison", (("delta", "0.0100"),)),
        AnalysisFact("comparison_percent", "毛利率比较。", "comparison", (("delta", "0.0350"),)),
        AnalysisFact("comparison_warn", "现金流比较。", "comparison", (("value", "1.00"),)),
        AnalysisFact("comparison_arith", "利润比较。", "comparison", (("value", "2.00"),)),
        AnalysisFact("alert_debt", "债务风险已由基线标记。", "alert", (("value", "1.234500"),)),
    ]
    annotations = {
        "annotations": [
            {"fact_id": "comparison_margin", "annotation": "盈利质量保持稳定，需进一步观察"},
            {"fact_id": "comparison_chinese", "annotation": "收入增长三倍"},
            {"fact_id": "comparison_percent", "annotation": "毛利率提升5%"},
            {"fact_id": "comparison_warn", "annotation": "警告：现金流可能恶化"},
            {"fact_id": "comparison_arith", "annotation": "利润等于收入减去成本"},
            {"fact_id": "alert_debt", "annotation": "需警惕债务到期压力"},
            {"fact_id": "unknown_fact", "annotation": "经营情况稳定"},
        ]
    }
    client = FakeClient(annotations)

    result = create_extractor(client=client).summarize(facts)

    assert result == {
        "comparison_margin": "盈利质量保持稳定，需进一步观察",
        "alert_debt": "需警惕债务到期压力",
    }
    call = client.calls[0]
    assert "Decimal" in call["messages"][0]["content"]
    assert "values" in call["messages"][0]["content"]
    user_prompt = call["messages"][1]["content"]
    assert user_prompt.startswith(DATA_MARKER)
    payload = json.loads(user_prompt[len(DATA_MARKER):])
    first = payload["facts"][0]
    assert first["fact_id"] == "comparison_margin"
    assert first["kind"] == "comparison"
    assert first["text"] == facts[0].text
    assert first["values"] == [
        {"name": "minimum", "value": "0.1234567890123456789012345678901234"},
        {"name": "maximum", "value": "-1.2300"},
        {"name": "mean", "value": "0.2500"},
    ]


def test_summary_api_error_and_empty_facts_return_empty_mapping(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    facts = [AnalysisFact("comparison_margin", "定性事实", "comparison")]
    client = FakeClient(RuntimeError("network down"))
    assert create_extractor(client=client).summarize(facts) == {}
    empty_client = FakeClient()
    assert create_extractor(client=empty_client).summarize([]) == {}
    assert empty_client.calls == []


def test_risk_requests_send_chapter_excerpts_only_and_reject_invented_amounts(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    excerpt = "公司预计存在运输波动风险。"
    report = ParsedReport(
        "private/location/report.pdf", {1: "其他章节机密文字", 2: excerpt}, (),
        (TextSection("其他说明", 1, "其他章节机密文字"), TextSection("风险因素", 2, excerpt)),
    )
    client = FakeClient({"risks": [
        risk_row(quote=excerpt, page_num=2, summary="利润将减少300万元。"),
        risk_row(quote=excerpt, page_num=2, summary="运营波动可能影响业务。"),
    ]})
    result = create_extractor(client=client).extract_risks(COMPANY, report)
    request = client.calls[0]["messages"][1]["content"]
    assert excerpt in request
    assert "其他章节机密文字" not in request
    assert "private/location" not in request
    assert len(result.issues) == len(result.items) == 1
    assert "numeric content" in result.issues[0]
    assert result.items[0].pdf_file == report.pdf_file


def test_no_target_sections_skips_risk_api(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    client = FakeClient()
    result = create_extractor(client=client).extract_risks(COMPANY, ParsedReport("a.pdf", {1:"text"}, (), ()))
    assert result.items == result.issues == ()
    assert client.calls == []
