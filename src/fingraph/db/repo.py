"""PostgreSQL 조회. get_quarterly 시그니처는 계약이다 (Claude만 수정, 변경은 docs/contract_requests.md로 요청)."""

from datetime import date

import psycopg

from fingraph.schemas import QuarterRow


def get_quarterly(conn: psycopg.Connection, corp_code: str, as_of: date) -> list[QuarterRow]:
    """as_of 시점에 공개된 분기 실적을 시간순(fiscal_year, quarter)으로 돌려준다. SPEC 4.5 순서:

    1. available_at <= as_of 인 행만 남긴다.
    2. 분기당 1건: F(확정)가 있으면 F, 없으면 P(잠정).
    3. 결과 행들의 basis가 섞이면 fingraph.ingest.financials.BasisMismatchError (CFS/OFS 혼용 금지).

    금액은 원 단위 그대로다. 십억원 변환·OPM·QoQ/YoY는 호출 쪽이 fingraph.metrics로 계산한다.
    """
    raise NotImplementedError("Phase 2 DB 단계에서 구현")
