"""초안 조회·생성(mock)·피드백·애널리스트 목록 FastAPI 라우터.

DB(fingraph.db)와 Agent(fingraph.agent)를 import하지 않고 MockDraftService만 사용한다.
"""

import hmac
import os
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict

from api.mock_service import MockDraftService
from fingraph.config import AnalystProfile
from fingraph.schemas import DraftRequest, DraftResponse, FeedbackRequest

ACCESS_CODE_ENV = "DEMO_ACCESS_CODE"

router = APIRouter()


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AnalystSummary(_Frozen):
    analyst_id: str
    coverage: tuple[str, ...]
    focus_kpis: tuple[str, ...]
    disclaimer: str


class FeedbackResponse(_Frozen):
    id: int
    draft_id: UUID
    model_id: str
    prompt_version: str
    is_approved: bool
    error_type: str | None
    analyst_edit: str | None


def _get_service(request: Request) -> MockDraftService:
    return request.app.state.mock_service


def _get_analysts(request: Request) -> dict[str, AnalystProfile]:
    return request.app.state.analysts


def _verify_access_code(access_code: str | None) -> None:
    if not access_code or not access_code.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="실시간 생성에는 X-Access-Code 헤더가 필요합니다.",
        )
    expected = os.environ.get(ACCESS_CODE_ENV, "").strip()
    if not expected or not hmac.compare_digest(access_code.strip(), expected):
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
def list_drafts(request: Request) -> list[DraftResponse]:
    return list(_get_service(request).list_drafts())


@router.post("/drafts", response_model=DraftResponse)
def create_or_get_draft(
    req: DraftRequest,
    request: Request,
    x_access_code: Annotated[str | None, Header(alias="X-Access-Code")] = None,
) -> DraftResponse:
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

    if req.mode == "live":
        _verify_access_code(x_access_code)
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="실시간 생성 파이프라인과 일일 상한 설정이 아직 연결되지 않았습니다.",
        )

    draft = _get_service(request).find_draft(req.analyst_id, req.stock_code, req.fy, req.q)
    if draft is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="해당 조건의 캐시 초안이 없습니다.",
        )
    return draft


@router.get("/drafts/{draft_id}", response_model=DraftResponse)
def get_draft(draft_id: UUID, request: Request) -> DraftResponse:
    draft = _get_service(request).get_draft(draft_id)
    if draft is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="초안을 찾을 수 없습니다.",
        )
    return draft


@router.post("/feedback", response_model=FeedbackResponse, status_code=status.HTTP_201_CREATED)
def submit_feedback(req: FeedbackRequest, request: Request) -> FeedbackResponse:
    try:
        record = _get_service(request).record_feedback(req)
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
