"""문장에서 재무 숫자(금액 단위·비율 단위가 붙은 숫자)만 추출한다 (SPEC 7장 규칙 1).

값은 기준 단위(금액=원, 비율=%, 변화폭=%p)로 바꾸고, 허용 오차는 문장에 쓰인 정밀도로 정한다:
"83조원"은 ±0.5조원, "83.3조원"은 ±0.05조원, "79.7%"는 ±0.05%.
부호(-, −, △)를 명시한 숫자는 signed=True로 남겨 SQL 증감과 부호까지 대조한다.
"""

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from fingraph.verify.whitelist import mask

Kind = Literal["money", "pct", "pp"]

# 긴 단위부터 맞춘다(조원 > 조, %포인트 > %).
MONEY_UNITS: dict[str, int] = {
    "조원": 10**12, "조": 10**12, "천억원": 10**11, "천억": 10**11, "십억원": 10**9,
    "억원": 10**8, "억": 10**8, "백만원": 10**6, "만원": 10**4, "원": 1,
}  # fmt: skip
PP_UNITS: dict[str, Decimal] = {"퍼센트포인트": Decimal(1), "%포인트": Decimal(1), "%pt": Decimal(1),
                                "%p": Decimal(1), "bp": Decimal("0.01")}  # fmt: skip
PCT_UNITS: dict[str, Decimal] = {"퍼센트": Decimal(1), "%": Decimal(1)}
HALF = Decimal("0.5")
NEGATIVE_SIGNS = "-−△"

_UNIT = "|".join(re.escape(u) for u in sorted([*MONEY_UNITS, *PP_UNITS, *PCT_UNITS], key=len, reverse=True))
_LEFT = r"(?<![A-Za-z0-9])(?<!\d[.,])"  # HBM4·3Q26처럼 영문·숫자에 붙은 숫자, 숫자 중간은 시작점이 아니다
_NUM = r"[-−△+▲]?\d[\d,]*(?:\.\d+)?"
_COMPOUND = re.compile(rf"{_LEFT}(?P<a>\d[\d,]*)\s*조\s*(?P<b>\d[\d,]*)\s*억원?")
_RANGE = re.compile(rf"{_LEFT}(?P<lead>{_NUM})\s*[~∼]\s*(?=\d[\d,]*(?:\.\d+)?\s*(?P<u>{_UNIT}))")
_SINGLE = re.compile(rf"{_LEFT}(?P<n>{_NUM})\s*(?P<u>{_UNIT})")
_SPACED_WON = re.compile(r"(조|억|십억|백만|천억|만)\s+원")


@dataclass(frozen=True)
class ExtractedNumber:
    text: str
    value: Decimal  # 금액은 원, 비율은 %, 변화폭은 %p
    kind: Kind
    tolerance: Decimal
    signed: bool = False  # 부호를 명시했는지 (부호 없으면 절댓값으로 대조)


def normalize(text: str) -> str:
    """전각 ％ 등은 NFKC로, "억 원"·"조 원"은 붙여 쓴다."""
    return _SPACED_WON.sub(r"\1원", unicodedata.normalize("NFKC", text))


def _parse(raw: str) -> tuple[Decimal, Decimal, bool]:
    """(값, 마지막 자리 절반, 부호 명시 여부)."""
    sign = raw[0] if raw[0] in NEGATIVE_SIGNS + "+▲" else ""
    digits = raw[len(sign) :].replace(",", "")
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    value = Decimal(digits) * (-1 if sign in NEGATIVE_SIGNS and sign else 1)
    return value, HALF.scaleb(-decimals), bool(sign)


def _number(text: str, raw: str, unit: str) -> ExtractedNumber:
    value, half, signed = _parse(raw)
    if unit in MONEY_UNITS:
        scale = MONEY_UNITS[unit]
        return ExtractedNumber(text, value * scale, "money", half * scale, signed)
    if unit in PP_UNITS:
        return ExtractedNumber(text, value * PP_UNITS[unit], "pp", half * PP_UNITS[unit], signed)
    return ExtractedNumber(text, value, "pct", half, signed)


def _blank(s: str, start: int, end: int) -> str:
    return s[:start] + " " * (end - start) + s[end:]


def extract_numbers(text: str) -> list[ExtractedNumber]:
    text = normalize(text)
    masked = mask(text)
    found: list[tuple[int, ExtractedNumber]] = []
    for m in _COMPOUND.finditer(masked):
        value = Decimal(m["a"].replace(",", "")) * 10**12 + Decimal(m["b"].replace(",", "")) * 10**8
        found.append((m.start(), ExtractedNumber(text[m.start() : m.end()], value, "money", HALF * 10**8)))
        masked = _blank(masked, m.start(), m.end())
    for m in _RANGE.finditer(masked):  # "50~83조원"의 앞 숫자는 뒤 숫자의 단위를 따른다
        found.append((m.start(), _number(m["lead"], m["lead"], m["u"])))
        masked = _blank(masked, m.start(), m.end())
    for m in _SINGLE.finditer(masked):
        found.append((m.start(), _number(text[m.start() : m.end()], m["n"], m["u"])))
    return [n for _, n in sorted(found, key=lambda item: item[0])]
