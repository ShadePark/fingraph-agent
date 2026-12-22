"""LangGraph 상태 (SPEC 6.2). 노드는 이 dict의 일부 키만 돌려준다."""

from datetime import date
from typing import TypedDict

from fingraph.config import AnalystProfile
from fingraph.estimates import EstimateComparison
from fingraph.schemas import (
    AttemptError,
    DraftOutput,
    KGPath,
    QuarterRow,
    RetrievedChunk,
    VerifierError,
    VerifierReport,
)


class DraftState(TypedDict, total=False):
    # 입력
    analyst_id: str
    stock_code: str
    fy: int
    q: int
    as_of: date | None  # None이면 SPEC 4.6 기본값
    started: float  # time.perf_counter() 실행 시작 시각 (drafts.latency_ms)
    # load_profile
    profile: AnalystProfile
    corp_code: str
    company_name: str
    # fetch_financials / retrieve
    rows: list[QuarterRow]
    comparison: EstimateComparison | None
    filings: dict[str, tuple[str, date]]  # 실적표 출처 공시 rcept_no → (공시명, 접수일). 출처 ID로 인정
    query: str
    kg_paths: list[KGPath]
    chunks: list[RetrievedChunk]
    # draft / verify (시도마다 하나씩 쌓인다)
    output: DraftOutput
    quote_errors: list[VerifierError]
    quotes: list[dict]  # draft_v2에서 마지막 시도에 통과한 문장별 근거
    attempt_errors: list[list[VerifierError]]
    attempt_records: list[AttemptError]  # 시도별 오류(유형·위치·해당 문장·사유). 재시도 프롬프트에는 쓰지 않는다
    removed_sentences: list[dict]  # draft_v2 인용 검증에서 지운 문장(시도·위치·문장·사유). retrieval에만 저장
    v3_selection: dict  # draft_v3 IR 우선 배정 기록(후보·배정 수·빠진 청크·당기 공시 수). retrieval에만 저장
    model_id: str
    # render / save
    report: VerifierReport
    output_md: str
    draft_id: str
