"""실제 PostgreSQL + pgvector + Neo4j Aura + LangGraph 파이프라인 연동 서비스.

- 시작 시점에는 DB·Aura·LLM 접속을 하지 않고, 실제 요청 시점에 지연 연결한다.
- 모든 SQL은 파라미터 바인딩만 사용하며, 조회 쿼리는 as_of 이하 조건을 강제한다.
- call_quota로 일일 호출 상한(demo.daily_cap)을 원자적으로 선점하고, 생성 실패 시 횟수를 원복한다.
- 근거 조회(get_evidence)는 DB drafts.retrieval(chunks 메타·kg_evidence)과 chunks((chunk_id, doc_id))에서 복원한다.
"""

import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import psycopg
import requests
from neo4j.exceptions import DriverError, Neo4jError
from psycopg.rows import dict_row
from pydantic import ValidationError

from api.service import (
    DraftDataIntegrityError,
    DraftEvidence,
    DraftNotFoundError,
    DraftValidationError,
    EvidenceQuote,
    FeedbackRecord,
    QuotaExceededError,
    ServiceUnavailableError,
    UpstreamServiceError,
)
from fingraph.agent.graph import run_draft
from fingraph.agent.nodes import Deps
from fingraph.config import AnalystProfile, AppConfig, ConfigError
from fingraph.db.graph import open_driver
from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.embed.search import VectorSearch
from fingraph.ingest.financials import BasisMismatchError
from fingraph.kg.query import GraphSearch
from fingraph.llm.factory import make_client
from fingraph.llm.llm_client import LLMClient, LLMError
from fingraph.schemas import (
    ChunkRetriever,
    DraftOutput,
    DraftResponse,
    FeedbackRequest,
    KGPath,
    KGRetriever,
    RetrievedChunk,
    VerifierReport,
)

log = logging.getLogger(__name__)

DB_CONNECT_TIMEOUT_S = 5
MISSING_CHUNK_TEXT = "원문 없음"

_SELECT_DRAFT_BASE = """
SELECT d.draft_id, d.analyst_id, c.stock_code, d.fiscal_year, d.quarter,
       d.pipeline, d.model_id, d.prompt_version, d.as_of,
       d.output_json, d.output_md, d.verifier_report, d.latency_ms
FROM drafts d
JOIN companies c ON c.corp_code = d.corp_code
WHERE d.pipeline = 'fingraph'
"""
# 평가 Baseline 초안은 output_json이 NULL이라 DraftResponse로 바꿀 수 없다. 화면·API는 FinGraph 초안만 다룬다.

_LIST_DRAFTS_ALL_SQL = _SELECT_DRAFT_BASE + "ORDER BY d.created_at DESC"
_LIST_DRAFTS_AS_OF_SQL = _SELECT_DRAFT_BASE + "AND d.as_of <= %s ORDER BY d.created_at DESC"
_GET_DRAFT_SQL = _SELECT_DRAFT_BASE + "AND d.draft_id = %s"
_FIND_DRAFT_SQL = (
    _SELECT_DRAFT_BASE
    + "AND d.analyst_id = %s AND c.stock_code = %s AND d.fiscal_year = %s AND d.quarter = %s "
    + "ORDER BY d.as_of DESC, d.created_at DESC LIMIT 1"
)
_FIND_DRAFT_AS_OF_SQL = (
    _SELECT_DRAFT_BASE
    + "AND d.analyst_id = %s AND c.stock_code = %s AND d.fiscal_year = %s AND d.quarter = %s "
    + "AND d.as_of <= %s ORDER BY d.as_of DESC, d.created_at DESC LIMIT 1"
)

_SELECT_DRAFT_RETRIEVAL_SQL = "SELECT retrieval, as_of FROM drafts WHERE draft_id = %s"
_SELECT_CHUNK_TEXTS_SQL = """
SELECT chunk_id, doc_id, text
FROM chunks
WHERE chunk_id = ANY(%s)
  AND doc_id = ANY(%s)
  AND doc_date <= %s
"""

_RESERVE_QUOTA_SQL = """
INSERT INTO call_quota (day, count)
VALUES (%s, 1)
ON CONFLICT (day) DO UPDATE
  SET count = call_quota.count + 1
  WHERE call_quota.count < %s
RETURNING count
"""

_RELEASE_QUOTA_SQL = """
UPDATE call_quota
SET count = GREATEST(count - 1, 0)
WHERE day = %s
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


def _fetch_chunk_texts(conn: Any, raw_chunks: list[dict[str, Any]], draft_as_of: date) -> dict[tuple[int, str], str]:
    """chunks 테이블에서 (chunk_id, doc_id)와 doc_date <= as_of를 함께 비교해 원문을 조회한다."""
    pairs = [
        (item["chunk_id"], item["doc_id"])
        for item in raw_chunks
        if isinstance(item.get("chunk_id"), int) and isinstance(item.get("doc_id"), str) and not item.get("text")
    ]
    if not pairs:
        return {}
    chunk_ids = list(dict.fromkeys(cid for cid, _ in pairs))
    doc_ids = list(dict.fromkeys(did for _, did in pairs))
    rows = conn.execute(_SELECT_CHUNK_TEXTS_SQL, (chunk_ids, doc_ids, draft_as_of)).fetchall()
    return {(int(row[0]), str(row[1])): str(row[2]) for row in rows}


def _parse_retrieval_evidence(conn: Any, retrieval: dict[str, Any] | None, draft_as_of: date) -> DraftEvidence:
    """drafts.retrieval JSONB(chunks 메타 + kg_evidence)를 RetrievedChunk·KGPath로 복원한다."""
    if not retrieval:
        return DraftEvidence()

    raw_chunks = [item for item in (retrieval.get("chunks") or []) if isinstance(item, dict)]
    prelim_chunks = [
        RetrievedChunk.model_validate({**item, "text": item.get("text") or MISSING_CHUNK_TEXT}) for item in raw_chunks
    ]
    in_window = [
        (item, chunk) for item, chunk in zip(raw_chunks, prelim_chunks, strict=True) if chunk.doc_date <= draft_as_of
    ]
    text_by_key = _fetch_chunk_texts(conn, [item for item, _ in in_window], draft_as_of)

    restored_chunks: list[RetrievedChunk] = []
    for item, chunk in in_window:
        text = item.get("text")
        if not text:
            text = text_by_key.get((chunk.chunk_id, chunk.doc_id))
        if not text:
            log.warning(
                "근거 청크 원문을 찾지 못함: chunk_id=%s doc_id=%s",
                chunk.chunk_id,
                chunk.doc_id,
            )
            text = MISSING_CHUNK_TEXT
        restored_chunks.append(chunk.model_copy(update={"text": text}))
    chunks = tuple(restored_chunks)

    raw_kg_evidence = retrieval.get("kg_evidence")
    if raw_kg_evidence:
        parsed_paths = [KGPath.model_validate(item) for item in raw_kg_evidence]
        kg_paths = tuple(path for path in parsed_paths if all(edge.source_date <= draft_as_of for edge in path.edges))
    else:
        if retrieval.get("kg_paths"):
            log.info("drafts.retrieval에 kg_evidence가 없어 구형 kg_paths 근거 표시를 생략함")
        kg_paths = ()

    return DraftEvidence(chunks=chunks, kg_paths=kg_paths, quotes=_restore_quotes(retrieval, chunks))


def _restore_quotes(retrieval: dict[str, Any], chunks: tuple[RetrievedChunk, ...]) -> tuple[EvidenceQuote, ...]:
    """원문이 기준일 이내로 조회된 청크(as_of 필터를 통과한 chunks)를 가리키는 인용만 돌려준다."""
    available = {(c.chunk_id, c.doc_id) for c in chunks if c.text != MISSING_CHUNK_TEXT}
    quotes = []
    for item in retrieval.get("quotes") or []:
        quote = EvidenceQuote.model_validate(item)
        if (quote.chunk_id, quote.doc_id) not in available:
            log.warning("인용 구절의 원문 청크가 근거에 없어 제외: chunk_id=%s doc_id=%s", quote.chunk_id, quote.doc_id)
            continue
        quotes.append(quote)
    return tuple(quotes)


def _classify_pipeline_value_error(err: ValueError) -> RuntimeError:
    """run_draft의 ValueError를 원인별 도메인 예외(400/404/500)로 구분한다."""
    msg = str(err)
    not_found_markers = ("companies에", "실적 공시가 없어", "실적이 공개되지 않음", "당기 행이 없어")
    if any(marker in msg for marker in not_found_markers):
        return DraftNotFoundError("요청한 종목·분기·기준일에 해당하는 실적 데이터가 없습니다.")

    bad_request_markers = ("analyst_id", "커버 종목이 아님")
    if any(marker in msg for marker in bad_request_markers):
        return DraftValidationError("유효하지 않은 애널리스트 또는 종목 요청입니다.")

    return DraftDataIntegrityError("초안 생성 중 내부 데이터 정합성 오류가 발생했습니다.")


class PipelineDraftService:
    """PostgreSQL + pgvector + Neo4j Aura + LangGraph(run_draft) 기반 실제 초안 서비스."""

    def __init__(
        self,
        db_params: dict[str, str],
        config: AppConfig,
        analysts: dict[str, AnalystProfile],
        *,
        connect_fn: Callable[[], Any] | None = None,
        llm_factory: Callable[[AppConfig], LLMClient] | None = None,
        run_draft_fn: Callable[..., dict[str, Any]] = run_draft,
        embedder_factory: Callable[[], Any] = OllamaEmbedder,
        chunk_retriever_factory: Callable[[Any, Any], ChunkRetriever] | None = None,
        kg_driver_factory: Callable[[], Any] = open_driver,
        kg_retriever_factory: Callable[[Any], KGRetriever] | None = None,
    ) -> None:
        self._db_params = dict(db_params)
        self._config = config
        self._analysts = analysts
        self._connect_fn = connect_fn
        self._llm_factory = llm_factory or make_client
        self._run_draft = run_draft_fn
        self._embedder_factory = embedder_factory
        self._chunk_retriever_factory = chunk_retriever_factory or (lambda conn, embed: VectorSearch(conn, embed))
        self._kg_driver_factory = kg_driver_factory
        self._kg_retriever_factory = kg_retriever_factory or GraphSearch

    def _connect(self) -> Any:
        if self._connect_fn is not None:
            return self._connect_fn()
        return psycopg.connect(**self._db_params, connect_timeout=DB_CONNECT_TIMEOUT_S)

    def _reserve_quota(self, daily_cap: int, day: date) -> int:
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

    def _release_quota(self, day: date) -> None:
        try:
            with self._connect() as conn:
                conn.execute(_RELEASE_QUOTA_SQL, (day,))
                conn.commit()
        except psycopg.Error as e:
            log.warning("실패한 실시간 호출 한도 원복 실패: %s", type(e).__name__)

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
        # 1. LLM·임베딩 설정을 먼저 검증해 설정 누락 시 쿼터를 소모하지 않는다.
        try:
            llm = self._llm_factory(self._config)
            embedder = self._embedder_factory()
        except ConfigError as e:
            log.warning("실시간 생성 필수 설정 누락: %s", type(e).__name__)
            raise ServiceUnavailableError("LLM 또는 임베딩 실행 설정이 완료되지 않았습니다.") from e
        except ValueError as e:
            log.warning("임베딩 설정 정합성 오류: %s", type(e).__name__)
            raise DraftDataIntegrityError("임베딩 설정 정합성 오류가 발생했습니다.") from e

        # 2. call_quota를 별도 커밋으로 선점하고, 이후 파이프라인이 실패하면 횟수를 원복한다.
        quota_day = datetime.now(UTC).date()
        self._reserve_quota(daily_cap, quota_day)

        started = time.perf_counter()
        try:
            with (
                self._connect() as conn,
                self._kg_driver_factory() as kg_driver,
                kg_driver.session() as kg_session,
            ):
                deps = Deps(
                    conn=conn,
                    llm=llm,
                    analysts=self._analysts,
                    retrieve_chunks=self._chunk_retriever_factory(conn, embedder),
                    retrieve_kg=self._kg_retriever_factory(kg_session),
                )
                state = self._run_draft(deps, analyst_id, stock_code, fy, q, as_of=as_of)
                conn.commit()
        except ConfigError as e:
            self._release_quota(quota_day)
            log.warning("실시간 생성 외부 연결 설정 오류: %s", type(e).__name__)
            raise ServiceUnavailableError("Neo4j Aura 또는 외부 연결 설정이 완료되지 않았습니다.") from e
        except psycopg.Error as e:
            self._release_quota(quota_day)
            log.warning("실시간 초안 생성 중 DB 오류: %s", type(e).__name__)
            raise ServiceUnavailableError("데이터베이스 처리 중 오류가 발생했습니다.") from e
        except (LLMError, Neo4jError, DriverError, requests.RequestException) as e:
            self._release_quota(quota_day)
            log.warning("실시간 초안 생성 중 업스트림 오류: %s", type(e).__name__)
            raise UpstreamServiceError("외부 모델 또는 검색 서비스 호출에 실패했습니다.") from e
        except BasisMismatchError as e:
            self._release_quota(quota_day)
            log.warning("연결·별도 재무 기준 혼용 감지: %s", type(e).__name__)
            raise DraftDataIntegrityError("재무 기준 정합성 오류가 발생했습니다.") from e
        except ValueError as e:
            self._release_quota(quota_day)
            log.warning("실시간 초안 생성 실패(%s): %s", type(e).__name__, e)
            raise _classify_pipeline_value_error(e) from e
        except Exception:
            self._release_quota(quota_day)
            raise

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
