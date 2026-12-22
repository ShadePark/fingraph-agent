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


def unique_match(candidates: list[str], needle: str) -> int | None:
    """needle이 정확히 한 후보에만 있을 때 그 위치. 숫자는 앞뒤 숫자와 붙지 않게 본다("5%"가 "15%"에 걸리지 않게).

    둘 이상에 있거나 없으면 None으로 두고 추측하지 않는다.
    """
    if not needle:
        return None
    left = r"(?<![\d.,])" if needle[0].isdigit() else ""
    right = r"(?![\d])" if needle[-1].isdigit() else ""
    pattern = re.compile(left + re.escape(needle) + right)
    hits = [i for i, text in enumerate(candidates) if pattern.search(text)]
    return hits[0] if len(hits) == 1 else None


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
        idx = int(m[2]) - 1
        line = lines[m[1]][idx] if 0 <= idx < len(lines[m[1]]) else None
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
            hit = unique_match([c.text for c in output.context], err.text)
            records.append(AttemptError(
                **base, location=f"context[{hit + 1}]" if hit is not None else "context",
                sentence=output.context[hit].text if hit is not None else None, sentences_in_field=None, removed=False,
            ))  # fmt: skip
        else:
            sents = _sentences(getattr(output, err.field))
            hit = unique_match(sents, err.text)
            sentence = sents[hit] if hit is not None else None
            records.append(AttemptError(**base, location=err.field, sentence=sentence,
                                        sentences_in_field=len(sents), removed=False))  # fmt: skip
    return records
