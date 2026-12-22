"""API 초안 서비스 공통 인터페이스, 예외, 환경변수 분기(USE_MOCK)."""

import os
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from fingraph.schemas import DraftResponse, FeedbackRequest, KGPath, RetrievedChunk

USE_MOCK_ENV = "USE_MOCK"


class ServiceUnavailableError(RuntimeError):
    """백엔드 데이터(DB·mock 파일·필수 설정 등)를 사용할 수 없을 때 발생한다 (HTTP 503)."""


class UpstreamServiceError(RuntimeError):
    """외부 업스트림(LLM·Ollama 임베딩·Neo4j Aura) 호출에 실패했을 때 발생한다 (HTTP 502)."""


class QuotaExceededError(RuntimeError):
    """일일 실시간 생성 호출 상한(demo.daily_cap)에 도달했을 때 발생한다 (HTTP 429)."""


class LiveNotSupportedError(RuntimeError):
    """mock 모드 등 실시간 생성 파이프라인을 지원하지 않을 때 발생한다 (HTTP 501)."""


class DraftNotFoundError(RuntimeError):
    """요청한 종목·분기·기준일(as_of)에 해당하는 공시·실적 데이터가 없을 때 발생한다 (HTTP 404)."""


class DraftValidationError(RuntimeError):
    """애널리스트·커버리지 등 요청 입력 조건이 유효하지 않을 때 발생한다 (HTTP 400)."""


class DraftDataIntegrityError(RuntimeError):
    """CFS/OFS 혼용·검색기 계약 위반 등 내부 데이터 정합성 오류가 발생했을 때 사용한다 (HTTP 500)."""


@dataclass(frozen=True)
class FeedbackRecord:
    """검수 피드백 저장 결과. model_id·prompt_version은 drafts에서 조회해 기록한다."""

    id: int
    draft_id: UUID
    model_id: str
    prompt_version: str
    is_approved: bool
    error_type: str | None
    analyst_edit: str | None
    created_at: datetime


class EvidenceQuote(BaseModel):
    """draft_v2가 Key·맥락 문장마다 인용해 검증을 통과한 원문 구절(drafts.retrieval.quotes 한 항목)."""

    # 화면 표시용 선택 항목이라 저장 형식에 필드가 늘어도 초안을 열 수 있게 모르는 필드는 무시한다.
    model_config = ConfigDict(frozen=True, extra="ignore")

    field: Literal["key", "context"]
    text: str  # 초안에 남은 문장
    doc_id: str
    chunk_id: int
    quote: str  # 청크 원문에서 그대로 복사한 구절


@dataclass(frozen=True)
class DraftEvidence:
    """초안 생성에 사용된 근거 청크(RetrievedChunk)와 KG 2-hop 경로(KGPath), draft_v2 인용 구절."""

    chunks: tuple[RetrievedChunk, ...] = ()
    kg_paths: tuple[KGPath, ...] = ()
    quotes: tuple[EvidenceQuote, ...] = ()  # draft_v1·baseline 초안은 비어 있다


class DraftService(Protocol):
    def list_drafts(self, as_of: date | None = None) -> tuple[DraftResponse, ...]: ...

    def get_draft(self, draft_id: UUID) -> DraftResponse | None: ...

    def find_draft(
        self,
        analyst_id: str,
        stock_code: str,
        fy: int,
        q: int,
        as_of: date | None = None,
    ) -> DraftResponse | None: ...

    def generate_live_draft(
        self,
        analyst_id: str,
        stock_code: str,
        fy: int,
        q: int,
        as_of: date | None,
        daily_cap: int,
    ) -> DraftResponse: ...

    def get_evidence(self, draft_id: UUID) -> DraftEvidence | None: ...

    def record_feedback(self, req: FeedbackRequest) -> FeedbackRecord: ...


def is_use_mock() -> bool:
    """USE_MOCK=true일 때만 mock 서비스를 쓰고, 기본값은 실제 LangGraph 파이프라인이다."""
    return os.environ.get(USE_MOCK_ENV, "").strip().lower() == "true"
