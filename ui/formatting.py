"""Streamlit 화면용 순수 포맷·파싱 헬퍼.

수치를 계산하거나 변형하지 않고, 서버가 준 output_md와 VerifierReport를 그대로 표시용 구조로 정리한다.
"""

import html
from collections.abc import Sequence
from dataclasses import dataclass

from fingraph.schemas import VerifierReport

MOCK_MARKER = "[MOCK]"
SYNTHETIC_PREFIX = "SYN_"
SYNTHETIC_LABEL = "(가상)"
TABLE_HEADING = "### 분기 연결 실적 추이"
CONTEXT_HEADING = "### 밸류체인 영향 및 주요 맥락"
WARNING_PREFIX = "Verifier 경고"


@dataclass(frozen=True)
class ReportSections:
    """output_md에서 수치 변형 없이 분리한 섹션."""

    title: str
    disclaimer: str
    warning_banner: str | None
    table_md: str
    sources_line: str


@dataclass(frozen=True)
class VerifierBadge:
    """Verifier 상태 배지와 사유 목록."""

    status: str  # "pass" | "warning" | "none"
    label: str
    badge_html: str
    summary: str
    reasons: tuple[str, ...]


def is_mock_text(text: str) -> bool:
    return MOCK_MARKER in text


def format_text_html(text: str) -> str:
    """[MOCK]이 포함된 문장은 회색으로 표시하고, HTML 특수문자는 이스케이프한다."""
    escaped = html.escape(text)
    if is_mock_text(text):
        return f'<span class="mock-text" style="color: #6b7280;">{escaped}</span>'
    return escaped


def is_synthetic_source(source_id: str) -> bool:
    normalized = source_id.strip()
    return normalized.upper().startswith(SYNTHETIC_PREFIX) or SYNTHETIC_LABEL in normalized


def format_source_badges_html(source_ids: Sequence[str]) -> str:
    """출처 ID 배지를 만든다. 가상 메모 출처에는 '가상' 배지를 붙인다."""
    parts: list[str] = []
    for source_id in source_ids:
        escaped_id = html.escape(source_id)
        chip = (
            '<span class="source-chip" '
            'style="display:inline-block;padding:1px 6px;margin-left:4px;'
            'border-radius:4px;background:#f3f4f6;color:#374151;font-size:0.8em;">'
            f"{escaped_id}</span>"
        )
        parts.append(chip)
        if is_synthetic_source(source_id):
            parts.append(
                '<span class="synthetic-badge" '
                'style="display:inline-block;padding:1px 6px;margin-left:4px;'
                "border-radius:4px;background:#e0e7ff;color:#3730a3;"
                'font-size:0.8em;font-weight:600;">가상</span>'
            )
    return "".join(parts)


def split_report_sections(output_md: str) -> ReportSections:
    """output_md에서 제목·면책 문구·실적표·맥락 출처 줄을 원형 그대로 분리한다."""
    lines = output_md.splitlines()
    title = ""
    disclaimer = ""
    warning_banner: str | None = None

    for line in lines:
        stripped = line.strip()
        if not title and stripped.startswith("# "):
            title = stripped[2:].strip()
        elif stripped.startswith("> "):
            quote_body = stripped[2:].strip()
            if quote_body.startswith(WARNING_PREFIX) and warning_banner is None:
                warning_banner = quote_body
            elif not disclaimer:
                disclaimer = quote_body

    table_md = _extract_section(lines, TABLE_HEADING)
    context_md = _extract_section(lines, CONTEXT_HEADING)
    sources_line = _extract_sources_line(context_md)

    return ReportSections(
        title=title,
        disclaimer=disclaimer,
        warning_banner=warning_banner,
        table_md=table_md,
        sources_line=sources_line,
    )


def _extract_section(lines: list[str], heading_prefix: str) -> str:
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip().startswith(heading_prefix):
            start_idx = idx
            break
    if start_idx is None:
        return ""

    end_idx = len(lines)
    for idx in range(start_idx + 1, len(lines)):
        if lines[idx].strip().startswith("### "):
            end_idx = idx
            break

    return "\n".join(lines[start_idx:end_idx]).strip()


def _extract_sources_line(section_md: str) -> str:
    for line in section_md.splitlines():
        if line.strip().startswith("자료:"):
            return line.strip()
    return ""


def format_verifier_badge(report: VerifierReport | None) -> VerifierBadge:
    """VerifierReport를 통과(초록)/경고(노랑+사유)/해당 없음 배지로 변환한다."""
    if report is None:
        return VerifierBadge(
            status="none",
            label="해당 없음",
            badge_html=_pill_html("해당 없음", bg="#f3f4f6", fg="#374151", border="#d1d5db", css_class="badge-none"),
            summary="Verifier 미적용 (baseline)",
            reasons=(),
        )

    summary = f"시도 {report.attempts}회 · 탐지 {report.detected}건 · 보정 {report.corrected}건"
    reasons = tuple(f"[{err.rule} / {err.field}] '{err.text}' — {err.detail}" for err in report.errors)

    if report.final_status == "pass":
        return VerifierBadge(
            status="pass",
            label="통과",
            badge_html=_pill_html(
                "Verifier 통과",
                bg="#dcfce7",
                fg="#166534",
                border="#86efac",
                css_class="badge-pass",
            ),
            summary=summary,
            reasons=reasons,
        )

    return VerifierBadge(
        status="warning",
        label="경고",
        badge_html=_pill_html(
            "Verifier 경고",
            bg="#fef9c3",
            fg="#854d0e",
            border="#fde047",
            css_class="badge-warning",
        ),
        summary=summary,
        reasons=reasons,
    )


def _pill_html(text: str, *, bg: str, fg: str, border: str, css_class: str) -> str:
    escaped = html.escape(text)
    return (
        f'<span class="{css_class}" '
        f'style="display:inline-block;padding:4px 12px;border-radius:999px;'
        f"background-color:{bg};color:{fg};border:1px solid {border};"
        f'font-weight:700;font-size:0.95em;">{escaped}</span>'
    )
