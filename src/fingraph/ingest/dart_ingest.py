"""DART → PostgreSQL 적재 (companies, disclosures, financials). SPEC 4.1~4.3.

- F(확정): 분기·반기·사업보고서 fnltt. 4분기는 사업보고서 연간 − 3분기 누적(같은 basis만).
  연결(CFS)이 없을 때만 별도(OFS)를 쓰고 basis='OFS'로 남긴다.
- P(잠정): report_nm에 "(잠정)실적"이 든 공시 원문을 파싱해 분기당 1건(choose_prelims).
  파싱에 실패하면 경고만 남기고 그 분기는 F 값만 쓴다(SPEC 4.2).
- available_at은 list.json의 rcept_dt(공시 접수일). as_of 필터의 기준이다.

실행: python -m fingraph.ingest.dart_ingest --from-year 2024 --end 2026-12-21
"""

import argparse
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime

import psycopg
from dotenv import load_dotenv

from fingraph.config import db_params, load_analysts, require_env
from fingraph.db.repo import upsert_company, upsert_disclosure, upsert_financial
from fingraph.ingest.dart_client import NO_DATA, DartClient
from fingraph.ingest.financials import ANNUAL, Q3, Amounts, Report, parse_report, q4_standalone
from fingraph.ingest.prelim_parser import PrelimParseError, PrelimResult, parse_prelim
from fingraph.schemas import QuarterRow

log = logging.getLogger(__name__)

PRELIM_MARK = "(잠정)실적"
CORRECTION_MARK = "[기재정정]"
PERIODIC = "A"  # 정기공시
EXCHANGE = "I"  # 거래소공시 (잠정실적)
REPRT_CODES = ("11013", "11012", "11014", ANNUAL)  # 1분기, 반기, 3분기, 사업보고서 (Q4 계산에 Q3가 먼저 필요)


@dataclass(frozen=True)
class PrelimCandidate:
    rcept_no: str
    rcept_dt: date
    report_nm: str
    result: PrelimResult

    @property
    def is_correction(self) -> bool:
        return self.report_nm.startswith(CORRECTION_MARK)


def choose_prelims(cands: list[PrelimCandidate]) -> dict[tuple[int, int], PrelimCandidate]:
    """분기당 1건: [기재정정]이 아닌 공시 중 가장 늦게 접수된 것.

    한 분기에 잠정실적이 2건(월초·월말)이면 월말 공시를 쓴다(사용자 결정, docs/troubleshooting.md).
    선택한 공시보다 늦은 정정공시가 있으면 어느 공시를 고친 것인지 원문으로 확인해야 하므로 경고한다.
    """
    by_quarter: dict[tuple[int, int], list[PrelimCandidate]] = {}
    for c in cands:
        by_quarter.setdefault((c.result.fiscal_year, c.result.quarter), []).append(c)

    chosen: dict[tuple[int, int], PrelimCandidate] = {}
    for key, group in by_quarter.items():
        group = sorted(group, key=lambda c: (c.rcept_dt, c.rcept_no))
        originals = [c for c in group if not c.is_correction]
        if not originals:
            log.warning("%dQ%d 잠정실적 원공시 없음 → 정정공시 %s 사용", key[1], key[0], group[-1].rcept_no)
            chosen[key] = group[-1]
            continue
        pick = originals[-1]
        later = [
            c.rcept_no for c in group if c.is_correction and (c.rcept_dt, c.rcept_no) > (pick.rcept_dt, pick.rcept_no)
        ]
        if later:
            log.warning(
                "%dQ%d 잠정실적 %s 이후 정정공시 %s 있음 → 정정 대상 확인 필요", key[1], key[0], pick.rcept_no, later
            )
        chosen[key] = pick
    return chosen


def _row(rep: Report, quarter: int, amounts: Amounts, filed: date) -> QuarterRow:
    return QuarterRow(fiscal_year=rep.fiscal_year, quarter=quarter, status="F", basis=rep.basis, available_at=filed,
                      revenue=amounts.revenue, op_income=amounts.op_income, net_income_ctl=amounts.net_income_ctl,
                      rcept_no=rep.rcept_no)  # fmt: skip


def _fetch_report(client: DartClient, corp_code: str, year: int, reprt_code: str) -> Report | None:
    data = client.fnltt(corp_code, year, reprt_code, "CFS")
    if data["status"] != NO_DATA:
        return parse_report(data, "CFS")
    data = client.fnltt(corp_code, year, reprt_code, "OFS")
    if data["status"] == NO_DATA:
        log.info("%s %d %s 재무 없음(미제출)", corp_code, year, reprt_code)
        return None
    log.warning("%s %d %s 연결 재무 없음 → 별도 기준(OFS) 사용", corp_code, year, reprt_code)
    return parse_report(data, "OFS")


def _parse_dt(raw: str) -> date:
    return datetime.strptime(raw, "%Y%m%d").date()


def ingest_confirmed(conn: psycopg.Connection, client: DartClient, corp_code: str, years: range, end: date) -> int:
    periodic = {it["rcept_no"]: it for it in client.list_disclosures(corp_code, date(years.start, 1, 1), end, PERIODIC)}
    q3_reports: dict[int, Report] = {}
    count = 0
    for year in years:
        for reprt_code in REPRT_CODES:
            rep = _fetch_report(client, corp_code, year, reprt_code)
            if rep is None:
                continue
            item = periodic.get(rep.rcept_no)
            if item is None:
                log.warning("%s %d %s 접수번호 %s가 %s까지 정기공시 목록에 없음 → 건너뜀",
                            corp_code, year, reprt_code, rep.rcept_no, end)  # fmt: skip
                continue
            filed = _parse_dt(item["rcept_dt"])
            upsert_disclosure(conn, rep.rcept_no, corp_code, item["report_nm"], filed,
                              "annual" if rep.is_annual else "quarterly")  # fmt: skip
            if not rep.is_annual:
                upsert_financial(conn, corp_code, _row(rep, rep.quarter, rep.three_month, filed))
                if rep.reprt_code == Q3:
                    q3_reports[year] = rep
            elif year in q3_reports:
                upsert_financial(conn, corp_code, _row(rep, 4, q4_standalone(rep, q3_reports[year]), filed))
            else:
                log.warning("%s %d 3분기 보고서 없음 → 4분기 미기재", corp_code, year)
                continue
            count += 1
    return count


def ingest_prelims(conn: psycopg.Connection, client: DartClient, corp_code: str, bgn: date, end: date) -> int:
    cands: list[PrelimCandidate] = []
    for it in client.list_disclosures(corp_code, bgn, end, EXCHANGE):
        if PRELIM_MARK not in it["report_nm"]:
            continue
        filed = _parse_dt(it["rcept_dt"])
        upsert_disclosure(conn, it["rcept_no"], corp_code, it["report_nm"], filed, "prelim")
        try:
            result = parse_prelim(client.document_html(it["rcept_no"]))
        except PrelimParseError as e:
            log.warning("%s 잠정실적 파싱 실패 → 이 공시는 쓰지 않고 확정(F) 값만 사용: %s", it["rcept_no"], e)
            continue
        cands.append(PrelimCandidate(it["rcept_no"], filed, it["report_nm"], result))

    chosen = choose_prelims(cands)
    for c in chosen.values():
        r = c.result
        upsert_financial(conn, corp_code, QuarterRow(
            fiscal_year=r.fiscal_year, quarter=r.quarter, status="P", basis=r.basis, available_at=c.rcept_dt,
            revenue=r.revenue, op_income=r.op_income, net_income_ctl=r.net_income_ctl, rcept_no=c.rcept_no,
        ))  # fmt: skip
    return len(chosen)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-year", type=int, required=True, help="확정 재무를 받을 첫 사업연도 (YoY 기준 분기 포함)")
    ap.add_argument("--end", type=date.fromisoformat, required=True, help="이 날짜까지 접수된 공시만 (YYYY-MM-DD)")
    args = ap.parse_args()

    load_dotenv()
    client = DartClient(require_env("DART_API_KEY"))
    mapping = client.corp_codes()
    coverage = [code for profile in load_analysts().values() for code in profile.coverage]
    log.info("적재 DB: %s, 종목 %d개", os.environ.get("POSTGRES_DB"), len(coverage))

    with psycopg.connect(**db_params()) as conn:
        for stock_code in coverage:
            corp_code, name = mapping[stock_code]
            with conn.transaction():
                upsert_company(conn, corp_code, stock_code, name)
                n_f = ingest_confirmed(conn, client, corp_code, range(args.from_year, args.end.year + 1), args.end)
                n_p = ingest_prelims(conn, client, corp_code, date(args.from_year, 1, 1), args.end)
            log.info("%s %s: 확정 %d분기, 잠정 %d분기", stock_code, corp_code, n_f, n_p)


if __name__ == "__main__":
    main()
