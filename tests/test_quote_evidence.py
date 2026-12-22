"""draft_v2 인용 구절 근거(API 복원·as_of 필터)와 화면 표시, 저장된 Verifier 오류 정리.

원문은 삼성전자 [기재정정]연결재무제표기준영업(잠정)실적(공정공시), 접수번호 20260730800103, chunk 236
(eval/results/fingraph_bedrock_draft_v2.jsonl Q15의 retrieval.quotes)에서 가져왔다.
"""

from datetime import date
from uuid import UUID

from api.pipeline_service import MISSING_CHUNK_TEXT, _parse_retrieval_evidence
from api.router import EvidenceResponse
from fingraph.schemas import DraftOutput, DraftResponse, RetrievedChunk, SourcedLine, VerifierError, VerifierReport
from ui.formatting import build_sentence_evidences, format_sentence_evidence_html
from ui.quotes import (
    QuoteRef,
    highlight_quote_html,
    locate_quote,
    missing_quote_note,
    quote_views,
    unsaved_error_note,
    verifier_error_rows,
)

RCEPT = "20260730800103"
AS_OF = date(2026, 7, 30)
BODY = (
    "26-07-30\n1. 정정관련 공시서류 | 연결재무제표기준영업(잠정)실적(공정공시)\n"
    "2. 정정관련 공시서류제출일 | 2026년 7월 7일\n"
    "3. 정정사유 | 2026년 2분기 연결재무제표기준영업(잠정)실적(공정공시) 내용 정정\n4. 정정사항"
)
QUOTE = "2026년 2분기 연결재무제표기준영업(잠정)실적(공정공시) 내용 정정"
CHUNK = RetrievedChunk(
    chunk_id=236,
    doc_id=RCEPT,
    source_type="dart",
    doc_name="[기재정정]연결재무제표기준영업(잠정)실적(공정공시)",
    doc_date=AS_OF,
    corp_code="00126380",
    text=BODY,
    is_synthetic=False,
)
STORED = {"text": QUOTE, "field": "context", "quote": QUOTE, "doc_id": RCEPT, "chunk_id": 236}


def _draft(prompt_version: str, context: list[SourcedLine], report: VerifierReport | None = None) -> DraftResponse:
    return DraftResponse(
        draft_id=UUID("570155c4-dd7a-4e62-9edd-92076e65be78"),
        analyst_id="memory",
        stock_code="005930",
        fy=2026,
        q=2,
        pipeline="fingraph",
        model_id="fake-llm",
        prompt_version=prompt_version,
        as_of=AS_OF,
        output=DraftOutput(signal="2Q26P 영업이익 89,492십억원.", key="공시에서 원인 확인 불가", key_source_ids=[],
                           step="추가 확인 필요.", context=context),  # fmt: skip
        output_md="# 삼성전자 (005930) 2Q26P 실적 코멘트 초안\n",
        verifier_report=report,
        latency_ms=1,
    )


# ---------- API: 저장된 인용 복원 ----------


class _FakeConn:
    """chunks 원문 조회 SQL(chunk_id·doc_id·doc_date <= as_of)만 흉내 낸다."""

    def __init__(self, rows: list[tuple[int, str, str, date]]):
        self.rows = rows

    def execute(self, sql: str, params: tuple):
        chunk_ids, doc_ids, as_of = params
        hits = [(c, d, t) for c, d, t, dd in self.rows if c in chunk_ids and d in doc_ids and dd <= as_of]
        return type("R", (), {"fetchall": lambda self_: hits})()


def _retrieval(quotes: list[dict] | None) -> dict:
    meta = {k: v for k, v in CHUNK.model_dump(mode="json").items() if k != "text"}
    late = {**meta, "chunk_id": 999, "doc_id": "20260731000001", "doc_date": "2026-07-30"}
    out = {"chunks": [meta, late], "kg_evidence": []}
    if quotes is not None:
        out["quotes"] = quotes
    return out


def test_restores_quotes_only_for_chunks_whose_text_passed_as_of_filter():
    # chunk 999는 메타데이터 날짜는 기준일 이내지만 DB doc_date가 기준일 이후라 원문이 조회되지 않는다.
    conn = _FakeConn([(236, RCEPT, BODY, AS_OF), (999, "20260731000001", "미래 원문", date(2026, 7, 31))])
    late_quote = {**STORED, "doc_id": "20260731000001", "chunk_id": 999, "quote": "미래 원문"}
    evidence = _parse_retrieval_evidence(conn, _retrieval([STORED, late_quote]), AS_OF)
    assert [c.text for c in evidence.chunks] == [BODY, MISSING_CHUNK_TEXT]
    assert [(q.chunk_id, q.quote) for q in evidence.quotes] == [(236, QUOTE)]


def test_draft_without_stored_quotes_still_opens_with_empty_quotes():
    evidence = _parse_retrieval_evidence(_FakeConn([(236, RCEPT, BODY, AS_OF)]), _retrieval(None), AS_OF)
    assert evidence.quotes == () and len(evidence.chunks) == 2
    assert EvidenceResponse(chunks=list(evidence.chunks), kg_paths=[]).quotes == []


# ---------- UI: 인용 구절 강조 ----------


def test_locate_quote_ignores_whitespace_like_quote_verification():
    body = "3. 정정사유 | 2026년 2분기\n연결재무제표기준영업(잠정)실적(공정공시) 내용 정정"
    start, end = locate_quote(body, QUOTE)
    assert body[start:end].replace("\n", " ") == QUOTE
    assert locate_quote(body, "없는 구절") is None


def test_highlight_marks_quote_inside_original_without_raw_newlines():
    excerpt, found = highlight_quote_html(BODY, QUOTE)
    assert found
    assert f'">{QUOTE}</mark>' in excerpt
    assert "3. 정정사유 | " in excerpt and "\n" not in excerpt


def test_quote_views_match_context_sentence_and_flag_missing_chunk():
    views = quote_views("context", QUOTE, [QuoteRef(**STORED)], [CHUNK])
    assert len(views) == 1 and views[0].found and views[0].doc_date == "2026-07-30"
    assert quote_views("context", "다른 문장", [QuoteRef(**STORED)], [CHUNK]) == ()
    no_chunk = quote_views("context", QUOTE, [QuoteRef(**STORED)], [])
    assert not no_chunk[0].found and no_chunk[0].doc_date is None


def test_sentence_evidence_shows_quote_with_date_and_dart_link_for_v2():
    draft = _draft("draft_v2", [SourcedLine(text=QUOTE, source_ids=[RCEPT])])
    items = build_sentence_evidences(draft, [CHUNK], (), [QuoteRef(**STORED)])
    context = next(i for i in items if i.label == "맥락 1")
    rendered = format_sentence_evidence_html(context)
    assert "인용 구절" in rendered and "<mark" in rendered and "2026-07-30" in rendered
    assert f"rcpNo={RCEPT}" in rendered
    key = next(i for i in items if i.label == "Key")
    assert key.quotes == () and key.quote_note == missing_quote_note("draft_v2", "key")
    assert "인용 구절 없음" in format_sentence_evidence_html(key)


def test_v1_draft_says_quotes_are_not_stored_and_signal_has_no_note():
    draft = _draft("draft_v1", [SourcedLine(text=QUOTE, source_ids=[RCEPT])])
    items = build_sentence_evidences(draft, [CHUNK], ())
    context = next(i for i in items if i.label == "맥락 1")
    assert "draft_v1 초안은 문장별 인용 구절을 저장하지 않습니다" in context.quote_note
    assert items[0].label == "Signal" and items[0].quote_note is None


# ---------- 저장된 Verifier 오류 ----------


def test_error_rows_show_rule_and_sentence_or_removed_line():
    report = VerifierReport(detected=5, corrected=2, attempts=3, final_status="warning", errors=[
        VerifierError(rule="number", field="signal", text="89,492십억원", detail="SQL 값과 다름"),
        VerifierError(rule="source", field="context", text="context[2]", detail="quote를 그대로 복사하라."),
    ])  # fmt: skip
    rows = verifier_error_rows(report, _draft("draft_v2", []).output)
    signal = "2Q26P 영업이익 89,492십억원."
    assert (rows[0].rule, rows[0].location, rows[0].sentence) == ("수치 불일치", "Signal", signal)
    assert rows[1].rule == "출처" and rows[1].location == "맥락 2번째 후보 문장"
    assert "삭제됨" in rows[1].sentence
    assert unsaved_error_note(report).startswith("앞선 시도에서 탐지된 오류 3건")


def test_unsaved_note_for_pass_after_regeneration_and_none_when_nothing_hidden():
    passed = VerifierReport(detected=1, corrected=1, attempts=2, final_status="pass", errors=[])
    assert verifier_error_rows(passed, _draft("draft_v2", []).output) == ()
    assert "1건" in unsaved_error_note(passed)
    clean = VerifierReport(detected=0, corrected=0, attempts=1, final_status="pass", errors=[])
    assert unsaved_error_note(clean) is None


def test_api_client_reads_quotes_and_tolerates_responses_without_them(monkeypatch):
    from ui import api_client

    payloads = [{"chunks": [], "kg_paths": [], "quotes": [STORED]}, {"chunks": [], "kg_paths": []}]

    class FakeResp:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    monkeypatch.setattr(api_client.requests, "request", lambda *a, **kw: FakeResp(payloads.pop(0)))
    client = api_client.FinGraphApiClient(base_url="http://localhost:8000")
    draft_id = UUID("570155c4-dd7a-4e62-9edd-92076e65be78")
    assert client.get_evidence(draft_id).quotes == (QuoteRef(**STORED),)
    assert client.get_evidence(draft_id).quotes == ()  # 구버전 API 응답(quotes 없음)
