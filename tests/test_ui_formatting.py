"""UI 포맷 헬퍼 및 FastAPI HTTP 클라이언트 단위 테스트."""

from dataclasses import fields
from datetime import date

import pytest
import requests

from api.mock_service import MockDraftService
from ui import api_client
from ui.formatting import (
    ReportSections,
    build_quarter_options,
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
    assert "badge-pass" in pass_badge.badge_html
    assert "#dcfce7" in pass_badge.badge_html
    assert pass_badge.reasons == ()

    assert warn_badge.status == "warning"
    assert "badge-warning" in warn_badge.badge_html
    assert "#fef9c3" in warn_badge.badge_html
    assert len(warn_badge.reasons) == 1
    assert "banned_term" in warn_badge.reasons[0]
    assert "목표주가" in warn_badge.reasons[0]

    assert none_badge.status == "none"
    assert none_badge.label == "해당 없음"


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
