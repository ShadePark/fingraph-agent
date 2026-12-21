"""문장에서 재무 숫자(금액 단위·비율 단위가 붙은 숫자)만 추출한다 (SPEC 7장 규칙 1).

값은 기준 단위(금액=원, 비율=%, 변화폭=%p)로 바꾸고, 허용 오차는 문장에 쓰인 정밀도로 정한다:
"83조원"은 ±0.5조원, "83.3조원"은 ±0.05조원, "79.7%"는 ±0.05%.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from fingraph.verify.whitelist import mask

Kind = Literal["money", "pct", "pp"]

MONEY_UNITS: dict[str, int] = {"조원": 10**12, "조": 10**12, "십억원": 10**9, "억원": 10**8, "백만원": 10**6}
HALF = Decimal("0.5")

_LEFT = r"(?<![A-Za-z0-9.,])"  # HBM4·3Q26처럼 영문·숫자에 붙은 숫자는 시작점이 될 수 없다
_NUM = r"-?\d[\d,]*(?:\.\d+)?"
_COMPOUND = re.compile(rf"{_LEFT}(?P<a>\d[\d,]*)\s*조\s*(?P<b>\d[\d,]*)\s*억원")
_SINGLE = re.compile(rf"{_LEFT}(?P<n>{_NUM})\s*(?P<u>조원|십억원|억원|백만원|조|%p|%)")


@dataclass(frozen=True)
class ExtractedNumber:
    text: str
    value: Decimal  # 금액은 원, 비율은 %, 변화폭은 %p
    kind: Kind
    tolerance: Decimal


def _decimal(raw: str) -> Decimal:
    return Decimal(raw.replace(",", ""))


def _half_step(raw: str) -> Decimal:
    """마지막 자리의 절반: "83" → 0.5, "83.3" → 0.05."""
    decimals = len(raw.split(".")[1]) if "." in raw else 0
    return HALF.scaleb(-decimals)


def extract_numbers(text: str) -> list[ExtractedNumber]:
    masked = mask(text)
    found: list[tuple[int, ExtractedNumber]] = []
    for m in _COMPOUND.finditer(masked):
        value = _decimal(m["a"]) * 10**12 + _decimal(m["b"]) * 10**8
        found.append((m.start(), ExtractedNumber(text[m.start() : m.end()], value, "money", HALF * 10**8)))
        masked = masked[: m.start()] + " " * (m.end() - m.start()) + masked[m.end() :]
    for m in _SINGLE.finditer(masked):
        raw, unit = m["n"], m["u"]
        if unit in MONEY_UNITS:
            scale = MONEY_UNITS[unit]
            num = ExtractedNumber(text[m.start() : m.end()], _decimal(raw) * scale, "money", _half_step(raw) * scale)
        else:
            kind: Kind = "pp" if unit == "%p" else "pct"
            num = ExtractedNumber(text[m.start() : m.end()], _decimal(raw), kind, _half_step(raw))
        found.append((m.start(), num))
    return [n for _, n in sorted(found, key=lambda item: item[0])]
