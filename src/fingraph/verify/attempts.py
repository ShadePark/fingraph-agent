"""시도별 Verifier 오류와 인용 검증에서 지운 문장을 기록한다(저장·화면용).

여기서 만든 기록은 재시도 프롬프트에 넣지 않는다. 프롬프트는 지금처럼 직전 시도의 VerifierError만 쓴다.
"""

import re

from fingraph.schemas import AttemptError, DraftOutput, VerifierError
from fingraph.verify.quotes import QuotedDraft

_CANDIDATE = re.compile(r"(key|context)\[(\d+)\]")  # check_quotes가 지운 후보 문장의 위치 표기
_SENTENCE_END = re.compile(r"(?<=[.!?。])\s+|\n+")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def _is_removed(err: VerifierError) -> re.Match[str] | None:
    return _CANDIDATE.fullmatch(err.text) if err.rule == "source" else None


def removed_lines(draft: QuotedDraft, errors: list[VerifierError], attempt: int) -> list[dict]:
    """check_quotes가 지운 Key·맥락 후보 문장을 시도·위치·문장·사유로 남긴다. 구조가 깨진 후보는 문장이 None."""
    lines = {"key": draft.key, "context": draft.context}
    out = []
    for err in errors:
        m = _is_removed(err)
        if m is None:
            continue
        line = lines[m[1]][int(m[2]) - 1]
        out.append({
            "attempt": attempt, "field": m[1], "location": err.text,
            "sentence": line.text.strip() if line is not None else None, "reason": err.detail,
        })  # fmt: skip
    return out


def attempt_records(
    errors: list[VerifierError], output: DraftOutput, attempt: int, removed: list[dict]
) -> list[AttemptError]:
    """한 시도의 오류를 해당 문장과 함께 기록한다. 문장을 특정하지 못하면 sentence는 None으로 둔다."""
    records = []
    for err in errors:
        base = {"attempt": attempt, "rule": err.rule, "field": err.field, "text": err.text, "detail": err.detail}
        if _is_removed(err):
            hit = next((r for r in removed if r["attempt"] == attempt and r["location"] == err.text), None)
            sentence = hit["sentence"] if hit else None
            records.append(AttemptError(**base, location=err.text, sentence=sentence, sentences_in_field=None,
                                        removed=True))  # fmt: skip
        elif err.field == "context":
            idx = next((i for i, c in enumerate(output.context, 1) if err.text and err.text in c.text), None)
            records.append(AttemptError(
                **base, location=f"context[{idx}]" if idx else "context",
                sentence=output.context[idx - 1].text if idx else None, sentences_in_field=None, removed=False,
            ))  # fmt: skip
        else:
            sents = _sentences(getattr(output, err.field))
            sentence = next((s for s in sents if err.text and err.text in s), None)
            records.append(AttemptError(**base, location=err.field, sentence=sentence,
                                        sentences_in_field=len(sents), removed=False))  # fmt: skip
    return records
