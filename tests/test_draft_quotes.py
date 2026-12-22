"""draft_v2 인용 검증. 모델·검색·저장은 모두 mock으로 대체한다."""

from datetime import date
from unittest.mock import Mock

import pytest

from fingraph.agent import nodes
from fingraph.agent.graph import run_draft
from fingraph.config import load_analysts
from fingraph.schemas import DraftOutput, QuarterRow, RetrievedChunk

pytestmark = pytest.mark.unit
AS_OF = date(2026, 10, 28)
DOC = "20261028800036"  # Q20 잠정실적, 청크 254
TABLE = "영업이익 | 당해실적 | 83,333,818 | 60,542,608 | 37.6"
MISSING = "공시에서 원인 확인 불가"
# 아래 문장은 인과 표현의 긍정·부정 구별만 시험하는 가상 문법 예시다. 실제 공시 내용이 아니다.
CAUSE = "비용 감소로 인해 영업이익이 증가했다."


def chunk(text=TABLE, doc=DOC, cid=254):
    return RetrievedChunk(
        chunk_id=cid, doc_id=doc, source_type="dart", doc_name="공시", doc_date=AS_OF,
        corp_code="00164779", text=text, is_synthetic=False,
    )


def claim(text, **overrides):
    return {"text": text, "doc_id": DOC, "chunk_id": 254, "quote": text, **overrides}


def response(key=(), context=()):
    return {"signal": "실적 발표.", "key": list(key), "context": list(context), "step": "추가 확인 필요."}


@pytest.fixture
def run(monkeypatch):
    def invoke(*answers, chunks=None, version="draft_v2", receipt=DOC):
        row = QuarterRow(
            fiscal_year=2026, quarter=3, available_at=AS_OF, status="P", basis="CFS", rcept_no=receipt,
            revenue=None, op_income=None, net_income_ctl=None,
        )
        monkeypatch.setattr(nodes, "get_company", Mock(return_value=("00164779", "발행사")))
        monkeypatch.setattr(nodes, "get_quarterly", Mock(return_value=[row]))
        monkeypatch.setattr(nodes, "get_disclosures", Mock(return_value={receipt: ("공시", AS_OF)}))
        save = Mock(return_value="mock")
        monkeypatch.setattr(nodes, "insert_draft", save)
        llm = Mock()
        llm.generate.side_effect = [Mock(parsed_json=a, model_id="mock") for a in (*answers, *[answers[-1]] * 2)]
        deps = nodes.Deps(
            Mock(), llm, load_analysts(), Mock(return_value=[chunk()] if chunks is None else chunks),
            Mock(return_value=[]), prompt_version=version, estimates_enabled=False,
        )
        state = run_draft(deps, "memory", "000660", 2026, 3, AS_OF)
        return state, llm.generate, save.call_args.args[1]

    return invoke


# eval/results/fingraph_qwen.jsonl의 실제 오답 문장과 해당 검토 시트의 원문 구절.
@pytest.mark.parametrize(("field", "doc", "cid", "quote", "bad"), [
    pytest.param("context", "20260806900173", 241, "매출액 | 당해실적 | 346,873 | 328,086 | 5.7 | - | 295,226 | 17.5",
                 "2Q26P 매출액은 전분기 대비 5.7% 증가하였으나, 전년 동기 대비 8.0% 감소하였으며, "
                 "영업이익률은 2.8%p 하락하여 17.1%를 기록했다.", id="Q11"),
    pytest.param("context", "20260730800103", 236, "171.00 304.87 89.40 146.63 | 171.50 305.37 89.49 146.73",
                 "DRAM과 NAND 시장의 가격 상승세가 지속될 것으로 예상된다.", id="Q15"),
    pytest.param("key", "20260423800001", 200, "매출액 | 당해실적 | 52,576,287 | 32,826,654 | 60.2",
                 "[실적표]에 따르면, 매출액 증가의 주요 원인은 DRAM 가격 상승과 HBM 수요 증가로 인한 것으로 보인다.",
                 id="Q18"),
    pytest.param("key", DOC, 254, TABLE,
                 "이는 DRAM 및 HBM 가격 상승과 수요 증가에 따른 수익성 개선이 주요 원인으로 분석된다.", id="Q20"),
])
def test_real_errors_removed_even_when_quoting_real_table(run, field, doc, cid, quote, bad):
    answer = response(**{field: [claim(bad, quote=quote, doc_id=doc, chunk_id=cid)]})
    state, generate, saved = run(answer, chunks=[chunk(quote, doc, cid)], receipt=doc)
    assert generate.call_count == 3 and state["report"].final_status == "warning"
    assert [(e.rule, e.field) for e in state["report"].errors] == [("source", field)]
    assert state["output"].key == MISSING and state["output"].context == []
    assert bad not in saved["output_md"] and bad not in str(saved["output_json"].obj)
    assert saved["retrieval"].obj["quotes"] == []


def test_retry_only_accepts_quote_in_given_chunk_and_saves_final_evidence(run):
    chunks = [chunk(), chunk(CAUSE, cid=255)]
    corrected = claim(CAUSE, chunk_id=255, quote="비용감소로\n 인해 영업이익이   증가했다.")
    state, generate, saved = run(response([claim(CAUSE)]), response([corrected]), chunks=chunks)
    assert state["report"].attempts == 2 and state["report"].corrected == 1
    assert state["report"].final_status == "pass"
    assert state["output"].key == CAUSE and state["output"].key_source_ids == [DOC]
    assert saved["retrieval"].obj["quotes"] == [{"field": "key", **corrected}]
    assert DraftOutput.model_validate(saved["output_json"].obj) == state["output"]
    system, user, schema = generate.call_args.args
    assert "quote" in system and f"{DOC} | 255 |" in user and "source / key" in user
    assert all(schema["properties"][f]["type"] == "array" for f in ("key", "context"))
    assert any("quote" in item["required"] for item in schema["$defs"].values())


@pytest.mark.parametrize("changes", [
    {"quote": ""}, {"quote": " \t "}, {"quote": None}, {"quote": "영업이익 ｜ 당해실적"},
    {"quote": "영업이익 | 83,333,818"}, {"chunk_id": 255}, {"doc_id": "20260423800001"},
    {"text": "영업이익. 당해실적."}, {},
])
def test_invalid_line_dropped_while_valid_sibling_survives(run, changes):
    good = claim("영업이익 | 당해실적")
    bad = {**good, **changes}
    if not changes:
        del bad["quote"]
    state, generate, saved = run(response(context=[bad, good]))
    assert generate.call_count == 3
    assert [c.text for c in state["output"].context] == [good["text"]]
    assert saved["retrieval"].obj["quotes"] == [{"field": "context", **good}]


def test_tail_outside_prompt_is_not_evidence(run):
    state, generate, _ = run(response([claim(CAUSE)]), chunks=[chunk("가" * nodes.MAX_CHUNK_CHARS + CAUSE)])
    assert CAUSE not in generate.call_args.args[1]
    assert generate.call_count == 3 and state["output"].key == MISSING


@pytest.mark.parametrize("invalid", [
    "영업이익 | 당해실적 | 83333818 | 60,542,608 | 37.6", "영업이익 | 83,333,818",
    "영업이익 | 당해실적 | 83,333,818 | 60,542,608 | 37.60",
])
def test_even_identical_text_and_quote_cannot_change_or_skip_table_characters(run, invalid):
    state, generate, _ = run(response(context=[claim(invalid)]))
    assert generate.call_count == 3 and not state["output"].context


def test_correctly_quoted_other_filing_is_not_a_current_quarter_cause(run):
    other = "20260423800001"  # Q18, 이전 분기 접수번호
    state, generate, _ = run(response([claim(CAUSE, doc_id=other)]), chunks=[chunk(CAUSE, doc=other)])
    assert generate.call_count == 3 and state["output"].key == MISSING


@pytest.mark.parametrize("source", [
    chunk(TABLE), chunk("영업이익 증가 원인은 확인되지 않았다."),
    chunk("비용 감소로 인해 영업이익이 증가했을 것으로 추정된다."),
    chunk("영업이익 증가 원인 | -"), chunk("영업이익 변동 원인은 미상이다."),
    chunk(CAUSE).model_copy(update={"source_type": "memo", "is_synthetic": True, "doc_id": "SYN_001.md"}),
])
def test_a_match_alone_does_not_establish_a_disclosed_cause(run, source):
    state, generate, _ = run(response([claim(source.text, doc_id=source.doc_id)]), chunks=[source])
    assert generate.call_count == 3 and state["output"].key == MISSING
    assert state["output"].key_source_ids == []


def test_no_cause_is_a_valid_abstention_without_fabricated_ids(run):
    state, generate, _ = run(response(), chunks=[])
    assert state["output"].key == MISSING and state["output"].key_source_ids == []
    assert generate.call_count == 1 and state["report"].final_status == "pass"


def test_v2_retries_legacy_response_without_quotes_then_drops_claims(run):
    raw = {**response(), "key": CAUSE, "key_source_ids": [DOC], "context": [{"text": TABLE, "source_ids": [DOC]}]}
    state, generate, saved = run(raw)
    assert generate.call_count == 3
    assert state["output"].key == MISSING and not state["output"].context
    assert saved["retrieval"].obj["quotes"] == []


def test_cannot_extract_cause_by_omitting_negation_or_citing_heading(run):
    fragment = "비용 감소로 인해 영업이익이 증가"
    title = "영업이익 변동 원인"
    body = f"{fragment}한 것은 아니다. {title} | -"
    state, generate, _ = run(response([claim(fragment), claim(title)]), chunks=[chunk(body)])
    assert generate.call_count == 3 and state["output"].key == MISSING


def test_each_key_is_checked_independently_and_decimal_is_not_a_boundary(run):
    answer = response([claim(CAUSE), claim(TABLE)], [claim(TABLE)])
    state, generate, saved = run(answer, chunks=[chunk(f"{CAUSE} {TABLE}")])
    assert generate.call_count == 3 and state["output"].key == CAUSE
    assert [c.text for c in state["output"].context] == [TABLE]
    assert [q["field"] for q in saved["retrieval"].obj["quotes"]] == ["key", "context"]
    assert [e.text for e in state["report"].errors] == ["key[2]"]


def test_v1_keeps_original_wire_format_and_source_rule(run):
    raw = {**response(), "key": MISSING, "key_source_ids": []}
    state, generate, saved = run(raw, version="draft_v1")
    assert generate.call_count == 3 and state["report"].errors[0].detail == "출처 ID 없음"
    assert generate.call_args.args[2] == DraftOutput.model_json_schema()
    assert "quotes" not in saved["retrieval"].obj and f"{DOC} | 254 |" not in generate.call_args.args[1]
