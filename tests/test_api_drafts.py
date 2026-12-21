"""MockDraftService 및 FastAPI 초안·피드백 라우터 단위 테스트."""

import ast
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from api import main, router
from api.mock_service import MockDraftService
from fingraph.schemas import DraftResponse

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parent.parent
PASS_DRAFT_ID = "00000000-0000-4000-8000-000000000001"
WARNING_DRAFT_ID = "00000000-0000-4000-8000-000000000002"
UNKNOWN_DRAFT_ID = "00000000-0000-4000-8000-000000009999"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    for name, value in {
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
        "OLLAMA_HOST": "http://ollama:11434",
    }.items():
        monkeypatch.setenv(name, value)
    with TestClient(main.app) as c:
        yield c


def test_mock_service_loads_pass_and_warning_drafts():
    service = MockDraftService()

    drafts = service.list_drafts()

    assert len(drafts) == 2
    assert all(isinstance(d, DraftResponse) for d in drafts)
    assert sorted(d.verifier_report.final_status for d in drafts if d.verifier_report) == ["pass", "warning"]


def test_get_analysts_returns_configured_profiles(client):
    resp = client.get("/analysts")

    assert resp.status_code == 200
    body = resp.json()
    ids = {item["analyst_id"] for item in body}
    assert {"memory", "equipment"}.issubset(ids)


def test_get_drafts_lists_all_mock_drafts(client):
    resp = client.get("/drafts")

    assert resp.status_code == 200
    items = [DraftResponse.model_validate(item) for item in resp.json()]
    assert [str(item.draft_id) for item in items] == [PASS_DRAFT_ID, WARNING_DRAFT_ID]


@pytest.mark.parametrize(
    ("draft_id", "expected_status"),
    [(PASS_DRAFT_ID, "pass"), (WARNING_DRAFT_ID, "warning")],
)
def test_get_draft_by_id_returns_draft_response(client, draft_id, expected_status):
    resp = client.get(f"/drafts/{draft_id}")

    assert resp.status_code == 200
    draft = DraftResponse.model_validate(resp.json())
    assert str(draft.draft_id) == draft_id
    assert draft.verifier_report is not None
    assert draft.verifier_report.final_status == expected_status


def test_get_draft_by_unknown_id_returns_404(client):
    resp = client.get(f"/drafts/{UNKNOWN_DRAFT_ID}")

    assert resp.status_code == 404


def test_post_drafts_cached_returns_matching_mock_draft(client):
    payload = {"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "cached"}

    resp = client.post("/drafts", json=payload)

    assert resp.status_code == 200
    draft = DraftResponse.model_validate(resp.json())
    assert str(draft.draft_id) == PASS_DRAFT_ID


def test_post_drafts_rejects_stock_outside_analyst_coverage(client):
    payload = {"analyst_id": "equipment", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "cached"}

    resp = client.post("/drafts", json=payload)

    assert resp.status_code == 400


def test_post_drafts_rejects_unknown_analyst(client):
    payload = {"analyst_id": "unknown", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "cached"}

    resp = client.post("/drafts", json=payload)

    assert resp.status_code == 400


def test_post_drafts_cached_returns_404_when_no_cached_result(client):
    payload = {"analyst_id": "memory", "stock_code": "005930", "fy": 2026, "q": 3, "mode": "cached"}

    resp = client.post("/drafts", json=payload)

    assert resp.status_code == 404


def test_post_drafts_live_requires_access_code_header(client, monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "secret-code")
    payload = {"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"}

    resp = client.post("/drafts", json=payload)

    assert resp.status_code == 401
    assert "secret-code" not in resp.text


def test_post_drafts_live_rejects_wrong_access_code_without_leaking_secret(client, monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "secret-code")
    payload = {"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"}

    resp = client.post("/drafts", json=payload, headers={"X-Access-Code": "wrong-code"})

    assert resp.status_code == 403
    assert "secret-code" not in resp.text


def test_post_drafts_live_returns_501_when_access_code_valid(client, monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "secret-code")
    payload = {"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"}

    resp = client.post("/drafts", json=payload, headers={"X-Access-Code": "secret-code"})

    assert resp.status_code == 501


def test_post_feedback_resolves_model_and_prompt_version_from_draft(client):
    payload = {
        "draft_id": WARNING_DRAFT_ID,
        "is_approved": False,
        "error_type": "기타",
        "analyst_edit": "Step 문장 수정 필요",
    }

    resp = client.post("/feedback", json=payload)

    assert resp.status_code == 201
    body = resp.json()
    assert body["draft_id"] == WARNING_DRAFT_ID
    assert body["model_id"] == "us.anthropic.claude-sonnet-4-6"
    assert body["prompt_version"] == "draft_v1"
    assert body["is_approved"] is False
    assert body["error_type"] == "기타"
    assert len(main.app.state.mock_service.list_feedback()) == 1


def test_post_feedback_rejects_client_supplied_model_id(client):
    payload = {
        "draft_id": PASS_DRAFT_ID,
        "is_approved": True,
        "model_id": "forged-model",
    }

    resp = client.post("/feedback", json=payload)

    assert resp.status_code == 422


def test_post_feedback_returns_404_for_unknown_draft(client):
    payload = {"draft_id": UNKNOWN_DRAFT_ID, "is_approved": True}

    resp = client.post("/feedback", json=payload)

    assert resp.status_code == 404


def test_new_api_and_ui_modules_do_not_import_db_or_agent():
    target_files = [
        REPO_ROOT / "api" / "mock_service.py",
        REPO_ROOT / "api" / "router.py",
        REPO_ROOT / "ui" / "api_client.py",
        REPO_ROOT / "ui" / "formatting.py",
        REPO_ROOT / "ui" / "app.py",
    ]
    forbidden_prefixes = ("fingraph.db", "fingraph.agent")

    for path in target_files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
        for mod in imported:
            assert not mod.startswith(forbidden_prefixes), f"{path.name}이 금지 모듈 {mod}를 import함"
            if path.parent.name == "ui":
                assert mod != "api.mock_service", f"{path.name}이 api.mock_service로 폴백 import함"


def test_mock_service_get_draft_accepts_uuid_object():
    service = MockDraftService()

    draft = service.get_draft(UUID(PASS_DRAFT_ID))

    assert draft is not None
    assert draft.stock_code == "000660"
