"""get_quarterly as_of 필터·F 우선·CFS/OFS 혼용 차단 (SPEC 4.5, 4.6). fingraph_test DB에서만 돈다.

행은 실제 공시 fixture를 파서로 읽어 만든다. 접수일은 list.json의 rcept_dt(=접수번호 앞 8자리)다.
"""

import json
from datetime import date
from pathlib import Path

import pytest

from fingraph.db.repo import get_quarterly, upsert_company, upsert_disclosure, upsert_financial
from fingraph.ingest.financials import BasisMismatchError, parse_report, q4_standalone
from fingraph.ingest.prelim_parser import parse_prelim
from fingraph.schemas import QuarterRow

pytestmark = pytest.mark.integration

FIX = Path(__file__).parent / "fixtures"
CORP = "00164779"
OTHER_CORP = "00126380"


def report(name: str, basis: str = "CFS"):
    return parse_report(json.loads((FIX / "fnltt" / f"{name}.json").read_text(encoding="utf-8")), basis)


def f_row(rep, amounts, quarter: int) -> QuarterRow:
    return QuarterRow(
        fiscal_year=rep.fiscal_year,
        quarter=quarter,
        status="F",
        basis=rep.basis,
        available_at=date(int(rep.rcept_no[:4]), int(rep.rcept_no[4:6]), int(rep.rcept_no[6:8])),
        revenue=amounts.revenue,
        op_income=amounts.op_income,
        net_income_ctl=amounts.net_income_ctl,
        rcept_no=rep.rcept_no,
    )


def insert(conn, corp_code: str, row: QuarterRow, kind: str) -> None:
    upsert_company(conn, corp_code=corp_code, stock_code=f"9{corp_code[-5:]}", name=f"corp {corp_code}")
    upsert_disclosure(conn, row.rcept_no, corp_code, f"test {kind}", row.available_at, kind)
    upsert_financial(conn, corp_code, row)


@pytest.fixture
def db(db_conn):
    db_conn.execute("TRUNCATE companies, disclosures, financials CASCADE")
    return db_conn


@pytest.fixture
def q3_26_prelim() -> QuarterRow:
    p = parse_prelim((FIX / "prelim" / "20261028800036.html").read_text(encoding="utf-8"))
    return QuarterRow(
        fiscal_year=p.fiscal_year,
        quarter=p.quarter,
        status="P",
        basis=p.basis,
        available_at=date(2026, 10, 28),  # 20261028800036 접수일
        revenue=p.revenue,
        op_income=p.op_income,
        net_income_ctl=p.net_income_ctl,
        rcept_no="20261028800036",
    )


@pytest.fixture
def q3_26_final() -> QuarterRow:
    rep = report("00164779_2026_11014_CFS")  # 20261116001715 분기보고서 (2026.09)
    return f_row(rep, rep.three_month, 3)


def test_excludes_quarter_published_after_as_of(db, q3_26_prelim):
    insert(db, CORP, q3_26_prelim, "prelim")

    rows = get_quarterly(db, CORP, date(2026, 10, 27))

    assert rows == []


def test_returns_prelim_on_its_filing_date(db, q3_26_prelim, q3_26_final):
    insert(db, CORP, q3_26_prelim, "prelim")
    insert(db, CORP, q3_26_final, "quarterly")

    rows = get_quarterly(db, CORP, date(2026, 10, 28))

    assert [(r.fiscal_year, r.quarter, r.status) for r in rows] == [(2026, 3, "P")]
    assert rows[0].op_income == 83_333_818_000_000  # 20261028800036 영업이익 83,333,818백만원
    assert rows[0].rcept_no == "20261028800036"


def test_prefers_confirmed_over_prelim_once_report_is_filed(db, q3_26_prelim, q3_26_final):
    insert(db, CORP, q3_26_prelim, "prelim")
    insert(db, CORP, q3_26_final, "quarterly")

    rows = get_quarterly(db, CORP, date(2026, 11, 16))

    assert [(r.status, r.rcept_no) for r in rows] == [("F", "20261116001715")]


def test_returns_quarters_in_time_order_with_q4_from_annual_minus_q3(db, q3_26_prelim):
    q3 = report("00164779_2025_11014_CFS")  # 20251114001805
    annual = report("00164779_2025_11011_CFS")  # 20260317000635
    insert(db, CORP, q3_26_prelim, "prelim")
    insert(db, CORP, f_row(annual, q4_standalone(annual, q3), 4), "annual")
    insert(db, CORP, f_row(q3, q3.three_month, 3), "quarterly")

    rows = get_quarterly(db, CORP, date(2026, 10, 28))

    assert [(r.fiscal_year, r.quarter) for r in rows] == [(2025, 3), (2025, 4), (2026, 3)]
    assert rows[1].available_at == date(2026, 3, 17)


def test_ignores_other_companies(db, q3_26_prelim):
    insert(db, CORP, q3_26_prelim, "prelim")
    other = report("00126380_2026_11014_CFS")  # 20261116001482
    insert(db, OTHER_CORP, f_row(other, other.three_month, 3), "quarterly")

    rows = get_quarterly(db, CORP, date(2026, 12, 21))

    assert [r.rcept_no for r in rows] == ["20261028800036"]


def test_raises_when_consolidated_and_separate_rows_mix(db, q3_26_prelim):
    ofs = report("00164779_2025_11014_OFS", basis="OFS")  # 같은 20251114001805의 별도 재무
    insert(db, CORP, f_row(ofs, ofs.three_month, 3), "quarterly")
    insert(db, CORP, q3_26_prelim, "prelim")

    with pytest.raises(BasisMismatchError):
        get_quarterly(db, CORP, date(2026, 10, 28))


def test_confirmed_wins_when_filed_on_same_day_as_prelim(db):
    # corp 00161383 1Q26: 잠정 20260515801516과 분기보고서 20260515001572가 같은 날(2026-05-15) 접수됨
    p = parse_prelim((FIX / "prelim" / "20260515801516.html").read_text(encoding="utf-8"))
    prelim = QuarterRow(fiscal_year=p.fiscal_year, quarter=p.quarter, status="P", basis=p.basis,
                        available_at=date(2026, 5, 15), revenue=p.revenue, op_income=p.op_income,
                        net_income_ctl=p.net_income_ctl, rcept_no="20260515801516")  # fmt: skip
    q1 = report("00161383_2026_11013_CFS")
    insert(db, "00161383", prelim, "prelim")
    insert(db, "00161383", f_row(q1, q1.three_month, 1), "quarterly")

    rows = get_quarterly(db, "00161383", date(2026, 5, 15))

    assert [(r.fiscal_year, r.quarter, r.status, r.rcept_no) for r in rows] == [(2026, 1, "F", "20260515001572")]
