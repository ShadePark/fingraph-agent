"""초안 조회·생성·근거·피드백·애널리스트 목록 FastAPI 라우터.

app.state.draft_service(USE_MOCK=true면 MockDraftService, 기본값은 PipelineDraftService)를 통해 동작한다.
"""

import hmac
import logging
import os
from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from api.service import (
    DraftDataIntegrityError,
    DraftNotFoundError,
    DraftService,
    DraftValidationError,
    EvidenceQuote,
    LiveNotSupportedError,
    QuotaExceededError,
    ServiceUnavailableError,
    UpstreamServiceError,
)
from fingraph.config import AnalystProfile, AppConfig
from fingraph.schemas import DraftRequest, DraftResponse, FeedbackRequest, KGPath, RetrievedChunk

log = logging.getLogger(__name__)

ACCESS_CODE_ENV = "DEMO_ACCESS_CODE"
MAX_ANALYST_EDIT_LENGTH = 2000

router = APIRouter()


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AnalystSummary(_Frozen):
    analyst_id: str
    coverage: tuple[str, ...]
    focus_kpis: tuple[str, ...]
    disclaimer: str


class EvidenceResponse(_Frozen):
    chunks: list[RetrievedChunk]
    kg_paths: list[KGPath]
    quotes: list[EvidenceQuote] = Field(default_factory=list)  # 선택 항목. draft_v1·baseline·mock은 빈 리스트


class FeedbackResponse(_Frozen):
    id: int
    draft_id: UUID
    model_id: str
    prompt_version: str
    is_approved: bool
    error_type: str | None
    analyst_edit: str | None


def _get_service(request: Request) -> DraftService:
    return request.app.state.draft_service


def _get_analysts(request: Request) -> dict[str, AnalystProfile]:
    return request.app.state.analysts


def _get_config(request: Request) -> AppConfig:
    return request.app.state.config


def _verify_access_code(access_code: str | None) -> None:
    expected = os.environ.get(ACCESS_CODE_ENV, "").strip()
    if not expected:
        log.warning("%s 환경변수가 설정되지 않아 실시간 생성을 차단함", ACCESS_CODE_ENV)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="실시간 생성 접근 코드가 서버에 설정되지 않았습니다.",
        )
    if not access_code or not access_code.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="실시간 생성에는 X-Access-Code 헤더가 필요합니다.",
        )
    if not hmac.compare_digest(access_code.strip().encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="유효하지 않은 접근 코드입니다.",
        )


@router.get("/analysts", response_model=list[AnalystSummary])
def list_analysts(request: Request) -> list[AnalystSummary]:
    analysts = _get_analysts(request)
    return [
        AnalystSummary(
            analyst_id=profile.analyst_id,
            coverage=profile.coverage,
            focus_kpis=profile.focus_kpis,
            disclaimer=profile.disclaimer,
        )
        for _, profile in sorted(analysts.items())
    ]


@router.get("/drafts", response_model=list[DraftResponse])
def list_drafts(request: Request, as_of: date | None = None) -> list[DraftResponse]:
    try:
        return list(_get_service(request).list_drafts(as_of=as_of))
    except ServiceUnavailableError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(e),
        ) from e


@router.post("/drafts", response_model=DraftResponse)
def create_or_get_draft(
    req: DraftRequest,
    request: Request,
    x_access_code: Annotated[str | None, Header(alias="X-Access-Code")] = None,
) -> DraftResponse:
    if req.mode == "live":
        _verify_access_code(x_access_code)

    analysts = _get_analysts(request)
    profile = analysts.get(req.analyst_id)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="등록되지 않은 애널리스트입니다.",
        )
    if req.stock_code not in profile.coverage:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="해당 애널리스트의 커버 종목이 아닙니다.",
        )

    service = _get_service(request)
    if req.mode == "live":
        daily_cap = _get_config(request).demo.daily_cap
        try:
            return service.generate_live_draft(
                req.analyst_id,
                req.stock_code,
                req.fy,
                req.q,
                as_of=req.as_of,
                daily_cap=daily_cap,
            )
        except QuotaExceededError as e:
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e)) from e
        except LiveNotSupportedError as e:
            raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(e)) from e
        except DraftValidationError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
        except DraftNotFoundError as e:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
        except DraftDataIntegrityError as e:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)) from e
        except UpstreamServiceError as e:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e)) from e
        except ServiceUnavailableError as e:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(e)) from e

    try:
        draft = service.find_draft(req.analyst_id, req.stock_code, req.fy, req.q, as_of=req.as_of)
    except ServiceUnavailableError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(e),
        ) from e

    if draft is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="해당 조건의 캐시 초안이 없습니다.",
        )
    return draft


@router.get("/drafts/{draft_id}", response_model=DraftResponse)
def get_draft(draft_id: UUID, request: Request) -> DraftResponse:
    try:
        draft = _get_service(request).get_draft(draft_id)
    except ServiceUnavailableError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(e),
        ) from e

    if draft is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="초안을 찾을 수 없습니다.",
        )
    return draft


@router.get("/drafts/{draft_id}/evidence", response_model=EvidenceResponse)
def get_draft_evidence(draft_id: UUID, request: Request) -> EvidenceResponse:
    try:
        evidence = _get_service(request).get_evidence(draft_id)
    except ServiceUnavailableError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(e),
        ) from e

    if evidence is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="초안을 찾을 수 없습니다.",
        )
    return EvidenceResponse(
        chunks=list(evidence.chunks), kg_paths=list(evidence.kg_paths), quotes=list(evidence.quotes)
    )


@router.post("/feedback", response_model=FeedbackResponse, status_code=status.HTTP_201_CREATED)
def submit_feedback(req: FeedbackRequest, request: Request) -> FeedbackResponse:
    if req.analyst_edit is not None and len(req.analyst_edit) > MAX_ANALYST_EDIT_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"수정 의견은 최대 {MAX_ANALYST_EDIT_LENGTH}자까지 입력할 수 있습니다.",
        )

    try:
        record = _get_service(request).record_feedback(req)
    except ServiceUnavailableError as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(e),
        ) from e
    except KeyError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="대상 초안을 찾을 수 없습니다.",
        ) from e

    return FeedbackResponse(
        id=record.id,
        draft_id=record.draft_id,
        model_id=record.model_id,
        prompt_version=record.prompt_version,
        is_approved=record.is_approved,
        error_type=record.error_type,
        analyst_edit=record.analyst_edit,
    )
