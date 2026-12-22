"""Streamlit 화면용 순수 포맷·파싱 헬퍼.

수치를 계산하거나 변형하지 않고, 서버가 준 output_md·VerifierReport·근거(RetrievedChunk·KGPath)를
그대로 표시용 구조로 정리한다.
"""

import csv
import html
import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from fingraph.schemas import DraftResponse, KGPath, RetrievedChunk, SourcedLine, VerifierReport
from fingraph.verify.numbers import extract_numbers
from ui.quotes import QuoteRef, QuoteView, missing_quote_note, quote_views

MOCK_MARKER = "[MOCK]"
SYNTHETIC_PREFIX = "SYN_"
SYNTHETIC_LABEL = "(가상)"
SYNTHETIC_ESTIMATE_LABEL = "가상 추정치"
TABLE_ROW_MIN_CELLS = 3  # 칸 3개 이상(구분자 2개 이상)이면 문장이 아니라 공시 표의 행
TABLE_HEADING = "### 분기 연결 실적 추이"
CONTEXT_HEADING = "### 밸류체인 영향 및 주요 맥락"
WARNING_PREFIX = "Verifier 경고"
RECENT_QUARTER_COUNT = 4
MAX_ANALYST_EDIT_LENGTH = 2000
MAX_REGENERATIONS = 2
DART_VIEWER_BASE_URL = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="

_RCEPT_NO_EXACT = re.compile(r"^\d{14}$")
_RCEPT_NO_FIND = re.compile(r"\b(\d{14})\b")
_NEWLINE_RE = re.compile(r"\r?\n")
_UNIT_RE = re.compile(r"\(단위:\s*([^)]+)\)")
_TABLE_SEP_RE = re.compile(r"^[\s|:\-]+$")

_SOURCE_TYPE_LABELS: dict[str, str] = {
    "dart": "공시",
    "concall": "컨콜",
    "memo": "메모",
    "ir": "IR",
}

TOOLTIP_NUMBER_MATCH = (
    "Verifier가 SQL 원천값·주입 청크와 대조해 통과시킨 재무 숫자가 포함된 문장입니다."
    " 지표명이나 증감 방향 해석은 별도로 확인해야 합니다."
)
TOOLTIP_NUMBER_WARN = "Verifier 수치·전환 대조에서 오류가 남아 있어 원천 수치 확인이 필요합니다."
TOOLTIP_HAS_SOURCE = "출처 ID가 확인되었다는 뜻이며, 문장의 내용이나 해석이 맞다는 뜻은 아닙니다."
TOOLTIP_SOURCE_WARN = "Verifier 출처 검증에서 누락 또는 미주입 ID 경고가 발생했습니다."
TOOLTIP_REVIEW_INTERPRETATION = (
    "Verifier는 수치와 출처 ID만 대조하며, 인과관계·지표명·증감 방향 해석은 검수자가 직접 확인해야 합니다."
)


@dataclass(frozen=True)
class ReportSections:
    """output_md에서 수치 변형 없이 분리한 섹션."""

    title: str
    disclaimer: str
    table_md: str
    sources_line: str


@dataclass(frozen=True)
class DraftMetadata:
    """화면 상단에 표시할 초안 메타 배지 정보."""

    filing_status: str  # "잠정 (P)" | "확정 (F)" | "미기재"
    basis: str  # "연결 (CFS)" | "별도 (OFS)" | "미기재"
    unit: str  # 예: "십억원" | "미기재"
    as_of: str
    has_synthetic_memo: bool
    has_synthetic_estimate: bool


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


@dataclass(frozen=True)
class StatusPill:
    """문장별 검토 상태 배지(툴팁 포함)."""

    label: str
    tooltip: str
    css_class: str
    bg: str
    fg: str
    border: str


@dataclass(frozen=True)
class SourceSnippet:
    """문장에 연결된 출처 스니펫(날짜·가상 여부·DART 원문 링크)."""

    source_id: str
    title: str
    doc_date: str | None
    text: str
    is_synthetic: bool
    dart_url: str | None


@dataclass(frozen=True)
class SentenceEvidence:
    """초안 문장 1건의 검토 상태 배지와 연결 출처 스니펫."""

    label: str
    field: str
    text: str
    statuses: tuple[StatusPill, ...]
    snippets: tuple[SourceSnippet, ...]
    quotes: tuple[QuoteView, ...] = ()  # draft_v2 인용 구절. 있으면 문서 단위 스니펫 대신 보인다
    quote_note: str | None = None  # Key·맥락에 인용 구절이 없을 때 안내


def is_mock_text(text: str) -> bool:
    return MOCK_MARKER in text


def format_text_html(text: str) -> str:
    """[MOCK]이 포함된 문장은 회색으로 표시하고, HTML 특수문자는 이스케이프한다."""
    escaped = html.escape(text)
    if is_mock_text(text):
        return f'<span class="mock-text" style="color: #6b7280;">{escaped}</span>'
    return escaped


def is_table_row_text(text: str) -> bool:
    """공시 표의 행을 그대로 옮긴 문장인지. 셀 구분자 '|'로 나뉜 칸이 TABLE_ROW_MIN_CELLS개 이상이면 표 행으로 본다."""
    return len(text.split("|")) >= TABLE_ROW_MIN_CELLS


def split_context_lines(lines: Sequence[SourcedLine]) -> tuple[list[SourcedLine], list[SourcedLine]]:
    """맥락 줄을 (본문에 둘 문장, 접기 영역에 둘 공시 표 행)으로 나눈다. 순서는 유지한다."""
    prose = [line for line in lines if not is_table_row_text(line.text)]
    rows = [line for line in lines if is_table_row_text(line.text)]
    return prose, rows


def is_synthetic_source(source_id: str) -> bool:
    normalized = source_id.strip()
    return normalized.upper().startswith(SYNTHETIC_PREFIX) or SYNTHETIC_LABEL in normalized


def dart_viewer_url(rcept_no: str) -> str | None:
    """14자리 공시 접수번호이면 DART 원문 뷰어 URL을 돌려준다."""
    cleaned = rcept_no.strip()
    if _RCEPT_NO_EXACT.match(cleaned):
        return f"{DART_VIEWER_BASE_URL}{cleaned}"
    return None


def extract_rcept_nos(text: str) -> tuple[str, ...]:
    """문자열에서 14자리 공시 접수번호를 등장 순서대로 중복 없이 추출한다."""
    return tuple(dict.fromkeys(_RCEPT_NO_FIND.findall(text)))


def highlight_numbers_html(text: str) -> str:
    """HTML 이스케이프 후 Verifier가 추출하는 재무 숫자만 <strong>으로 강조한다."""
    extracted = extract_numbers(text)
    if not extracted:
        return html.escape(text)

    spans: list[tuple[int, int]] = []
    cursor = 0
    for item in extracted:
        pos = text.find(item.text, cursor)
        if pos == -1:
            pos = text.find(item.text)
        if pos == -1:
            continue
        end = pos + len(item.text)
        if spans and pos < spans[-1][1]:
            continue
        spans.append((pos, end))
        cursor = end

    if not spans:
        return html.escape(text)

    parts: list[str] = []
    prev = 0
    for start, end in spans:
        if start > prev:
            parts.append(html.escape(text[prev:start]))
        parts.append(f"<strong>{html.escape(text[start:end])}</strong>")
        prev = end
    if prev < len(text):
        parts.append(html.escape(text[prev:]))
    return "".join(parts)


def _html_block_text(text: str) -> str:
    """숫자를 강조하고 줄바꿈을 <br>로 바꾼다. 빈 줄이 남으면 Streamlit 마크다운이 HTML 블록을 끊는다."""
    return _NEWLINE_RE.sub("<br>", highlight_numbers_html(text))


def _synthetic_badge_html() -> str:
    return (
        '<span class="synthetic-badge" '
        'style="display:inline-block;padding:1px 6px;margin-left:4px;'
        "border-radius:4px;background:#e0e7ff;color:#3730a3;"
        'font-size:0.8em;font-weight:600;">가상</span>'
    )


def _dart_link_html(rcept_no: str) -> str:
    url = dart_viewer_url(rcept_no)
    if url is None:
        return ""
    safe_url = html.escape(url, quote=True)
    return (
        f' <a class="dart-link" href="{safe_url}" target="_blank" rel="noopener noreferrer" '
        'style="font-size:0.82em;color:#1d4ed8;text-decoration:underline;margin-left:4px;">DART 원문</a>'
    )


def format_source_badges_html(source_ids: Sequence[str]) -> str:
    """출처 ID 배지를 만든다. 가상 메모 출처에는 '가상' 배지, 14자리 공시에는 DART 링크를 붙인다."""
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
        parts.append(_dart_link_html(source_id))
    return "".join(parts)


def extract_draft_metadata(
    draft: DraftResponse,
    chunks: Sequence[RetrievedChunk] = (),
    kg_paths: Sequence[KGPath] = (),
) -> DraftMetadata:
    """output_md·as_of·근거에서 상단 메타 배지 정보(잠정/확정, 기준, 단위, 기준일, 가상 포함)를 추출한다."""
    sections = split_report_sections(draft.output_md)
    q_short = f"{draft.q}Q{draft.fy % 100:02d}"
    header_scope = f"{sections.title}\n{sections.table_md}"
    if f"{q_short}P" in header_scope:
        filing_status = "잠정 (P)"
    elif q_short in header_scope:
        filing_status = "확정 (F)"
    else:
        filing_status = "미기재"

    if "별도 기준" in sections.table_md:
        basis = "별도 (OFS)"
    elif "연결" in sections.table_md:
        basis = "연결 (CFS)"
    else:
        basis = "미기재"

    unit_match = _UNIT_RE.search(sections.table_md)
    unit = unit_match.group(1).strip() if unit_match else "미기재"

    has_synthetic_memo = (
        any(c.is_synthetic or is_synthetic_source(c.doc_id) for c in chunks)
        or any(e.is_synthetic or is_synthetic_source(e.source_doc) for p in kg_paths for e in p.edges)
        or any(is_synthetic_source(sid) for sid in draft.output.key_source_ids)
        or any(is_synthetic_source(sid) for line in draft.output.context for sid in line.source_ids)
        or "(가상)" in draft.output_md
        or "(가상," in draft.output_md
    )
    # 추정치 비교를 켜면 Signal 요약("[가상 추정치] ...")과 면책 문구에 이 표시가 남는다.
    has_synthetic_estimate = SYNTHETIC_ESTIMATE_LABEL in draft.output_md

    return DraftMetadata(
        filing_status=filing_status,
        basis=basis,
        unit=unit,
        as_of=draft.as_of.isoformat(),
        has_synthetic_memo=has_synthetic_memo,
        has_synthetic_estimate=has_synthetic_estimate,
    )


def format_metadata_bar_html(meta: DraftMetadata) -> str:
    """화면 상단 메타 배지(가상 추정치가 있으면 6개)를 HTML 문자열로 렌더링한다."""
    syn_text = "가상 메모 포함" if meta.has_synthetic_memo else "가상 메모 없음"
    syn_bg, syn_fg, syn_border = (
        ("#e0e7ff", "#3730a3", "#a5b4fc") if meta.has_synthetic_memo else ("#f3f4f6", "#374151", "#d1d5db")
    )
    pills = [
        _meta_pill("구분", meta.filing_status, bg="#eff6ff", fg="#1e40af", border="#bfdbfe", css_class="meta-status"),
        _meta_pill("기준", meta.basis, bg="#f3f4f6", fg="#1f2937", border="#d1d5db", css_class="meta-basis"),
        _meta_pill("단위", meta.unit, bg="#f3f4f6", fg="#1f2937", border="#d1d5db", css_class="meta-unit"),
        _meta_pill("기준일", meta.as_of, bg="#f3f4f6", fg="#1f2937", border="#d1d5db", css_class="meta-as-of"),
        _meta_pill("출처", syn_text, bg=syn_bg, fg=syn_fg, border=syn_border, css_class="meta-synthetic"),
    ]
    if meta.has_synthetic_estimate:
        pills.append(
            _meta_pill(
                "추정치",
                f"{SYNTHETIC_ESTIMATE_LABEL} 포함",
                bg="#e0e7ff",
                fg="#3730a3",
                border="#a5b4fc",
                css_class="meta-synthetic-estimate",
            )
        )
    return (
        '<div class="draft-metadata-bar" '
        'style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:4px 0 10px 0;">'
        + "".join(pills)
        + "</div>"
    )


def _meta_pill(label: str, value: str, *, bg: str, fg: str, border: str, css_class: str) -> str:
    return (
        f'<span class="{css_class}" '
        f'style="display:inline-block;padding:3px 10px;border-radius:999px;'
        f"background-color:{bg};color:{fg};border:1px solid {border};"
        f'font-size:0.85em;">'
        f"<strong>{html.escape(label)}:</strong> {html.escape(value)}</span>"
    )


def _status_pill_html(pill: StatusPill) -> str:
    return (
        f'<span class="{pill.css_class}" title="{html.escape(pill.tooltip, quote=True)}" '
        f'style="display:inline-block;padding:2px 8px;margin-right:6px;border-radius:999px;'
        f"background-color:{pill.bg};color:{pill.fg};border:1px solid {pill.border};"
        f'font-size:0.78em;font-weight:600;cursor:help;">{html.escape(pill.label)}</span>'
    )


def _sentence_statuses(
    *,
    field: str,
    text: str,
    has_source: bool,
    report: VerifierReport | None,
) -> tuple[StatusPill, ...]:
    """Verifier 결과에 근거해서만 '수치 일치'를 붙이고, '출처 있음'·'해석 검토 필요'를 구분한다."""
    pills: list[StatusPill] = []
    has_numbers = bool(extract_numbers(text))

    if report is not None and has_numbers:
        num_errors = [e for e in report.errors if e.field == field and e.rule in ("number", "transition")]
        if not num_errors:
            pills.append(
                StatusPill(
                    label="수치 일치",
                    tooltip=TOOLTIP_NUMBER_MATCH,
                    css_class="status-number-match",
                    bg="#dcfce7",
                    fg="#166534",
                    border="#86efac",
                )
            )
        else:
            pills.append(
                StatusPill(
                    label="수치 확인 필요",
                    tooltip=TOOLTIP_NUMBER_WARN,
                    css_class="status-number-warn",
                    bg="#fef9c3",
                    fg="#854d0e",
                    border="#fde047",
                )
            )

    source_errors = [
        e for e in (report.errors if report is not None else []) if e.field == field and e.rule == "source"
    ]
    if has_source and not source_errors:
        pills.append(
            StatusPill(
                label="출처 있음",
                tooltip=TOOLTIP_HAS_SOURCE,
                css_class="status-has-source",
                bg="#dbeafe",
                fg="#1e40af",
                border="#93c5fd",
            )
        )
    elif source_errors:
        pills.append(
            StatusPill(
                label="출처 확인 필요",
                tooltip=TOOLTIP_SOURCE_WARN,
                css_class="status-source-warn",
                bg="#fef9c3",
                fg="#854d0e",
                border="#fde047",
            )
        )

    if field in ("key", "step", "context") or report is None:
        pills.append(
            StatusPill(
                label="해석 검토 필요",
                tooltip=TOOLTIP_REVIEW_INTERPRETATION,
                css_class="status-review-needed",
                bg="#ffedd5",
                fg="#9a3412",
                border="#fdba74",
            )
        )

    return tuple(pills)


def _snippets_for_source_ids(
    source_ids: Sequence[str],
    chunks_by_doc: dict[str, list[RetrievedChunk]],
) -> tuple[SourceSnippet, ...]:
    snippets: list[SourceSnippet] = []
    for sid in dict.fromkeys(source_ids):
        matched_chunks = chunks_by_doc.get(sid)
        if matched_chunks:
            for chunk in matched_chunks:
                snippets.append(
                    SourceSnippet(
                        source_id=chunk.doc_id,
                        title=chunk.doc_name or chunk.doc_id,
                        doc_date=chunk.doc_date.isoformat(),
                        text=chunk.text,
                        is_synthetic=chunk.is_synthetic or is_synthetic_source(chunk.doc_id),
                        dart_url=dart_viewer_url(chunk.doc_id),
                    )
                )
        else:
            snippets.append(
                SourceSnippet(
                    source_id=sid,
                    title=sid,
                    doc_date=None,
                    text="연결된 원문 스니펫 없음",
                    is_synthetic=is_synthetic_source(sid),
                    dart_url=dart_viewer_url(sid),
                )
            )
    return tuple(snippets)


def build_sentence_evidences(
    draft: DraftResponse,
    chunks: Sequence[RetrievedChunk] = (),
    kg_paths: Sequence[KGPath] = (),
    quotes: Sequence[QuoteRef] = (),
) -> tuple[SentenceEvidence, ...]:
    """Signal·Key·Step·Context 문장별 검토 상태 배지와 출처 스니펫(draft_v2는 인용 구절)을 구성한다."""

    def quote_fields(field: str, text: str) -> dict:
        views = quote_views(field, text, quotes, chunks)
        return {"quotes": views, "quote_note": None if views else missing_quote_note(draft.prompt_version, field)}

    chunks_by_doc: dict[str, list[RetrievedChunk]] = {}
    for chunk in chunks:
        chunks_by_doc.setdefault(chunk.doc_id, []).append(chunk)

    sections = split_report_sections(draft.output_md)
    table_rcepts = extract_rcept_nos(sections.table_md)
    report = draft.verifier_report
    results: list[SentenceEvidence] = []

    signal_snippets = tuple(
        SourceSnippet(
            source_id=rcept,
            title=f"전자공시 (접수번호 {rcept})",
            doc_date=draft.as_of.isoformat(),
            text="실적표 원천 공시 수치와 대조 대상입니다.",
            is_synthetic=False,
            dart_url=dart_viewer_url(rcept),
        )
        for rcept in table_rcepts
    )
    results.append(
        SentenceEvidence(
            label="Signal",
            field="signal",
            text=draft.output.signal,
            statuses=_sentence_statuses(
                field="signal",
                text=draft.output.signal,
                has_source=bool(signal_snippets),
                report=report,
            ),
            snippets=signal_snippets,
        )
    )

    key_snippets = _snippets_for_source_ids(draft.output.key_source_ids, chunks_by_doc)
    results.append(
        SentenceEvidence(
            label="Key",
            field="key",
            text=draft.output.key,
            statuses=_sentence_statuses(
                field="key",
                text=draft.output.key,
                has_source=bool(draft.output.key_source_ids),
                report=report,
            ),
            snippets=key_snippets,
            **quote_fields("key", draft.output.key),
        )
    )

    step_snippets = tuple(
        SourceSnippet(
            source_id=edge.source_doc or f"{edge.source}-{edge.relation}-{edge.target}",
            title=f"{edge.source} ─[{edge.relation}]→ {edge.target}",
            doc_date=edge.source_date.isoformat(),
            text=edge.evidence or "연결된 KG 관계 근거",
            is_synthetic=edge.is_synthetic or is_synthetic_source(edge.source_doc),
            dart_url=dart_viewer_url(edge.source_doc),
        )
        for path in kg_paths
        for edge in path.edges
    )
    results.append(
        SentenceEvidence(
            label="Step",
            field="step",
            text=draft.output.step,
            statuses=_sentence_statuses(
                field="step",
                text=draft.output.step,
                has_source=bool(step_snippets),
                report=report,
            ),
            snippets=step_snippets,
        )
    )

    for idx, line in enumerate(draft.output.context, start=1):
        ctx_snippets = _snippets_for_source_ids(line.source_ids, chunks_by_doc)
        results.append(
            SentenceEvidence(
                label=f"맥락 {idx}",
                field="context",
                text=line.text,
                statuses=_sentence_statuses(
                    field="context",
                    text=line.text,
                    has_source=bool(line.source_ids),
                    report=report,
                ),
                snippets=ctx_snippets,
                **quote_fields("context", line.text),
            )
        )

    return tuple(results)


def format_sentence_evidence_html(item: SentenceEvidence) -> str:
    """문장별 검토 상태 배지(툴팁 포함)와 출처 스니펫(날짜·가상 배지·숫자 굵게·DART 링크)을 HTML로 렌더링한다."""
    badges_html = "".join(_status_pill_html(pill) for pill in item.statuses)
    sentence_html = (
        f'<span class="mock-text" style="color:#6b7280;">{_NEWLINE_RE.sub("<br>", html.escape(item.text))}</span>'
        if is_mock_text(item.text)
        else _html_block_text(item.text)
    )

    snippet_blocks: list[str] = []
    for snip in item.snippets:
        syn_badge = _synthetic_badge_html() if snip.is_synthetic else ""
        date_text = f" · {html.escape(snip.doc_date)}" if snip.doc_date else ""
        dart_html = _dart_link_html(snip.source_id)
        body_html = _html_block_text(snip.text)
        snippet_blocks.append(
            '<div class="sentence-snippet" '
            'style="margin-top:6px;padding:8px 10px;border-left:3px solid #cbd5e1;'
            'background:#f8fafc;border-radius:4px;">'
            f'<div style="font-size:0.84em;color:#475569;margin-bottom:3px;">'
            f"<strong>{html.escape(snip.title)}</strong>{date_text}{syn_badge}{dart_html}</div>"
            f'<div style="font-size:0.88em;line-height:1.45;color:#1f2937;">{body_html}</div>'
            "</div>"
        )

    snippets_html = (
        "".join(snippet_blocks)
        if snippet_blocks
        else '<div style="margin-top:6px;font-size:0.85em;color:#6b7280;">연결된 출처 스니펫이 없습니다.</div>'
    )
    if item.quotes:
        snippets_html = "".join(_quote_block_html(view) for view in item.quotes)
    elif item.quote_note:
        snippets_html = (
            f'<div class="quote-note" style="margin-top:6px;font-size:0.85em;color:#92400e;">'
            f"{html.escape(item.quote_note)}</div>{snippets_html}"
        )
    return (
        '<div class="sentence-evidence-card" '
        'style="border:1px solid #e5e7eb;border-radius:8px;padding:10px 12px;margin-bottom:10px;">'
        f'<div style="margin-bottom:6px;"><strong>{html.escape(item.label)}</strong> {badges_html}</div>'
        f'<div style="font-size:0.94em;line-height:1.5;">{sentence_html}</div>'
        f"{snippets_html}"
        "</div>"
    )


def _quote_block_html(view: QuoteView) -> str:
    """인용 구절 1건: 문서명·날짜·가상 배지·DART 링크와, 원문 안에서 강조한 구절."""
    syn_badge = _synthetic_badge_html() if view.is_synthetic else ""
    date_text = f" · {html.escape(view.doc_date)}" if view.doc_date else ""
    not_found = (
        ""
        if view.found
        else '<div style="font-size:0.82em;color:#92400e;">원문에서 구절 위치를 찾지 못해 구절만 표시합니다.</div>'
    )
    return (
        '<div class="quote-evidence" style="margin-top:6px;padding:8px 10px;border-left:3px solid #f59e0b;'
        'background:#fffbeb;border-radius:4px;">'
        f'<div style="font-size:0.84em;color:#475569;margin-bottom:3px;"><strong>인용 구절</strong> · '
        f"{html.escape(view.title)}{date_text} · chunk {view.chunk_id}{syn_badge}{_dart_link_html(view.doc_id)}</div>"
        f'<div style="font-size:0.88em;line-height:1.5;color:#1f2937;">{view.excerpt_html}</div>{not_found}'
        "</div>"
    )


def format_chunk_card_html(chunk: RetrievedChunk) -> str:
    """RetrievedChunk 1건을 HTML 카드 문자열로 정리한다(is_synthetic이면 '가상' 배지, 인용 숫자 굵게, DART 링크)."""
    type_label = _SOURCE_TYPE_LABELS.get(chunk.source_type, chunk.source_type)
    title = html.escape(chunk.doc_name or chunk.doc_id)
    doc_id = html.escape(chunk.doc_id)
    doc_date = html.escape(chunk.doc_date.isoformat())
    body = _html_block_text(chunk.text) if chunk.text else '<span style="color:#6b7280;">(본문 미기재)</span>'
    syn_badge = _synthetic_badge_html() if (chunk.is_synthetic or is_synthetic_source(chunk.doc_id)) else ""
    dart_html = _dart_link_html(chunk.doc_id)
    return (
        '<div class="evidence-chunk-card" '
        'style="border:1px solid #e5e7eb;border-radius:8px;padding:10px 12px;margin-bottom:8px;">'
        f'<div style="font-weight:600;margin-bottom:4px;">'
        f'<span style="display:inline-block;padding:1px 6px;margin-right:6px;border-radius:4px;'
        f'background:#f3f4f6;color:#111827;font-size:0.8em;">{html.escape(type_label)}</span>'
        f"{title}{syn_badge}{dart_html}</div>"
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
            ev = _html_block_text(edge.evidence) if edge.evidence else "미기재"
            meta_text = f"{edge.source_doc} ({edge.source_date.isoformat()})" if edge.source_doc else ""
            meta_html = (
                f' <span style="color:#6b7280;font-size:0.85em;">[{html.escape(meta_text)}]</span>' if meta_text else ""
            )
            dart_html = _dart_link_html(edge.source_doc)
            detail_parts.append(
                f'<div style="font-size:0.9em;margin-top:4px;">{hop}-hop 근거: {ev}{meta_html}{dart_html}</div>'
            )

    details_html = "".join(detail_parts)
    return (
        '<div class="evidence-kg-card" '
        'style="border:1px solid #e5e7eb;border-radius:8px;padding:10px 12px;margin-bottom:8px;">'
        f'<div style="font-weight:600;">{chain}{syn_badge}</div>'
        f"{details_html}"
        "</div>"
    )


def parse_markdown_table(table_md: str) -> tuple[tuple[str, ...], ...]:
    """마크다운 실적표의 셀 문자열을 수치 변형 없이 그대로 2차원 튜플로 파싱한다."""
    rows: list[tuple[str, ...]] = []
    for raw_line in table_md.splitlines():
        line = raw_line.strip()
        if not line.startswith("|") or not line.endswith("|"):
            continue
        if _TABLE_SEP_RE.match(line):
            continue
        cells = tuple(cell.strip() for cell in line[1:-1].split("|"))
        if cells:
            rows.append(cells)
    return tuple(rows)


def table_to_tsv(table_md: str) -> str:
    """실적표를 엑셀 붙여넣기용 TSV(탭 구분) 문자열로 변환한다."""
    rows = parse_markdown_table(table_md)
    return "\n".join("\t".join(row) for row in rows)


def table_to_csv(table_md: str) -> str:
    """실적표를 Excel 한글 호환 UTF-8 BOM CSV 문자열로 변환한다."""
    rows = parse_markdown_table(table_md)
    if not rows:
        return ""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerows(rows)
    return "\ufeff" + buf.getvalue()


def resolve_review_copy_text(original_md: str, analyst_edit: str | None) -> tuple[str, bool]:
    """검수자가 수정한 텍스트가 있으면 수정본을, 비어 있을 때만 생성 원문을 반환한다."""
    if analyst_edit is not None and analyst_edit.strip():
        return analyst_edit.strip(), True
    return original_md, False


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
