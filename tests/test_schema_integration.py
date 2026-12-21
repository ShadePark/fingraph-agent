"""docker compose up 뒤 실제 DB에 schema.sql이 적용됐는지 확인. 실행: pytest -m integration"""

import psycopg
import pytest
from dotenv import load_dotenv

from api.main import db_params

pytestmark = pytest.mark.integration

TABLES = {"companies", "disclosures", "financials", "chunks", "drafts", "feedback_logs", "call_quota"}


def test_schema_tables_and_vector_dim_exist():
    load_dotenv()
    with psycopg.connect(**db_params(), connect_timeout=3) as conn:
        tables = {r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
        dim = conn.execute(
            "SELECT atttypmod FROM pg_attribute WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
        ).fetchone()

    assert TABLES <= tables
    assert dim == (1024,)
