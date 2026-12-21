import pytest
from fastapi.testclient import TestClient

from api import main
from fingraph.config import ConfigError

pytestmark = pytest.mark.unit


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "load_dotenv", lambda: None)  # 로컬 .env를 읽지 않는다
    for name, value in {
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
        "OLLAMA_HOST": "http://ollama:11434",
    }.items():
        monkeypatch.setenv(name, value)
    with TestClient(main.app) as c:
        yield c


def test_health_ok_when_db_and_ollama_ok(client, monkeypatch):
    monkeypatch.setattr(main, "check_db", lambda params: main.OK)
    monkeypatch.setattr(main, "check_ollama", lambda host, model: main.OK)

    resp = client.get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok", "ollama": "ok", "neo4j": "미설정"}


def test_health_503_when_db_down(client, monkeypatch):
    monkeypatch.setattr(main, "check_db", lambda params: main.ERROR)
    monkeypatch.setattr(main, "check_ollama", lambda host, model: main.OK)

    resp = client.get("/health")

    assert resp.status_code == 503
    assert resp.json()["db"] == "error"


def test_startup_fails_without_db_password(monkeypatch):
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    monkeypatch.setenv("POSTGRES_USER", "u")
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)

    with pytest.raises(ConfigError, match="POSTGRES_PASSWORD"), TestClient(main.app):
        pass


def test_check_ollama_matches_latest_tag(monkeypatch):
    class Resp:
        def raise_for_status(self) -> None: ...

        def json(self) -> dict:
            return {"models": [{"name": "bge-m3:latest"}]}  # 2026-12-21 로컬 /api/tags 실측 형태

    monkeypatch.setattr(main.requests, "get", lambda url, timeout: Resp())

    assert main.check_ollama("http://x", "bge-m3") == main.OK
    assert main.check_ollama("http://x", "nomic-embed-text") == main.ERROR


def test_check_db_reports_error_when_unreachable():
    params = {"host": "127.0.0.1", "user": "u", "password": "p", "dbname": "d", "port": "1"}

    assert main.check_db(params) == main.ERROR


@pytest.mark.parametrize("ollama_value", [None, "", "   "])
def test_health_ok_when_ollama_host_unset_for_ec2_bedrock_only(monkeypatch, ollama_value):
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    monkeypatch.setattr(main, "check_db", lambda params: main.OK)
    monkeypatch.setattr(main, "check_ollama", lambda host, model: pytest.fail("OLLAMA_HOST 미설정 시 호출 금지"))
    for name, value in {
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
    }.items():
        monkeypatch.setenv(name, value)
    if ollama_value is None:
        monkeypatch.delenv("OLLAMA_HOST", raising=False)
    else:
        monkeypatch.setenv("OLLAMA_HOST", ollama_value)

    with TestClient(main.app) as c:
        resp = c.get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok", "ollama": "미설정", "neo4j": "미설정"}


def test_health_503_when_db_down_and_ollama_unset(monkeypatch):
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    monkeypatch.setattr(main, "check_db", lambda params: main.ERROR)
    for name, value in {
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)

    with TestClient(main.app) as c:
        resp = c.get("/health")

    assert resp.status_code == 503
    assert resp.json() == {"status": "error", "db": "error", "ollama": "미설정", "neo4j": "미설정"}
