"""시도별 Verifier 오류 기록과 인용 검증에서 지운 문장 저장. 모델·검색·저장은 모두 mock(Bedrock 호출 없음).

지운 문장 예시는 tests/test_draft_quotes.py의 Q15 사례(eval/results/fingraph_qwen.jsonl 실제 오답 문장,
삼성전자 [기재정정] 잠정실적 공시 접수번호 20260730800103, 청크 236)를 그대로 쓴다.
"""

from datetime import date
from unittest.mock import Mock

import pytest

from fingraph.agent import nodes
from fingraph.agent.graph import run_draft
from fingraph.config import load_analysts
from fingraph.schemas import AttemptError, DraftOutput, QuarterRow, RetrievedChunk, VerifierReport
from fingraph.verify.attempts import attempt_records

pytestmark = pytest.mark.unit
AS_OF = date(2026, 7, 30)
DOC = "20260730800103"
TABLE = "171.00 304.87 89.40 146.63 | 171.50 305.37 89.49 146.73"
NOTICE = "2026년 2분기 연결재무제표기준영업(잠정)실적(공정공시) 내용 정정"
BAD = "DRAM과 NAND 시장의 가격 상승세가 지속될 것으로 예상된다."


def chunk() -> RetrievedChunk:
    return RetrievedChunk(chunk_id=236, doc_id=DOC, source_type="dart", doc_name="[기재정정]잠정실적",
                          doc_date=AS_OF, corp_code="00126380", text=f"3. 정정사유 | {NOTICE}\n{TABLE}",
                          is_synthetic=False)  # fmt: skip


def line(text: str, quote: str) -> dict:
    return {"text": text, "doc_id": DOC, "chunk_id": 236, "quote": quote}


def answer(context=(), signal="실적 발표.") -> dict:
    return {"signal": signal, "key": [], "context": list(context), "step": "추가 확인 필요."}


@pytest.fixture
def run(monkeypatch):
    def invoke(*answers):
        row = QuarterRow(fiscal_year=2026, quarter=2, available_at=AS_OF, status="P", basis="CFS", rcept_no=DOC,
                         revenue=None, op_income=None, net_income_ctl=None)  # fmt: skip
        monkeypatch.setattr(nodes, "get_company", Mock(return_value=("00126380", "발행사")))
        monkeypatch.setattr(nodes, "get_quarterly", Mock(return_value=[row]))
        monkeypatch.setattr(nodes, "get_disclosures", Mock(return_value={DOC: ("공시", AS_OF)}))
        save = Mock(return_value="mock")
        monkeypatch.setattr(nodes, "insert_draft", save)
        llm = Mock()
        llm.generate.side_effect = [Mock(parsed_json=a, model_id="mock") for a in (*answers, *[answers[-1]] * 2)]
        deps = nodes.Deps(Mock(), llm, load_analysts(), Mock(return_value=[chunk()]), Mock(return_value=[]),
                          prompt_version="draft_v2", estimates_enabled=False)  # fmt: skip
        state = run_draft(deps, "memory", "005930", 2026, 2, AS_OF)
        return state, llm.generate, save.call_args.args[1]

    return invoke


def test_removed_sentence_is_saved_with_attempt_location_reason_but_never_reaches_retry_prompt(run):
    state, generate, saved = run(answer([line(BAD, TABLE)]), answer([line(NOTICE, NOTICE)]))

    removed = saved["retrieval"].obj["removed_sentences"]
    got = [(r["attempt"], r["field"], r["location"], r["sentence"]) for r in removed]
    assert got == [(1, "context", "context[1]", BAD)]
    assert removed[0]["reason"] == state["report"].attempt_errors[0].detail
    # 재시도 프롬프트에는 위치·사유만 들어가고 지운 문장 본문은 들어가지 않는다.
    retry_system, retry_user, _ = generate.call_args_list[1].args
    assert "context[1]" in retry_user and BAD not in retry_user and BAD not in retry_system
    assert [c.text for c in state["output"].context] == [NOTICE] and BAD not in saved["output_md"]


def test_attempt_errors_keep_every_attempt_with_rule_location_sentence_and_reason(run):
    state, _, saved = run(answer([line(BAD, TABLE)]), answer([line(NOTICE, NOTICE)]))

    report = VerifierReport.model_validate(saved["verifier_report"].obj)
    assert (report.attempts, report.detected, report.corrected, report.final_status) == (2, 1, 1, "pass")
    assert report.errors == []
    [rec] = report.attempt_errors
    assert (rec.attempt, rec.rule, rec.field, rec.location, rec.sentence, rec.removed) == (
        1, "source", "context", "context[1]", BAD, True)  # fmt: skip
    assert rec.detail


def test_number_error_records_the_sentence_and_sentence_count_of_that_attempt(run):
    wrong = "2Q26P 매출액은 171,500십억원이다. 영업이익은 99,999십억원이다."
    state, _, _ = run(answer(signal=wrong), answer())
    numbers = [r for r in state["report"].attempt_errors if r.rule == "number"]
    assert numbers and all(r.attempt == 1 and r.location == "signal" and r.sentences_in_field == 2 for r in numbers)
    assert {r.sentence for r in numbers} <= set(wrong.replace("다. ", "다.|").split("|"))


def test_sentence_is_left_empty_instead_of_guessing_when_text_is_not_found():
    output = DraftOutput(signal="실적 발표.", key="원인 미기재", key_source_ids=[], step="추가 확인 필요.", context=[])
    err = {"rule": "banned_term", "field": "step", "text": "목표주가", "detail": "금지어"}
    from fingraph.schemas import VerifierError

    [rec] = attempt_records([VerifierError(**err)], output, 1, [])
    assert rec.sentence is None and rec.sentences_in_field == 1 and not rec.removed


def test_reports_saved_before_this_change_still_load_with_empty_attempt_errors():
    # eval/results/fingraph_bedrock_draft_v2.jsonl Q15(삼성전자 2Q26)에 저장된 값 그대로
    old = {"detected": 1, "corrected": 1, "attempts": 2, "final_status": "pass", "errors": []}
    report = VerifierReport.model_validate(old)
    assert report.attempt_errors == []
    assert report.model_dump(exclude={"attempt_errors"}) == old
    assert AttemptError.model_fields.keys() >= {"attempt", "rule", "location", "sentence", "detail"}


# ---------- 화면: 처음 쓴 문장 → 잡은 이유 → 최종 문장 ----------


def _rec(**kw) -> AttemptError:
    base = {"attempt": 1, "rule": "number", "field": "signal", "location": "signal", "text": "99,999십억원",
            "sentence": "영업이익은 99,999십억원이다.", "sentences_in_field": 1, "removed": False,
            "detail": "SQL 값과 다름"}
    return AttemptError(**{**base, **kw})  # fmt: skip


def _report(*recs: AttemptError, attempts: int = 2, errors=()) -> VerifierReport:
    status = "warning" if errors else "pass"
    return VerifierReport(detected=len(recs), corrected=0, attempts=attempts, final_status=status,
                          errors=list(errors), attempt_errors=list(recs))  # fmt: skip


FINAL = DraftOutput(signal="2Q26P 영업이익 89,492십억원.", key="공시에서 원인 확인 불가", key_source_ids=[],
                    step="[가상 관계] KG로 다시 쓴 Step. 추가 확인 필요.", context=[])  # fmt: skip


def test_rows_pair_only_exact_single_sentence_fields_and_never_pair_context():
    from ui.quotes import attempt_rows

    rows = attempt_rows(_report(
        _rec(),  # signal 한 문장 → 최종 signal 한 문장: 짝짓는다
        _rec(sentence="A다. B 99,999십억원이다.", sentences_in_field=2),  # 여러 문장: 짝짓지 않는다
        _rec(field="context", location="context[1]", sentences_in_field=None),  # 맥락: 짝짓지 않는다
    ), FINAL)  # fmt: skip
    assert rows[0].final == "2Q26P 영업이익 89,492십억원." and rows[0].final_note == ""
    assert rows[1].final is None and "대응하지 않아" in rows[1].final_note
    assert rows[2].final is None and "대응하지 않아" in rows[2].final_note


def test_removed_sentence_is_marked_excluded_and_visually_separated():
    from ui.quotes import REMOVED_LABEL, attempt_row_html, attempt_rows

    removed = _rec(rule="source", field="context", location="context[1]", text="context[1]", sentence=BAD,
                   sentences_in_field=None, removed=True,
                   detail="지정한 청크 본문에서 연속된 quote를 복사하라.")  # fmt: skip
    [row] = attempt_rows(_report(removed), FINAL)
    assert row.final is None and row.final_note.startswith(REMOVED_LABEL) and "최종 초안에 없음" in row.final_note
    rendered = attempt_row_html(row)
    assert "line-through" in rendered and f">{REMOVED_LABEL}</span>" in rendered
    assert "① 처음 쓴 문장" in rendered and "② 잡은 이유" in rendered and "③ 최종 문장" in rendered
    assert "\n" not in rendered


def test_last_attempt_error_is_paired_only_if_sentence_survives_rendering():
    from ui.quotes import attempt_rows

    kept = _rec(attempt=3, sentence="2Q26P 영업이익 89,492십억원.")
    rewritten = _rec(attempt=3, field="step", location="step", text="목표주가", sentence="목표주가를 점검한다.")
    rows = attempt_rows(_report(kept, rewritten, attempts=3, errors=[]), FINAL)
    assert rows[0].final == "2Q26P 영업이익 89,492십억원." and "경고" in rows[0].final_note
    assert rows[1].final is None and "찾지 못함" in rows[1].final_note


def test_old_drafts_without_attempt_records_fall_back_to_saved_error_table(monkeypatch):
    from unittest.mock import patch

    from api.mock_service import MockDraftService
    from ui import app

    old = MockDraftService().list_drafts()[0]
    assert old.verifier_report.attempt_errors == []
    with patch.object(app, "st") as st:
        app._render_saved_errors(old)
    assert not any("시도별 검증 기록" in str(c.args[0]) for c in st.markdown.call_args_list)

    new = old.model_copy(update={"verifier_report": _report(_rec())})
    with patch.object(app, "st") as st:
        app._render_saved_errors(new)
    assert any("시도별 검증 기록" in str(c.args[0]) for c in st.markdown.call_args_list)
    st.table.assert_not_called()


def test_end_to_end_mock_run_shows_removed_first_sentence_and_final_context(run):
    from ui.quotes import attempt_rows

    state, _, _ = run(answer([line(BAD, TABLE)]), answer([line(NOTICE, NOTICE)]))
    [row] = attempt_rows(state["report"], state["output"])
    assert (row.attempt, row.first, row.removed, row.final) == (1, BAD, True, None)
    assert [c.text for c in state["output"].context] == [NOTICE]


# ---------- 리뷰 반영: 추측하지 않기 ----------


def test_unique_match_respects_number_boundaries_and_refuses_ambiguous_hits():
    from fingraph.verify.attempts import unique_match

    sentences = ["매출 15% 증가.", "영업이익 5% 감소."]
    assert unique_match(sentences, "5%") == 1  # "15%" 안의 "5%"는 세지 않는다
    assert unique_match(["영업이익 5% 감소.", "순이익도 5% 감소."], "5%") is None  # 두 문장에 있으면 비운다
    assert unique_match(sentences, "없는 말") is None and unique_match(sentences, "") is None


def test_ambiguous_error_leaves_sentence_empty_in_records_and_legacy_rows():
    from fingraph.schemas import VerifierError
    from ui.quotes import UNKNOWN_SENTENCE, verifier_error_rows

    output = DraftOutput(signal="영업이익 5% 감소. 순이익도 5% 감소.", key="원인 미기재", key_source_ids=[],
                         step="추가 확인 필요.", context=[])  # fmt: skip
    err = VerifierError(rule="number", field="signal", text="5%", detail="SQL 값과 다름")
    [rec] = attempt_records([err], output, 1, [])
    assert rec.sentence is None and rec.sentences_in_field == 2
    report = VerifierReport(detected=1, corrected=0, attempts=3, final_status="warning", errors=[err])
    assert verifier_error_rows(report, output)[0].sentence == UNKNOWN_SENTENCE


def test_step_is_never_paired_even_when_both_sides_are_one_sentence():
    from ui.quotes import attempt_rows

    step = _rec(field="step", location="step", text="목표주가", sentence="목표주가를 점검한다.")
    final = FINAL.model_copy(update={"step": "수요 변화 확인 필요."})
    [row] = attempt_rows(_report(step), final)
    assert row.final is None and "대응하지 않아" in row.final_note


def test_evidence_quote_ignores_unknown_stored_fields():
    from api.service import EvidenceQuote

    stored = {"text": "a", "field": "context", "quote": "a", "doc_id": DOC, "chunk_id": 236, "added_later": 1}
    assert EvidenceQuote.model_validate(stored).chunk_id == 236


def test_removed_key_sentence_that_survives_as_context_is_not_called_missing():
    # 2026-12-22 삼성전자 2Q26 draft_v2 실제 생성(draft 97d7e7c5…): 첫 시도 Key[1]이 "당기 실적 공시 본문만 Key로
    # 쓸 수 있다"로 빠졌고, 같은 문장이 최종 초안의 맥락 1에 남았다.
    from fingraph.schemas import SourcedLine
    from ui.quotes import REMOVED_LABEL, attempt_rows

    removed = _rec(rule="source", field="key", location="key[1]", text="key[1]", sentence=NOTICE,
                   sentences_in_field=None, removed=True, detail="당기 실적 공시 본문만 Key로 쓸 수 있다.")  # fmt: skip
    final = FINAL.model_copy(update={"context": [SourcedLine(text=NOTICE, source_ids=[DOC])]})
    [row] = attempt_rows(_report(removed), final)
    assert row.final == NOTICE and "최종 초안에 없음" not in row.final_note
    assert row.final_note == f"Key에서 {REMOVED_LABEL} · 같은 문장이 최종 초안의 맥락 1에 있음"
    [gone] = attempt_rows(_report(removed), FINAL)
    assert gone.final is None and gone.final_note == f"{REMOVED_LABEL} · 최종 초안에 없음"
