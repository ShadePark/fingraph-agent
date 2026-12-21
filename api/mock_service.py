"""mock_response.json을 DraftResponse로 제공하는 Mock 서비스.

DB(fingraph.db)와 Agent(fingraph.agent)를 import하지 않고 계약 스키마(DraftResponse)만 사용한다.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter

from fingraph.schemas import DraftResponse, FeedbackRequest

DEFAULT_MOCK_PATH = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "mock_response.json"
_DRAFT_LIST_ADAPTER = TypeAdapter(list[DraftResponse])


@dataclass(frozen=True)
class FeedbackRecord:
    """인메모리 검수 피드백 로그. model_id·prompt_version은 drafts에서 조회해 기록한다."""

    id: int
    draft_id: UUID
    model_id: str
    prompt_version: str
    is_approved: bool
    error_type: str | None
    analyst_edit: str | None
    created_at: datetime


class MockDraftService:
    """tests/fixtures/mock_response.json 기반 초안 조회 및 피드백 기록 서비스."""

    def __init__(self, mock_path: Path = DEFAULT_MOCK_PATH) -> None:
        raw = mock_path.read_text(encoding="utf-8")
        drafts = _DRAFT_LIST_ADAPTER.validate_json(raw)
        self._drafts: tuple[DraftResponse, ...] = tuple(drafts)
        self._by_id: dict[UUID, DraftResponse] = {draft.draft_id: draft for draft in self._drafts}
        self._feedback_logs: list[FeedbackRecord] = []

    def list_drafts(self) -> tuple[DraftResponse, ...]:
        return self._drafts

    def get_draft(self, draft_id: UUID) -> DraftResponse | None:
        return self._by_id.get(draft_id)

    def find_draft(self, analyst_id: str, stock_code: str, fy: int, q: int) -> DraftResponse | None:
        for draft in self._drafts:
            if (draft.analyst_id, draft.stock_code, draft.fy, draft.q) == (analyst_id, stock_code, fy, q):
                return draft
        return None

    def record_feedback(self, req: FeedbackRequest) -> FeedbackRecord:
        draft = self.get_draft(req.draft_id)
        if draft is None:
            raise KeyError(str(req.draft_id))
        record = FeedbackRecord(
            id=len(self._feedback_logs) + 1,
            draft_id=draft.draft_id,
            model_id=draft.model_id,
            prompt_version=draft.prompt_version,
            is_approved=req.is_approved,
            error_type=req.error_type,
            analyst_edit=req.analyst_edit,
            created_at=datetime.now(UTC),
        )
        self._feedback_logs.append(record)
        return record

    def list_feedback(self) -> tuple[FeedbackRecord, ...]:
        return tuple(self._feedback_logs)
