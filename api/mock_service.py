"""mock_response.json을 DraftResponse로 제공하는 Mock 서비스.

DB(fingraph.db)와 Agent(fingraph.agent)를 import하지 않는다.
mock 파일은 시작 시가 아니라 실제 요청 시점에 지연 로드하며, 동시 요청에도 안전하게 ID와 호출량을 관리한다.
"""

import itertools
import logging
import re
import threading
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter

from api.service import (
    DraftEvidence,
    FeedbackRecord,
    LiveNotSupportedError,
    QuotaExceededError,
    ServiceUnavailableError,
)
from fingraph.estimates import comparison_for, estimates_enabled
from fingraph.ingest.prelim_parser import parse_prelim
from fingraph.render.report import add_estimate_column, estimate_disclaimer
from fingraph.schemas import DraftResponse, FeedbackRequest, QuarterRow

log = logging.getLogger(__name__)

DEFAULT_MOCK_PATH = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "mock_response.json"
_DRAFT_LIST_ADAPTER = TypeAdapter(list[DraftResponse])


def _with_estimate(draft: DraftResponse) -> DraftResponse:
    """기본 모의 초안의 공시 접수번호로 원 단위 실적을 복원한다. 원본 JSON은 유지한다."""
    match = re.search(
        r"^\| 구분 \|.*\n(?:\|.*\n){5}자료: 전자공시\(접수번호 (\d{14})\)", draft.output_md, re.MULTILINE
    )
    if not match or draft.pipeline != "fingraph":
        return draft
    receipt = match[1]
    path = DEFAULT_MOCK_PATH.parent / "prelim" / f"{receipt}.html"
    filed = date.fromisoformat(receipt[:8])
    if filed > draft.as_of or not path.is_file():
        return draft
    p = parse_prelim(path.read_text(encoding="utf-8"))
    if (p.fiscal_year, p.quarter) != (draft.fy, draft.q):
        return draft
    actual = QuarterRow(
        fiscal_year=p.fiscal_year, quarter=p.quarter, status="P", basis=p.basis, available_at=filed,
        revenue=p.revenue, op_income=p.op_income, net_income_ctl=p.net_income_ctl, rcept_no=receipt,
    )
    comparison = comparison_for(draft.analyst_id, draft.stock_code, actual, draft.as_of)
    if not comparison:
        return draft
    output = comparison.with_summary(draft.output)
    md = estimate_disclaimer(draft.output_md, comparison)
    md = md.replace(match[0], add_estimate_column(match[0], comparison), 1)
    md = md.replace(draft.output.signal, output.signal, 1)
    return draft.model_copy(update={"output": output, "output_md": md})


class MockDataUnavailableError(ServiceUnavailableError):
    """mock 데이터 파일을 찾을 수 없거나 읽을 수 없을 때 발생한다."""


class MockDraftService:
    """tests/fixtures/mock_response.json 기반 초안 조회 및 피드백 기록 서비스."""

    def __init__(self, mock_path: Path | None = None) -> None:
        self._mock_path = mock_path
        self._lock = threading.Lock()
        self._drafts: tuple[DraftResponse, ...] | None = None
        self._by_id: dict[UUID, DraftResponse] = {}
        self._feedback_logs: list[FeedbackRecord] = []
        self._feedback_seq = itertools.count(1)
        self._daily_quota: dict[date, int] = {}

    def _ensure_loaded(self) -> tuple[DraftResponse, ...]:
        if self._drafts is not None:
            return self._drafts
        with self._lock:
            if self._drafts is not None:
                return self._drafts
            path = self._mock_path if self._mock_path is not None else DEFAULT_MOCK_PATH
            try:
                raw = path.read_text(encoding="utf-8")
                drafts = tuple(_DRAFT_LIST_ADAPTER.validate_json(raw))
                if self._mock_path is None and estimates_enabled():
                    drafts = tuple(_with_estimate(draft) for draft in drafts)
            except (OSError, ValueError) as e:
                log.warning("Mock 초안 데이터 로드 실패: %s", type(e).__name__)
                raise MockDataUnavailableError("초안 데이터를 불러올 수 없습니다.") from e
            self._drafts = drafts
            self._by_id = {draft.draft_id: draft for draft in drafts}
            return drafts

    def list_drafts(self, as_of: date | None = None) -> tuple[DraftResponse, ...]:
        drafts = self._ensure_loaded()
        if as_of is None:
            return drafts
        return tuple(draft for draft in drafts if draft.as_of <= as_of)

    def get_draft(self, draft_id: UUID) -> DraftResponse | None:
        self._ensure_loaded()
        return self._by_id.get(draft_id)

    def find_draft(
        self,
        analyst_id: str,
        stock_code: str,
        fy: int,
        q: int,
        as_of: date | None = None,
    ) -> DraftResponse | None:
        for draft in self._ensure_loaded():
            if (draft.analyst_id, draft.stock_code, draft.fy, draft.q) != (analyst_id, stock_code, fy, q):
                continue
            if as_of is not None and draft.as_of > as_of:
                continue
            return draft
        return None

    def has_live_quota(self, daily_cap: int, today: date | None = None) -> bool:
        day = today or datetime.now(UTC).date()
        with self._lock:
            return self._daily_quota.get(day, 0) < daily_cap

    def consume_live_quota(self, daily_cap: int, today: date | None = None) -> int:
        day = today or datetime.now(UTC).date()
        with self._lock:
            current = self._daily_quota.get(day, 0)
            if current >= daily_cap:
                raise QuotaExceededError("오늘 실시간 생성 호출 상한에 도달했습니다.")
            updated = current + 1
            self._daily_quota[day] = updated
            return updated

    def generate_live_draft(
        self,
        analyst_id: str,
        stock_code: str,
        fy: int,
        q: int,
        as_of: date | None,
        daily_cap: int,
    ) -> DraftResponse:
        if not self.has_live_quota(daily_cap):
            raise QuotaExceededError("오늘 실시간 생성 호출 상한에 도달했습니다.")
        raise LiveNotSupportedError("USE_MOCK=true 모드에서는 실시간 생성 파이프라인을 실행할 수 없습니다.")

    def get_evidence(self, draft_id: UUID) -> DraftEvidence | None:
        if self.get_draft(draft_id) is None:
            return None
        return DraftEvidence()

    def record_feedback(self, req: FeedbackRequest) -> FeedbackRecord:
        draft = self.get_draft(req.draft_id)
        if draft is None:
            raise KeyError(str(req.draft_id))
        with self._lock:
            record = FeedbackRecord(
                id=next(self._feedback_seq),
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
        with self._lock:
            return tuple(self._feedback_logs)
