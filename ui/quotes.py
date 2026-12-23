"""draft_v2 인용 구절 표시와 저장된 Verifier 오류 정리(화면 전용, 생성 로직과 무관)."""

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass

from fingraph.schemas import DraftOutput, RetrievedChunk, VerifierReport
from fingraph.verify.attempts import unique_match

QUOTE_PROMPTS = ("draft_v2", "draft_v3", "draft_v3_1", "draft_v3_2")  # 인용 구절을 저장하는 프롬프트 버전
QUOTE_WINDOW = 160  # 강조한 구절 앞뒤로 보여 줄 원문 글자 수
RULE_LABELS = {
    "number": "수치 불일치",
    "transition": "흑전·적전·적지 표기",
    "banned_term": "금지어",
    "source": "출처",
}
FIELD_LABELS = {"signal": "Signal", "key": "Key", "step": "Step", "context": "맥락"}
_REMOVED_LINE = re.compile(r"^(key|context)\[(\d+)\]$")
_SENTENCE_END = re.compile(r"(?<=[.!?。])\s+|\n+")


@dataclass(frozen=True)
class QuoteRef:
    """API가 돌려준 인용 구절 한 건(api.service.EvidenceQuote와 같은 필드)."""

    field: str
    text: str
    doc_id: str
    chunk_id: int
    quote: str


@dataclass(frozen=True)
class QuoteView:
    """화면에 그릴 인용 구절: 원문 안 강조 HTML과 문서 메타."""

    quote: str
    doc_id: str
    chunk_id: int
    title: str
    doc_date: str | None
    is_synthetic: bool
    excerpt_html: str  # 원문 일부(이스케이프 완료) + <mark>구절</mark>
    found: bool  # 원문 안에서 구절 위치를 찾았는지


@dataclass(frozen=True)
class ErrorRow:
    rule: str
    location: str
    sentence: str
    detail: str


def _compact(text: str) -> str:
    return "".join(text.split())


def locate_quote(body: str, quote: str) -> tuple[int, int] | None:
    """공백 차이를 무시하고(검증과 같은 기준) 원문에서 구절의 [시작, 끝) 위치를 찾는다."""
    target = _compact(quote)
    if not target:
        return None
    positions = [i for i, ch in enumerate(body) if not ch.isspace()]
    start = "".join(body[i] for i in positions).find(target)
    if start == -1:
        return None
    return positions[start], positions[start + len(target) - 1] + 1


def _block(text: str) -> str:
    # 줄바꿈이 남으면 Streamlit 마크다운이 HTML 블록을 끊는다.
    return re.sub(r"\r?\n", "<br>", html.escape(text))


def highlight_quote_html(body: str, quote: str, window: int = QUOTE_WINDOW) -> tuple[str, bool]:
    span = locate_quote(body, quote)
    if span is None:
        return _block(quote), False
    start, end = span
    left, right = max(0, start - window), min(len(body), end + window)
    return (
        ("…" if left else "")
        + _block(body[left:start])
        + f'<mark class="quote-mark" style="background:#fde68a;padding:0 2px;">{_block(body[start:end])}</mark>'
        + _block(body[end:right])
        + ("…" if right < len(body) else ""),
        True,
    )


def quote_views(
    field: str, text: str, quotes: Sequence[QuoteRef], chunks: Sequence[RetrievedChunk]
) -> tuple[QuoteView, ...]:
    """Key는 Key 인용 전부, 맥락 문장은 문장이 같은 인용만 고른다."""
    by_key = {(c.chunk_id, c.doc_id): c for c in chunks}
    picked = [q for q in quotes if q.field == field and (field == "key" or _compact(q.text) == _compact(text))]
    views = []
    for q in picked:
        chunk = by_key.get((q.chunk_id, q.doc_id))
        excerpt, found = highlight_quote_html(chunk.text, q.quote) if chunk else (_block(q.quote), False)
        views.append(
            QuoteView(
                quote=q.quote,
                doc_id=q.doc_id,
                chunk_id=q.chunk_id,
                title=(chunk.doc_name if chunk and chunk.doc_name else q.doc_id),
                doc_date=chunk.doc_date.isoformat() if chunk else None,
                is_synthetic=bool(chunk and chunk.is_synthetic),
                excerpt_html=excerpt,
                found=found,
            )
        )
    return tuple(views)


def missing_quote_note(prompt_version: str, field: str) -> str | None:
    """Key·맥락 문장에 인용 구절이 없을 때 화면에 남길 한 줄. Signal·Step은 인용 대상이 아니다."""
    if field not in ("key", "context"):
        return None
    if prompt_version not in QUOTE_PROMPTS:
        return f"인용 구절 없음: {prompt_version} 초안은 문장별 인용 구절을 저장하지 않습니다(문서 단위 출처만 표시)."
    return "인용 구절 없음: 이 문장에 저장된 원문 인용 구절이 없습니다."


UNKNOWN_SENTENCE = "(문장을 특정하지 못함)"


def _sentence_with(text: str, needle: str) -> str:
    sentences = [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]
    hit = unique_match(sentences, needle)
    return sentences[hit] if hit is not None else UNKNOWN_SENTENCE


def verifier_error_rows(report: VerifierReport | None, output: DraftOutput) -> tuple[ErrorRow, ...]:
    """마지막 시도에 남아 저장된 오류를 유형·위치·해당 문장으로 정리한다."""
    if report is None:
        return ()
    fields = {"signal": output.signal, "key": output.key, "step": output.step}
    rows = []
    for err in report.errors:
        removed = _REMOVED_LINE.match(err.text)
        if removed:
            location = f"{FIELD_LABELS[removed[1]]} {removed[2]}번째 후보 문장"
            sentence = "(검증 실패로 삭제됨, 문장 본문은 저장하지 않음)"
        elif err.field == "context":
            hit = unique_match([c.text for c in output.context], err.text)
            line = output.context[hit].text if hit is not None else ""
            location = FIELD_LABELS["context"]
            sentence = _sentence_with(line, err.text) if line else UNKNOWN_SENTENCE
        else:
            location, sentence = FIELD_LABELS[err.field], _sentence_with(fields[err.field], err.text)
        rows.append(ErrorRow(RULE_LABELS.get(err.rule, err.rule), location, sentence, f"'{err.text}' — {err.detail}"))
    return tuple(rows)


def unsaved_error_note(report: VerifierReport | None) -> str | None:
    """앞선 시도에서 탐지됐지만 유형·문장이 저장되지 않은 오류 수를 알린다."""
    if report is None:
        return None
    unsaved = report.detected - len(report.errors)
    if unsaved <= 0:
        return None
    return (
        f"앞선 시도에서 탐지된 오류 {unsaved}건은 유형과 문장이 저장되지 않았습니다"
        " (저장되는 것은 마지막 시도에 남은 오류뿐입니다)."
    )


# ---------- 시도별 검증 기록: 처음 쓴 문장 → 잡은 이유 → 최종 문장 ----------

REMOVED_LABEL = "근거를 찾지 못해 제외"


@dataclass(frozen=True)
class AttemptRow:
    attempt: int
    rule: str
    location: str
    first: str | None  # 그 시도에서 처음 쓴 문장. 특정하지 못하면 None
    reason: str
    final: str | None  # 최종 문장. 정확히 대응할 때만 채운다
    final_note: str  # 최종 문장 칸 설명
    removed: bool


def _field_text(output: DraftOutput, field: str) -> str:
    return "\n".join(c.text for c in output.context) if field == "context" else getattr(output, field)


def _same_sentence_in_final(output: DraftOutput, sentence: str | None) -> str | None:
    """공백을 무시하고 완전히 같은 문장이 최종 초안 어느 항목에 있는지. 없으면 None."""
    if not sentence:
        return None
    target = _compact(sentence)
    for i, line in enumerate(output.context, 1):
        if _compact(line.text) == target:
            return f"맥락 {i}"
    for field in ("signal", "key", "step"):
        if any(_compact(s) == target for s in _final_sentences(output, field)):
            return FIELD_LABELS[field]
    return None


def _final_sentences(output: DraftOutput, field: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(getattr(output, field)) if s.strip()]


def attempt_rows(report: VerifierReport | None, final_output: DraftOutput) -> tuple[AttemptRow, ...]:
    """저장된 시도별 오류를 화면 행으로 만든다. 최종 문장과 1:1로 대응하지 않으면 짝짓지 않는다."""
    if report is None:
        return ()
    rows = []
    for rec in report.attempt_errors:
        label = FIELD_LABELS.get(rec.field, rec.field)
        final, note = None, f"최종 초안의 {label}과 1:1로 대응하지 않아 짝짓지 않음"
        if rec.removed:
            # 같은 문장이 다른 항목(예: Key에서 빠져 맥락)에 남았으면 밝힌다.
            # 공백만 다른 동일 문장일 때만 잇는다.
            where = _same_sentence_in_final(final_output, rec.sentence)
            if where:
                final, note = rec.sentence, f"{label}에서 {REMOVED_LABEL} · 같은 문장이 최종 초안의 {where}에 있음"
            else:
                note = f"{REMOVED_LABEL} · 최종 초안에 없음"
        elif rec.attempt == report.attempts:
            # 마지막 시도의 문장도 렌더링(예: draft_v2 Step의 KG 조립)으로 바뀔 수 있어 실제로 남아 있을 때만 잇는다.
            kept = rec.sentence and rec.sentence in _field_text(final_output, rec.field)
            final = rec.sentence if kept else None
            note = "마지막 시도에 남은 오류(경고로 표시됨)" + ("" if kept else " · 최종 초안에서 같은 문장을 찾지 못함")
        elif rec.field in ("signal", "key") and rec.sentences_in_field == 1:
            # Step은 렌더링(draft_v2의 KG 조립)으로 통째로 바뀔 수 있어 한 문장끼리여도 짝짓지 않는다.
            finals = _final_sentences(final_output, rec.field)
            if len(finals) == 1:
                final, note = finals[0], ""
        rows.append(AttemptRow(
            attempt=rec.attempt, rule=RULE_LABELS.get(rec.rule, rec.rule), location=rec.location,
            first=rec.sentence, reason=f"'{rec.text}' — {rec.detail}", final=final, final_note=note,
            removed=rec.removed,
        ))  # fmt: skip
    return tuple(rows)


def attempt_row_html(row: AttemptRow) -> str:
    """한 행을 HTML 카드로. 제외된 문장은 회색·취소선과 배지로 최종 초안 내용과 구분한다."""
    first = html.escape(row.first) if row.first else '<span style="color:#6b7280;">(문장을 특정하지 못함)</span>'
    if row.removed:
        first = f'<span style="color:#6b7280;text-decoration:line-through;">{first}</span>'
        badge = (
            '<span class="removed-badge" style="display:inline-block;padding:1px 6px;margin-left:6px;border-radius:4px;'
            f'background:#f3f4f6;color:#374151;border:1px solid #d1d5db;font-size:0.8em;">{REMOVED_LABEL}</span>'
        )
    else:
        badge = ""
    final = html.escape(row.final) if row.final else ""
    note = f'<span style="color:#6b7280;">{html.escape(row.final_note)}</span>' if row.final_note else ""
    border = "#d1d5db" if row.removed else "#fcd34d"
    return (
        f'<div class="attempt-row" style="border-left:3px solid {border};padding:6px 10px;margin:6px 0;'
        'background:#fafafa;border-radius:4px;font-size:0.9em;line-height:1.5;">'
        f"<div><strong>시도 {row.attempt}</strong> · {html.escape(row.rule)} · {html.escape(row.location)}{badge}</div>"
        f"<div>① 처음 쓴 문장: {_block_br(first)}</div>"
        f"<div>② 잡은 이유: {_block(row.reason)}</div>"
        f"<div>③ 최종 문장: {_block_br(final)}{' ' if final and note else ''}{note}</div>"
        "</div>"
    )


def _block_br(escaped: str) -> str:
    return re.sub(r"\r?\n", "<br>", escaped)
