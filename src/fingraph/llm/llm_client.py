"""계약 파일 (Claude만 수정, 변경은 docs/contract_requests.md로 요청).

모든 LLM 어댑터(Bedrock Converse, Ollama /api/chat)가 따르는 인터페이스 (SPEC 6.1).
OpenAI·GPT 어댑터는 만들지 않는다.
"""

from dataclasses import dataclass
from typing import Any, Protocol


class LLMError(RuntimeError):
    """호출 실패·응답 스키마 불일치. 어댑터는 실패를 빈 문자열로 바꾸지 않고 이 예외를 올린다."""


@dataclass(frozen=True)
class LLMResult:
    text: str
    parsed_json: dict[str, Any] | None  # json_schema를 준 호출만 채운다
    model_id: str
    latency_ms: int
    input_tokens: int
    output_tokens: int


class LLMClient(Protocol):
    def generate(
        self,
        system: str,
        user: str,
        json_schema: dict[str, Any] | None,
        temperature: float = 0.0,
        max_tokens: int = 1500,
    ) -> LLMResult: ...
