"""draft_v3.2: IR 사업부·섹션 제목(ir_section) 표시, 전망 페이지 보강, 연간 실적 분리, holdout 태그. LLM 호출 없음.

연간 범위 예문은 draft_v3.1 Q17(SK하이닉스 4Q25 보도자료, 청크 785)에서 Key로 인용된 실제 문장이다.
전망 페이지 예문의 마지막 줄은 draft_v3.1 H02(SK하이닉스 2Q25 IR p.11, 청크 860)에서 Key로 인용된 실제 문구다.
"""

from datetime import date

import pytest

from eval.experiments.ir_materials.extractor import extract_ir_summary, is_cause_statement
from eval.experiments.ir_materials.pdf_text import PageText
from fingraph.ingest.ir_chunks import IrItem, plan_chunks, section_title, skip_reason
from fingraph.schemas import RetrievedChunk
from fingraph.verify.quotes import QuotedDraft, check_quotes

pytestmark = pytest.mark.unit

ANNUAL = (
    "낸드 부문 역시 상반기 수요 부진 속에서도 321단 QLC 제품 개발을 완료하고, "
    "하반기에는 기업용 SSD 중심 수요에 대응하며 연간 기준 최대 매출을 기록했다."
)
PLAN = "실제 수요가 늘어나는 제품 중심으로 판매 확대"
QUARTER_CAUSE = "DRAM·NAND 전반에 걸친 가격 상승 및 원가 개선"  # draft_v3.1 테스트의 실제 분기 원인 줄


# ---------- 1. 연간 실적 분리 ----------


@pytest.mark.parametrize("text", [
    ANNUAL,                                          # 연간 기준 + 상반기·하반기
    "고부가 제품 판매 확대로 연간 영업이익이 크게 증가했다.",
    "AI 메모리 수요 강세에 힘입어 연간 최대 실적을 기록했다.",
    "가격 상승 효과로 연간 매출이 증가했다.",
    "상반기 재고 조정 영향 속에서 하반기 판매 확대로 실적이 개선됐다.",
])  # fmt: skip
def test_sentences_that_state_an_annual_range_are_not_quarter_causes(text):
    assert is_cause_statement(text) is False


def test_quarter_cause_without_annual_range_stays_a_cause():
    assert is_cause_statement(QUARTER_CAUSE) is True


# ---------- 2. 전망 페이지 보강 ----------


def _deck(page_lines: list[str]):
    pages = [PageText(page=1, text="표지"), PageText(page=2, text="목차"), PageText(page=5, text="\n".join(page_lines))]
    return extract_ir_summary(pages, "IR발표자료")


@pytest.mark.parametrize("marker", ["사업 전략", "계획 유지", "성장 계획"])
def test_plan_or_strategy_marker_in_top_six_lines_makes_the_whole_page_outlook(marker):
    summary = _deck(["Memory", marker, QUARTER_CAUSE, PLAN])
    assert summary.change_reasons == []
    assert [i.text for i in summary.outlook] == [QUARTER_CAUSE, PLAN]


def test_page_with_half_or_more_outlook_lines_is_outlook_page():
    lines = ["Memory", "수요 확대에 대응해 고부가 제품 공급을 늘릴 계획", QUARTER_CAUSE]
    summary = _deck(lines)
    assert summary.change_reasons == []
    assert [i.text for i in summary.outlook] == lines[1:]


def test_page_with_fewer_outlook_lines_keeps_causes():
    lines = ["Memory", QUARTER_CAUSE, "서버 수요 강세에 따른 판매 확대 지속", "하반기 고객 수요 회복 기대"]
    summary = _deck(lines)
    assert [i.text for i in summary.change_reasons] == lines[1:3]
    assert [i.text for i in summary.outlook] == [lines[3]]
    assert {i.page_title for i in summary.change_reasons} == {"Memory"}


def test_lines_under_an_outlook_heading_do_not_count_toward_the_page_ratio():
    # 실적 줄 1개 + "전망" 제목 + 전망 줄 1개(삼성전자 IR 쪽 구성). 제목 아래 줄은 비율에 넣지 않아 원인이 남는다.
    lines = ["Memory", QUARTER_CAUSE, "전망", "고객 수요 회복으로 판매 확대가 이어질 것으로 전망"]
    summary = _deck(lines)
    assert [i.text for i in summary.change_reasons] == [QUARTER_CAUSE]
    assert [i.text for i in summary.outlook] == [lines[3]]


# ---------- 3. ir_section: 슬라이드 첫 줄 ----------


@pytest.mark.parametrize(("first_line", "doc_type", "expected"), [
    ("메모리", "IR발표자료", "메모리"),
    ("  DS 부문  ", "IR발표자료", "DS 부문"),               # 앞뒤 공백만 지운다
    ("사업 부문별 실적", "IR발표자료", None),                # 일반 요약 제목
    ("재무실적", "IR발표자료", None),
    ("경영실적 요약", "IR발표자료", None),
    ("2025년 4분기 실적", "IR발표자료", None),               # 숫자
    ("가" * 26, "IR발표자료", None),                          # 25자 초과
    ("메모리", "보도자료", None),                             # 보도자료
    ("", "IR발표자료", None),
])  # fmt: skip
def test_section_title_uses_only_short_non_generic_deck_first_lines(first_line, doc_type, expected):
    assert section_title(first_line, doc_type) == expected


ROW = {"company": "삼성전자", "stock_code": "005930", "quarter": "3Q26", "doc_type": "IR발표자료",
       "title": "삼성전자 2026년 3분기 실적발표", "published_date": "2026-10-29", "eval_question_id": "Q16",
       "usability": "사용 가능", "local_file": "data/raw/ir_materials/samsung_3Q26_ir.pdf"}  # fmt: skip


def test_chunks_carry_the_page_section_title():
    chunks = plan_chunks(ROW, [IrItem(7, "원인", QUARTER_CAUSE, "메모리"), IrItem(9, "원인", PLAN)])
    assert [(c.page, c.ir_section) for c in chunks] == [(7, "메모리"), (9, None)]


# ---------- 4. Key 조립: 제목은 인용문 밖에 코드가 붙인다 ----------


def _ir(section: str | None) -> RetrievedChunk:
    return RetrievedChunk(chunk_id=940, doc_id="IR_005930_3Q26_deck", source_type="ir", doc_name="p.7",
                          doc_date=date(2026, 10, 29), corp_code="00126380", text=QUARTER_CAUSE, is_synthetic=False,
                          ir_quarter="3Q26", ir_page=7, ir_label="원인", ir_section=section)  # fmt: skip


def _check(chunk: RetrievedChunk, text: str, quote: str):
    draft = QuotedDraft.model_validate({"signal": "s", "step": "추가 확인 필요.", "context": [],
                                        "key": [{"text": text, "doc_id": chunk.doc_id, "chunk_id": chunk.chunk_id,
                                                 "quote": quote}]})  # fmt: skip
    return check_quotes(draft, [chunk], "20261029800001", ir_quarter="3Q26", ir_items=True)


def test_key_shows_section_in_parentheses_outside_the_quote():
    output, errors, quotes = _check(_ir("메모리"), QUARTER_CAUSE, QUARTER_CAUSE)
    assert errors == []
    assert output.key == f"회사 설명(메모리)에 따르면 {QUARTER_CAUSE}"
    assert quotes[0]["quote"] == QUARTER_CAUSE  # 저장 인용은 원문 그대로


def test_key_without_section_keeps_the_old_prefix():
    output, errors, _ = _check(_ir(None), QUARTER_CAUSE, QUARTER_CAUSE)
    assert errors == [] and output.key == f"회사 설명에 따르면 {QUARTER_CAUSE}"


def test_text_must_still_equal_quote_even_with_section():
    output, errors, _ = _check(_ir("메모리"), f"메모리 {QUARTER_CAUSE}", QUARTER_CAUSE)
    assert len(errors) == 1 and "메모리" not in output.key


# ---------- 5. holdout 태그 ----------


def test_holdout_2024_rows_load_only_with_their_own_tag():
    row = {**ROW, "quarter": "3Q24", "usability": "holdout_2024", "eval_question_id": "holdout_2024"}
    assert skip_reason(row) == "holdout"
    assert skip_reason(row, include_holdout=True) == "holdout"  # draft_v3.1의 holdout 플래그로는 넣지 않는다
    assert skip_reason(row, include_holdout="holdout") == "holdout"
    assert skip_reason(row, include_holdout="holdout_2024") is None
    old = {**ROW, "quarter": "1Q25", "usability": "holdout", "eval_question_id": "holdout"}
    assert skip_reason(old, include_holdout="holdout_2024") == "holdout"


# ---------- 6. 격리: 적재 대상 DB, 평가 DB, holdout 태그 ----------


@pytest.mark.parametrize("db", ["fingraph_v3", "fingraph_v3_1", "fingraph"])
def test_loader_refuses_preserved_and_operational_dbs(monkeypatch, db):
    from eval.experiments.ir_materials import load_v3

    monkeypatch.setattr("sys.argv", ["load_v3", "--raw-root", ".", "--db", db])
    with pytest.raises(SystemExit, match="fingraph_v3_2 또는"):
        load_v3.main()


@pytest.mark.parametrize(("prompt", "db", "ok"), [
    ("draft_v3_2", "fingraph_v3_2", True), ("draft_v3_2", "fingraph_v3_1", False),
    ("draft_v3_1", "fingraph_v3_2", False), ("draft_v2", "fingraph_v3_2", False),
])  # fmt: skip
def test_run_eval_ties_draft_v3_2_to_its_own_db(monkeypatch, prompt, db, ok):
    from eval import run_eval

    monkeypatch.setattr(run_eval, "db_params", lambda: {"dbname": db})
    monkeypatch.setattr(run_eval, "_questions", lambda path, ids: [])
    argv = ["--pipeline", "fingraph", "--provider", "bedrock", "--prompt", prompt]
    if ok:
        assert run_eval.main(argv) == 0
    else:
        with pytest.raises(SystemExit):
            run_eval.main(argv)


def test_holdout_2024_tag_is_only_for_draft_v3_2(monkeypatch):
    from eval import run_eval

    monkeypatch.setattr(run_eval, "db_params", lambda: {"dbname": "fingraph_v3_1"})
    with pytest.raises(SystemExit):
        run_eval.main(["--pipeline", "fingraph", "--provider", "bedrock", "--prompt", "draft_v3_1",
                       "--holdout-tag", "holdout_2024"])  # fmt: skip


@pytest.mark.integration
def test_holdout_2024_questions_take_only_their_tag_and_use_default_as_of(db_conn, monkeypatch, capsys):
    from types import SimpleNamespace

    from eval import run_eval
    from eval.experiments.ir_materials import extractor
    from fingraph.db.repo import upsert_company

    upsert_company(db_conn, "00164779", "000660", "corp")
    db_conn.execute("INSERT INTO disclosures VALUES ('20241024800001', '00164779', '잠정실적', '2024-10-24', 'prelim')")
    db_conn.execute(
        "INSERT INTO financials (corp_code, fiscal_year, quarter, status, basis, available_at, revenue, op_income,"
        " net_income_ctl, rcept_no) VALUES ('00164779', 2024, 3, 'P', 'CFS', '2024-10-24', 1, 1, 1, '20241024800001')"
    )
    rows = [SimpleNamespace(stock_code="000660", quarter=q, usability=tag, eval_question_id=tag)
            for q, tag in (("3Q24", "holdout_2024"), ("4Q24", "holdout_2024"), ("1Q25", "holdout"))]  # fmt: skip
    monkeypatch.setattr(extractor, "load_manifest", lambda: rows)
    monkeypatch.setattr(run_eval, "db_params", lambda: {"dbname": "fingraph_test"})
    monkeypatch.setattr(run_eval.psycopg, "connect", lambda **kw: _Borrowed(db_conn))
    questions = run_eval.holdout_questions(tag="holdout_2024")
    assert [(q.id, q.fy, q.q, q.as_of) for q in questions] == [("H2401", 2024, 3, date(2024, 10, 24))]
    assert "H2402 000660 4Q24 누락" in capsys.readouterr().out


class _Borrowed:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *exc):
        return None


# ---------- 7. 실제 테스트 DB: ir_section 열 유무와 무관한 IR 검색 ----------


@pytest.mark.integration
def test_ir_search_reads_section_and_still_works_without_the_column(db_conn):
    import json

    from fingraph.db.repo import upsert_company
    from fingraph.embed.ir_search import IrSearch

    corp = "00126380"
    upsert_company(db_conn, corp, "005930", "corp")
    db_conn.execute(
        "INSERT INTO chunks (doc_id, source_type, doc_name, doc_date, corp_code, text, embedding,"
        " ir_quarter, ir_page, ir_label, ir_doc_type, ir_section)"
        " VALUES ('IR_doc', 'ir', 'IR', '2026-10-29', %s, %s, %s::vector, '3Q26', 7, '원인', 'IR발표자료', '메모리')",
        (corp, QUARTER_CAUSE, json.dumps([0.01] * 1024)),
    )
    search = IrSearch(db_conn, lambda texts: [[0.01] * 1024 for _ in texts])
    [found] = search("질의", corp, "3Q26", date(2026, 10, 29), 2)
    assert found.ir_section == "메모리"

    db_conn.execute("ALTER TABLE chunks DROP COLUMN ir_section")  # fingraph_v3·v3_1처럼 열이 없는 DB
    [old] = search("질의", corp, "3Q26", date(2026, 10, 29), 2)
    assert (old.text, old.ir_section) == (QUARTER_CAUSE, None)
