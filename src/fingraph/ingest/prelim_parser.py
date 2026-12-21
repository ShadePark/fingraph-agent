"""잠정실적(공정공시) 원문 파서. SPEC 4.2: 1~2개 양식만 지원하고, 실패하면 PrelimParseError를 던진다.

2026-12-21 실제 document.xml로 확인한 사항:
- ZIP 안의 HTML. meta는 euc-kr이지만 바이트는 UTF-8이다(호출하는 쪽이 디코딩).
- 실적기간 행: ["당기실적", "2026-07-01", "~", "2026-09-30"]
- 단위: 유가증권 양식 "1. 연결실적내용 | 단위 : 백만원, %", 코스닥 양식 머리 칸 "구분(단위 : 백만원, %)"
- 값 행: ["매출액", "당해실적", 당기, 전기, ...]. 값이 없으면 "-", 음수는 "-1,215".
- 기재정정 문서는 정정 내역 표 뒤에 정정 후 전체 표가 온다. 실적 행은 전체 표에만 있다.
"""

from __future__ import annotations

import calendar
import logging
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

UNIT_WON = {"백만원": 10**6, "억원": 10**8, "조원": 10**12}
ITEMS = {"매출액": "revenue", "영업이익": "op_income", "지배기업 소유주지분 순이익": "net_income_ctl"}
REQUIRED = ("revenue", "op_income")
CURRENT_ROW = "당해실적"
PERIOD_ROW = "당기실적"
CONSOLIDATED_MARK = "연결실적내용"
UNIT_RE = re.compile(r"단위\s*:\s*([^,\s)]+)")
EMPTY = {"-", ""}

log = logging.getLogger(__name__)


class PrelimParseError(ValueError):
    pass


@dataclass(frozen=True)
class PrelimResult:
    fiscal_year: int
    quarter: int
    period_start: date
    period_end: date
    basis: str
    unit: str
    revenue: int
    op_income: int
    net_income_ctl: int | None  # None → "미기재"


class _Rows(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def parse_prelim(html: str) -> PrelimResult:
    parser = _Rows()
    parser.feed(html)
    rows = parser.rows
    start, end = _period(rows)
    unit = _unit(rows)
    marker = next((i for i, row in enumerate(rows) if any(CONSOLIDATED_MARK in c for c in row)), None)
    if marker is None:
        raise PrelimParseError("연결실적내용 표가 없음(미지원 양식)")
    values = _items(rows[marker + 1 :], UNIT_WON[unit])
    return PrelimResult(
        fiscal_year=start.year,
        quarter=(start.month - 1) // 3 + 1,
        period_start=start,
        period_end=end,
        basis="CFS",
        unit=unit,
        revenue=values["revenue"],
        op_income=values["op_income"],
        net_income_ctl=values.get("net_income_ctl"),
    )


def _period(rows: list[list[str]]) -> tuple[date, date]:
    found = {(r[1], r[3]) for r in rows if len(r) >= 4 and r[0] == PERIOD_ROW and r[2] == "~"}
    if len(found) != 1:
        raise PrelimParseError(f"당기실적 기간 행을 하나로 특정할 수 없음: {found}")
    try:
        start, end = (date.fromisoformat(s) for s in found.pop())
    except ValueError as e:
        raise PrelimParseError(f"실적기간 날짜 형식 오류: {e}") from e
    if start.day != 1 or start.month not in (1, 4, 7, 10):
        raise PrelimParseError(f"달력 분기가 아님: {start}~{end}")
    end_month = start.month + 2
    if end != date(start.year, end_month, calendar.monthrange(start.year, end_month)[1]):
        raise PrelimParseError(f"달력 분기가 아님: {start}~{end}")
    return start, end


def _unit(rows: list[list[str]]) -> str:
    units = {m.group(1) for row in rows for cell in row for m in UNIT_RE.finditer(cell)}
    if len(units) != 1:
        raise PrelimParseError(f"단위를 하나로 특정할 수 없음: {units}")
    unit = units.pop()
    if unit not in UNIT_WON:
        raise PrelimParseError(f"지원하지 않는 단위: {unit}")
    return unit


def _items(rows: list[list[str]], won_per_unit: int) -> dict[str, int | None]:
    values: dict[str, int | None] = {}
    for row in rows:
        if len(row) < 3 or row[1] != CURRENT_ROW or row[0] not in ITEMS:
            continue
        key = ITEMS[row[0]]
        if key in values:
            raise PrelimParseError(f"{row[0]} 당해실적 행이 두 번 이상 나옴")
        values[key] = _to_won(row[2], won_per_unit)
    missing = [k for k in REQUIRED if values.get(k) is None]
    if missing:
        raise PrelimParseError(f"필수 항목 없음: {missing}")
    for label, key in ITEMS.items():
        if key not in values:
            log.warning("잠정실적 %s 당해실적 행 없음 → 미기재", label)
        elif values[key] is None:
            log.warning("잠정실적 %s 값이 '-' → 미기재", label)
    return values


def _to_won(cell: str, won_per_unit: int) -> int | None:
    text = cell.replace(",", "").strip()
    if text in EMPTY:
        return None
    try:
        won = Decimal(text) * won_per_unit
    except InvalidOperation as e:
        raise PrelimParseError(f"숫자가 아님: {cell!r}") from e
    if won != won.to_integral_value():
        raise PrelimParseError(f"원 단위 정수가 아님: {cell!r}")
    return int(won)
