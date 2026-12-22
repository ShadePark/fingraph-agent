"""Streamlit UI 전용 FastAPI HTTP 클라이언트.

mock_service로 폴백하지 않고 FastAPI 서버와 HTTP로만 통신한다.
"""

import logging
import os
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import requests
from pydantic import TypeAdapter

from fingraph.schemas import DraftRequest, DraftResponse, FeedbackRequest, KGPath, RetrievedChunk
from ui.quotes import QuoteRef

log = logging.getLogger(__name__)

DEFAULT_API_BASE_URL = "http://localhost:8000"
API_BASE_URL_ENV = "API_BASE_URL"
DEFAULT_TIMEOUT_S = 5.0
LIVE_TIMEOUT_S = 300.0  # 로컬 Qwen(7B) + 재생성 최대 2회 소요 시간을 고려한 넉넉한 타임아웃

_DRAFT_LIST_ADAPTER = TypeAdapter(list[DraftResponse])
_CHUNK_LIST_ADAPTER = TypeAdapter(list[RetrievedChunk])
_KG_PATH_LIST_ADAPTER = TypeAdapter(list[KGPath])
_QUOTE_LIST_ADAPTER = TypeAdapter(list[QuoteRef])


class ApiConnectionError(RuntimeError):
    """FastAPI 서버에 연결할 수 없을 때 발생한다."""


class ApiResponseError(RuntimeError):
    """FastAPI 서버가 4xx/5xx 응답을 반환했을 때 발생한다."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class AnalystOption:
    analyst_id: str
    coverage: tuple[str, ...]
    focus_kpis: tuple[str, ...]
    disclaimer: str


@dataclass(frozen=True)
class DraftEvidence:
    chunks: tuple[RetrievedChunk, ...] = ()
    kg_paths: tuple[KGPath, ...] = ()
    quotes: tuple[QuoteRef, ...] = ()  # draft_v2 인용 구절(선택 항목, 없으면 빈 튜플)


def resolve_api_base_url() -> str:
    raw = os.environ.get(API_BASE_URL_ENV, DEFAULT_API_BASE_URL).strip()
    return (raw or DEFAULT_API_BASE_URL).rstrip("/")


def _extract_error_detail(resp: requests.Response) -> str:
    try:
        payload = resp.json()
    except ValueError:
        return f"API 요청이 실패했습니다 (HTTP {resp.status_code})."
    if isinstance(payload, dict) and isinstance(payload.get("detail"), str):
        return payload["detail"]
    return f"API 요청이 실패했습니다 (HTTP {resp.status_code})."


class FinGraphApiClient:
    """FastAPI 엔드포인트를 호출하는 얇은 HTTP 클라이언트."""

    def __init__(
        self,
        base_url: str | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        live_timeout_s: float = LIVE_TIMEOUT_S,
    ) -> None:
        self.base_url = (base_url or resolve_api_base_url()).rstrip("/")
        self.timeout_s = timeout_s
        self.live_timeout_s = live_timeout_s

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        effective_timeout = self.timeout_s if timeout_s is None else timeout_s
        try:
            resp = requests.request(
                method,
                url,
                json=json_body,
                headers=headers,
                timeout=effective_timeout,
            )
        except requests.Timeout as e:
            log.warning("API 요청 시간 초과: %s %s", method, path)
            raise ApiConnectionError("API 응답 시간이 초과되었습니다. 잠시 후 다시 시도해 주세요.") from e
        except requests.RequestException as e:
            log.warning("API 서버 연결 실패: %s", type(e).__name__)
            raise ApiConnectionError(
                "API 서버에 연결할 수 없습니다. 백엔드 API 서버가 실행 중인지 확인해 주세요."
            ) from e

        if resp.status_code >= 400:
            raise ApiResponseError(resp.status_code, _extract_error_detail(resp))

        try:
            return resp.json()
        except ValueError as e:
            raise ApiResponseError(resp.status_code, "API 응답 형식을 해석할 수 없습니다.") from e

    def list_analysts(self) -> tuple[AnalystOption, ...]:
        data = self._request("GET", "/analysts")
        return tuple(
            AnalystOption(
                analyst_id=item["analyst_id"],
                coverage=tuple(item["coverage"]),
                focus_kpis=tuple(item["focus_kpis"]),
                disclaimer=item["disclaimer"],
            )
            for item in data
        )

    def list_drafts(self) -> tuple[DraftResponse, ...]:
        data = self._request("GET", "/drafts")
        return tuple(_DRAFT_LIST_ADAPTER.validate_python(data))

    def get_draft(self, draft_id: UUID) -> DraftResponse:
        data = self._request("GET", f"/drafts/{draft_id}")
        return DraftResponse.model_validate(data)

    def request_draft(self, req: DraftRequest, access_code: str | None = None) -> DraftResponse:
        headers = {"X-Access-Code": access_code.strip()} if access_code and access_code.strip() else None
        timeout = self.live_timeout_s if req.mode == "live" else self.timeout_s
        data = self._request(
            "POST",
            "/drafts",
            json_body=req.model_dump(mode="json"),
            headers=headers,
            timeout_s=timeout,
        )
        return DraftResponse.model_validate(data)

    def get_evidence(self, draft_id: UUID) -> DraftEvidence:
        data = self._request("GET", f"/drafts/{draft_id}/evidence")
        chunks = tuple(_CHUNK_LIST_ADAPTER.validate_python(data.get("chunks", [])))
        kg_paths = tuple(_KG_PATH_LIST_ADAPTER.validate_python(data.get("kg_paths", [])))
        quotes = tuple(_QUOTE_LIST_ADAPTER.validate_python(data.get("quotes", [])))
        return DraftEvidence(chunks=chunks, kg_paths=kg_paths, quotes=quotes)

    def submit_feedback(self, req: FeedbackRequest) -> dict[str, Any]:
        return self._request("POST", "/feedback", json_body=req.model_dump(mode="json"))
