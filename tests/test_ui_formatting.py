"""UI 포맷 헬퍼 및 FastAPI HTTP 클라이언트 단위 테스트."""

from dataclasses import fields
from datetime import date
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest
import requests

from api.mock_service import MockDraftService
from fingraph.schemas import DraftRequest, KGEdge, KGPath, RetrievedChunk, SourcedLine, VerifierError, VerifierReport
from ui import api_client
from ui.formatting import (
    TOOLTIP_HAS_SOURCE,
    ReportSections,
    SentenceEvidence,
    SourceSnippet,
    build_quarter_options,
    build_sentence_evidences,
    dart_viewer_url,
    extract_draft_metadata,
    format_chunk_card_html,
    format_kg_path_html,
    format_metadata_bar_html,
    format_sentence_evidence_html,
    format_source_badges_html,
    format_text_html,
    format_verifier_badge,
    highlight_numbers_html,
    is_mock_text,
    is_synthetic_source,
    resolve_review_copy_text,
    split_context_lines,
    split_report_sections,
    table_to_csv,
    table_to_tsv,
)

pytestmark = pytest.mark.unit


def test_split_report_sections_preserves_financial_table_verbatim():
    draft = MockDraftService().list_drafts()[0]

    sections = split_report_sections(draft.output_md)

    assert "### 분기 연결 실적 추이 (단위: 십억원)" in sections.table_md
    # 20261028800036 잠정 공시 기준 mock_response.json 수치 무변형 확인
    assert "| 매출액 | 24,449 | 79,319 | 104,615 | 31.9% | 327.9% |" in sections.table_md
    assert "| 영업이익 | 11,383 | 60,543 | 83,334 | 37.6% | 632.1% |" in sections.table_md
    assert "| 영업이익률 (%) | 46.6 | 76.3 | 79.7 | 3.3%p | 33.1%p |" in sections.table_md
    assert "| 지배순이익 | 12,595 | 93,820 | 39,534 | -57.9% | 213.9% |" in sections.table_md
    assert "자료: 전자공시(접수번호 20261028800036)" in sections.table_md
    assert "### 밸류체인 영향 및 주요 맥락" not in sections.table_md


def test_format_text_html_styles_mock_sentence_in_gray_and_keeps_normal_text():
    mock_line = "[MOCK] 컨콜·탐방 메모 근거 문장 자리."
    real_line = "3Q26P 영업이익은 83,334십억원으로 79.7%다."

    mock_html = format_text_html(mock_line)
    real_html = format_text_html(real_line)

    assert is_mock_text(mock_line) is True
    assert 'class="mock-text"' in mock_html
    assert "#6b7280" in mock_html
    assert is_mock_text(real_line) is False
    assert "mock-text" not in real_html
    assert real_html == real_line


def test_format_text_html_escapes_html_tags():
    escaped = format_text_html("[MOCK] <script>alert(1)</script>")

    assert "<script>" not in escaped
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in escaped


def test_format_verifier_badge_green_for_pass_and_yellow_with_reasons_for_warning():
    drafts = MockDraftService().list_drafts()
    pass_draft = next(d for d in drafts if d.verifier_report and d.verifier_report.final_status == "pass")
    warn_draft = next(d for d in drafts if d.verifier_report and d.verifier_report.final_status == "warning")

    pass_badge = format_verifier_badge(pass_draft.verifier_report)
    warn_badge = format_verifier_badge(warn_draft.verifier_report)
    none_badge = format_verifier_badge(None)

    assert pass_badge.status == "pass"
    assert pass_badge.regenerations == 0
    assert "badge-pass" in pass_badge.badge_html
    assert "#dcfce7" in pass_badge.badge_html
    assert pass_badge.reasons == ()

    assert warn_badge.status == "warning"
    assert warn_badge.regenerations == 2
    assert "badge-warning" in warn_badge.badge_html
    assert "#fef9c3" in warn_badge.badge_html
    assert len(warn_badge.reasons) == 1
    assert "banned_term" in warn_badge.reasons[0]
    assert "목표주가" in warn_badge.reasons[0]

    assert none_badge.status == "none"
    assert none_badge.regenerations == 0
    assert none_badge.label == "해당 없음"

    retried_pass = format_verifier_badge(
        VerifierReport(detected=1, corrected=1, attempts=2, final_status="pass", errors=[])
    )
    assert retried_pass.regenerations == 1
    assert "재생성 1회" in retried_pass.summary


def test_synthetic_source_gets_virtual_badge_and_disclosure_does_not():
    assert is_synthetic_source("SYN_memo_2026Q3.md") is True
    assert is_synthetic_source("20261028800036") is False

    syn_html = format_source_badges_html(["SYN_memo_2026Q3.md"])
    dart_html = format_source_badges_html(["20261028800036"])

    assert 'class="synthetic-badge"' in syn_html
    assert ">가상<" in syn_html
    assert "synthetic-badge" not in dart_html


def test_resolve_api_base_url_uses_env_or_default(monkeypatch):
    monkeypatch.delenv(api_client.API_BASE_URL_ENV, raising=False)
    assert api_client.resolve_api_base_url() == "http://localhost:8000"

    monkeypatch.setenv(api_client.API_BASE_URL_ENV, "http://127.0.0.1:9000/")
    assert api_client.resolve_api_base_url() == "http://127.0.0.1:9000"


def test_api_client_raises_connection_error_without_fallback_or_url_leak(monkeypatch):
    def fail_request(*args, **kwargs):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(api_client.requests, "request", fail_request)
    client = api_client.FinGraphApiClient(base_url="http://internal-api:8011")

    with pytest.raises(api_client.ApiConnectionError) as exc_info:
        client.list_drafts()

    assert "http://internal-api:8011" not in str(exc_info.value)
    assert "8011" not in str(exc_info.value)


def test_report_sections_omits_unused_warning_banner_field():
    field_names = {f.name for f in fields(ReportSections)}

    assert "warning_banner" not in field_names


def test_build_quarter_options_derives_recent_quarters_dynamically():
    drafts = MockDraftService().list_drafts()

    options = build_quarter_options(drafts, "memory", "005930", today=date(2027, 5, 10))
    matched_options = build_quarter_options(drafts, "memory", "000660", today=date(2027, 5, 10))

    assert options[:4] == [(2027, 2), (2027, 1), (2026, 4), (2026, 3)]
    assert (2026, 3) in matched_options
    assert matched_options[0] == (2026, 3)


def test_format_chunk_card_and_kg_path_include_virtual_badge_and_escape_html():
    chunk = RetrievedChunk(
        chunk_id=1,
        doc_id="SYN_memo_01.md",
        source_type="memo",
        doc_name="<b>탐방 메모</b>",
        doc_date=date(2026, 10, 20),
        corp_code="00164779",
        text="수요 확대 <script>x</script>",
        is_synthetic=True,
    )
    dart_chunk = chunk.model_copy(
        update={"chunk_id": 2, "doc_id": "20261028800036", "source_type": "dart", "is_synthetic": False}
    )
    path = KGPath(
        edges=(
            KGEdge(
                source="KR:000660",
                relation="SUPPLIES_TO",
                target="EXT:CUST_A",
                source_doc="SYN_memo_01.md",
                source_date=date(2026, 10, 20),
                evidence="HBM 공급",
                is_synthetic=True,
            ),
            KGEdge(
                source="EXT:CUST_A",
                relation="AFFECTS",
                target="KR:042700",
                source_doc="SYN_memo_01.md",
                source_date=date(2026, 10, 20),
                evidence="장비 수요",
                is_synthetic=False,
            ),
        )
    )
    compact_path = KGPath(
        edges=(
            KGEdge(
                source="EXT:SUPPLIER",
                relation="SUPPLIES_TO",
                target="KR:000660",
                source_doc="",
                source_date=date(2026, 10, 28),
                evidence="",
                is_synthetic=True,
            ),
            KGEdge(
                source="EXT:SUPPLIER",
                relation="AFFECTS",
                target="KR:042700",
                source_doc="",
                source_date=date(2026, 10, 28),
                evidence="",
                is_synthetic=True,
            ),
        )
    )
    real_path = KGPath(
        edges=(
            KGEdge(
                source="KR:000660",
                relation="SUPPLIES_TO",
                target="EXT:CUST_A",
                source_doc="20261028800036",
                source_date=date(2026, 10, 28),
                evidence="공시 근거",
                is_synthetic=False,
            ),
            KGEdge(
                source="EXT:CUST_A",
                relation="AFFECTS",
                target="KR:042700",
                source_doc="20261028800036",
                source_date=date(2026, 10, 28),
                evidence="공시 근거",
                is_synthetic=False,
            ),
        )
    )

    syn_html = format_chunk_card_html(chunk)
    dart_html = format_chunk_card_html(dart_chunk)
    kg_html = format_kg_path_html(path)
    compact_kg_html = format_kg_path_html(compact_path)
    real_kg_html = format_kg_path_html(real_path)

    assert "synthetic-badge" in syn_html
    assert "<script>" not in syn_html
    assert "&lt;b&gt;탐방 메모&lt;/b&gt;" in syn_html
    assert "synthetic-badge" not in dart_html
    assert "KR:000660 ─[SUPPLIES_TO]→ EXT:CUST_A ─[AFFECTS]→ KR:042700" in kg_html
    assert "synthetic-badge" in kg_html
    assert "EXT:SUPPLIER ─[SUPPLIES_TO]→ KR:000660 / EXT:SUPPLIER ─[AFFECTS]→ KR:042700" in compact_kg_html
    assert "synthetic-badge" in compact_kg_html
    assert ">가상<" in compact_kg_html
    assert "1-hop 근거" not in compact_kg_html
    assert "synthetic-badge" not in real_kg_html


def test_api_client_uses_live_timeout_and_access_code_header(monkeypatch):
    captured: list[dict] = []
    mock_draft = MockDraftService().list_drafts()[0].model_dump(mode="json")

    class FakeResp:
        status_code = 200

        def json(self):
            return mock_draft

    def fake_request(method, url, *, json=None, headers=None, timeout=None):
        captured.append({"method": method, "url": url, "headers": headers, "timeout": timeout})
        return FakeResp()

    monkeypatch.setattr(api_client.requests, "request", fake_request)
    client = api_client.FinGraphApiClient(base_url="http://localhost:8000")

    client.request_draft(
        DraftRequest(analyst_id="memory", stock_code="000660", fy=2026, q=3, mode="live"),
        access_code="my-code",
    )
    client.request_draft(DraftRequest(analyst_id="memory", stock_code="000660", fy=2026, q=3, mode="cached"))

    assert captured[0]["headers"] == {"X-Access-Code": "my-code"}
    assert captured[0]["timeout"] == api_client.LIVE_TIMEOUT_S
    assert captured[1]["headers"] is None
    assert captured[1]["timeout"] == api_client.DEFAULT_TIMEOUT_S


def test_api_client_get_evidence_parses_empty_and_populated_responses(monkeypatch):
    payload = {
        "chunks": [
            {
                "chunk_id": 7,
                "doc_id": "SYN_memo.md",
                "source_type": "memo",
                "doc_name": "메모",
                "doc_date": "2026-10-20",
                "corp_code": "00164779",
                "text": "근거 문장",
                "is_synthetic": True,
            }
        ],
        "kg_paths": [],
    }

    class FakeResp:
        status_code = 200

        def json(self):
            return payload

    monkeypatch.setattr(api_client.requests, "request", lambda *a, **kw: FakeResp())
    client = api_client.FinGraphApiClient(base_url="http://localhost:8000")

    evidence = client.get_evidence(UUID("00000000-0000-4000-8000-000000000001"))

    assert len(evidence.chunks) == 1
    assert evidence.chunks[0].is_synthetic is True
    assert evidence.kg_paths == ()


def test_resolve_active_live_draft_clears_when_switching_cached_scenario_in_same_quarter():
    from ui import app as ui_app

    drafts = MockDraftService().list_drafts()
    preset_a, preset_b = drafts[0], drafts[1]
    live_draft = preset_a.model_copy(update={"draft_id": UUID("99999999-9999-4999-8999-999999999999")})
    key_a = (preset_a.analyst_id, preset_a.stock_code, preset_a.fy, preset_a.q, preset_a.draft_id)
    key_b = (preset_b.analyst_id, preset_b.stock_code, preset_b.fy, preset_b.q, preset_b.draft_id)

    state: dict = {ui_app._LIVE_RESULT_KEY: (key_a, live_draft)}

    assert ui_app.resolve_active_live_draft(state, key_a) == live_draft
    # 같은 분기에서 다른 시나리오(preset_b)로 바꾸면 실시간 결과 우선 상태가 해제된다
    assert ui_app.resolve_active_live_draft(state, key_b) is None
    assert ui_app._LIVE_RESULT_KEY not in state
    # 다시 preset_a로 돌아와도 이미 해제되어 이전 캐시 시나리오가 보인다
    assert ui_app.resolve_active_live_draft(state, key_a) is None


def test_streamlit_switching_scenario_after_live_generation_shows_selected_cached_draft(monkeypatch):
    from streamlit.testing.v1 import AppTest

    drafts = MockDraftService().list_drafts()
    pass_draft, warn_draft = drafts[0], drafts[1]
    live_output = pass_draft.output.model_copy(update={"signal": "LIVE_SIGNAL_MARKER"})
    live_draft = pass_draft.model_copy(
        update={
            "draft_id": UUID("99999999-9999-4999-8999-999999999999"),
            "output": live_output,
            "output_md": pass_draft.output_md.replace(pass_draft.output.signal, "LIVE_SIGNAL_MARKER"),
        }
    )

    class FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def list_analysts(self):
            return (
                api_client.AnalystOption(
                    analyst_id="memory",
                    coverage=("000660",),
                    focus_kpis=("HBM",),
                    disclaimer="면책",
                ),
            )

        def list_drafts(self):
            return (pass_draft, warn_draft)

        def get_draft(self, draft_id: UUID):
            return pass_draft if draft_id == pass_draft.draft_id else warn_draft

        def request_draft(self, req: DraftRequest, access_code: str | None = None):
            assert req.mode == "live" and access_code == "pass-code"
            return live_draft

        def get_evidence(self, draft_id: UUID):
            return api_client.DraftEvidence()

    monkeypatch.setattr(api_client, "FinGraphApiClient", FakeClient)

    app_path = Path(__file__).resolve().parent.parent / "ui" / "app.py"
    at = AppTest.from_file(app_path, default_timeout=10).run()
    at.text_input[0].input("pass-code").run()
    at.button[0].click().run()
    assert any("LIVE_SIGNAL_MARKER" in m.value for m in at.markdown)

    # 같은 분기에서 #2 경고 시나리오로 변경하면 실시간 결과가 해제되고 #2 경고가 표시된다
    at.radio[0].set_value(1).run()
    assert not any("LIVE_SIGNAL_MARKER" in m.value for m in at.markdown)
    assert any("목표주가" in w.value for w in at.warning)


def test_extract_draft_metadata_detects_prelim_final_basis_unit_and_synthetic():
    draft = MockDraftService().list_drafts()[0]
    meta_default = extract_draft_metadata(draft)
    assert meta_default.filing_status == "잠정 (P)"
    assert meta_default.basis == "연결 (CFS)"
    assert meta_default.unit == "십억원"
    assert meta_default.as_of == "2026-10-28"
    assert meta_default.has_synthetic_memo is False
    assert meta_default.has_synthetic_estimate is False

    syn_chunk = RetrievedChunk(
        chunk_id=1,
        doc_id="SYN_001.md",
        source_type="memo",
        doc_name="가상 메모",
        doc_date=date(2026, 10, 20),
        corp_code="00164779",
        text="HBM 출하 확대",
        is_synthetic=True,
    )
    ofs_final_draft = draft.model_copy(
        update={
            "output_md": draft.output_md.replace("3Q26P", "3Q26").replace(
                "접수번호 20261028800036)", "접수번호 20261028800036, 별도 기준)"
            )
        }
    )
    meta_ofs = extract_draft_metadata(ofs_final_draft, chunks=[syn_chunk])
    assert meta_ofs.filing_status == "확정 (F)"
    assert meta_ofs.basis == "별도 (OFS)"
    assert meta_ofs.has_synthetic_memo is True
    assert meta_ofs.has_synthetic_estimate is False

    bar_html = format_metadata_bar_html(meta_ofs)
    assert "확정 (F)" in bar_html
    assert "별도 (OFS)" in bar_html
    assert "가상 메모 포함" in bar_html


def test_highlight_numbers_html_bolds_financial_numbers_only_and_escapes_html():
    text = "HBM4 3Q26 매출은 104,615십억원(+31.9%, +3.3%p) <script>x</script>"

    rendered = highlight_numbers_html(text)

    assert "<strong>104,615십억원</strong>" in rendered
    assert "<strong>+31.9%</strong>" in rendered
    assert "<strong>+3.3%p</strong>" in rendered
    assert "<strong>4</strong>" not in rendered
    assert "<strong>3Q26</strong>" not in rendered
    assert "<script>" not in rendered


def test_dart_viewer_url_validates_14_digit_rcept_no():
    assert dart_viewer_url("20261028800036") == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261028800036"
    assert dart_viewer_url("SYN_001.md") is None


def test_sentence_evidences_only_mark_number_match_when_verifier_passed_and_include_source_tooltip():
    draft = MockDraftService().list_drafts()[0]
    chunk = RetrievedChunk(
        chunk_id=10,
        doc_id="20261028800036",
        source_type="dart",
        doc_name="잠정실적 공시",
        doc_date=date(2026, 10, 28),
        corp_code="00164779",
        text="영업이익 83,334십억원으로 37.6% 증가",
        is_synthetic=False,
    )
    items = build_sentence_evidences(draft, chunks=[chunk])
    by_label = {item.label: item for item in items}

    # Signal: Verifier가 통과시킨 숫자 포함 → "수치 일치" + "출처 있음"
    signal_labels = [p.label for p in by_label["Signal"].statuses]
    assert "수치 일치" in signal_labels
    assert "출처 있음" in signal_labels
    source_pill = next(p for p in by_label["Signal"].statuses if p.label == "출처 있음")
    assert source_pill.tooltip == TOOLTIP_HAS_SOURCE
    assert "맞다는 뜻은 아닙니다" in source_pill.tooltip

    # Key: 숫자 없음 → "수치 일치" 미부착, "출처 있음" + "해석 검토 필요"
    key_labels = [p.label for p in by_label["Key"].statuses]
    assert "수치 일치" not in key_labels
    assert "출처 있음" in key_labels
    assert "해석 검토 필요" in key_labels

    # HTML에 스니펫 날짜·인용 숫자 굵게·DART 링크·툴팁 포함
    key_html = format_sentence_evidence_html(by_label["Key"])
    assert "2026-10-28" in key_html
    assert "<strong>83,334십억원</strong>" in key_html
    assert "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261028800036" in key_html
    assert 'title="' in key_html

    # Baseline(verifier_report=None) 및 Verifier 수치 오류 발생 시에는 "수치 일치"를 붙이지 않는다
    baseline_draft = draft.model_copy(update={"pipeline": "baseline", "verifier_report": None})
    baseline_signal = build_sentence_evidences(baseline_draft)[0]
    assert "수치 일치" not in [p.label for p in baseline_signal.statuses]

    err_report = VerifierReport(
        detected=1,
        corrected=0,
        attempts=3,
        final_status="warning",
        errors=[VerifierError(rule="number", field="signal", text="83,334십억원", detail="불일치")],
    )
    err_draft = draft.model_copy(update={"verifier_report": err_report})
    err_signal = build_sentence_evidences(err_draft)[0]
    assert "수치 일치" not in [p.label for p in err_signal.statuses]
    assert "수치 확인 필요" in [p.label for p in err_signal.statuses]


def test_table_to_tsv_and_csv_preserve_numbers_verbatim():
    draft = MockDraftService().list_drafts()[0]
    table_md = split_report_sections(draft.output_md).table_md

    tsv = table_to_tsv(table_md)
    csv_out = table_to_csv(table_md)

    assert "구분\t3Q25\t2Q26\t3Q26P\tQoQ\tYoY" in tsv
    assert "영업이익\t11,383\t60,543\t83,334\t37.6%\t632.1%" in tsv
    assert "영업이익률 (%)\t46.6\t76.3\t79.7\t3.3%p\t33.1%p" in tsv
    assert csv_out.startswith("\ufeff")
    assert '"11,383"' in csv_out
    assert '"83,334"' in csv_out


def test_resolve_review_copy_text_uses_edited_text_and_falls_back_to_original_when_empty():
    original = "# 원문 코멘트"

    text_empty, edited_empty = resolve_review_copy_text(original, "")
    text_blank, edited_blank = resolve_review_copy_text(original, "   \n ")
    text_edited, edited_flag = resolve_review_copy_text(original, "  검수자가 수정한 코멘트  ")

    assert (text_empty, edited_empty) == (original, False)
    assert (text_blank, edited_blank) == (original, False)
    assert (text_edited, edited_flag) == ("검수자가 수정한 코멘트", True)


def test_streamlit_review_ux_renders_metadata_exports_evidence_and_edited_copy(monkeypatch):
    from streamlit.testing.v1 import AppTest

    draft = MockDraftService().list_drafts()[0]
    chunk = RetrievedChunk(
        chunk_id=1,
        doc_id="20261028800036",
        source_type="dart",
        doc_name="잠정실적 공시",
        doc_date=date(2026, 10, 28),
        corp_code="00164779",
        text="영업이익 83,334십억원 기록",
        is_synthetic=False,
    )

    class FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def list_analysts(self):
            return (
                api_client.AnalystOption(
                    analyst_id="memory",
                    coverage=("000660",),
                    focus_kpis=("HBM",),
                    disclaimer="면책",
                ),
            )

        def list_drafts(self):
            return (draft,)

        def get_draft(self, draft_id: UUID):
            return draft

        def get_evidence(self, draft_id: UUID):
            return api_client.DraftEvidence(chunks=(chunk,), kg_paths=())

    monkeypatch.setattr(api_client, "FinGraphApiClient", FakeClient)

    app_path = Path(__file__).resolve().parent.parent / "ui" / "app.py"
    at = AppTest.from_file(app_path, default_timeout=10).run()

    assert len(at.exception) == 0
    assert any("draft-metadata-bar" in m.value and "잠정 (P)" in m.value for m in at.markdown)
    assert any("dart.fss.or.kr/dsaf001/main.do?rcpNo=20261028800036" in m.value for m in at.markdown)
    assert [t.label for t in at.tabs] == ["문장별 근거 (4)", "검색 청크 (1)", "KG 2-hop 경로 (0)"]
    assert any("83,334\t37.6%" in c.value for c in at.code)
    # 수정 전에는 생성 원문을 복사 대상으로 표시
    assert any(draft.output_md.strip() == c.value.strip() for c in at.code)

    # 검수자가 텍스트를 수정하면 원문이 아니라 수정본을 복사 대상으로 전환
    at.text_area[0].input("검수자가 직접 고친 최종 코멘트").run()
    assert any(c.value == "검수자가 직접 고친 최종 코멘트" for c in at.code)
    assert any("복사 대상: 검수자 수정본" in cap.value for cap in at.caption)


def test_metadata_bar_separates_synthetic_estimate_from_synthetic_memo(monkeypatch):
    # 추정치 비교를 켜면 "[가상 추정치]"가 화면에 나오므로 배지도 이를 알려야 한다(SPEC §10).
    monkeypatch.setenv("FINGRAPH_ESTIMATES_ENABLED", "true")
    draft = MockDraftService().list_drafts()[0]
    assert "[가상 추정치]" in draft.output_md

    meta = extract_draft_metadata(draft)
    assert meta.has_synthetic_memo is False
    assert meta.has_synthetic_estimate is True
    bar_html = format_metadata_bar_html(meta)
    assert "가상 메모 없음" in bar_html
    assert "가상 추정치 포함" in bar_html

    syn_chunk = RetrievedChunk(
        chunk_id=1,
        doc_id="SYN_001.md",
        source_type="memo",
        doc_name="가상 메모",
        doc_date=date(2026, 10, 20),
        corp_code="00164779",
        text="HBM 출하 확대",
        is_synthetic=True,
    )
    both_html = format_metadata_bar_html(extract_draft_metadata(draft, chunks=[syn_chunk]))
    assert "가상 메모 포함" in both_html
    assert "가상 추정치 포함" in both_html


def test_metadata_bar_has_no_estimate_badge_when_estimates_off(monkeypatch):
    monkeypatch.delenv("FINGRAPH_ESTIMATES_ENABLED", raising=False)
    meta = extract_draft_metadata(MockDraftService().list_drafts()[0])
    assert meta.has_synthetic_estimate is False
    assert "추정치" not in format_metadata_bar_html(meta)


BLANK_LINE_TEXT = "1문단 영업이익 1,234억원\n\n[링크](https://example.com) ![img](x.png)\r\n3문단"


def test_chunk_card_keeps_blank_lines_inside_html_block():
    # 빈 줄이 남으면 Streamlit 마크다운이 HTML 블록을 끊고 뒤 내용을 마크다운(링크·이미지)으로 해석한다.
    chunk = RetrievedChunk(
        chunk_id=1,
        doc_id="20261028800036",
        source_type="dart",
        doc_name="잠정실적",
        doc_date=date(2026, 10, 28),
        corp_code="00164779",
        text=BLANK_LINE_TEXT,
        is_synthetic=False,
    )
    rendered = format_chunk_card_html(chunk)
    assert "\n" not in rendered
    assert "1,234억원</strong><br><br>[링크]" in rendered
    assert "3문단" in rendered


def test_sentence_evidence_snippet_and_sentence_keep_blank_lines_inside_html_block():
    snippet = SourceSnippet(
        source_id="20261028800036",
        title="잠정실적",
        doc_date="2026-10-28",
        text=BLANK_LINE_TEXT,
        is_synthetic=False,
        dart_url=None,
    )
    item = SentenceEvidence(
        label="Signal",
        field="signal",
        text="영업이익 83,334십억원\n\n[가상 추정치] 당사 추정치 대비 영업이익 4.2% 상회.",
        statuses=(),
        snippets=(snippet,),
    )
    rendered = format_sentence_evidence_html(item)
    assert "\n" not in rendered
    assert rendered.count("<br><br>") == 2


# eval/results/fingraph_bedrock_draft_v2.jsonl의 실제 draft_v2 맥락 문장(Q19·Q14·Q04·Q16)
V2_TABLE_ROW = "매출액 | 당해실적 | 79,318,746 | 52,576,287 | 50.9 | - | 22,231,952 | 256.8 | -"
V2_TWO_BAR_ROW = "·당기실적('26.1Q) - 매출액(당해실적) - 영업이익(당해실적) | 133.00 133.00 57.20 57.20 | 133.87 133.87"
V2_NOTICE_ROW = (
    "정보제공대상자 | 국내외 기관투자자, 애널리스트, 언론기관, 일반투자자 등 정보제공(예정)일자 | "
    "본 공정공시후 수시 제공"
)
V2_PROSE = (
    "상기 내용 중 2026년 3분기 당해 및 누계실적은 외부감사인의 회계감사가 완료되지 않은 상태에서 작성된 자료이므로, "
    "그 내용 중 일부는 회계검토 과정에서 변경 가능함."
)


def test_split_context_lines_moves_disclosure_table_rows_out_of_body_in_order():
    lines = [SourcedLine(text=t, source_ids=["20260729800013"]) for t in
             (V2_TABLE_ROW, V2_PROSE, V2_TWO_BAR_ROW, V2_NOTICE_ROW)]  # fmt: skip
    prose, rows = split_context_lines(lines)
    assert [line.text for line in prose] == [V2_PROSE]
    assert [line.text for line in rows] == [V2_TABLE_ROW, V2_TWO_BAR_ROW, V2_NOTICE_ROW]


def test_draft_section_folds_table_rows_into_expander_and_says_so():
    from ui import app

    draft = MockDraftService().list_drafts()[0]
    context = [SourcedLine(text=V2_PROSE, source_ids=["20261029800087"]),
               SourcedLine(text=V2_TABLE_ROW, source_ids=["20260729800013"])]  # fmt: skip
    draft = draft.model_copy(update={"output": draft.output.model_copy(update={"context": context})})
    with patch.object(app, "st") as st:
        app._render_draft_section(draft)
    body = [c.args[0] for c in st.markdown.call_args_list]
    assert sum(V2_PROSE in b for b in body) == 1
    assert sum("79,318,746" in b for b in body) == 1  # 접기 영역 안에서 한 번만
    st.expander.assert_called_once_with("공시 원문 인용 (1줄)")
    assert any("맥락 1줄" in c.args[0] for c in st.caption.call_args_list)


def test_draft_section_has_no_expander_when_all_context_is_prose():
    from ui import app

    with patch.object(app, "st") as st:
        app._render_draft_section(MockDraftService().list_drafts()[0])
    st.expander.assert_not_called()
