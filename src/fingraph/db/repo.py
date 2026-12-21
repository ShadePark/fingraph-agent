"""PostgreSQL 조회·적재. get_quarterly 시그니처는 계약이다 (Claude만 수정, 변경은 docs/contract_requests.md로 요청).

SQL은 모두 파라미터 바인딩. 금액은 원 단위 정수 그대로 넣고 꺼낸다.
"""

from datetime import date

import psycopg
from psycopg.rows import dict_row

from fingraph.ingest.financials import BasisMismatchError
from fingraph.schemas import QuarterRow

# SPEC 4.5: as_of 이하만 남기고(1) 분기당 F 우선 1건(2). 계산(3)은 호출 쪽이 fingraph.metrics로 한다.
_QUARTERLY_SQL = """
WITH avail AS (
  SELECT DISTINCT ON (fiscal_year, quarter)
         fiscal_year, quarter, status, basis, available_at, revenue, op_income, net_income_ctl, rcept_no
  FROM financials
  WHERE corp_code = %(corp_code)s AND available_at <= %(as_of)s
  ORDER BY fiscal_year, quarter, (status = 'F') DESC, available_at DESC
)
SELECT * FROM avail ORDER BY fiscal_year, quarter
"""


def get_quarterly(conn: psycopg.Connection, corp_code: str, as_of: date) -> list[QuarterRow]:
    """as_of 시점에 공개된 분기 실적을 시간순(fiscal_year, quarter)으로 돌려준다. SPEC 4.5 순서:

    1. available_at <= as_of 인 행만 남긴다.
    2. 분기당 1건: F(확정)가 있으면 F, 없으면 P(잠정).
    3. 결과 행들의 basis가 섞이면 fingraph.ingest.financials.BasisMismatchError (CFS/OFS 혼용 금지).

    금액은 원 단위 그대로다. 십억원 변환·OPM·QoQ/YoY는 호출 쪽이 fingraph.metrics로 계산한다.
    """
    if as_of is None:  # available_at <= NULL은 빈 결과가 되므로 조용히 넘기지 않는다
        raise ValueError("as_of가 없음: 호출 쪽에서 SPEC 4.6 기본값(실적 공시 접수일)을 채워야 한다")
    with conn.cursor(row_factory=dict_row) as cur:
        rows = [QuarterRow(**r) for r in cur.execute(_QUARTERLY_SQL, {"corp_code": corp_code, "as_of": as_of})]
    bases = {r.basis for r in rows}
    if len(bases) > 1:
        raise BasisMismatchError(f"{corp_code} as_of {as_of}: 연결·별도 혼용 {sorted(bases)}")
    return rows


def upsert_company(conn: psycopg.Connection, corp_code: str, stock_code: str, name: str) -> None:
    conn.execute(
        """
        INSERT INTO companies (corp_code, stock_code, name) VALUES (%s, %s, %s)
        ON CONFLICT (corp_code) DO UPDATE SET stock_code = EXCLUDED.stock_code, name = EXCLUDED.name
        """,
        (corp_code, stock_code, name),
    )


def upsert_disclosure(
    conn: psycopg.Connection, rcept_no: str, corp_code: str, report_nm: str, rcept_dt: date, kind: str
) -> None:
    conn.execute(
        """
        INSERT INTO disclosures (rcept_no, corp_code, report_nm, rcept_dt, kind) VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (rcept_no) DO UPDATE
        SET corp_code = EXCLUDED.corp_code, report_nm = EXCLUDED.report_nm,
            rcept_dt = EXCLUDED.rcept_dt, kind = EXCLUDED.kind
        """,
        (rcept_no, corp_code, report_nm, rcept_dt, kind),
    )


def upsert_financial(conn: psycopg.Connection, corp_code: str, row: QuarterRow) -> None:
    """(corp_code, fiscal_year, quarter, status)당 1행. 다시 적재하면 같은 키의 값을 덮어쓴다."""
    conn.execute(
        """
        INSERT INTO financials (corp_code, fiscal_year, quarter, status, basis, available_at,
                                revenue, op_income, net_income_ctl, rcept_no)
        VALUES (%(corp_code)s, %(fiscal_year)s, %(quarter)s, %(status)s, %(basis)s, %(available_at)s,
                %(revenue)s, %(op_income)s, %(net_income_ctl)s, %(rcept_no)s)
        ON CONFLICT (corp_code, fiscal_year, quarter, status) DO UPDATE
        SET basis = EXCLUDED.basis, available_at = EXCLUDED.available_at, revenue = EXCLUDED.revenue,
            op_income = EXCLUDED.op_income, net_income_ctl = EXCLUDED.net_income_ctl, rcept_no = EXCLUDED.rcept_no
        """,
        {"corp_code": corp_code, **row.model_dump()},
    )
