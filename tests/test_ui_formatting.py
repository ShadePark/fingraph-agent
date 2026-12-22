"""UI 포맷 헬퍼 및 FastAPI HTTP 클라이언트 단위 테스트."""

from dataclasses import fields
from datetime import date
from pathlib import Path
from uuid import UUID

import pytest
import requests

from api.mock_service import MockDraftService
from fingraph.schemas import DraftRequest, KGEdge, KGPath, RetrievedChunk, VerifierReport
from ui import api_client
from ui.formatting import (
    ReportSections,
    build_quarter_options,
    format_chunk_card_html,
    format_kg_path_html,
    format_source_badges_html,
    format_text_html,
    format_verifier_badge,
    is_mock_text,
    is_synthetic_source,
    split_report_sections,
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
