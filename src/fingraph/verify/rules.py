"""Verifier 규칙 1~4와 리포트 (SPEC 7장). 요약과 본문을 검사한다(실적표는 코드가 그린다)."""

import re
from dataclasses import dataclass
from decimal import Decimal

from fingraph.estimates import EstimateComparison
from fingraph.metrics import ChangeKind, compare, opm, opm_change_pp
from fingraph.schemas import DraftOutput, QuarterRow, VerifierError, VerifierReport
from fingraph.verify.numbers import ExtractedNumber, Kind, extract_numbers, normalize
from fingraph.verify.quotes import NO_CAUSE
from fingraph.verify.whitelist import mask

FIELDS = ("revenue", "op_income", "net_income_ctl")
NON_PCT = (ChangeKind.TURN_PROFIT, ChangeKind.TURN_LOSS, ChangeKind.CONT_LOSS)
# % 숫자는 문장에서 가장 가까운 앞쪽 지표명에 붙인다. 영업이익률·OPM은 영업이익과 다른 지표다.
_METRIC = re.compile(r"영업이익률|OPM|영업이익|매출|순이익")
_METRIC_FIELD = {
    "매출": "revenue",
    "영업이익": "op_income",
    "순이익": "net_income_ctl",
    "영업이익률": "opm",
    "OPM": "opm",
}
DIRECTION_WORDS = {"qoq": re.compile(r"QoQ|전분기|직전\s*분기|전기\s*대비"), "yoy": re.compile(r"YoY|전년")}
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n")
# 공시 표는 숫자에 단위를 붙이지 않고 표 머리에 "단위 : 백만원"으로 한 번만 쓴다. 그 단위로 표의 숫자를 환산한다.
_UNIT_DECL = re.compile(r"단위\s*[:：]\s*(조원|억원|백만원|천원|원)(\s*,\s*%)?")
_TABLE_PCT = re.compile(r"(?<![\d.,])-?\d+\.\d+(?![\d.,])")  # "단위 : 백만원, %" 표의 증감율 열(37.6, 547.3)
_TABLE_NUM = re.compile(r"(?<![\d.,])-?\d{1,3}(?:,\d{3})+(?![\d,])")  # 천 단위 쉼표가 있는 숫자만(전화번호·연도 제외)
TABLE_UNITS = {"조원": 10**12, "억원": 10**8, "백만원": 10**6, "천원": 10**3, "원": 1}


@dataclass(frozen=True)
class VerifyContext:
    rows: list[QuarterRow]  # get_quarterly 결과 (as_of 필터 적용 후)
    fy: int
    q: int
    chunk_texts: tuple[str, ...]  # 이번 실행에서 주입된 청크 원문
    known_ids: frozenset[str]  # 이번 실행에서 주입된 청크·공시의 doc_id (DB에 있는 것만)
    banned_terms: tuple[str, ...]  # analysts/*.yaml banned_terms
    comparison: EstimateComparison | None = None
    allow_no_cause: bool = False


def _texts(output: DraftOutput) -> list[tuple[str, str]]:
    return [("signal", output.signal), ("key", output.key), ("step", output.step)] + [
        ("context", line.text) for line in output.context
    ]


def _rows(ctx: VerifyContext) -> tuple[QuarterRow | None, QuarterRow | None, QuarterRow | None]:
    by_q = {(r.fiscal_year, r.quarter): r for r in ctx.rows}
    prev_key = (ctx.fy - 1, 4) if ctx.q == 1 else (ctx.fy, ctx.q - 1)
    return by_q.get((ctx.fy - 1, ctx.q)), by_q.get(prev_key), by_q.get((ctx.fy, ctx.q))


Allowed = dict[Kind, list[tuple[Decimal, bool]]]  # (값, 부호까지 대조할지)


def allowed_values(ctx: VerifyContext, *, include_estimates: bool = True) -> Allowed:
    """SQL 원천값(원) ∪ 파생 비율·변화폭 ∪ 주입 청크 원문의 숫자 ∪ 선택한 추정치 대비 변화.

    SQL에서 계산한 비율·변화폭은 부호가 확실하므로 문장에 부호를 명시했으면 부호까지 맞춘다.
    금액과 청크 숫자는 절댓값으로 대조한다("57.9% 감소"처럼 부호를 말로 쓰는 경우가 정상이다).
    """
    yago, prev, cur = _rows(ctx)
    cols = [r for r in (yago, prev, cur) if r is not None]
    allowed: Allowed = {"money": [], "pct": [], "pp": []}
    allowed["money"] += [(Decimal(v), False) for r in cols for f in FIELDS if (v := getattr(r, f)) is not None]
    margins = {id(r): opm(r.op_income, r.revenue) for r in cols}
    allowed["pct"] += [(Decimal(str(m)), True) for m in margins.values() if m is not None]
    if cur is not None:
        for base in (prev, yago):
            if base is None:
                continue
            for f in FIELDS:
                change = compare(getattr(base, f), getattr(cur, f))
                if change.kind is ChangeKind.PCT:
                    allowed["pct"].append((Decimal(str(change.pct)), True))
            pp = opm_change_pp(margins[id(base)], margins[id(cur)])
            if pp is not None:
                allowed["pp"].append((Decimal(str(pp)), True))
    for chunk in ctx.chunk_texts:
        for n in extract_numbers(chunk):
            allowed[n.kind].append((n.value, False))
        if unit := _UNIT_DECL.search(chunk):
            scale = TABLE_UNITS[unit.group(1)]
            allowed["money"] += [(Decimal(x.replace(",", "")) * scale, False) for x in _TABLE_NUM.findall(mask(chunk))]
            if unit.group(2):
                allowed["pct"] += [(Decimal(x), False) for x in _TABLE_PCT.findall(mask(chunk))]
    if include_estimates and ctx.comparison:
        _add_estimates(allowed, ctx.comparison)
    return allowed


def _add_estimates(allowed: Allowed, comparison: EstimateComparison) -> None:
    for change in (comparison.revenue, comparison.op_income, comparison.net_income_ctl):
        if change.pct is not None:
            allowed["pct"].append((Decimal(str(change.pct)), True))
    if comparison.margin_pp is not None:
        allowed["pp"].append((Decimal(str(comparison.margin_pp)), True))


def _non_pct_pairs(ctx: VerifyContext) -> list[tuple[str, str]]:
    """흑전·적전·적지인 (지표, 방향). 이 조합에 % 증감률을 쓰면 규칙 2 오류."""
    yago, prev, cur = _rows(ctx)
    if cur is None:
        return []
    pairs = []
    for direction, base in (("qoq", prev), ("yoy", yago)):
        for f in FIELDS:
            if base is not None and compare(getattr(base, f), getattr(cur, f)).kind in NON_PCT:
                pairs.append((f, direction))
    return pairs


def _matches(num: ExtractedNumber, allowed: Allowed) -> bool:
    for v, sign_known in allowed[num.kind]:
        diff = abs(num.value - v) if num.signed and sign_known else abs(abs(num.value) - abs(v))
        if diff <= num.tolerance:
            return True
    return False


def _check_numbers(output: DraftOutput, ctx: VerifyContext) -> list[VerifierError]:
    # 추정치 대비 비율이 다른 문장의 QoQ·YoY 오류를 통과시키지 않도록 분리한다.
    ordinary = allowed_values(ctx, include_estimates=False)
    estimates: Allowed = {"money": [], "pct": [], "pp": []}
    if ctx.comparison:
        _add_estimates(estimates, ctx.comparison)
    pairs = _non_pct_pairs(ctx)
    errors: list[VerifierError] = []
    for field, text in _texts(output):
        for sentence in _SENTENCE_END.split(text):
            allowed = ordinary
            if ctx.comparison and "추정치" in sentence:
                if field != "signal" or sentence != ctx.comparison.summary:
                    detail = "추정치 비교 수치·방향 또는 가상 표시 불일치"
                    errors.append(VerifierError(rule="number", field=field, text=sentence, detail=detail))
                    continue
                allowed = estimates
            norm = normalize(sentence)
            directions = {d for d, pattern in DIRECTION_WORDS.items() if pattern.search(norm)}
            metrics = [(m.start(), _METRIC_FIELD[m.group(0)]) for m in _METRIC.finditer(norm)]
            cursor = 0
            for num in extract_numbers(sentence):
                pos = norm.find(num.text, cursor)
                cursor = pos + len(num.text) if pos >= 0 else cursor
                metric = next((f for start, f in reversed(metrics) if 0 <= start < pos), None)
                hit = [d for d in directions if (metric, d) in pairs]
                if hit and num.kind == "pct":
                    detail = f"흑전·적전·적지 지표({metric} {hit[0]})에 % 증감률 사용"
                    errors.append(VerifierError(rule="transition", field=field, text=num.text, detail=detail))
                elif not _matches(num, allowed):
                    detail = "SQL 값·주입 청크 어디에도 없는 숫자"
                    errors.append(VerifierError(rule="number", field=field, text=num.text, detail=detail))
    return errors


def _check_banned(output: DraftOutput, ctx: VerifyContext) -> list[VerifierError]:
    return [
        VerifierError(rule="banned_term", field="step", text=term, detail="Step 금지어(투자 판단)")
        for term in ctx.banned_terms
        if term in output.step
    ]


def _check_sources(output: DraftOutput, ctx: VerifyContext) -> list[VerifierError]:
    errors: list[VerifierError] = []
    groups = [("key", output.key_source_ids)] + [("context", line.source_ids) for line in output.context]
    for field, ids in groups:
        if field == "key" and ctx.allow_no_cause and output.key == NO_CAUSE and not ids:
            continue
        if not ids:
            errors.append(VerifierError(rule="source", field=field, text="", detail="출처 ID 없음"))
        errors += [
            VerifierError(rule="source", field=field, text=sid, detail="이번 실행에서 주입되지 않은 출처 ID")
            for sid in ids
            if sid not in ctx.known_ids
        ]
    return errors


def verify(output: DraftOutput, ctx: VerifyContext) -> list[VerifierError]:
    return _check_numbers(output, ctx) + _check_banned(output, ctx) + _check_sources(output, ctx)


def build_report(attempt_errors: list[list[VerifierError]]) -> VerifierReport:
    """detected=모든 시도의 오류 수 합, corrected=앞선 시도에 있었고 마지막 시도에 없는 오류 수."""
    if not attempt_errors:
        raise ValueError("시도가 하나도 없음")
    final = attempt_errors[-1]

    def key(e: VerifierError) -> tuple[str, str, str]:
        return (e.rule, e.field, e.text)

    earlier = {key(e) for errors in attempt_errors[:-1] for e in errors}
    return VerifierReport(
        detected=sum(len(errors) for errors in attempt_errors),
        corrected=len(earlier - {key(e) for e in final}),
        attempts=len(attempt_errors),
        final_status="warning" if final else "pass",
        errors=final,
    )
