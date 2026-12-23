"""draft_v2 전용 모델 응답을 검증하고 공개 DraftOutput으로 변환한다."""

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, ValidationError, WrapValidator, field_validator
from pydantic.json_schema import SkipJsonSchema

from fingraph.schemas import DraftOutput, RetrievedChunk, SourcedLine, VerifierError

NO_CAUSE = "공시에서 원인 확인 불가"
IR_PREFIX = "회사 설명에 따르면 "  # draft_v3: IR 원인 문장으로 쓴 Key 앞에 코드가 붙인다
IR_SECTION_PREFIX = "회사 설명({section})에 따르면 "  # draft_v3.2: IR 청크에 ir_section이 있을 때
TABLE_ROW_MIN_CELLS = 3  # draft_v3: 세로줄로 나눈 칸이 이 수 이상이면 표 행 복사로 보고 맥락에서 뺀다
_METRIC = re.compile(r"실적|매출|이익|손익|손실|수익성|흑자|적자")
_CAUSAL = re.compile(r"원인|요인|기인|때문|로인해|로인한|영향으로|에따른|에따라|덕분|견인|이끌|주도|힘입")
_UNCERTAIN = re.compile(
    r"추정|예상|전망|가능성|보인다|수있|수없|미확인|미기재|미상|미정|조사중|검토중|불명|불가|않|아니|아님|없|못했|여부|[?？]"
)
_END = re.compile(r"[!?。]|(?<!\d)\.|\.(?!\d)")


class QuotedSentence(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    text: str
    doc_id: str
    chunk_id: int
    quote: str


def _validate_sentence(value, handler):
    # 모델에는 네 필드를 모두 요구한다. 누락·타입 오류는 해당 문장만 source 재시도로 보낸다.
    try:
        return handler(value)
    except ValidationError:
        return None


Sentence = Annotated[QuotedSentence | SkipJsonSchema[None], WrapValidator(_validate_sentence)]


class QuotedDraft(BaseModel):
    signal: str
    key: list[Sentence]
    step: str
    context: list[Sentence]

    @field_validator("key", "context", mode="before")
    @classmethod
    def _as_lines(cls, value):
        # 구형 Key 문자열 등도 인용 누락으로 처리해 다른 문장의 검증을 계속한다.
        return value if isinstance(value, list) else [value]


def _compact(text: str) -> str:
    return "".join(text.split())


def _explicit_cause(quote: str, body: str) -> bool:
    # '…증가한 것은 아니다'에서 앞부분만 잘라 인용하거나 표 제목을 인용하는 것을 막는다.
    sentence = quote.removesuffix(".")
    if sentence not in _END.split(body) or sentence.rstrip("|:：-–—").endswith(("원인", "요인", "때문", "영향으로")):
        return False
    return bool(_METRIC.search(quote) and _CAUSAL.search(quote) and not _UNCERTAIN.search(quote))


def _problem(
    line: QuotedSentence,
    chunk: RetrievedChunk | None,
    key: bool,
    receipt: str,
    ir_quarter: str | None = None,
    ir_items: bool = False,
) -> str | None:
    if chunk is None:
        return "text, doc_id, chunk_id, quote를 한 청크에서 모두 채워라."
    quote, text, body = _compact(line.quote), _compact(line.text), _compact(chunk.text)
    if not quote or quote not in body:
        return "지정한 청크 본문에서 연속된 quote를 공백 외 변경 없이 복사하라."
    end = _END.search(text)
    if not text or (end and end.end() != len(text)) or "\n" in line.text.strip():
        return "항목 하나에 한 문장만 써라."
    if text != quote:
        return "text는 quote 그대로 써라. 원문에 없는 해석을 덧붙이지 마라."
    if ir_quarter is not None:  # draft_v3
        return _problem_v3(line, chunk, key, receipt, ir_quarter, quote, body, ir_items)
    if key:
        if chunk.source_type != "dart" or chunk.is_synthetic or chunk.doc_id != receipt:
            return "당기 실적 공시 본문만 Key로 쓸 수 있다. 없으면 key=[]로 써라."
        if not _explicit_cause(quote, body):
            return "공시가 실적 원인을 명시한 문장만 써라. 없으면 key=[]로 써라."
    elif _CAUSAL.search(quote):
        return "실적 원인은 Key에서만 다루고 맥락에서는 생략하라."
    return None


def _problem_v3(
    line: QuotedSentence,
    chunk: RetrievedChunk,
    key: bool,
    receipt: str,
    ir_quarter: str,
    quote: str,
    body: str,
    ir_items: bool = False,
) -> str | None:
    """Key 출처는 당기 실적 공시(원인 명시 문장)와 요청 분기 IR "원인" 청크만. 맥락은 표 행 복사를 뺀다.

    ir_items(draft_v3_1): IR 청크는 줄마다 항목 하나다. 인용은 한 항목 안에 있어야 하고 여러 항목을 이을 수 없다.
    """
    if ir_items and chunk.source_type == "ir" and not any(quote in _compact(item) for item in chunk.text.split("\n")):
        return "IR 항목 하나(한 줄) 안의 구절만 인용하라. 여러 항목을 이어 붙이지 마라."
    if key:
        if chunk.source_type == "ir":
            if chunk.ir_label != "원인":
                return "IR 전망 문장은 원인으로 쓸 수 없다. 당분기 IR 원인 문장이나 당기 공시만 Key로 써라."
            if chunk.ir_quarter != ir_quarter:
                return "요청 분기의 IR 원인 문장만 Key로 쓸 수 있다. 없으면 key=[]로 써라."
            return None
        if chunk.source_type != "dart" or chunk.is_synthetic or chunk.doc_id != receipt:
            return "당기 실적 공시 본문이나 당분기 IR 원인 문장만 Key로 쓸 수 있다. 없으면 key=[]로 써라."
        if not _explicit_cause(quote, body):
            return "공시가 실적 원인을 명시한 문장만 써라. 없으면 key=[]로 써라."
        return None
    if len(line.quote.split("|")) >= TABLE_ROW_MIN_CELLS:
        return "표 행을 그대로 옮긴 문장은 맥락에 쓰지 않는다."
    if _CAUSAL.search(quote) or chunk.source_type == "ir" and chunk.ir_label == "원인":
        return "실적 원인은 Key에서만 다루고 맥락에서는 생략하라."
    return None


def _key_text(line: QuotedSentence, by_id: dict) -> str:
    """최종 Key 문장. IR 문장 앞에만 접두를 붙인다(draft_v3.2: 사업부·섹션 제목이 있으면 괄호로 함께 표시).

    검증(text == quote)은 접두 없이 모델 원문으로 이미 끝났다. 제목은 인용문 밖에 코드가 붙인다.
    """
    chunk = by_id[(line.doc_id, line.chunk_id)]
    text = line.text.strip()
    if chunk.source_type != "ir":
        return text
    if chunk.ir_section:
        return f"{IR_SECTION_PREFIX.format(section=chunk.ir_section)}{text}"
    return f"{IR_PREFIX}{text}"


def check_quotes(
    draft: QuotedDraft,
    chunks: list[RetrievedChunk],
    receipt: str,
    *,
    ir_quarter: str | None = None,
    ir_items: bool = False,
) -> tuple[DraftOutput, list[VerifierError], list[dict]]:
    """검증에 성공한 문장과 인용만 반환한다. 오류에는 삭제한 문장의 본문을 넣지 않는다.

    ir_quarter(draft_v3의 요청 분기)가 있으면 Key에 당분기 IR 원인 문장을 허용하고 그 앞에 IR_PREFIX를 붙인다.
    """
    by_id = {(c.doc_id, c.chunk_id): c for c in chunks}
    errors = []
    quotes = []

    def accepted(field: Literal["key", "context"], lines: list[Sentence]) -> list[QuotedSentence]:
        valid = []
        for i, line in enumerate(lines, 1):
            problem = "문장마다 text, doc_id, chunk_id, quote를 모두 써라."
            if line is not None:
                chunk = by_id.get((line.doc_id, line.chunk_id))
                problem = _problem(line, chunk, field == "key", receipt, ir_quarter, ir_items)
                if problem is None:
                    valid.append(line)
                    quotes.append({"field": field, **line.model_dump()})
                    continue
            errors.append(VerifierError(rule="source", field=field, text=f"{field}[{i}]", detail=problem))
        return valid

    keys = accepted("key", draft.key)
    context = accepted("context", draft.context)
    output = DraftOutput(
        signal=draft.signal,
        key=" ".join(_key_text(line, by_id) for line in keys) or NO_CAUSE,
        key_source_ids=list(dict.fromkeys(line.doc_id for line in keys)),
        step=draft.step,
        context=[SourcedLine(text=line.text.strip(), source_ids=[line.doc_id]) for line in context],
    )
    return output, errors, quotes
