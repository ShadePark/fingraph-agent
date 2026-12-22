"""Streamlit 화면용 순수 포맷·파싱 헬퍼.

수치를 계산하거나 변형하지 않고, 서버가 준 output_md·VerifierReport·근거(RetrievedChunk·KGPath)를
그대로 표시용 구조로 정리한다.
"""

import html
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from fingraph.schemas import DraftResponse, KGPath, RetrievedChunk, VerifierReport

MOCK_MARKER = "[MOCK]"
SYNTHETIC_PREFIX = "SYN_"
SYNTHETIC_LABEL = "(가상)"
TABLE_HEADING = "### 분기 연결 실적 추이"
CONTEXT_HEADING = "### 밸류체인 영향 및 주요 맥락"
WARNING_PREFIX = "Verifier 경고"
RECENT_QUARTER_COUNT = 4
MAX_ANALYST_EDIT_LENGTH = 2000
MAX_REGENERATIONS = 2

_SOURCE_TYPE_LABELS: dict[str, str] = {
    "dart": "공시",
    "concall": "컨콜",
    "memo": "메모",
}


@dataclass(frozen=True)
class ReportSections:
    """output_md에서 수치 변형 없이 분리한 섹션."""

    title: str
    disclaimer: str
    table_md: str
    sources_line: str


@dataclass(frozen=True)
class VerifierBadge:
    """Verifier 상태 배지, 재생성 횟수, 사유 목록."""

    status: str  # "pass" | "warning" | "none"
    label: str
    badge_html: str
    regenerations: int
    attempts: int
    detected: int
    corrected: int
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


def _synthetic_badge_html() -> str:
    return (
        '<span class="synthetic-badge" '
        'style="display:inline-block;padding:1px 6px;margin-left:4px;'
        "border-radius:4px;background:#e0e7ff;color:#3730a3;"
        'font-size:0.8em;font-weight:600;">가상</span>'
    )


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
            parts.append(_synthetic_badge_html())
    return "".join(parts)


def format_chunk_card_html(chunk: RetrievedChunk) -> str:
    """RetrievedChunk 1건을 HTML 카드 문자열로 정리한다(is_synthetic이면 '가상' 배지 포함)."""
    type_label = _SOURCE_TYPE_LABELS.get(chunk.source_type, chunk.source_type)
    title = html.escape(chunk.doc_name or chunk.doc_id)
    doc_id = html.escape(chunk.doc_id)
    doc_date = html.escape(chunk.doc_date.isoformat())
    body = html.escape(chunk.text) if chunk.text else '<span style="color:#6b7280;">(본문 미기재)</span>'
    syn_badge = _synthetic_badge_html() if (chunk.is_synthetic or is_synthetic_source(chunk.doc_id)) else ""
    return (
        '<div class="evidence-chunk-card" '
        'style="border:1px solid #e5e7eb;border-radius:8px;padding:10px 12px;margin-bottom:8px;">'
        f'<div style="font-weight:600;margin-bottom:4px;">'
        f'<span style="display:inline-block;padding:1px 6px;margin-right:6px;border-radius:4px;'
        f'background:#f3f4f6;color:#111827;font-size:0.8em;">{html.escape(type_label)}</span>'
        f"{title}{syn_badge}</div>"
        f'<div style="color:#6b7280;font-size:0.85em;margin-bottom:6px;">'
        f"문서 ID: {doc_id} · 기준일: {doc_date}</div>"
        f'<div style="font-size:0.92em;line-height:1.5;">{body}</div>'
        "</div>"
    )


def format_kg_path_html(path: KGPath) -> str:
    """KGPath 2-hop 경로 1건을 HTML 카드 문자열로 정리한다."""
    edge_a, edge_b = path.edges
    has_synthetic = (
        edge_a.is_synthetic
        or edge_b.is_synthetic
        or is_synthetic_source(edge_a.source_doc)
        or is_synthetic_source(edge_b.source_doc)
    )
    syn_badge = _synthetic_badge_html() if has_synthetic else ""
    if edge_a.target == edge_b.source:
        chain = (
            f"{html.escape(edge_a.source)} ─[{html.escape(edge_a.relation)}]→ "
            f"{html.escape(edge_a.target)} ─[{html.escape(edge_b.relation)}]→ "
            f"{html.escape(edge_b.target)}"
        )
    else:
        chain = (
            f"{html.escape(edge_a.source)} ─[{html.escape(edge_a.relation)}]→ {html.escape(edge_a.target)} / "
            f"{html.escape(edge_b.source)} ─[{html.escape(edge_b.relation)}]→ {html.escape(edge_b.target)}"
        )

    detail_parts: list[str] = []
    for hop, edge in ((1, edge_a), (2, edge_b)):
        if edge.evidence or edge.source_doc:
            ev = html.escape(edge.evidence or "미기재")
            meta_text = f"{edge.source_doc} ({edge.source_date.isoformat()})" if edge.source_doc else ""
            meta_html = (
                f' <span style="color:#6b7280;font-size:0.85em;">[{html.escape(meta_text)}]</span>' if meta_text else ""
            )
            detail_parts.append(f'<div style="font-size:0.9em;margin-top:4px;">{hop}-hop 근거: {ev}{meta_html}</div>')

    details_html = "".join(detail_parts)
    return (
        '<div class="evidence-kg-card" '
        'style="border:1px solid #e5e7eb;border-radius:8px;padding:10px 12px;margin-bottom:8px;">'
        f'<div style="font-weight:600;">{chain}{syn_badge}</div>'
        f"{details_html}"
        "</div>"
    )


def build_quarter_options(
    drafts: Sequence[DraftResponse],
    analyst_id: str,
    stock_code: str,
    *,
    today: date | None = None,
    recent_count: int = RECENT_QUARTER_COUNT,
) -> list[tuple[int, int]]:
    """보유 초안의 분기를 우선 두고, 최근 분기 목록은 기준 날짜에서 동적으로 계산한다."""
    matched = sorted(
        {(d.fy, d.q) for d in drafts if d.analyst_id == analyst_id and d.stock_code == stock_code},
        reverse=True,
    )
    ref = today or date.today()
    year = ref.year
    quarter = (ref.month - 1) // 3 + 1
    recent: list[tuple[int, int]] = []
    for _ in range(recent_count):
        recent.append((year, quarter))
        if quarter == 1:
            year -= 1
            quarter = 4
        else:
            quarter -= 1

    return list(dict.fromkeys([*matched, *recent]))


def split_report_sections(output_md: str) -> ReportSections:
    """output_md에서 제목·면책 문구·실적표·맥락 출처 줄을 원형 그대로 분리한다."""
    lines = output_md.splitlines()
    title = ""
    disclaimer = ""

    for line in lines:
        stripped = line.strip()
        if not title and stripped.startswith("# "):
            title = stripped[2:].strip()
        elif not disclaimer and stripped.startswith("> "):
            quote_body = stripped[2:].strip()
            if not quote_body.startswith(WARNING_PREFIX):
                disclaimer = quote_body

    table_md = _extract_section(lines, TABLE_HEADING)
    context_md = _extract_section(lines, CONTEXT_HEADING)
    sources_line = _extract_sources_line(context_md)

    return ReportSections(
        title=title,
        disclaimer=disclaimer,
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
    """VerifierReport를 통과(초록)/경고(노랑+사유)/해당 없음 배지와 재생성 횟수로 변환한다."""
    if report is None:
        return VerifierBadge(
            status="none",
            label="해당 없음",
            badge_html=_pill_html("해당 없음", bg="#f3f4f6", fg="#374151", border="#d1d5db", css_class="badge-none"),
            regenerations=0,
            attempts=0,
            detected=0,
            corrected=0,
            summary="Verifier 미적용 (baseline)",
            reasons=(),
        )

    regenerations = max(0, report.attempts - 1)
    summary = (
        f"재생성 {regenerations}회 (총 시도 {report.attempts}회) · 탐지 {report.detected}건 · 보정 {report.corrected}건"
    )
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
            regenerations=regenerations,
            attempts=report.attempts,
            detected=report.detected,
            corrected=report.corrected,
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
        regenerations=regenerations,
        attempts=report.attempts,
        detected=report.detected,
        corrected=report.corrected,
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
