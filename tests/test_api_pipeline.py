"""실제 LangGraph 파이프라인 연동 서비스(PipelineDraftService) 단위 테스트.

LLM·임베딩·Neo4j Aura·DB는 모두 mock으로 대체해 실제 Bedrock·네트워크 호출 없이 검증한다.
검증 범위:
- B1: 근거 복원 SQL (chunk_id, doc_id, doc_date <= as_of) 비교 + 원문 누락 시 "원문 없음" 및 경고 로그
- B2: retrieval.kg_evidence의 실제 날짜·근거·is_synthetic 복원 (구형 6원소는 보수적 기본값 없이 생략)
- 3: 생성 실패 원인별 HTTP 상태 구분 (400 / 404 / 500 / 502 / 503)
- 4: 실시간 생성 실패 시 일일 호출 횟수(call_quota) 원복
- 5: 실제 검색기(VectorSearch + GraphSearch) 연결 및 요청별 Neo4j 세션·드라이버 정리
"""

import logging
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest
import requests
from fastapi.testclient import TestClient
from neo4j.exceptions import ServiceUnavailable as Neo4jUnavailable

from api import main, router
from api.mock_service import MockDraftService
from api.pipeline_service import MISSING_CHUNK_TEXT, PipelineDraftService
from api.service import is_use_mock
from fingraph.config import ConfigError, load_analysts, load_app_config
from fingraph.embed.search import VectorSearch
from fingraph.ingest.financials import BasisMismatchError
from fingraph.kg.query import GraphSearch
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
            source_date=date(2026, 10, 21),
            evidence="후공정 장비 발주 증가",
            is_synthetic=False,
        ),
    )
)
SAMPLE_RETRIEVAL_JSON: dict[str, Any] = {
    "query": "실적 배경과 HBM 동인",
    "filings": ["20261028800036"],
    "chunks": [SAMPLE_CHUNK.model_dump(mode="json", exclude={"text"})],
    "kg_paths": [["KR:000660", "SUPPLIES_TO", "EXT:GPU_CUSTOMER", "EXT:GPU_CUSTOMER", "AFFECTS", "KR:042700", True]],
    "kg_evidence": [SAMPLE_KG_PATH.model_dump(mode="json")],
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
    def generate(self, system: str, user: str, json_schema: dict | None, temperature=0.0, max_tokens=1500) -> LLMResult:
        return LLMResult("{}", SAMPLE_OUTPUT.model_dump(), "fake-llm", 12, 10, 10)


class FakeEmbedder:
    def __call__(self, texts: list[str]) -> list[list[float]]:
        return [[0.1] * 1024 for _ in texts]


class FakeNeo4jSession:
    def __init__(self) -> None:
        self.closed = False

    def __enter__(self) -> "FakeNeo4jSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.closed = True

    def run(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        return []


class FakeNeo4jDriver:
    def __init__(self) -> None:
        self.closed = False
        self.sessions: list[FakeNeo4jSession] = []

    def __enter__(self) -> "FakeNeo4jDriver":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.closed = True

    def session(self) -> FakeNeo4jSession:
        sess = FakeNeo4jSession()
        self.sessions.append(sess)
        return sess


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
        quota_used: int = 0,
        draft_rows: list[dict[str, Any]] | None = None,
        chunk_rows: list[tuple[int, str, str, date]] | None = None,
    ) -> None:
        self.quota_used = quota_used
        self.quota_calls: list[tuple[Any, ...]] = []
        self.quota_releases: list[tuple[Any, ...]] = []
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.draft_rows = draft_rows if draft_rows is not None else []
        self.chunk_rows = chunk_rows if chunk_rows is not None else []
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
            daily_cap = int(params[1])
            if self.quota_used >= daily_cap:
                return _FakeResult(one=None)
            self.quota_used += 1
            return _FakeResult(one=(self.quota_used,))

        if "UPDATE call_quota" in sql:
            self.quota_releases.append(params)
            self.quota_used = max(self.quota_used - 1, 0)
            return _FakeResult()

        if "SELECT retrieval, as_of FROM drafts" in sql:
            target = str(params[0])
            for row in self.draft_rows:
                if str(row["draft_id"]) == target:
                    return _FakeResult(one=(row.get("retrieval"), row["as_of"]))
            return _FakeResult(one=None)

        if "SELECT chunk_id, doc_id, text" in sql:
            chunk_ids, doc_ids, as_of = params
            matched = [
                (cid, did, text)
                for cid, did, text, doc_date in self.chunk_rows
                if cid in chunk_ids and did in doc_ids and doc_date <= as_of
            ]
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
            if "d.draft_id = %s" in sql:
                target = str(params[0])
                match = next((r for r in self.draft_rows if str(r["draft_id"]) == target), None)
                return _FakeResult(one=match)
            if "d.analyst_id = %s" in sql:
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


def _make_service(conn: FakeConn, driver: FakeNeo4jDriver | None = None, **overrides: Any) -> PipelineDraftService:
    drv = driver if driver is not None else FakeNeo4jDriver()
    kwargs: dict[str, Any] = {
        "db_params": {},
        "config": load_app_config(),
        "analysts": load_analysts(),
        "connect_fn": lambda: conn,
        "llm_factory": lambda cfg: FakeLLM(),
        "embedder_factory": FakeEmbedder,
        "kg_driver_factory": lambda: drv,
    }
    kwargs.update(overrides)
    return PipelineDraftService(**kwargs)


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


def test_pipeline_live_wires_real_vector_and_graph_search_and_closes_neo4j(monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "demo-pass")
    conn = FakeConn(
        quota_used=0,
        chunk_rows=[(101, "SYN_memo_2026Q3.md", SAMPLE_CHUNK.text, date(2026, 10, 20))],
    )
    driver = FakeNeo4jDriver()
    captured: list[tuple[Any, ...]] = []

    def fake_run_draft(deps, analyst_id, stock_code, fy, q, as_of=None):
        captured.append(
            (
                isinstance(deps.llm, FakeLLM),
                isinstance(deps.retrieve_chunks, VectorSearch),
                isinstance(deps.retrieve_kg, GraphSearch),
                deps.retrieve_chunks.conn is conn,
                deps.retrieve_kg.session is driver.sessions[0],
            )
        )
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

    service = _make_service(conn, driver, run_draft_fn=fake_run_draft)
    client = _make_client_with_service(monkeypatch, service)
    try:
        resp = client.post(
            "/drafts",
            json={"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"},
            headers={"X-Access-Code": "demo-pass"},
        )
    finally:
        client.__exit__(None, None, None)

    assert resp.status_code == 200
    DraftResponse.model_validate(resp.json())
    assert captured == [(True, True, True, True, True)]
    assert driver.closed is True
    assert len(driver.sessions) == 1 and driver.sessions[0].closed is True
    assert conn.quota_used == 1
    assert conn.quota_releases == []


def test_b1_evidence_checks_chunk_id_and_doc_id_and_marks_missing_text_with_log(monkeypatch, caplog):
    # chunk_id=101은 doc_id가 달라 매칭 실패, chunk_id=102는 DB에 없음, chunk_id=103은 정상, chunk_id=104는 as_of 이후
    chunk_missing = SAMPLE_CHUNK.model_copy(update={"chunk_id": 102, "doc_id": "SYN_missing.md"})
    chunk_ok = SAMPLE_CHUNK.model_copy(update={"chunk_id": 103, "doc_id": "SYN_ok.md"})
    chunk_late = SAMPLE_CHUNK.model_copy(
        update={"chunk_id": 104, "doc_id": "SYN_late.md", "doc_date": date(2026, 10, 29)}
    )
    retrieval = {
        "query": "실적 동인",
        "filings": [],
        "chunks": [
            SAMPLE_CHUNK.model_dump(mode="json", exclude={"text"}),
            chunk_missing.model_dump(mode="json", exclude={"text"}),
            chunk_ok.model_dump(mode="json", exclude={"text"}),
            chunk_late.model_dump(mode="json", exclude={"text"}),
        ],
        "kg_evidence": [],
    }
    conn = FakeConn(
        draft_rows=[_sample_db_row(retrieval=retrieval)],
        chunk_rows=[
            (101, "DIFFERENT_DOC.md", "잘못된 문서 본문", date(2026, 10, 20)),
            (103, "SYN_ok.md", "정상 원문", date(2026, 10, 20)),
            (104, "SYN_late.md", "미래 원문", date(2026, 10, 29)),
        ],
    )
    service = _make_service(conn)
    client = _make_client_with_service(monkeypatch, service)
    try:
        with caplog.at_level(logging.WARNING, logger="api.pipeline_service"):
            ev_resp = client.get(f"/drafts/{SAMPLE_DRAFT_ID}/evidence")
    finally:
        client.__exit__(None, None, None)

    assert ev_resp.status_code == 200
    chunks = ev_resp.json()["chunks"]
    assert [c["chunk_id"] for c in chunks] == [101, 102, 103]
    assert [c["text"] for c in chunks] == [MISSING_CHUNK_TEXT, MISSING_CHUNK_TEXT, "정상 원문"]
    assert "잘못된 문서 본문" not in ev_resp.text
    assert "미래 원문" not in ev_resp.text
    chunk_sqls = [(sql, params) for sql, params in conn.executed if "FROM chunks" in sql]
    assert chunk_sqls
    assert "chunk_id = ANY(%s)" in chunk_sqls[0][0]
    assert "doc_id = ANY(%s)" in chunk_sqls[0][0]
    assert "doc_date <= %s" in chunk_sqls[0][0]
    assert any("원문을 찾지 못함" in rec.message for rec in caplog.records)


def test_b2_evidence_reads_real_dates_evidence_and_synthetic_from_kg_evidence_without_default(monkeypatch):
    # 실제 kg_evidence에 있는 날짜(10-20, 10-21)·근거 문장·is_synthetic(True/False)을 그대로 읽는다
    non_syn_path = KGPath(
        edges=(
            SAMPLE_KG_PATH.edges[0].model_copy(
                update={"is_synthetic": False, "source_doc": "20261028800036", "evidence": "공시 기반 1-hop"}
            ),
            SAMPLE_KG_PATH.edges[1].model_copy(
                update={"is_synthetic": False, "source_doc": "20261028800036", "evidence": "공시 기반 2-hop"}
            ),
        )
    )
    late_path = KGPath(
        edges=(
            SAMPLE_KG_PATH.edges[0],
            SAMPLE_KG_PATH.edges[1].model_copy(update={"source_date": date(2026, 10, 29)}),
        )
    )
    retrieval = {
        "query": "밸류체인",
        "filings": [],
        "chunks": [],
        "kg_evidence": [
            SAMPLE_KG_PATH.model_dump(mode="json"),
            non_syn_path.model_dump(mode="json"),
            late_path.model_dump(mode="json"),
        ],
    }
    conn = FakeConn(draft_rows=[_sample_db_row(retrieval=retrieval)])
    service = _make_service(conn)
    client = _make_client_with_service(monkeypatch, service)
    try:
        ev_resp = client.get(f"/drafts/{SAMPLE_DRAFT_ID}/evidence")
    finally:
        client.__exit__(None, None, None)

    assert ev_resp.status_code == 200
    paths = ev_resp.json()["kg_paths"]
    assert len(paths) == 2
    assert paths[0]["edges"][0]["source_date"] == "2026-10-20"
    assert paths[0]["edges"][0]["evidence"] == "HBM3E 공급 확대"
    assert paths[0]["edges"][0]["is_synthetic"] is True
    assert paths[0]["edges"][1]["source_date"] == "2026-10-21"
    assert paths[0]["edges"][1]["is_synthetic"] is False
    assert paths[1]["edges"][0]["is_synthetic"] is False
    assert paths[1]["edges"][1]["is_synthetic"] is False


def test_b2_legacy_kg_paths_without_kg_evidence_is_omitted_without_fabricating_defaults(monkeypatch):
    # kg_evidence 없이 구형 6원소 kg_paths만 있으면 drafts.as_of나 is_synthetic=True를 지어내지 않고 생략한다
    legacy_retrieval = {
        "query": "구형",
        "filings": [],
        "chunks": [],
        "kg_paths": [["KR:000660", "SUPPLIES_TO", "EXT:GPU_CUSTOMER", "EXT:GPU_CUSTOMER", "AFFECTS", "KR:042700"]],
    }
    conn = FakeConn(draft_rows=[_sample_db_row(retrieval=legacy_retrieval)])
    service = _make_service(conn)
    client = _make_client_with_service(monkeypatch, service)
    try:
        ev_resp = client.get(f"/drafts/{SAMPLE_DRAFT_ID}/evidence")
    finally:
        client.__exit__(None, None, None)

    assert ev_resp.status_code == 200
    assert ev_resp.json()["kg_paths"] == []


@pytest.mark.parametrize(
    ("exc", "expected_status"),
    [
        (ValueError("as_of 2026-10-27 시점에 3Q26 실적이 공개되지 않음"), 404),
        (ValueError("companies에 000660 없음: dart_ingest를 먼저 실행"), 404),
        (ValueError("analyst_id ghost 없음"), 400),
        (BasisMismatchError("CFS/OFS 혼용"), 500),
        (ValueError("as_of 2026-10-28 이후 청크가 반환됨: ['SYN_late.md']"), 500),
        (LLMError("bedrock failed /secret/key"), 502),
        (Neo4jUnavailable("aura down"), 502),
        (requests.ConnectionError("ollama down"), 502),
        (ConfigError("NEO4J_URI 없음"), 503),
    ],
)
def test_live_failures_return_specific_status_and_release_quota_and_close_neo4j(monkeypatch, exc, expected_status):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "demo-pass")
    conn = FakeConn(quota_used=3)
    driver = FakeNeo4jDriver()

    def failing_run_draft(*args, **kwargs):
        raise exc

    service = _make_service(conn, driver, run_draft_fn=failing_run_draft)
    client = _make_client_with_service(monkeypatch, service)
    try:
        resp = client.post(
            "/drafts",
            json={"analyst_id": "memory", "stock_code": "000660", "fy": 2026, "q": 3, "mode": "live"},
            headers={"X-Access-Code": "demo-pass"},
        )
    finally:
        client.__exit__(None, None, None)

    assert resp.status_code == expected_status
    assert "/secret/key" not in resp.text
    # 실패한 호출은 일일 호출 횟수를 차감하지 않는다 (원복 확인)
    assert conn.quota_used == 3
    assert len(conn.quota_releases) == 1
    assert driver.closed is True
    assert len(driver.sessions) == 1 and driver.sessions[0].closed is True


def test_pipeline_live_enforces_access_code_and_daily_cap_without_calling_llm(monkeypatch):
    monkeypatch.setenv(router.ACCESS_CODE_ENV, "demo-pass")
    conn = FakeConn(quota_used=20)
    run_called = False

    def fail_if_called(*args, **kwargs):
        nonlocal run_called
        run_called = True
        raise AssertionError("run_draft가 호출되면 안 됨")

    service = _make_service(conn, run_draft_fn=fail_if_called)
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


def test_pipeline_cached_and_feedback_work_with_as_of_and_audit_lookup(monkeypatch):
    conn = FakeConn(draft_rows=[_sample_db_row(retrieval=None)])
    service = _make_service(conn)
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
        fb = client.post(
            "/feedback",
            json={"draft_id": SAMPLE_DRAFT_ID, "is_approved": True, "analyst_edit": "확인 완료"},
        )
        ev_missing = client.get(f"/drafts/{UNKNOWN_DRAFT_ID}/evidence")
    finally:
        client.__exit__(None, None, None)

    assert early.status_code == 404
    assert exact.status_code == 200
    assert fb.status_code == 201
    assert fb.json()["model_id"] == "fake-llm"
    assert fb.json()["prompt_version"] == "draft_v1"
    assert ev_missing.status_code == 404


class _BorrowedConn:
    """세션 스코프 db_conn이 with 블록 종료 시 닫히지 않게 감싸는 테스트용 래퍼."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def __enter__(self) -> Any:
        return self._conn

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


@pytest.mark.integration
def test_integration_get_evidence_sql_matches_chunk_doc_id_and_filters_as_of(db_conn, caplog):
    from psycopg.types.json import Jsonb

    from fingraph.db.repo import insert_draft, upsert_company

    truncate_sql = "TRUNCATE companies, disclosures, financials, chunks, drafts, feedback_logs, call_quota CASCADE"
    db_conn.execute(truncate_sql)
    try:
        corp_code = "00164779"
        upsert_company(db_conn, corp_code, "000660", f"corp {corp_code}")

        def insert_chunk(doc_id: str, doc_date: date, text: str) -> int:
            row = db_conn.execute(
                """
                INSERT INTO chunks (doc_id, source_type, doc_name, doc_date, corp_code, text, is_synthetic)
                VALUES (%s, 'memo', %s, %s, %s, %s, TRUE)
                RETURNING chunk_id
                """,
                (doc_id, doc_id, doc_date, corp_code, text),
            ).fetchone()
            return int(row[0])

        match_id = insert_chunk("SYN_match.md", date(2026, 10, 20), "정상 매칭 원문")
        wrong_doc_chunk_id = insert_chunk("SYN_other.md", date(2026, 10, 20), "다른 문서의 원문")
        # 메타데이터 doc_date는 as_of 이내(10-20)이지만 DB chunks.doc_date는 as_of 이후(10-29)인 청크:
        # SQL의 AND doc_date <= %s 조건이 빠지면 DB 본문이 그대로 노출되어 이 테스트가 실패한다.
        db_late_chunk_id = insert_chunk("SYN_db_late.md", date(2026, 10, 29), "DB만 미래인 원문")
        late_chunk_id = insert_chunk("SYN_late.md", date(2026, 10, 29), "기준일 이후 미래 원문")
        missing_chunk_id = late_chunk_id + 999

        valid_path = SAMPLE_KG_PATH.model_dump(mode="json")
        late_path = KGPath(
            edges=(
                SAMPLE_KG_PATH.edges[0],
                SAMPLE_KG_PATH.edges[1].model_copy(update={"source_date": date(2026, 10, 29)}),
            )
        ).model_dump(mode="json")

        retrieval = {
            "query": "HBM 수요 동인",
            "filings": [],
            "chunks": [
                {
                    "chunk_id": match_id,
                    "doc_id": "SYN_match.md",
                    "source_type": "memo",
                    "doc_name": "매칭 메모",
                    "doc_date": "2026-10-20",
                    "corp_code": corp_code,
                    "is_synthetic": True,
                },
                {
                    # chunk_id는 DB에 있지만 doc_id가 다르다 → 원문 오연결 금지, "원문 없음"
                    "chunk_id": wrong_doc_chunk_id,
                    "doc_id": "SYN_expected_other.md",
                    "source_type": "memo",
                    "doc_name": "doc_id 불일치 메모",
                    "doc_date": "2026-10-20",
                    "corp_code": corp_code,
                    "is_synthetic": True,
                },
                {
                    # 메타데이터 날짜는 as_of 이내지만 DB doc_date가 as_of 이후 → SQL 조건으로 차단, "원문 없음"
                    "chunk_id": db_late_chunk_id,
                    "doc_id": "SYN_db_late.md",
                    "source_type": "memo",
                    "doc_name": "DB 날짜만 미래 메모",
                    "doc_date": "2026-10-20",
                    "corp_code": corp_code,
                    "is_synthetic": True,
                },
                {
                    # DB에 존재하지 않는 chunk_id → "원문 없음"
                    "chunk_id": missing_chunk_id,
                    "doc_id": "SYN_deleted.md",
                    "source_type": "memo",
                    "doc_name": "삭제된 메모",
                    "doc_date": "2026-10-20",
                    "corp_code": corp_code,
                    "is_synthetic": True,
                },
                {
                    # 메타데이터 doc_date > as_of → 기준일 이후 청크 제외
                    "chunk_id": late_chunk_id,
                    "doc_id": "SYN_late.md",
                    "source_type": "memo",
                    "doc_name": "미래 메모",
                    "doc_date": "2026-10-29",
                    "corp_code": corp_code,
                    "is_synthetic": True,
                },
            ],
            "kg_evidence": [valid_path, late_path],
        }

        draft_id_str = insert_draft(
            db_conn,
            {
                "analyst_id": "memory",
                "corp_code": corp_code,
                "fiscal_year": 2026,
                "quarter": 3,
                "pipeline": "fingraph",
                "model_id": "fake-llm",
                "prompt_version": "draft_v1",
                "as_of": date(2026, 10, 28),
                "output_json": Jsonb(SAMPLE_OUTPUT.model_dump()),
                "output_md": SAMPLE_MD,
                "attempts": 1,
                "verifier_report": Jsonb(SAMPLE_REPORT.model_dump()),
                "retrieval": Jsonb(retrieval),
                "latency_ms": 10,
            },
        )

        service = PipelineDraftService(
            db_params={},
            config=load_app_config(),
            analysts=load_analysts(),
            connect_fn=lambda: _BorrowedConn(db_conn),
            llm_factory=lambda cfg: FakeLLM(),
            embedder_factory=FakeEmbedder,
            kg_driver_factory=FakeNeo4jDriver,
        )

        with caplog.at_level(logging.WARNING, logger="api.pipeline_service"):
            evidence = service.get_evidence(UUID(draft_id_str))

        assert evidence is not None
        assert [c.chunk_id for c in evidence.chunks] == [
            match_id,
            wrong_doc_chunk_id,
            db_late_chunk_id,
            missing_chunk_id,
        ]
        assert [c.text for c in evidence.chunks] == [
            "정상 매칭 원문",
            MISSING_CHUNK_TEXT,
            MISSING_CHUNK_TEXT,
            MISSING_CHUNK_TEXT,
        ]
        assert all("다른 문서의 원문" not in c.text for c in evidence.chunks)
        assert all("DB만 미래인 원문" not in c.text for c in evidence.chunks)
        assert all(c.doc_date <= date(2026, 10, 28) for c in evidence.chunks)
        assert len(evidence.kg_paths) == 1
        assert evidence.kg_paths[0].edges[0].source_date == date(2026, 10, 20)
        assert evidence.kg_paths[0].edges[1].source_date == date(2026, 10, 21)
        assert any("원문을 찾지 못함" in rec.message for rec in caplog.records)
    finally:
        db_conn.execute(truncate_sql)


@pytest.mark.integration
def test_integration_baseline_drafts_without_output_json_are_not_listed_or_found(db_conn):
    # 평가 Baseline 초안은 구조화 출력이 없어 output_json이 NULL이다. 목록·조회가 이 행에서 500을 내면 안 된다.
    from psycopg.types.json import Jsonb

    from fingraph.db.repo import insert_draft, upsert_company

    truncate_sql = "TRUNCATE companies, disclosures, financials, chunks, drafts, feedback_logs, call_quota CASCADE"
    db_conn.execute(truncate_sql)
    try:
        corp_code = "00164779"
        upsert_company(db_conn, corp_code, "000660", f"corp {corp_code}")
        common = {"analyst_id": "memory", "corp_code": corp_code, "fiscal_year": 2026, "quarter": 3,
                  "model_id": "fake-llm", "as_of": date(2026, 10, 28), "output_md": SAMPLE_MD, "attempts": 1,
                  "retrieval": Jsonb({}), "latency_ms": 10}  # fmt: skip
        fingraph_id = insert_draft(db_conn, {**common, "pipeline": "fingraph", "prompt_version": "draft_v2",
                                             "output_json": Jsonb(SAMPLE_OUTPUT.model_dump()),
                                             "verifier_report": Jsonb(SAMPLE_REPORT.model_dump())})  # fmt: skip
        # 같은 종목·분기에 더 늦게 저장된 Baseline 초안: find_draft가 이 행을 고르면 안 된다.
        baseline_id = insert_draft(db_conn, {**common, "pipeline": "baseline", "prompt_version": "baseline_v1",
                                             "output_json": None, "verifier_report": None})  # fmt: skip

        service = PipelineDraftService(
            db_params={},
            config=load_app_config(),
            analysts=load_analysts(),
            connect_fn=lambda: _BorrowedConn(db_conn),
            llm_factory=lambda cfg: FakeLLM(),
            embedder_factory=FakeEmbedder,
            kg_driver_factory=FakeNeo4jDriver,
        )

        assert [str(d.draft_id) for d in service.list_drafts()] == [fingraph_id]
        assert [str(d.draft_id) for d in service.list_drafts(as_of=date(2026, 10, 28))] == [fingraph_id]
        assert service.get_draft(UUID(baseline_id)) is None
        found = service.find_draft("memory", "000660", 2026, 3)
        assert found is not None and str(found.draft_id) == fingraph_id
    finally:
        db_conn.execute(truncate_sql)


@pytest.mark.integration
def test_integration_evidence_quotes_drop_chunks_after_as_of(db_conn):
    # draft_v2 인용 구절은 원문 청크가 as_of 이하로 조회될 때만 내보낸다(불변식 2).
    from psycopg.types.json import Jsonb

    from fingraph.db.repo import insert_draft, upsert_company

    truncate_sql = "TRUNCATE companies, disclosures, financials, chunks, drafts, feedback_logs, call_quota CASCADE"
    db_conn.execute(truncate_sql)
    try:
        corp_code = "00164779"
        upsert_company(db_conn, corp_code, "000660", f"corp {corp_code}")

        def insert_chunk(doc_id: str, doc_date: date, text: str) -> int:
            row = db_conn.execute(
                "INSERT INTO chunks (doc_id, source_type, doc_name, doc_date, corp_code, text, is_synthetic) "
                "VALUES (%s, 'dart', %s, %s, %s, %s, FALSE) RETURNING chunk_id",
                (doc_id, doc_id, doc_date, corp_code, text),
            ).fetchone()
            return int(row[0])

        ok_id = insert_chunk("20261028800036", date(2026, 10, 28), "동 정보는 잠정치로서 향후 확정치와는 다를 수 있음.")
        late_id = insert_chunk("20261029000001", date(2026, 10, 29), "기준일 이후 공시 문장.")
        meta = [
            {"chunk_id": cid, "doc_id": did, "source_type": "dart", "doc_name": did, "doc_date": "2026-10-28",
             "corp_code": corp_code, "is_synthetic": False}
            for cid, did in ((ok_id, "20261028800036"), (late_id, "20261029000001"))
        ]  # fmt: skip
        notice = "동 정보는 잠정치로서 향후 확정치와는 다를 수 있음."
        quotes = [
            {"field": "context", "text": notice, "quote": notice, "doc_id": "20261028800036", "chunk_id": ok_id},
            {"field": "context", "text": "기준일 이후 공시 문장.", "quote": "기준일 이후 공시 문장.",
             "doc_id": "20261029000001", "chunk_id": late_id},
        ]  # fmt: skip
        draft_id = insert_draft(
            db_conn,
            {
                "analyst_id": "memory", "corp_code": corp_code, "fiscal_year": 2026, "quarter": 3,
                "pipeline": "fingraph", "model_id": "fake-llm", "prompt_version": "draft_v2",
                "as_of": date(2026, 10, 28), "output_json": Jsonb(SAMPLE_OUTPUT.model_dump()), "output_md": SAMPLE_MD,
                "attempts": 1, "verifier_report": Jsonb(SAMPLE_REPORT.model_dump()),
                "retrieval": Jsonb({"chunks": meta, "kg_evidence": [], "quotes": quotes}), "latency_ms": 10,
            },
        )  # fmt: skip
        service = PipelineDraftService(
            db_params={},
            config=load_app_config(),
            analysts=load_analysts(),
            connect_fn=lambda: _BorrowedConn(db_conn),
            llm_factory=lambda cfg: FakeLLM(),
            embedder_factory=FakeEmbedder,
            kg_driver_factory=FakeNeo4jDriver,
        )
        evidence = service.get_evidence(UUID(draft_id))
        assert [(q.chunk_id, q.doc_id) for q in evidence.quotes] == [(ok_id, "20261028800036")]
        assert all("기준일 이후" not in q.quote for q in evidence.quotes)
    finally:
        db_conn.execute(truncate_sql)
