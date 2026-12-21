"""docker compose up 뒤 fingraph_test DB에 schema.sql이 적용되는지 확인. 실행: pytest -m integration"""

import pytest

pytestmark = pytest.mark.integration

TABLES = {"companies", "disclosures", "financials", "chunks", "drafts", "feedback_logs", "call_quota"}


def test_schema_tables_and_vector_dim_exist_in_test_db(db_conn):
    db_name = db_conn.execute("SELECT current_database()").fetchone()
    tables = {r[0] for r in db_conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    dim = db_conn.execute(
        "SELECT atttypmod FROM pg_attribute WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
    ).fetchone()

    assert db_name == ("fingraph_test",)
    assert TABLES <= tables
    assert dim == (1024,)
