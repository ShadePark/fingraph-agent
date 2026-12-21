"""확정 재무(fnlttSinglAcntAll.json) 추출과 4분기 단독 값 계산.

2026-12-21 실제 응답으로 확인한 사항:
- 계정은 account_id로 고른다. account_nm은 회사마다 다르고 "지배기업의 소유주지분"은 포괄손익에도 나온다.
- 손익 행은 sj_div가 IS(corp 00126380) 또는 CIS(나머지)다.
- 금액은 원 단위 문자열. thstrm_amount = 당기 3개월(사업보고서는 연간), thstrm_add_amount = 누적
  (사업보고서는 빈 문자열).
- 응답에는 fs_div가 없어서 호출한 쪽이 요청 값(CFS/OFS)을 basis로 넘긴다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

ACCOUNT_IDS = {
    "ifrs-full_Revenue": "revenue",
    "dart_OperatingIncomeLoss": "op_income",
    "ifrs-full_ProfitLossAttributableToOwnersOfParent": "net_income_ctl",
}
INCOME_SECTIONS = ("IS", "CIS")
REPRT_QUARTER = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
ANNUAL = "11011"
Q3 = "11014"
BASES = ("CFS", "OFS")
OK = "000"
_FIELDS = ("revenue", "op_income", "net_income_ctl")

log = logging.getLogger(__name__)


class DartResponseError(RuntimeError):
    pass


class BasisMismatchError(ValueError):
    """한 계산 안에서 연결(CFS)과 별도(OFS)가 섞였다."""


@dataclass(frozen=True)
class Amounts:
    revenue: int | None
    op_income: int | None
    net_income_ctl: int | None  # None → "미기재"


@dataclass(frozen=True)
class Report:
    rcept_no: str
    corp_code: str
    fiscal_year: int
    quarter: int
    reprt_code: str
    basis: str
    period: Amounts  # thstrm_amount: 분기보고서는 3개월, 사업보고서는 연간
    cumulative: Amounts | None  # thstrm_add_amount. 사업보고서는 None

    @property
    def is_annual(self) -> bool:
        return self.reprt_code == ANNUAL

    @property
    def three_month(self) -> Amounts:
        if self.is_annual:
            raise ValueError("사업보고서의 thstrm_amount는 연간 값이다. q4_standalone을 쓴다")
        return self.period

    @property
    def annual(self) -> Amounts:
        if not self.is_annual:
            raise ValueError("분기·반기보고서에는 연간 값이 없다")
        return self.period


def parse_report(resp: dict, basis: str) -> Report:
    if resp.get("status") != OK:
        raise DartResponseError(f"fnlttSinglAcntAll 실패: {resp.get('status')} {resp.get('message')}")
    if basis not in BASES:
        raise ValueError(f"basis는 CFS/OFS: {basis}")
    try:
        rows = resp["list"]
        meta = {(r["rcept_no"], r["corp_code"], r["bsns_year"], r["reprt_code"]) for r in rows}
    except KeyError as e:
        raise DartResponseError(f"fnlttSinglAcntAll 응답에 필드 없음: {e}") from e
    if len(meta) != 1:
        raise DartResponseError(f"한 응답에 보고서가 여러 개: {meta}")
    rcept_no, corp_code, year, reprt_code = meta.pop()
    if reprt_code not in REPRT_QUARTER:
        raise DartResponseError(f"알 수 없는 reprt_code: {reprt_code}")
    income = [r for r in rows if r["sj_div"] in INCOME_SECTIONS and r["account_id"] in ACCOUNT_IDS]
    period = _amounts(income, "thstrm_amount", rcept_no)
    cumulative = None if reprt_code == ANNUAL else _amounts(income, "thstrm_add_amount", rcept_no)
    return Report(rcept_no, corp_code, int(year), REPRT_QUARTER[reprt_code], reprt_code, basis, period, cumulative)


def q4_standalone(annual: Report, q3: Report) -> Amounts:
    """4분기 단독 = 사업보고서 연간 − 3분기 누적. 같은 연도, 같은 basis만 허용한다."""
    if annual.reprt_code != ANNUAL or q3.reprt_code != Q3:
        raise ValueError(f"사업보고서와 3분기보고서가 필요: {annual.reprt_code}, {q3.reprt_code}")
    if (annual.corp_code, annual.fiscal_year) != (q3.corp_code, q3.fiscal_year):
        a, b = f"{annual.corp_code}/{annual.fiscal_year}", f"{q3.corp_code}/{q3.fiscal_year}"
        raise ValueError(f"회사·연도가 다름: {a} vs {b}")
    if annual.basis != q3.basis:
        raise BasisMismatchError(f"4분기 차감에 {annual.basis}와 {q3.basis}가 섞임")
    return Amounts(
        **{k: _sub(getattr(annual.period, k), getattr(q3.cumulative, k), k, annual.rcept_no) for k in _FIELDS}
    )


def _sub(full_year: int | None, cum_q3: int | None, field: str, rcept_no: str) -> int | None:
    if full_year is None or cum_q3 is None:
        log.warning("4분기 %s 계산 불가(값 없음) → 미기재, 사업보고서 %s", field, rcept_no)
        return None
    return full_year - cum_q3


def _amounts(rows: list[dict], field: str, rcept_no: str) -> Amounts:
    found: dict[str, int | None] = {}
    for r in rows:
        key = ACCOUNT_IDS[r["account_id"]]
        value = _to_int(r.get(field), rcept_no, r["account_id"])
        if key in found and found[key] != value:
            raise DartResponseError(f"{rcept_no} {r['account_id']} 값이 둘: {found[key]} / {value}")
        found[key] = value
    for k in _FIELDS:
        if found.get(k) is None:
            log.warning("%s %s.%s 없음 → 미기재", rcept_no, field, k)
    return Amounts(**{k: found.get(k) for k in _FIELDS})


def _to_int(raw: str | None, rcept_no: str, account_id: str) -> int | None:
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw.replace(",", ""))
    except ValueError as e:
        raise DartResponseError(f"{rcept_no} {account_id} 숫자가 아님: {raw!r}") from e
