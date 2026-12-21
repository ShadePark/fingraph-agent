"""SPEC 4.3 단위·반올림과 4.4 증감률 규칙. 입력은 모두 원 단위 정수다."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum

WON_PER_BN = 10**9
MISSING = "미기재"
PCT_DECIMALS = Decimal("0.1")

log = logging.getLogger(__name__)


class ChangeKind(Enum):
    PCT = "pct"
    TURN_PROFIT = "흑전"
    TURN_LOSS = "적전"
    CONT_LOSS = "적지"
    MISSING = MISSING


@dataclass(frozen=True)
class Change:
    kind: ChangeKind
    pct: float | None = None

    def label(self) -> str:
        if self.kind is ChangeKind.PCT:
            return f"{round_half_up(self.pct)}%"
        return self.kind.value


def round_half_up(value: float, step: Decimal = PCT_DECIMALS) -> Decimal:
    """표시용 반올림(사사오입). float의 이진 오차를 피하려고 문자열로 Decimal을 만든다."""
    return Decimal(str(value)).quantize(step, rounding=ROUND_HALF_UP)


def compare(prev: int | None, curr: int | None) -> Change:
    """4.4 표: (전기 부호, 당기 부호)를 함께 보고 분기한다. 0 이하 기준값으로 나누지 않는다."""
    if prev is None or curr is None:
        return Change(ChangeKind.MISSING)
    match (prev > 0, curr > 0):
        case (True, True):
            return Change(ChangeKind.PCT, (curr - prev) / prev * 100)
        case (False, True):
            return Change(ChangeKind.TURN_PROFIT)
        case (True, False):
            return Change(ChangeKind.TURN_LOSS)
        case _:
            return Change(ChangeKind.CONT_LOSS)


def opm(op_income: int | None, revenue: int | None) -> float | None:
    """영업이익률(%). 반올림 전 원 단위 값으로 계산한다. 매출이 없거나 0 이하면 None(미기재)."""
    if op_income is None or revenue is None:
        return None
    if revenue <= 0:
        log.warning("매출이 0 이하(%s)라 영업이익률 계산 안 함 → 미기재", revenue)
        return None
    return op_income / revenue * 100


def opm_change_pp(prev: float | None, curr: float | None) -> float | None:
    if prev is None or curr is None:
        return None
    return curr - prev


def to_bn(won: int | None) -> int | None:
    """원 → 십억원 정수, 사사오입(0에서 먼 쪽). 정수 연산만 쓴다."""
    if won is None:
        return None
    q, r = divmod(abs(won), WON_PER_BN)
    if r * 2 >= WON_PER_BN:
        q += 1
    return q if won >= 0 else -q
