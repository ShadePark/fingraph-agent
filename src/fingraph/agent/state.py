"""LangGraph 상태 (SPEC 6.2). 노드는 이 dict의 일부 키만 돌려준다."""

from datetime import date
from typing import TypedDict

from fingraph.config import AnalystProfile
from fingraph.schemas import DraftOutput, KGPath, QuarterRow, RetrievedChunk, VerifierError, VerifierReport


class DraftState(TypedDict, total=False):
    # 입력
    analyst_id: str
    stock_code: str
    fy: int
    q: int
    as_of: date | None  # None이면 SPEC 4.6 기본값
    # load_profile
    profile: AnalystProfile
    corp_code: str
    company_name: str
    # fetch_financials / retrieve
    rows: list[QuarterRow]
    kg_paths: list[KGPath]
    chunks: list[RetrievedChunk]
    # draft / verify (시도마다 하나씩 쌓인다)
    output: DraftOutput
    attempt_errors: list[list[VerifierError]]
    model_id: str
    llm_ms: int
    # render / save
    report: VerifierReport
    output_md: str
    draft_id: str
