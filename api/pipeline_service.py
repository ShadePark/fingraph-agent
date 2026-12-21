"""실제 PostgreSQL + LangGraph 파이프라인 연동 서비스.

- 시작 시점에는 DB 접속이나 LLM 클라이언트 초기화를 하지 않고, 실제 요청 시점에 지연 연결한다.
- 모든 SQL은 파라미터 바인딩만 사용하며, 조회 쿼리는 as_of 이하 조건을 강제한다.
- call_quota 테이블로 일일 호출 상한(demo.daily_cap)을 원자적으로 검사한다.
- 근거 조회(get_evidence)는 인메모리 캐시 없이 DB의 drafts.retrieval 컬럼(및 chunks 원문)에서 직접 읽는다.
"""

import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from pydantic import ValidationError

from api.service import (
    DraftEvidence,
    DraftGenerationError,
    FeedbackRecord,
    QuotaExceededError,
    ServiceUnavailableError,
)
from fingraph.agent.graph import run_draft
from fingraph.agent.nodes import Deps
from fingraph.config import AnalystProfile, AppConfig, ConfigError
from fingraph.llm.factory import make_client
from fingraph.llm.llm_client import LLMClient, LLMError
from fingraph.schemas import (
    ChunkRetriever,
    DraftOutput,
    DraftResponse,
    FeedbackRequest,
    KGEdge,
    KGPath,
    KGRetriever,
    RetrievedChunk,
    VerifierReport,
)

log = logging.getLogger(__name__)

DB_CONNECT_TIMEOUT_S = 5
_KG_TUPLE_LEN = 6
_KG_TUPLE_WITH_FLAG_LEN = 7

_SELECT_DRAFT_BASE = """
SELECT d.draft_id, d.analyst_id, c.stock_code, d.fiscal_year, d.quarter,
       d.pipeline, d.model_id, d.prompt_version, d.as_of,
       d.output_json, d.output_md, d.verifier_report, d.latency_ms
FROM drafts d
JOIN companies c ON c.corp_code = d.corp_code
"""

_LIST_DRAFTS_ALL_SQL = _SELECT_DRAFT_BASE + "ORDER BY d.created_at DESC"
_LIST_DRAFTS_AS_OF_SQL = _SELECT_DRAFT_BASE + "WHERE d.as_of <= %s ORDER BY d.created_at DESC"
_GET_DRAFT_SQL = _SELECT_DRAFT_BASE + "WHERE d.draft_id = %s"
_FIND_DRAFT_SQL = (
    _SELECT_DRAFT_BASE
    + "WHERE d.analyst_id = %s AND c.stock_code = %s AND d.fiscal_year = %s AND d.quarter = %s "
    + "ORDER BY d.as_of DESC, d.created_at DESC LIMIT 1"
)
_FIND_DRAFT_AS_OF_SQL = (
    _SELECT_DRAFT_BASE
    + "WHERE d.analyst_id = %s AND c.stock_code = %s AND d.fiscal_year = %s AND d.quarter = %s "
    + "AND d.as_of <= %s ORDER BY d.as_of DESC, d.created_at DESC LIMIT 1"
)

_SELECT_DRAFT_RETRIEVAL_SQL = "SELECT retrieval, as_of FROM drafts WHERE draft_id = %s"
_SELECT_CHUNK_TEXTS_SQL = "SELECT chunk_id, text FROM chunks WHERE chunk_id = ANY(%s) AND doc_date <= %s"

_RESERVE_QUOTA_SQL = """
INSERT INTO call_quota (day, count)
VALUES (%s, 1)
ON CONFLICT (day) DO UPDATE
  SET count = call_quota.count + 1
  WHERE call_quota.count < %s
RETURNING count
"""

_SELECT_CHUNKS_SQL = """
SELECT chunk_id, doc_id, source_type, doc_name, doc_date, corp_code, text, is_synthetic
FROM chunks
WHERE doc_date <= %s
  AND (corp_code = ANY(%s) OR corp_code IS NULL)
ORDER BY doc_date DESC, chunk_id
LIMIT %s
"""

_SELECT_DRAFT_AUDIT_SQL = "SELECT model_id, prompt_version FROM drafts WHERE draft_id = %s"
_INSERT_FEEDBACK_SQL = """
INSERT INTO feedback_logs (draft_id, model_id, prompt_version, is_approved, error_type, analyst_edit)
VALUES (%s, %s, %s, %s, %s, %s)
RETURNING id, created_at
"""


def _row_to_draft_response(row: dict[str, Any]) -> DraftResponse:
    verifier_raw = row["verifier_report"]
    verifier_report = VerifierReport.model_validate(verifier_raw) if verifier_raw is not None else None
    return DraftResponse(
        draft_id=UUID(str(row["draft_id"])),
        analyst_id=row["analyst_id"],
        stock_code=row["stock_code"],
        fy=row["fiscal_year"],
        q=row["quarter"],
        pipeline=row["pipeline"],
        model_id=row["model_id"],
        prompt_version=row["prompt_version"],
        as_of=row["as_of"],
        output=DraftOutput.model_validate(row["output_json"]),
        output_md=row["output_md"],
        verifier_report=verifier_report,
        latency_ms=row["latency_ms"],
    )


def _fetch_chunk_texts(conn: Any, raw_chunks: list[dict[str, Any]], draft_as_of: date) -> dict[int, str]:
    missing_ids = [
        item["chunk_id"] for item in raw_chunks if isinstance(item.get("chunk_id"), int) and not item.get("text")
    ]
    if not missing_ids:
        return {}
    rows = conn.execute(_SELECT_CHUNK_TEXTS_SQL, (missing_ids, draft_as_of)).fetchall()
    return {int(row[0]): str(row[1]) for row in rows}


def _parse_kg_path(item: Any, draft_as_of: date) -> KGPath:
    if isinstance(item, dict):
        return KGPath.model_validate(item)
    if isinstance(item, (list, tuple)) and len(item) in (_KG_TUPLE_LEN, _KG_TUPLE_WITH_FLAG_LEN):
        s1, r1, t1, s2, r2, t2 = item[:_KG_TUPLE_LEN]
        # 6원소 저장 형식(nodes._retrieval_record)에는 is_synthetic이 생략되어 있어
        # 가상 메모 기반 경로가 실제 자료처럼 보이지 않도록 보수적으로 is_synthetic=True로 복원한다(SPEC 10장).
        is_synthetic = bool(item[6]) if len(item) == _KG_TUPLE_WITH_FLAG_LEN else True
        return KGPath(
            edges=(
                KGEdge(
                    source=s1,
                    relation=r1,
                    target=t1,
                    source_doc="",
                    source_date=draft_as_of,
                    evidence="",
                    is_synthetic=is_synthetic,
                ),
                KGEdge(
                    source=s2,
                    relation=r2,
                    target=t2,
                    source_doc="",
                    source_date=draft_as_of,
                    evidence="",
                    is_synthetic=is_synthetic,
                ),
            )
        )
    raise ValueError("지원하지 않는 kg_paths 형식")


def _parse_retrieval_evidence(conn: Any, retrieval: dict[str, Any] | None, draft_as_of: date) -> DraftEvidence:
    """drafts.retrieval JSONB를 RetrievedChunk·KGPath로 복원하고 drafts.as_of 이하만 남긴다."""
    if not retrieval:
        return DraftEvidence()

    raw_chunks = [item for item in (retrieval.get("chunks") or []) if isinstance(item, dict)]
    text_by_id = _fetch_chunk_texts(conn, raw_chunks, draft_as_of)
    parsed_chunks = [
        RetrievedChunk.model_validate(
            {
                **item,
                "text": item.get("text") or text_by_id.get(item.get("chunk_id"), ""),
            }
        )
        for item in raw_chunks
    ]
    chunks = tuple(chunk for chunk in parsed_chunks if chunk.doc_date <= draft_as_of)

    raw_paths = retrieval.get("kg_paths") or []
    parsed_paths = [_parse_kg_path(item, draft_as_of) for item in raw_paths]
    kg_paths = tuple(path for path in parsed_paths if all(edge.source_date <= draft_as_of for edge in path.edges))
    return DraftEvidence(chunks=chunks, kg_paths=kg_paths)


def _make_db_chunk_retriever(conn: psycopg.Connection) -> ChunkRetriever:
    """Phase 3 벡터 검색기 연결 전 기본 청크 조회기 (doc_date <= as_of 강제)."""

    def retrieve_chunks(query: str, corp_codes: list[str], as_of: date, k: int) -> list[RetrievedChunk]:
        with conn.cursor(row_factory=dict_row) as cur:
            rows = cur.execute(_SELECT_CHUNKS_SQL, (as_of, corp_codes, k)).fetchall()
        return [RetrievedChunk.model_validate(r) for r in rows]

    return retrieve_chunks


def _empty_kg_retriever(canonical_id: str, as_of: date, limit: int) -> list[KGPath]:
    """Phase 3 KG 검색기 연결 전 기본 빈 조회기."""
    return []


class PipelineDraftService:
    """PostgreSQL + LangGraph(run_draft) 기반 실제 초안 서비스."""

    def __init__(
        self,
        db_params: dict[str, str],
        config: AppConfig,
        analysts: dict[str, AnalystProfile],
        *,
        connect_fn: Callable[[], Any] | None = None,
        llm_factory: Callable[[AppConfig], LLMClient] | None = None,
        run_draft_fn: Callable[..., dict[str, Any]] = run_draft,
        chunk_retriever_factory: Callable[[Any], ChunkRetriever] | None = None,
        kg_retriever: KGRetriever = _empty_kg_retriever,
    ) -> None:
        self._db_params = dict(db_params)
        self._config = config
        self._analysts = analysts
        self._connect_fn = connect_fn
        self._llm_factory = llm_factory or make_client
        self._run_draft = run_draft_fn
        self._chunk_retriever_factory = chunk_retriever_factory or _make_db_chunk_retriever
        self._kg_retriever = kg_retriever

    def _connect(self) -> Any:
        if self._connect_fn is not None:
            return self._connect_fn()
        return psycopg.connect(**self._db_params, connect_timeout=DB_CONNECT_TIMEOUT_S)

    def _reserve_quota(self, daily_cap: int, today: date | None = None) -> int:
        day = today or datetime.now(UTC).date()
        try:
            with self._connect() as conn:
                row = conn.execute(_RESERVE_QUOTA_SQL, (day, daily_cap)).fetchone()
                conn.commit()
        except psycopg.Error as e:
            log.warning("일일 호출 한도 확인 실패: %s", type(e).__name__)
            raise ServiceUnavailableError("데이터베이스 연결에 실패했습니다.") from e
        if row is None:
            raise QuotaExceededError("오늘 실시간 생성 호출 상한에 도달했습니다.")
        return int(row[0])

    def list_drafts(self, as_of: date | None = None) -> tuple[DraftResponse, ...]:
        try:
            with self._connect() as conn, conn.cursor(row_factory=dict_row) as cur:
                if as_of is None:
                    rows = cur.execute(_LIST_DRAFTS_ALL_SQL).fetchall()
                else:
                    rows = cur.execute(_LIST_DRAFTS_AS_OF_SQL, (as_of,)).fetchall()
        except psycopg.Error as e:
            log.warning("초안 목록 조회 실패: %s", type(e).__name__)
            raise ServiceUnavailableError("데이터베이스 연결에 실패했습니다.") from e
        return tuple(_row_to_draft_response(row) for row in rows)

    def get_draft(self, draft_id: UUID) -> DraftResponse | None:
        try:
            with self._connect() as conn, conn.cursor(row_factory=dict_row) as cur:
                row = cur.execute(_GET_DRAFT_SQL, (draft_id,)).fetchone()
        except psycopg.Error as e:
            log.warning("초안 단건 조회 실패: %s", type(e).__name__)
            raise ServiceUnavailableError("데이터베이스 연결에 실패했습니다.") from e
        return _row_to_draft_response(row) if row is not None else None

    def find_draft(
        self,
        analyst_id: str,
        stock_code: str,
        fy: int,
        q: int,
        as_of: date | None = None,
    ) -> DraftResponse | None:
        try:
            with self._connect() as conn, conn.cursor(row_factory=dict_row) as cur:
                if as_of is None:
                    row = cur.execute(_FIND_DRAFT_SQL, (analyst_id, stock_code, fy, q)).fetchone()
                else:
                    row = cur.execute(_FIND_DRAFT_AS_OF_SQL, (analyst_id, stock_code, fy, q, as_of)).fetchone()
        except psycopg.Error as e:
            log.warning("캐시 초안 조회 실패: %s", type(e).__name__)
            raise ServiceUnavailableError("데이터베이스 연결에 실패했습니다.") from e
        return _row_to_draft_response(row) if row is not None else None

    def generate_live_draft(
        self,
        analyst_id: str,
        stock_code: str,
        fy: int,
        q: int,
        as_of: date | None,
        daily_cap: int,
    ) -> DraftResponse:
        # 1. LLM 클라이언트를 먼저 준비해 설정 오류 시 쿼터를 소모하지 않도록 한다.
        try:
            llm = self._llm_factory(self._config)
        except ConfigError as e:
            log.warning("LLM 설정 오류: %s", type(e).__name__)
            raise ServiceUnavailableError("LLM 실행 설정이 완료되지 않았습니다.") from e

        # 2. call_quota를 별도 커밋으로 선점해 LLM 추론 중 행 잠금이 유지되지 않도록 한다.
        self._reserve_quota(daily_cap)

        started = time.perf_counter()
        try:
            with self._connect() as conn:
                deps = Deps(
                    conn=conn,
                    llm=llm,
                    analysts=self._analysts,
                    retrieve_chunks=self._chunk_retriever_factory(conn),
                    retrieve_kg=self._kg_retriever,
                )
                state = self._run_draft(deps, analyst_id, stock_code, fy, q, as_of=as_of)
                conn.commit()
        except psycopg.Error as e:
            log.warning("실시간 초안 생성 중 DB 오류: %s", type(e).__name__)
            raise ServiceUnavailableError("데이터베이스 처리 중 오류가 발생했습니다.") from e
        except LLMError as e:
            log.warning("실시간 초안 생성 중 LLM 오류: %s", type(e).__name__)
            raise ServiceUnavailableError("LLM 초안 생성에 실패했습니다.") from e
        except ValueError as e:
            log.warning("실시간 초안 생성 조건 오류: %s", type(e).__name__)
            raise DraftGenerationError("요청한 종목·분기·기준일 조건으로 초안을 생성할 수 없습니다.") from e

        draft_id = UUID(str(state["draft_id"]))
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return DraftResponse(
            draft_id=draft_id,
            analyst_id=analyst_id,
            stock_code=stock_code,
            fy=fy,
            q=q,
            pipeline="fingraph",
            model_id=state["model_id"],
            prompt_version=deps.prompt_version,
            as_of=state["as_of"],
            output=state["output"],
            output_md=state["output_md"],
            verifier_report=state["report"],
            latency_ms=elapsed_ms,
        )

    def get_evidence(self, draft_id: UUID) -> DraftEvidence | None:
        try:
            with self._connect() as conn:
                row = conn.execute(_SELECT_DRAFT_RETRIEVAL_SQL, (draft_id,)).fetchone()
                if row is None:
                    return None
                retrieval, draft_as_of = row[0], row[1]
                return _parse_retrieval_evidence(conn, retrieval, draft_as_of)
        except psycopg.Error as e:
            log.warning("근거 조회 중 DB 오류: %s", type(e).__name__)
            raise ServiceUnavailableError("데이터베이스 연결에 실패했습니다.") from e
        except (ValidationError, ValueError) as e:
            log.warning("drafts.retrieval 파싱 실패: %s", type(e).__name__)
            raise ServiceUnavailableError("저장된 근거 데이터를 해석할 수 없습니다.") from e

    def record_feedback(self, req: FeedbackRequest) -> FeedbackRecord:
        try:
            with self._connect() as conn:
                audit = conn.execute(_SELECT_DRAFT_AUDIT_SQL, (req.draft_id,)).fetchone()
                if audit is None:
                    raise KeyError(str(req.draft_id))
                model_id, prompt_version = audit[0], audit[1]
                saved = conn.execute(
                    _INSERT_FEEDBACK_SQL,
                    (req.draft_id, model_id, prompt_version, req.is_approved, req.error_type, req.analyst_edit),
                ).fetchone()
                conn.commit()
        except KeyError:
            raise
        except psycopg.Error as e:
            log.warning("피드백 저장 중 DB 오류: %s", type(e).__name__)
            raise ServiceUnavailableError("데이터베이스 연결에 실패했습니다.") from e

        return FeedbackRecord(
            id=int(saved[0]),
            draft_id=req.draft_id,
            model_id=model_id,
            prompt_version=prompt_version,
            is_approved=req.is_approved,
            error_type=req.error_type,
            analyst_edit=req.analyst_edit,
            created_at=saved[1],
        )
