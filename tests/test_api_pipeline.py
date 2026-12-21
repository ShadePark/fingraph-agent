"""실제 LangGraph 파이프라인 연동 서비스(PipelineDraftService) 단위 테스트.

LLM은 mock(FakeLLM)으로 대체하고, 실제 Bedrock·DB 네트워크 호출 없이 동작을 검증한다.
근거 조회는 인메모리 캐시 대신 DB drafts.retrieval 컬럼(+ chunks 원문)에서 직접 읽는다.
"""

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from api import main, router
from api.mock_service import MockDraftService
from api.pipeline_service import PipelineDraftService
from api.service import is_use_mock
from fingraph.config import load_analysts, load_app_config
from fingraph.llm.llm_client import LLMError, LLMResult
from fingraph.schemas import (
    DraftOutput,
    DraftResponse,
    KGEdge,
    KGPath,
    RetrievedChunk,
    SourcedLine,
    VerifierReport,
)

pytestmark = pytest.mark.unit

SAMPLE_DRAFT_ID = "11111111-1111-4111-8111-111111111111"
UNKNOWN_DRAFT_ID = "00000000-0000-4000-8000-000000009999"

SAMPLE_CHUNK = RetrievedChunk(
    chunk_id=101,
    doc_id="SYN_memo_2026Q3.md",
    source_type="memo",
    doc_name="가상 탐방 메모",
    doc_date=date(2026, 10, 20),
    corp_code="00164779",
    text="HBM 수요 확대가 수익성을 견인했다.",
    is_synthetic=True,
)
SAMPLE_KG_PATH = KGPath(
    edges=(
        KGEdge(
            source="KR:000660",
            relation="SUPPLIES_TO",
            target="EXT:GPU_CUSTOMER",
            source_doc="SYN_memo_2026Q3.md",
            source_date=date(2026, 10, 20),
            evidence="HBM3E 공급 확대",
            is_synthetic=True,
        ),
        KGEdge(
            source="EXT:GPU_CUSTOMER",
            relation="AFFECTS",
            target="KR:042700",
            source_doc="SYN_memo_2026Q3.md",
            source_date=date(2026, 10, 20),
            evidence="후공정 장비 발주 증가",
            is_synthetic=True,
        ),
    )
)
SAMPLE_RETRIEVAL_JSON: dict[str, Any] = {
    "query": "실적 배경과 HBM 동인",
    "filings": ["20261028800036"],
    "chunks": [SAMPLE_CHUNK.model_dump(mode="json", exclude={"text"})],
    "kg_paths": [
        [
            "KR:000660",
            "SUPPLIES_TO",
            "EXT:GPU_CUSTOMER",
            "EXT:GPU_CUSTOMER",
            "AFFECTS",
            "KR:042700",
        ]
    ],
}
SAMPLE_OUTPUT = DraftOutput(
    signal="3Q26P 영업이익은 83,334십억원으로 QoQ 37.6% 늘었다.",
    key="HBM 수요 확대가 수익성을 견인했다.",
    key_source_ids=["SYN_memo_2026Q3.md"],
    step="후공정 장비 공급사 수주 흐름을 점검한다.",
    context=[SourcedLine(text="HBM3E 출하가 증가했다.", source_ids=["SYN_memo_2026Q3.md"])],
)
SAMPLE_REPORT = VerifierReport(
    detected=1,
    corrected=1,
    attempts=2,
    final_status="pass",
    errors=[],
)
SAMPLE_MD = (
    "# 000660 3Q26P 실적 코멘트 초안\n"
    "> 증권사 리서치 구조 참고 · AI 초안 (추정치·투자의견 미포함)\n\n"
    "### 분기 연결 실적 추이 (단위: 십억원)\n"
    "| 구분 | 3Q25 | 2Q26 | 3Q26P | QoQ | YoY |\n"
    "| :--- | ---: | ---: | ---: | ---: | ---: |\n"
    "| 영업이익 | 11,383 | 60,543 | 83,334 | 37.6% | 632.1% |\n"
    "자료: 전자공시(접수번호 20261028800036)\n"
)


class FakeLLM:
    """실제 Bedrock/Ollama 대신 주입하는 가짜 LLM."""

    def generate(self, system: str, user: str, json_schema: dict | None, temperature=0.0, max_tokens=1500) -> LLMResult:
        return LLMResult("{}", SAMPLE_OUTPUT.model_dump(), "fake-llm", 12, 10, 10)


class _FakeResult:
    def __init__(self, one: Any = None, many: list[Any] | None = None) -> None:
        self._one = one
        self._many = many if many is not None else []

    def fetchone(self) -> Any:
        return self._one

    def fetchall(self) -> list[Any]:
        return list(self._many)


class FakeConn:
    """SQL 파라미터 바인딩과 call_quota·drafts·chunks·feedback_logs 쿼리를 흉내 내는 가짜 연결."""

    def __init__(
        self,
        *,
        quota_remaining: int = 20,
        draft_rows: list[dict[str, Any]] | None = None,
        chunk_texts: dict[int, str] | None = None,
    ) -> None:
        self.quota_remaining = quota_remaining
        self.quota_calls: list[tuple[Any, ...]] = []
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.draft_rows = draft_rows if draft_rows is not None else []
        self.chunk_texts = chunk_texts if chunk_texts is not None else {}
        self.feedback_inserts: list[tuple[Any, ...]] = []
        self.committed = 0

    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def cursor(self, row_factory: Any = None) -> "FakeConn":
        return self

    def commit(self) -> None:
        self.committed += 1

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakeResult:
        self.executed.append((sql, params))
        if "INTO call_quota" in sql:
            self.quota_calls.append(params)
            if self.quota_remaining <= 0:
                return _FakeResult(one=None)
            self.quota_remaining -= 1
            return _FakeResult(one=(20 - self.quota_remaining,))

        if "SELECT retrieval, as_of FROM drafts" in sql:
            target = str(params[0])
            for row in self.draft_rows:
                if str(row["draft_id"]) == target:
                    return _FakeResult(one=(row.get("retrieval"), row["as_of"]))
            return _FakeResult(one=None)

        if "SELECT chunk_id, text FROM chunks" in sql:
            ids = params[0]
            as_of = params[1] if len(params) > 1 else None
            matched = []
            for cid in ids:
                entry = self.chunk_texts.get(cid)
                if entry is None:
                    continue
                if isinstance(entry, tuple):
                    text, doc_date = entry
                    if as_of is not None and doc_date > as_of:
                        continue
                    matched.append((cid, text))
                else:
                    matched.append((cid, entry))
            return _FakeResult(many=matched)

        if "SELECT model_id, prompt_version FROM drafts" in sql:
            target = str(params[0])
            for row in self.draft_rows:
                if str(row["draft_id"]) == target:
                    return _FakeResult(one=(row["model_id"], row["prompt_version"]))
            return _FakeResult(one=None)

        if "INTO feedback_logs" in sql:
            self.feedback_inserts.append(params)
            return _FakeResult(one=(len(self.feedback_inserts), datetime.now(UTC)))

        if "FROM drafts d" in sql:
            if "WHERE d.draft_id = %s" in sql:
                target = str(params[0])
                match = next((r for r in self.draft_rows if str(r["draft_id"]) == target), None)
                return _FakeResult(one=match)
            if "WHERE d.analyst_id = %s" in sql:
                analyst_id, stock_code, fy, q = params[:4]
                as_of = params[4] if len(params) > 4 else None
                for row in self.draft_rows:
                    if (row["analyst_id"], row["stock_code"], row["fiscal_year"], row["quarter"]) != (
                        analyst_id,
                        stock_code,
                        fy,
                        q,
                    ):
                        continue
                    if as_of is not None and row["as_of"] > as_of:
                        continue
                    return _FakeResult(one=row)
                return _FakeResult(one=None)
            as_of = params[0] if params else None
            filtered = [r for r in self.draft_rows if as_of is None or r["as_of"] <= as_of]
            return _FakeResult(many=filtered)

        return _FakeResult()


def _sample_db_row(retrieval: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "draft_id": UUID(SAMPLE_DRAFT_ID),
        "analyst_id": "memory",
        "stock_code": "000660",
        "fiscal_year": 2026,
        "quarter": 3,
        "pipeline": "fingraph",
        "model_id": "fake-llm",
        "prompt_version": "draft_v1",
        "as_of": date(2026, 10, 28),
        "output_json": SAMPLE_OUTPUT.model_dump(),
        "output_md": SAMPLE_MD,
        "verifier_report": SAMPLE_REPORT.model_dump(),
        "retrieval": retrieval,
        "latency_ms": 120,
    }


def _make_client_with_service(monkeypatch, service: PipelineDraftService):
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    monkeypatch.delenv("USE_MOCK", raising=False)
    for name, value in {
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
        "OLLAMA_HOST": "http://ollama:11434",
    }.items():
        monkeypatch.setenv(name, value)
    client = TestClient(main.app)
    client.__enter__()
    main.app.state.draft_service = service
    return client


def test_default_mode_selects_pipeline_service_and_use_mock_true_selects_mock(monkeypatch):
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    for name, value in {
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
        "OLLAMA_HOST": "http://ollama:11434",
    }.items():
        monkeypatch.setenv(name, value)

    monkeypatch.delenv("USE_MOCK", raising=False)
    assert is_use_mock() is False
    with TestClient(main.app):
        assert isinstance(main.app.state.draft_service, PipelineDraftService)
        assert not hasattr(main.app.state.draft_service, "_evidence_cache")

    monkeypatch.setenv("USE_MOCK", "true")
    assert is_use_mock() is True
    with TestClient(main.app):
        assert isinstance(main.app.state.draft_service, MockDraftService)


def test_pipeline_live_runs_langgraph_and_reads_evidence_from_drafts_retrieval(monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "demo-pass")
    conn = FakeConn(quota_remaining=5, chunk_texts={101: SAMPLE_CHUNK.text})
    invoked: list[tuple[Any, ...]] = []

    def fake_run_draft(deps, analyst_id, stock_code, fy, q, as_of=None):
        invoked.append((analyst_id, stock_code, fy, q, as_of, isinstance(deps.llm, FakeLLM)))
        # 실제 save 노드가 drafts.retrieval에 저장하는 동작을 시뮬레이션한다
        conn.draft_rows.append(_sample_db_row(retrieval=SAMPLE_RETRIEVAL_JSON))
        return {
            "draft_id": SAMPLE_DRAFT_ID,
            "model_id": "fake-llm",
            "as_of": as_of or date(2026, 10, 28),
            "output": SAMPLE_OUTPUT,
            "output_md": SAMPLE_MD,
            "report": SAMPLE_REPORT,
            "chunks": [SAMPLE_CHUNK],
            "kg_paths": [SAMPLE_KG_PATH],
        }

    service = PipelineDraftService(
        db_params={},
        config=load_app_config(),
        analysts=load_analysts(),
        connect_fn=lambda: conn,
        llm_factory=lambda cfg: FakeLLM(),
        run_draft_fn=fake_run_draft,
    )
    client = _make_client_with_service(monkeypatch, service)
    try:
        resp = client.post(
            "/drafts",
            json={"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"},
            headers={"X-Access-Code": "demo-pass"},
        )
        ev_resp = client.get(f"/drafts/{SAMPLE_DRAFT_ID}/evidence")
    finally:
        client.__exit__(None, None, None)

    assert resp.status_code == 200
    draft = DraftResponse.model_validate(resp.json())
    assert str(draft.draft_id) == SAMPLE_DRAFT_ID
    assert draft.verifier_report is not None
    assert draft.verifier_report.attempts == 2
    assert invoked == [("memory", "000660", 2026, 3, None, True)]
    assert conn.quota_calls[0][1] == 20

    assert ev_resp.status_code == 200
    ev = ev_resp.json()
    assert len(ev["chunks"]) == 1
    assert ev["chunks"][0]["chunk_id"] == 101
    assert ev["chunks"][0]["doc_id"] == "SYN_memo_2026Q3.md"
    assert ev["chunks"][0]["text"] == SAMPLE_CHUNK.text
    assert ev["chunks"][0]["is_synthetic"] is True
    assert len(ev["kg_paths"]) == 1
    assert ev["kg_paths"][0]["edges"][0]["source"] == "KR:000660"
    assert ev["kg_paths"][0]["edges"][0]["relation"] == "SUPPLIES_TO"
    assert ev["kg_paths"][0]["edges"][0]["is_synthetic"] is True
    assert ev["kg_paths"][0]["edges"][1]["target"] == "KR:042700"
    assert ev["kg_paths"][0]["edges"][1]["is_synthetic"] is True


def test_pipeline_evidence_survives_restart_by_reading_db_retrieval_directly(monkeypatch):
    # 새로운 PipelineDraftService 인스턴스(재시작 상황)에서도 DB drafts.retrieval에서 바로 복원한다
    conn = FakeConn(
        draft_rows=[_sample_db_row(retrieval=SAMPLE_RETRIEVAL_JSON)],
        chunk_texts={101: SAMPLE_CHUNK.text},
    )
    service = PipelineDraftService(
        db_params={},
        config=load_app_config(),
        analysts=load_analysts(),
        connect_fn=lambda: conn,
        llm_factory=lambda cfg: FakeLLM(),
    )
    client = _make_client_with_service(monkeypatch, service)
    try:
        ev_resp = client.get(f"/drafts/{SAMPLE_DRAFT_ID}/evidence")
    finally:
        client.__exit__(None, None, None)

    assert ev_resp.status_code == 200
    ev = ev_resp.json()
    assert ev["chunks"][0]["chunk_id"] == 101
    assert ev["chunks"][0]["text"] == SAMPLE_CHUNK.text
    assert len(ev["kg_paths"]) == 1


def test_pipeline_live_enforces_access_code_and_daily_cap_without_calling_llm(monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "demo-pass")
    conn = FakeConn(quota_remaining=0)
    run_called = False

    def fail_if_called(*args, **kwargs):
        nonlocal run_called
        run_called = True
        raise AssertionError("run_draft가 호출되면 안 됨")

    service = PipelineDraftService(
        db_params={},
        config=load_app_config(),
        analysts=load_analysts(),
        connect_fn=lambda: conn,
        llm_factory=lambda cfg: FakeLLM(),
        run_draft_fn=fail_if_called,
    )
    client = _make_client_with_service(monkeypatch, service)
    try:
        unauth = client.post(
            "/drafts",
            json={"analyst_id": "equipment", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"},
        )
        capped = client.post(
            "/drafts",
            json={"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"},
            headers={"X-Access-Code": "demo-pass"},
        )
    finally:
        client.__exit__(None, None, None)

    assert unauth.status_code == 401
    assert capped.status_code == 429
    assert run_called is False


def test_pipeline_cached_respects_as_of_filter(monkeypatch):
    conn = FakeConn(draft_rows=[_sample_db_row()])
    service = PipelineDraftService(
        db_params={},
        config=load_app_config(),
        analysts=load_analysts(),
        connect_fn=lambda: conn,
        llm_factory=lambda cfg: FakeLLM(),
    )
    client = _make_client_with_service(monkeypatch, service)
    try:
        early = client.post(
            "/drafts",
            json={
                "analyst_id": "memory",
                "stock_code": "000660",
                "fy": 2026,
                "q": 3,
                "as_of": "2026-10-27",
                "mode": "cached",
            },
        )
        exact = client.post(
            "/drafts",
            json={
                "analyst_id": "memory",
                "stock_code": "000660",
                "fy": 2026,
                "q": 3,
                "as_of": "2026-10-28",
                "mode": "cached",
            },
        )
    finally:
        client.__exit__(None, None, None)

    assert early.status_code == 404
    assert exact.status_code == 200
    assert exact.json()["draft_id"] == SAMPLE_DRAFT_ID


def test_pipeline_feedback_and_null_retrieval_evidence_behavior(monkeypatch):
    conn = FakeConn(draft_rows=[_sample_db_row(retrieval=None)])
    service = PipelineDraftService(
        db_params={},
        config=load_app_config(),
        analysts=load_analysts(),
        connect_fn=lambda: conn,
        llm_factory=lambda cfg: FakeLLM(),
    )
    client = _make_client_with_service(monkeypatch, service)
    try:
        fb = client.post(
            "/feedback",
            json={"draft_id": SAMPLE_DRAFT_ID, "is_approved": True, "analyst_edit": "확인 완료"},
        )
        fb_missing = client.post("/feedback", json={"draft_id": UNKNOWN_DRAFT_ID, "is_approved": True})
        ev_null = client.get(f"/drafts/{SAMPLE_DRAFT_ID}/evidence")
        ev_missing = client.get(f"/drafts/{UNKNOWN_DRAFT_ID}/evidence")
    finally:
        client.__exit__(None, None, None)

    assert fb.status_code == 201
    assert fb.json()["model_id"] == "fake-llm"
    assert fb.json()["prompt_version"] == "draft_v1"
    assert fb_missing.status_code == 404
    assert ev_null.status_code == 200
    assert ev_null.json() == {"chunks": [], "kg_paths": []}
    assert ev_missing.status_code == 404


def test_pipeline_live_maps_llm_error_without_leaking_details(monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "demo-pass")
    conn = FakeConn(quota_remaining=5)

    def raise_llm(*args, **kwargs):
        raise LLMError("internal bedrock error /secret/path")

    service = PipelineDraftService(
        db_params={},
        config=load_app_config(),
        analysts=load_analysts(),
        connect_fn=lambda: conn,
        llm_factory=lambda cfg: FakeLLM(),
        run_draft_fn=raise_llm,
    )
    client = _make_client_with_service(monkeypatch, service)
    try:
        resp = client.post(
            "/drafts",
            json={"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"},
            headers={"X-Access-Code": "demo-pass"},
        )
    finally:
        client.__exit__(None, None, None)

    assert resp.status_code == 503
    assert "/secret/path" not in resp.text


def test_pipeline_evidence_filters_out_chunks_and_kg_paths_after_draft_as_of(monkeypatch):
    late_chunk = SAMPLE_CHUNK.model_copy(
        update={"chunk_id": 102, "doc_id": "SYN_future.md", "doc_date": date(2026, 10, 29)}
    )
    valid_path = SAMPLE_KG_PATH.model_dump(mode="json")
    late_path = KGPath(
        edges=(
            SAMPLE_KG_PATH.edges[0],
            SAMPLE_KG_PATH.edges[1].model_copy(update={"source_date": date(2026, 10, 29)}),
        )
    ).model_dump(mode="json")
    retrieval = {
        "query": "실적 동인",
        "filings": ["20261028800036"],
        "chunks": [
            SAMPLE_CHUNK.model_dump(mode="json", exclude={"text"}),
            late_chunk.model_dump(mode="json", exclude={"text"}),
        ],
        "kg_paths": [valid_path, late_path],
    }
    conn = FakeConn(
        draft_rows=[_sample_db_row(retrieval=retrieval)],
        chunk_texts={
            101: (SAMPLE_CHUNK.text, date(2026, 10, 20)),
            102: ("미래 메모 본문", date(2026, 10, 29)),
        },
    )
    service = PipelineDraftService(
        db_params={},
        config=load_app_config(),
        analysts=load_analysts(),
        connect_fn=lambda: conn,
        llm_factory=lambda cfg: FakeLLM(),
    )
    client = _make_client_with_service(monkeypatch, service)
    try:
        ev_resp = client.get(f"/drafts/{SAMPLE_DRAFT_ID}/evidence")
    finally:
        client.__exit__(None, None, None)

    assert ev_resp.status_code == 200
    ev = ev_resp.json()
    assert [c["chunk_id"] for c in ev["chunks"]] == [101]
    assert len(ev["kg_paths"]) == 1
    assert ev["kg_paths"][0]["edges"][1]["source_date"] == "2026-10-20"
    chunk_sqls = [(sql, params) for sql, params in conn.executed if "FROM chunks" in sql]
    assert chunk_sqls
    assert "doc_date <= %s" in chunk_sqls[0][0]
    assert chunk_sqls[0][1][1] == date(2026, 10, 28)


def test_pipeline_evidence_marks_6tuple_kg_path_synthetic_and_preserves_explicit_flags(monkeypatch):
    non_syn_dict = KGPath(
        edges=(
            SAMPLE_KG_PATH.edges[0].model_copy(update={"is_synthetic": False, "source_doc": "20261028800036"}),
            SAMPLE_KG_PATH.edges[1].model_copy(update={"is_synthetic": False, "source_doc": "20261028800036"}),
        )
    ).model_dump(mode="json")
    retrieval = {
        "query": "밸류체인",
        "filings": [],
        "chunks": [],
        "kg_paths": [
            ["KR:000660", "SUPPLIES_TO", "EXT:GPU_CUSTOMER", "EXT:GPU_CUSTOMER", "AFFECTS", "KR:042700"],
            non_syn_dict,
        ],
    }
    conn = FakeConn(draft_rows=[_sample_db_row(retrieval=retrieval)])
    service = PipelineDraftService(
        db_params={},
        config=load_app_config(),
        analysts=load_analysts(),
        connect_fn=lambda: conn,
        llm_factory=lambda cfg: FakeLLM(),
    )
    client = _make_client_with_service(monkeypatch, service)
    try:
        ev_resp = client.get(f"/drafts/{SAMPLE_DRAFT_ID}/evidence")
    finally:
        client.__exit__(None, None, None)

    assert ev_resp.status_code == 200
    paths = ev_resp.json()["kg_paths"]
    assert len(paths) == 2
    assert paths[0]["edges"][0]["is_synthetic"] is True
    assert paths[0]["edges"][1]["is_synthetic"] is True
    assert paths[1]["edges"][0]["is_synthetic"] is False
    assert paths[1]["edges"][1]["is_synthetic"] is False
