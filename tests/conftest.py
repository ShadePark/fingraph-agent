"""pytest 공용 설정 (Claude만 수정). 테스트는 fingraph_test DB만 쓰고, 이름이 _test로 끝나지 않으면 바로 멈춘다."""

import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from dotenv import load_dotenv
from psycopg import sql

from fingraph.config import db_params

ROOT = Path(__file__).resolve().parents[1]
TEST_DB = "fingraph_test"
MAINTENANCE_DB = "postgres"
SCHEMA_SQL = ROOT / "src" / "fingraph" / "db" / "schema.sql"
EXIT_WRONG_DB = 3


def is_test_db(name: str) -> bool:
    return name.endswith("_test")


def _stop_unless_test_db(name: str) -> None:
    if not is_test_db(name):
        pytest.exit(
            f"테스트 DB 이름이 _test로 끝나지 않음: {name!r}. 운영 DB 보호를 위해 중단", returncode=EXIT_WRONG_DB
        )


def pytest_configure(config: pytest.Config) -> None:
    load_dotenv(ROOT / ".env")  # 이미 있는 환경변수는 덮어쓰지 않는다
    os.environ["POSTGRES_DB"] = TEST_DB  # .env의 운영 DB 이름 대신 항상 테스트 DB
    _stop_unless_test_db(os.environ["POSTGRES_DB"])


def _ensure_database(params: dict[str, str]) -> None:
    with psycopg.connect(**{**params, "dbname": MAINTENANCE_DB}, autocommit=True, connect_timeout=3) as conn:
        found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (params["dbname"],)).fetchone()
        if found is None:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(params["dbname"])))


@pytest.fixture(scope="session")
def db_conn() -> Iterator[psycopg.Connection]:
    """fingraph_test를 비우고 schema.sql을 새로 적용한 연결. integration 테스트 전용."""
    params = db_params()
    _stop_unless_test_db(params["dbname"])  # 접속 직전에 한 번 더 확인 (DROP SCHEMA 전)
    _ensure_database(params)
    with psycopg.connect(**params, autocommit=True, connect_timeout=3) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
        yield conn
