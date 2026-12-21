"""PostgreSQL 조회·적재. get_quarterly 시그니처는 계약이다 (Claude만 수정, 변경은 docs/contract_requests.md로 요청).

SQL은 모두 파라미터 바인딩. 금액은 원 단위 정수 그대로 넣고 꺼낸다.
"""

from datetime import date
from typing import Any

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


def get_company(conn: psycopg.Connection, stock_code: str) -> tuple[str, str]:
    """(corp_code, name). 적재되지 않은 종목이면 ValueError."""
    row = conn.execute("SELECT corp_code, name FROM companies WHERE stock_code = %s", (stock_code,)).fetchone()
    if row is None:
        raise ValueError(f"companies에 {stock_code} 없음: dart_ingest를 먼저 실행")
    return row[0], row[1]


def default_as_of(conn: psycopg.Connection, corp_code: str, fiscal_year: int, quarter: int) -> date:
    """SPEC 4.6 기본값: 해당 분기 실적 공시 접수일(잠정이 있으면 잠정실적 공시일 = 가장 이른 접수일)."""
    row = conn.execute(
        "SELECT min(available_at) FROM financials WHERE corp_code = %s AND fiscal_year = %s AND quarter = %s",
        (corp_code, fiscal_year, quarter),
    ).fetchone()
    if row is None or row[0] is None:
        raise ValueError(f"{corp_code} {quarter}Q{fiscal_year % 100:02d} 실적 공시가 없어 as_of 기본값을 정할 수 없음")
    return row[0]


def get_disclosures(conn: psycopg.Connection, rcept_nos: list[str]) -> dict[str, tuple[str, date]]:
    """rcept_no → (report_nm, rcept_dt). 출처 줄에 공시명과 접수일을 쓰기 위해 쓴다."""
    rows = conn.execute(
        "SELECT rcept_no, report_nm, rcept_dt FROM disclosures WHERE rcept_no = ANY(%s)", (rcept_nos,)
    ).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def insert_draft(conn: psycopg.Connection, draft: dict[str, Any]) -> str:
    """drafts 한 행. draft_id(UUID)는 DB가 만든다. 연결이 autocommit이 아니어도 저장되도록 트랜잭션으로 감싼다."""
    with conn.transaction():
        row = conn.execute(
            """
            INSERT INTO drafts (analyst_id, corp_code, fiscal_year, quarter, pipeline, model_id, prompt_version, as_of,
                                output_json, output_md, attempts, verifier_report, retrieval, latency_ms)
            VALUES (%(analyst_id)s, %(corp_code)s, %(fiscal_year)s, %(quarter)s, %(pipeline)s, %(model_id)s,
                    %(prompt_version)s, %(as_of)s, %(output_json)s, %(output_md)s, %(attempts)s,
                    %(verifier_report)s, %(retrieval)s, %(latency_ms)s)
            RETURNING draft_id
            """,
            draft,
        ).fetchone()
    return str(row[0])
