"""MockDraftService 및 FastAPI 초안·피드백 라우터 단위 테스트."""

import ast
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api import main, mock_service, router
from api.mock_service import MockDraftService
from fingraph.schemas import DraftResponse, FeedbackRequest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parent.parent
PASS_DRAFT_ID = "00000000-0000-4000-8000-000000000001"
WARNING_DRAFT_ID = "00000000-0000-4000-8000-000000000002"
UNKNOWN_DRAFT_ID = "00000000-0000-4000-8000-000000009999"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    for name, value in {
        "USE_MOCK": "true",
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


def test_get_draft_evidence_in_mock_mode_returns_empty_lists_and_404_for_unknown(client):
    ok_resp = client.get(f"/drafts/{PASS_DRAFT_ID}/evidence")
    missing_resp = client.get(f"/drafts/{UNKNOWN_DRAFT_ID}/evidence")

    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"chunks": [], "kg_paths": [], "quotes": []}
    assert missing_resp.status_code == 404


def test_mock_service_get_draft_accepts_uuid_object():
    service = MockDraftService()

    draft = service.get_draft(UUID(PASS_DRAFT_ID))

    assert draft is not None
    assert draft.stock_code == "000660"


def test_app_starts_and_health_succeeds_when_mock_file_missing(monkeypatch, tmp_path):
    missing_path = tmp_path / "missing_mock.json"
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    monkeypatch.setattr(mock_service, "DEFAULT_MOCK_PATH", missing_path)
    monkeypatch.setattr(main, "check_db", lambda params: main.OK)
    monkeypatch.setattr(main, "check_ollama", lambda host, model: main.OK)
    for name, value in {
        "USE_MOCK": "true",
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
        "OLLAMA_HOST": "http://ollama:11434",
    }.items():
        monkeypatch.setenv(name, value)

    with TestClient(main.app) as c:
        health_resp = c.get("/health")
        drafts_resp = c.get("/drafts")
        post_resp = c.post(
            "/drafts",
            json={"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "cached"},
        )

    assert health_resp.status_code == 200
    assert drafts_resp.status_code == 503
    assert post_resp.status_code == 503
    assert str(missing_path) not in drafts_resp.text
    assert "missing_mock.json" not in post_resp.text


def test_post_drafts_live_non_ascii_access_code_returns_403_not_500(client, monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "한글비밀코드")
    payload = {"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"}

    resp = client.post("/drafts", json=payload, headers={"X-Access-Code": "wrong-code"})

    assert resp.status_code == 403
    assert "한글비밀코드" not in resp.text
    with pytest.raises(HTTPException) as exc_info:
        router._verify_access_code("한글접근코드")
    assert exc_info.value.status_code == 403


def test_post_drafts_live_checks_access_code_before_coverage_validation(client, monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "secret-code")
    # equipment의 coverage 밖 종목이지만, live는 인증을 먼저 확인해야 coverage 유출을 막는다
    payload = {"analyst_id": "equipment", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"}

    missing_resp = client.post("/drafts", json=payload)
    wrong_resp = client.post("/drafts", json=payload, headers={"X-Access-Code": "wrong"})

    assert missing_resp.status_code == 401
    assert wrong_resp.status_code == 403


def test_post_drafts_live_returns_429_when_daily_cap_reached(client, monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "secret-code")
    cap = main.app.state.config.demo.daily_cap
    service = main.app.state.mock_service
    for _ in range(cap):
        service.consume_live_quota(cap)

    payload = {"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"}
    resp = client.post("/drafts", json=payload, headers={"X-Access-Code": "secret-code"})

    assert resp.status_code == 429


def test_post_drafts_cached_blocks_future_draft_after_as_of(client):
    # mock_response.json의 as_of는 2026-10-28
    before_payload = {
        "analyst_id": "memory",
        "stock_code": "000660",
        "fy": 2026,
        "q": 3,
        "as_of": "2026-10-27",
        "mode": "cached",
    }
    same_day_payload = {**before_payload, "as_of": "2026-10-28"}

    before_resp = client.post("/drafts", json=before_payload)
    same_day_resp = client.post("/drafts", json=same_day_payload)

    assert before_resp.status_code == 404
    assert same_day_resp.status_code == 200


def test_get_drafts_filters_by_as_of_query_param(client):
    before_resp = client.get("/drafts", params={"as_of": "2026-10-27"})
    on_day_resp = client.get("/drafts", params={"as_of": "2026-10-28"})

    assert before_resp.status_code == 200
    assert before_resp.json() == []
    assert on_day_resp.status_code == 200
    assert len(on_day_resp.json()) == 2


def test_post_drafts_live_returns_503_when_access_code_env_unset(client, monkeypatch):
    monkeypatch.delenv(router.ACCESS_CODE_ENV, raising=False)
    payload = {"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"}

    resp = client.post("/drafts", json=payload, headers={"X-Access-Code": "any-code"})

    assert resp.status_code == 503


def test_mock_service_record_feedback_assigns_unique_ids_concurrently():
    service = MockDraftService()
    req = FeedbackRequest(draft_id=UUID(PASS_DRAFT_ID), is_approved=True)

    with ThreadPoolExecutor(max_workers=8) as pool:
        records = list(pool.map(lambda _: service.record_feedback(req), range(40)))

    assert hasattr(service, "_lock")
    assert sorted(r.id for r in records) == list(range(1, 41))


def test_post_feedback_enforces_analyst_edit_max_length(client):
    too_long = {
        "draft_id": PASS_DRAFT_ID,
        "is_approved": False,
        "error_type": "기타",
        "analyst_edit": "가" * (router.MAX_ANALYST_EDIT_LENGTH + 1),
    }
    at_limit = {**too_long, "analyst_edit": "가" * router.MAX_ANALYST_EDIT_LENGTH}

    long_resp = client.post("/feedback", json=too_long)
    ok_resp = client.post("/feedback", json=at_limit)

    assert long_resp.status_code == 422
    assert ok_resp.status_code == 201
