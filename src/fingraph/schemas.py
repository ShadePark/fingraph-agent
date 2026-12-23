"""계약 파일 (Claude만 수정, 변경은 docs/contract_requests.md로 요청).

LLM 출력(SPEC 6.3), Verifier 리포트(SPEC 7.5), 분기 실적 행(SPEC 4.5), API 요청·응답(SPEC 11),
검색 결과와 검색 함수 시그니처(SPEC 4.5 chunks, 5장 KG, 6.2 retrieve_kg·retrieve_chunks).
금액은 원 단위 정수, 값이 없으면 None("미기재"). 십억원 변환은 render 단계에서 한 번만 한다.
"""

from datetime import date
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

StockCode = Annotated[str, StringConstraints(pattern=r"^\d{6}$")]
RceptNo = Annotated[str, StringConstraints(pattern=r"^\d{14}$")]
Quarter = Annotated[int, Field(ge=1, le=4)]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- LLM 출력 (SPEC 6.3). 출처 개수(1개 이상)는 스키마가 아니라 Verifier 규칙 4가 판정한다.
class SourcedLine(_Frozen):
    text: str
    source_ids: list[str]  # rcept_no 또는 메모 doc_id


class DraftOutput(_Frozen):
    signal: str  # 확정·잠정 실적에서 포착한 핵심 수치 팩트 (SQL 값만 사용)
    key: str  # 컨콜·탐방 메모에서 확인된 실적 배경·동인 (근거 필수)
    key_source_ids: list[str]  # key의 근거 청크 doc_id
    step: str  # KG로 연결된 밸류체인 영향 기업과 점검 포인트 (투자 판단 금지)
    context: list[SourcedLine]


# --- Verifier 리포트 (SPEC 7.5)
VerifierRule = Literal["number", "transition", "banned_term", "source"]  # 7장 규칙 1~4
DraftField = Literal["signal", "key", "step", "context"]


class VerifierError(_Frozen):
    rule: VerifierRule
    field: DraftField
    text: str  # 문제가 된 부분 (예: "83.5조원", "목표주가")
    detail: str  # 사람이 읽는 설명


class AttemptError(_Frozen):
    """시도별 Verifier 오류 기록(화면의 "처음 쓴 문장 → 잡은 이유 → 최종 문장"용). 재시도 프롬프트에는 쓰지 않는다."""

    attempt: int = Field(ge=1)  # 몇 번째 시도에서 잡혔는지 (1 = 첫 생성)
    rule: VerifierRule  # 유형
    field: DraftField
    location: str  # 위치: "signal" | "key" | "step" | "context[i]" | 인용 검증 후보 "key[i]"·"context[i]"
    text: str  # 문제가 된 부분
    sentence: str | None  # 그 시도 초안에서 문제가 된 문장. 특정하지 못하면 None
    sentences_in_field: int | None  # 그 시도에서 해당 항목(signal·key·step)의 문장 수. 맥락·삭제 후보는 None
    removed: bool  # 인용 검증에서 근거를 찾지 못해 최종 초안에서 제외된 문장
    detail: str  # 사유


class VerifierReport(_Frozen):
    detected: int = Field(ge=0)  # 모든 시도에서 나온 불일치 건수
    corrected: int = Field(ge=0)  # 재생성으로 해소된 건수
    attempts: int = Field(ge=1)  # 첫 생성 포함 시도 횟수 (재생성 최대 2회 → 최대 3)
    final_status: Literal["pass", "warning"]  # warning: 재생성 후에도 오류가 남아 경고를 붙여 종료
    errors: list[VerifierError]  # 마지막 시도에 남은 오류. pass면 빈 리스트
    # 선택 항목(2026-12-22 추가): 모든 시도의 오류. 이전에 저장된 초안은 빈 리스트로 읽힌다.
    attempt_errors: list[AttemptError] = Field(default_factory=list)


# --- 분기 실적 행 (SPEC 4.5, repo.get_quarterly 반환 원소)
class QuarterRow(_Frozen):
    fiscal_year: int
    quarter: Quarter
    status: Literal["P", "F"]  # P=잠정, F=확정
    basis: Literal["CFS", "OFS"]
    available_at: date  # 공시 접수일
    revenue: int | None  # 원 단위 3개월 값
    op_income: int | None
    net_income_ctl: int | None  # 지배주주 순이익
    rcept_no: RceptNo


# --- API (SPEC 11)
class DraftRequest(_Frozen):
    analyst_id: str
    stock_code: StockCode  # 해당 analyst_id의 coverage에 있어야 한다
    fy: int
    q: Quarter
    as_of: date | None = None  # 생략하면 해당 분기 실적 공시 접수일 (SPEC 4.6)
    mode: Literal["cached", "live"] = "cached"  # live는 X-Access-Code 헤더와 일일 상한 확인


class DraftResponse(_Frozen):
    """GET /drafts/{id}: 초안 마크다운 + JSON + Verifier 리포트."""

    draft_id: UUID
    analyst_id: str
    stock_code: StockCode
    fy: int
    q: Quarter
    pipeline: Literal["baseline", "fingraph"]
    model_id: str
    prompt_version: str  # 예: draft_v1
    as_of: date
    output: DraftOutput
    output_md: str
    verifier_report: VerifierReport | None  # baseline은 None ("해당 없음")
    latency_ms: int | None  # 측정하지 않았으면 None


class FeedbackRequest(_Frozen):
    """POST /feedback. model_id·prompt_version은 받지 않고 서버가 drafts에서 조회한다."""

    draft_id: UUID
    is_approved: bool
    error_type: Literal["수치오류", "출처누락", "인과비약", "기타"] | None = None
    analyst_edit: str | None = None


# --- 검색 (SPEC 6.2 retrieve_kg·retrieve_chunks). knowledge 담당이 구현하고 agent가 주입받아 쓴다.
class RetrievedChunk(_Frozen):
    """chunks 테이블 한 행 (SPEC 4.5). doc_date <= as_of인 것만 돌려줘야 한다."""

    chunk_id: int  # 한 문서(doc_id)가 여러 청크로 나뉘므로 평가 기록용으로 구분한다
    doc_id: str  # rcept_no 또는 메모 파일명. Verifier 출처 ID와 같은 값
    source_type: Literal["dart", "concall", "memo", "ir"]  # ir: draft_v3 IR 청크(복사본 DB에만 있음)
    doc_name: str | None
    doc_date: date
    corp_code: str | None
    text: str
    is_synthetic: bool  # 가상 메모(SYN_)면 True → 출처에 "가상" 표시
    # 선택 항목(2026-12-23, draft_v3): IR 청크의 분기·페이지·원인/전망 구분. IR이 아니면 None
    ir_quarter: str | None = None
    ir_page: int | None = None
    ir_label: Literal["원인", "전망"] | None = None
    # 선택 항목(2026-12-23, draft_v3.2): IR발표자료 슬라이드 사업부·섹션 제목. 없거나 열이 없는 DB면 None
    ir_section: str | None = None


class KGEdge(_Frozen):
    """Neo4j 관계 1개 (SPEC 5장). source_date <= as_of인 것만 돌려줘야 한다."""

    source: str  # canonical_id (예: KR:000660, EXT:NVIDIA)
    relation: Literal["SUPPLIES_TO", "COMPETES_WITH", "AFFECTS"]
    target: str  # canonical_id
    source_doc: str
    source_date: date
    evidence: str  # 짧은 근거 문장
    is_synthetic: bool


class KGPath(_Frozen):
    """기준 기업에서 시작하는 2-hop 경로: (c)-[r1]-(x)-[r2]-(y).

    각 관계는 저장된 방향(source→target) 그대로 담는다. 관계 방향과 무관하게
    edges[0]은 c와 x를, edges[1]은 x와 y를 잇고, y는 c가 아니다.
    """

    edges: tuple[KGEdge, KGEdge]


class ChunkRetriever(Protocol):
    def __call__(self, query: str, corp_codes: list[str], as_of: date, k: int) -> list[RetrievedChunk]:
        """pgvector exact search (근사 인덱스 금지). query는 구현 쪽이 적재와 같은 bge-m3로 임베딩한다.

        WHERE doc_date <= %(as_of)s AND (corp_code = ANY(%(corp_codes)s) OR corp_code IS NULL)
        ORDER BY embedding <=> %(q)s::vector, doc_date DESC, chunk_id
        LIMIT %(k)s
        - as_of 조건은 corp 조건과 AND로 묶는다(괄호 없이 OR을 쓰면 미래 메모가 샌다)
        - 거리는 코사인(<=>), 가까운 순. k는 최대 개수(적게 돌려줘도 된다). corp_codes는 CHAR(8)
        """
        ...


class KGRetriever(Protocol):
    def __call__(self, canonical_id: str, as_of: date, limit: int) -> list[KGPath]:
        """SPEC 5장 2-hop 조회. canonical_id는 상장사 "KR:<종목코드 6자리>", 그 외 "EXT:<이름>".

        Cypher에 r1.source_date <= date($as_of) AND r2.source_date <= date($as_of), y <> c 조건.
        같은 (x, y) 경로는 한 번만, ORDER BY r1.source_date DESC, r2.source_date DESC, LIMIT $limit(경로 수 상한).
        """
        ...
