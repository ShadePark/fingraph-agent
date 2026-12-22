"""draft_v3.1: IR 원인 분류 보정, PDF 글머리표, IR 항목 경계 인용, 적재·평가 격리와 holdout 규칙. LLM 호출 없음.

분류 예문은 docs/draft_v3_ir_label_check.md에서 대조한 실제 IR 문장이다(SK하이닉스 4Q25 IR p.6, 2Q26·3Q26 보도자료,
삼성전자 4Q25·2Q26 IR). 글머리표 U+F0D8은 삼성전자 3Q26 IR p.7(draft_v3 Q16 청크 940)에서 실제로 나온 문자다.
"""

from datetime import date

import pytest

from eval.experiments.ir_materials.extractor import is_cause_statement
from fingraph.agent import nodes
from fingraph.ingest.ir_chunks import IrItem, plan_chunks, skip_reason
from fingraph.schemas import RetrievedChunk
from fingraph.verify.quotes import NO_CAUSE, QuotedDraft, check_quotes

pytestmark = pytest.mark.unit


# ---------- 1. 원인 분류(일반 규칙) ----------


@pytest.mark.parametrize("text", [
    "외환관련 손익 -0.17조원",                                   # 계정 + 금액, 서술어 없음
    "환율 상승 효과로 외환관련이익 1.15 조원",                      # 끝이 금액
    "이 같은 실적 호조에 힘입어 2분기 말 회사의 현금성 자산은 전분기 말 대비 33.6조 원 늘어난 88조 원을 기록했다.",
    "이에 따라 순현금은 98.7조 원으로 확대됐다.",                     # 지시어 + 재무상태 결과
    "이에 따라 AI 메모리와 일반 메모리 수요가 함께 확대되는 구조적 변화가 나타나고 있다고 분석했다.",
    # 2차 보정(원문 대조에서 남은 1건): 시장 구조에 대한 회사의 분석. "매출 창출"은 고객 쪽 매출이다.
    "SK하이닉스는 소프트웨어 개발, 고객 응대, 검색 등 다양한 영역에서 AI가 생산성 향상과 새로운 매출 창출로 이어지면서 AI 사용량 증가가 인프라 투자 확대로 이어지는 선순환 구조가 자리 잡았다고 분석했다.",  # noqa: E501  # noqa: E501 (지시어, 실적 결과 없음)
])  # fmt: skip
def test_amount_balance_sheet_and_bare_demonstrative_lines_are_not_causes(text):
    assert is_cause_statement(text) is False


@pytest.mark.parametrize("text", [
    "에어컨의 계절적 비수기 및미국 관세 영향 등으로 실적 하락",
    "메모리 ,AI서버 수요 적극 대응하여 역대 최대 실적 재경신",
    "DRAM·NAND 전반에 걸친 가격 상승 및 원가 개선",
    "고부가 제품 판매 확대로 현금성 자산과 함께 영업이익도 크게 증가했다.",  # 재무상태 + 손익 변동 동인 → 예외
    "SK하이닉스는 “D램과 낸드플래시(이하 ‘낸드’) 모두 전분기에 이어 큰 폭의 가격 상승을 기록했다”며 “HBM과 AI 서버용 D램, eSSD 등 고부가가치 제품 중심으로 판매를 늘려 최고의 수익성을 창출했다”고 설명했다.",  # noqa: E501
])  # fmt: skip
def test_performance_explanations_stay_causes(text):
    assert is_cause_statement(text) is True


# ---------- 3. PDF 기호 글꼴 글머리표 ----------


ROW = {"company": "삼성전자", "stock_code": "005930", "quarter": "3Q26", "doc_type": "IR발표자료",
       "title": "삼성전자 2026년 3분기 실적발표", "published_date": "2026-10-29", "eval_question_id": "Q16",
       "usability": "사용 가능", "local_file": "data/raw/ir_materials/samsung_3Q26_ir.pdf"}  # fmt: skip


def test_private_use_arrow_bullet_is_stripped_like_other_bullets():
    [chunk] = plan_chunks(ROW, [IrItem(7, "원인", "\uf0d8 AI 응용 주도의 수요 강세 지속"),
                                 IrItem(7, "원인", "• 제한된 가용량下 AI향제품 중심의 Product Mix 운영")])  # fmt: skip
    assert chunk.text == "AI 응용 주도의 수요 강세 지속\n제한된 가용량下 AI향제품 중심의 Product Mix 운영"


def test_holdout_rows_load_only_with_include_holdout():
    holdout = {**ROW, "quarter": "1Q25", "usability": "holdout", "eval_question_id": "holdout"}
    assert skip_reason(holdout) == "holdout"
    assert skip_reason(holdout, include_holdout=True) is None


# ---------- 2. IR 항목 경계를 넘는 인용 차단(draft_v3_1만) ----------


ITEMS = "수요 모멘텀이 높은 서버 응용을 필두로 전응용 시장 가격 상승\nAI 응용 주도의 수요 강세 지속"
IR = RetrievedChunk(chunk_id=940, doc_id="IR_005930_3Q26_deck", source_type="ir", doc_name="p.7",
                    doc_date=date(2026, 10, 29), corp_code="00126380", text=ITEMS, is_synthetic=False,
                    ir_quarter="3Q26", ir_page=7, ir_label="원인")  # fmt: skip
SPAN = "수요 모멘텀이 높은 서버 응용을 필두로 전응용 시장 가격 상승 AI 응용 주도의 수요 강세 지속"


def _key(quote: str, ir_items: bool):
    draft = QuotedDraft.model_validate({"signal": "s", "step": "추가 확인 필요.", "context": [],
                                        "key": [{"text": quote, "doc_id": IR.doc_id, "chunk_id": 940,
                                                 "quote": quote}]})  # fmt: skip
    return check_quotes(draft, [IR], "20261029800087", ir_quarter="3Q26", ir_items=ir_items)


def test_v3_1_blocks_a_quote_spanning_two_ir_items():
    out, errors, _ = _key(SPAN, ir_items=True)
    assert out.key == NO_CAUSE and errors[0].detail.startswith("IR 항목 하나(한 줄) 안의 구절만")
    out_one, errors_one, _ = _key("AI 응용 주도의 수요 강세 지속", ir_items=True)
    assert errors_one == [] and out_one.key.endswith("AI 응용 주도의 수요 강세 지속")


def test_v3_keeps_its_original_behaviour_for_spanning_quotes():
    out, errors, _ = _key(SPAN, ir_items=False)
    assert errors == [] and out.key.endswith(SPAN)


def test_only_v3_1_keeps_ir_lines_in_prompt_and_verification():
    assert nodes._trim(IR, keep_ir_lines=True) == ITEMS
    assert "\n" not in nodes._trim(IR, keep_ir_lines=False)
    shown = nodes._fmt_chunks([IR], with_ids=True, ir_lines=True)
    assert "\n    수요 모멘텀이" in shown and "\n    AI 응용" in shown
    assert "\n" not in nodes._fmt_chunks([IR.model_copy(update={"text": nodes._one_line(ITEMS)})], with_ids=True)


# ---------- 격리: 적재 대상 DB와 평가 DB ----------


def test_loader_refuses_the_preserved_v3_db(monkeypatch):
    from eval.experiments.ir_materials import load_v3

    monkeypatch.setattr("sys.argv", ["load_v3", "--raw-root", ".", "--db", "fingraph_v3"])
    with pytest.raises(SystemExit, match="fingraph_v3는 보존"):
        load_v3.main()


@pytest.mark.parametrize(("prompt", "db", "ok"), [
    ("draft_v3_1", "fingraph_v3_1", True), ("draft_v3_1", "fingraph_v3", False), ("draft_v3", "fingraph_v3", True),
    ("draft_v3", "fingraph_v3_1", False), ("draft_v2", "fingraph_v3_1", False), ("draft_v2", "fingraph", True),
])  # fmt: skip
def test_run_eval_ties_each_ir_prompt_to_its_own_db(monkeypatch, prompt, db, ok):
    from eval import run_eval

    monkeypatch.setattr(run_eval, "db_params", lambda: {"dbname": db})
    monkeypatch.setattr(run_eval, "_questions", lambda path, ids: [])
    argv = ["--pipeline", "fingraph", "--provider", "bedrock", "--prompt", prompt]
    if ok:
        assert run_eval.main(argv) == 0
    else:
        with pytest.raises(SystemExit):
            run_eval.main(argv)


def test_holdout_flag_is_only_for_draft_v3_1(monkeypatch):
    from eval import run_eval

    monkeypatch.setattr(run_eval, "db_params", lambda: {"dbname": "fingraph_v3"})
    with pytest.raises(SystemExit):
        run_eval.main(["--pipeline", "fingraph", "--provider", "bedrock", "--prompt", "draft_v3", "--holdout"])


# ---------- 4(b). holdout as_of 규칙(실제 테스트 DB) ----------


@pytest.mark.integration
def test_holdout_questions_use_default_as_of_and_skip_quarters_without_results(db_conn, monkeypatch, capsys):
    from types import SimpleNamespace

    from eval import run_eval
    from eval.experiments.ir_materials import extractor
    from fingraph.db.repo import upsert_company

    upsert_company(db_conn, "00164779", "000660", "corp")
    db_conn.execute("INSERT INTO disclosures VALUES ('20250424800001', '00164779', '잠정실적', '2025-04-24', 'prelim')")
    db_conn.execute(
        "INSERT INTO financials (corp_code, fiscal_year, quarter, status, basis, available_at, revenue, op_income,"
        " net_income_ctl, rcept_no) VALUES ('00164779', 2025, 1, 'P', 'CFS', '2025-04-24', 1, 1, 1, '20250424800001')"
    )
    rows = [SimpleNamespace(stock_code="000660", quarter=q, usability="holdout", eval_question_id="holdout")
            for q in ("1Q25", "2Q25")]  # fmt: skip
    monkeypatch.setattr(extractor, "load_manifest", lambda: rows)
    monkeypatch.setattr(run_eval, "db_params", lambda: {"dbname": "fingraph_test"})
    monkeypatch.setattr(run_eval.psycopg, "connect", lambda **kw: _Borrowed(db_conn))
    questions = run_eval.holdout_questions()
    assert [(q.id, q.fy, q.q, q.as_of) for q in questions] == [("H01", 2025, 1, date(2025, 4, 24))]
    assert "H02 000660 2Q25 누락" in capsys.readouterr().out


class _Borrowed:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *exc):
        return None
