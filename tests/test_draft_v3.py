"""draft_v3: IR 청크 적재 규칙, IR 원인 우선 배정, IR 인용 검증. 모델·검색·저장은 mock(Bedrock 호출 없음).

IR 문장은 SK하이닉스 2026년 2분기 경영실적 발표 보도자료(공개일 2026-07-29, 공식 뉴스룸 게시일)와
같은 분기 IR 발표자료 p.5에서 extractor.py가 뽑은 실제 문장이다. 당기 공시는 20260729800013(2Q26 잠정실적).
"""

from datetime import date
from unittest.mock import Mock

import pytest

from fingraph.agent import nodes
from fingraph.agent.graph import run_draft
from fingraph.config import load_analysts
from fingraph.embed.ir_search import merge_v3
from fingraph.ingest.ir_chunks import IrItem, plan_chunks, skip_reason
from fingraph.schemas import QuarterRow, RetrievedChunk
from fingraph.verify.quotes import IR_PREFIX, NO_CAUSE, QuotedDraft, check_quotes

pytestmark = pytest.mark.unit
AS_OF = date(2026, 7, 29)
RECEIPT = "20260729800013"
CORP = "00164779"
CAUSE = "AI 인프라 투자 확대에 따른 수요 강세가 이어지는 가운데, AI 서버용 고성능 제품이 가격 상승세를 주도하면서 회사는 지난 분기에 기록한 역대 최고 실적을 다시 한번 넘어섰다."  # noqa: E501
DECK_CAUSE = "DRAM·NAND 전반에 걸친 가격 상승 및 원가 개선"
OUTLOOK = "회사는 이러한 투자가 AI 서비스에서 창출한 수익을 기반으로 이뤄지고 있는 만큼, 메모리 수요 성장세가 지속될 것으로 내다봤다."  # noqa: E501
NUMBER_CAUSE = "환율 상승 효과로 외환관련이익 1.15 조원"
ROW = {"company": "SK하이닉스", "stock_code": "000660", "quarter": "2Q26", "doc_type": "보도자료",
       "title": "SK하이닉스, 2026년 2분기 경영실적 발표", "published_date": "2026-07-29", "eval_question_id": "Q19",
       "usability": "사용 가능", "local_file": "data/raw/ir_materials/skhynix_2Q26_press.html"}  # fmt: skip


def ir(cid: int, text: str, label: str = "원인", quarter: str = "2Q26",
       doc: str = "IR_000660_2Q26_press") -> RetrievedChunk:  # fmt: skip
    return RetrievedChunk(chunk_id=cid, doc_id=doc, source_type="ir", doc_name="보도자료 p.1", doc_date=AS_OF,
                          corp_code=CORP, text=text, is_synthetic=False, ir_quarter=quarter, ir_page=1,
                          ir_label=label)  # fmt: skip


def dart(cid: int, doc: str = RECEIPT, day: date = AS_OF, corp: str = CORP) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=cid, doc_id=doc, source_type="dart", doc_name="잠정실적", doc_date=day,
                          corp_code=corp, text="영업이익 | 당해실적 | 60,542,608", is_synthetic=False)  # fmt: skip


# ---------- 1. 적재 규칙 ----------


@pytest.mark.parametrize(("change", "reason"), [
    ({"usability": "holdout"}, "holdout"),
    ({"eval_question_id": "holdout", "usability": ""}, "holdout"),
    ({"local_file": ""}, "원본 파일 없음"),
    ({"published_date": "미확인"}, "공개일 미확인"),
    ({"published_date": "없음"}, "공개일 미확인"),
    ({"published_date": ""}, "공개일 미확인"),
])  # fmt: skip
def test_holdout_missing_file_and_unconfirmed_dates_are_not_loaded(change, reason):
    assert skip_reason({**ROW, **change}) == reason
    with pytest.raises(ValueError):
        plan_chunks({**ROW, **change}, [IrItem(1, "원인", CAUSE)])


def test_gold_derived_usability_is_not_used_to_block_a_row():
    # "사용 불가"는 정답지 기준일로 만든 값이다. 차단은 검색 시점의 as_of로만 한다.
    assert skip_reason({**ROW, "usability": "사용 불가"}) is None


def test_chunks_keep_quarter_page_label_and_publish_date_and_split_at_item_boundaries():
    items = [IrItem(1, "원인", "• " + CAUSE), IrItem(1, "원인", CAUSE), IrItem(1, "전망", OUTLOOK),
             IrItem(5, "원인", "▪ " + DECK_CAUSE)]  # fmt: skip
    chunks = plan_chunks(ROW, items, max_chars=len(CAUSE) + 10)
    assert [(c.page, c.label) for c in chunks] == [(1, "원인"), (1, "원인"), (1, "전망"), (5, "원인")]
    assert chunks[0].text == CAUSE and chunks[3].text == DECK_CAUSE  # 글머리표 제거, 항목 경계에서 나눔
    assert {c.doc_date for c in chunks} == {AS_OF} and {c.quarter for c in chunks} == {"2Q26"}
    assert chunks[0].doc_id == "IR_000660_2Q26_press" and chunks[0].doc_name.endswith("p.1")


# ---------- 2. IR 원인 우선 배정 ----------


def _is_current(c: RetrievedChunk) -> bool:
    return c.source_type == "dart" and c.doc_date == AS_OF


def test_ir_takes_at_most_two_slots_and_never_pushes_out_current_filing():
    base = [dart(1), dart(2), dart(3, "20260423800001", date(2026, 4, 23)), dart(4), dart(5, "X", date(2025, 7, 24)),
            dart(6, "Y", date(2025, 4, 24))]  # fmt: skip
    final, sel = merge_v3(base, [ir(101, CAUSE), ir(102, DECK_CAUSE), ir(103, CAUSE)], _is_current, 6)
    assert [c.chunk_id for c in final] == [101, 102, 1, 2, 3, 4]
    assert sel["ir_used"] == 2 and sel["dropped_chunk_ids"] == [5, 6]
    assert sel["current_in_base"] == sel["current_in_final"] == 3


def test_ir_slots_shrink_when_only_current_filing_chunks_could_be_dropped():
    base = [dart(i) for i in range(1, 6)] + [dart(6, "X", date(2025, 7, 24))]
    final, sel = merge_v3(base, [ir(101, CAUSE), ir(102, DECK_CAUSE)], _is_current, 6)
    assert sel["ir_used"] == 1 and [c.chunk_id for c in final] == [101, 1, 2, 3, 4, 5]
    assert sel["current_in_final"] == 5


def test_without_ir_the_existing_order_is_kept():
    base = [dart(i) for i in range(1, 7)]
    final, sel = merge_v3(base, [], _is_current, 6)
    assert final == base and sel["ir_used"] == 0 and sel["dropped_chunk_ids"] == []


# ---------- 3. 인용 검증 ----------


def _line(text: str, cid: int, doc: str = "IR_000660_2Q26_press") -> dict:
    return {"text": text, "doc_id": doc, "chunk_id": cid, "quote": text}


def _check(key=(), context=(), chunks=(), ir_quarter="2Q26"):
    draft = QuotedDraft.model_validate({"signal": "s", "key": list(key), "step": "추가 확인 필요.",
                                        "context": list(context)})  # fmt: skip
    return check_quotes(draft, list(chunks), RECEIPT, ir_quarter=ir_quarter)


def test_current_quarter_ir_cause_is_accepted_and_marked_as_company_explanation():
    out, errors, quotes = _check(key=[_line(CAUSE, 1)], chunks=[ir(1, CAUSE)])
    assert errors == [] and out.key == IR_PREFIX + CAUSE and out.key_source_ids == ["IR_000660_2Q26_press"]
    assert quotes[0]["quote"] == CAUSE


@pytest.mark.parametrize(("chunk", "expected"), [
    (ir(1, OUTLOOK, label="전망"), "IR 전망 문장은 원인으로 쓸 수 없다"),
    (ir(1, OUTLOOK, quarter="1Q26"), "요청 분기의 IR 원인 문장만"),
])  # fmt: skip
def test_outlook_or_other_quarter_ir_is_removed_from_key(chunk, expected):
    out, errors, _ = _check(key=[_line(OUTLOOK, 1)], chunks=[chunk])
    assert out.key == NO_CAUSE and errors[0].detail.startswith(expected)


def test_table_row_copy_is_removed_from_context_in_v3_only():
    row = "영업이익 | 당해실적 | 60,542,608 | 37,610,283 | 61.0"
    chunk = dart(9)
    chunk = chunk.model_copy(update={"text": row})
    out, errors, _ = _check(context=[_line(row, 9, RECEIPT)], chunks=[chunk])
    assert out.context == [] and errors[0].detail == "표 행을 그대로 옮긴 문장은 맥락에 쓰지 않는다."
    v2_out, v2_errors, _ = _check(context=[_line(row, 9, RECEIPT)], chunks=[chunk], ir_quarter=None)
    assert [c.text for c in v2_out.context] == [row] and v2_errors == []


def test_v2_never_accepts_ir_as_key():
    out, errors, _ = _check(key=[_line(CAUSE, 1)], chunks=[ir(1, CAUSE)], ir_quarter=None)
    assert out.key == NO_CAUSE and errors[0].detail.startswith("당기 실적 공시 본문만 Key로")


# ---------- 4. 그래프 전체(mock): IR 배정·숫자는 DART 값만 ----------


@pytest.fixture
def run(monkeypatch):
    def invoke(*answers, ir_chunks=(), base=None):
        row = QuarterRow(fiscal_year=2026, quarter=2, available_at=AS_OF, status="P", basis="CFS", rcept_no=RECEIPT,
                         revenue=None, op_income=None, net_income_ctl=None)  # fmt: skip
        monkeypatch.setattr(nodes, "get_company", Mock(return_value=(CORP, "발행사")))
        monkeypatch.setattr(nodes, "get_quarterly", Mock(return_value=[row]))
        monkeypatch.setattr(nodes, "get_disclosures", Mock(return_value={RECEIPT: ("공시", AS_OF)}))
        save = Mock(return_value="mock")
        monkeypatch.setattr(nodes, "insert_draft", save)
        llm = Mock()
        llm.generate.side_effect = [Mock(parsed_json=a, model_id="mock") for a in (*answers, *[answers[-1]] * 2)]
        retrieve_ir = Mock(return_value=list(ir_chunks))
        pool = base if base is not None else [dart(1), dart(2, "X", date(2025, 7, 24))]
        deps = nodes.Deps(Mock(), llm, load_analysts(), Mock(return_value=pool), Mock(return_value=[]),
                          prompt_version="draft_v3", estimates_enabled=False, retrieve_ir=retrieve_ir)  # fmt: skip
        state = run_draft(deps, "memory", "000660", 2026, 2, AS_OF)
        return state, llm.generate, save.call_args.args[1], retrieve_ir

    return invoke


def _answer(key=()):
    return {"signal": "실적 발표.", "key": list(key), "context": [], "step": "추가 확인 필요."}


def test_v3_run_puts_ir_cause_first_marks_key_and_records_selection(run):
    state, generate, saved, retrieve_ir = run(_answer([_line(CAUSE, 101)]), ir_chunks=[ir(101, CAUSE)])
    assert retrieve_ir.call_args.args[1:4] == (CORP, "2Q26", AS_OF)  # 기업·요청 분기·as_of만
    assert [c.chunk_id for c in state["chunks"]][0] == 101
    assert state["output"].key == IR_PREFIX + CAUSE and state["report"].final_status == "pass"
    sel = saved["retrieval"].obj["v3_selection"]
    assert sel["ir_used"] == 1 and sel["current_in_base"] == sel["current_in_final"] == 1
    _, user, _ = generate.call_args.args
    assert "[IR 원인 · 2Q26 · p.1]" in user


def test_numbers_inside_ir_quotes_are_not_accepted_as_dart_values(run):
    state, _, _, _ = run(_answer([_line(NUMBER_CAUSE, 101)]), ir_chunks=[ir(101, NUMBER_CAUSE)])
    assert state["report"].final_status == "warning"
    assert any(e.rule == "number" and e.field == "key" for e in state["report"].errors)


# ---------- 5. 실제 테스트 DB: 공개일 as_of 차단과 IR 메타 제약 ----------


@pytest.mark.integration
def test_ir_search_blocks_after_as_of_outlook_other_quarter_and_other_company(db_conn):
    import json

    import psycopg

    from fingraph.db.repo import upsert_company
    from fingraph.embed.ir_search import IrSearch

    upsert_company(db_conn, CORP, "000660", "corp")
    upsert_company(db_conn, "00126380", "005930", "corp2")
    vec = json.dumps([0.01] * 1024)
    rows = [  # (corp, doc_date, quarter, label, text)
        (CORP, date(2026, 7, 29), "2Q26", "원인", CAUSE),            # 당일 공개: 허용
        (CORP, date(2026, 7, 30), "2Q26", "원인", "기준일 다음 날 공개"),  # as_of 이후: 차단
        (CORP, date(2026, 7, 29), "2Q26", "전망", OUTLOOK),          # 전망: 차단
        (CORP, date(2026, 4, 23), "1Q26", "원인", "지난 분기 원인"),      # 다른 분기: 차단
        ("00126380", date(2026, 7, 29), "2Q26", "원인", "다른 기업 원인"),  # 다른 기업: 차단
    ]
    for corp, day, quarter, label, text in rows:
        db_conn.execute(
            "INSERT INTO chunks (doc_id, source_type, doc_name, doc_date, corp_code, text, embedding,"
            " ir_quarter, ir_page, ir_label, ir_doc_type)"
            " VALUES (%s, 'ir', 'IR', %s, %s, %s, %s::vector, %s, 1, %s, '보도자료')",
            ("IR_doc", day, corp, text, vec, quarter, label),
        )
    found = IrSearch(db_conn, lambda texts: [[0.01] * 1024 for _ in texts])("질의", CORP, "2Q26", AS_OF, 2)
    assert [c.text for c in found] == [CAUSE]
    assert (found[0].ir_label, found[0].ir_quarter, found[0].ir_page) == ("원인", "2Q26", 1)

    with pytest.raises(psycopg.errors.CheckViolation):  # IR인데 분기·페이지·구분이 없으면 넣을 수 없다
        db_conn.execute("INSERT INTO chunks (doc_id, source_type, doc_date, corp_code, text) "
                        "VALUES ('IR_x', 'ir', '2026-07-29', %s, 'x')", (CORP,))  # fmt: skip
