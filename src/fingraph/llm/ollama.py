"""로컬 Ollama /api/chat 어댑터 (SPEC 6.1). 응답 필드는 Phase 0(2026-12-21) 실측:

message.content, done_reason, prompt_eval_count, eval_count. 구조화 출력은 format에 JSON 스키마를 넣는다.
CPU 전용이라 1건에 수 분 걸린다(qwen-timing 실측 약 308초). num_ctx를 꼭 지정한다(기본 4096이면 입력이 잘림).
"""

import json
import logging
import time
from typing import Any

import requests

from fingraph.llm.llm_client import LLMError, LLMResult

log = logging.getLogger(__name__)

TIMEOUT_S = 1200  # CPU 추론 실측 약 5분 + 여유
JSON_RETRIES = 1  # SPEC 6.1: 파싱 실패 시 1회 재시도


class OllamaClient:
    def __init__(self, model: str, host: str, num_ctx: int) -> None:
        self.model_id = model
        self._url = f"{host.rstrip('/')}/api/chat"
        self._num_ctx = num_ctx

    def _call(self, body: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = requests.post(self._url, json=body, timeout=TIMEOUT_S)
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as e:
            raise LLMError(f"Ollama {self.model_id}: {type(e).__name__}") from e

    def generate(
        self,
        system: str,
        user: str,
        json_schema: dict[str, Any] | None,
        temperature: float = 0.0,
        max_tokens: int = 1500,
    ) -> LLMResult:
        body: dict[str, Any] = {
            "model": self.model_id,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "options": {"temperature": temperature, "num_ctx": self._num_ctx, "num_predict": max_tokens},
        }
        if json_schema is not None:
            body["format"] = json_schema

        for attempt in range(JSON_RETRIES + 1):
            start = time.perf_counter()
            data = self._call(body)
            latency_ms = round((time.perf_counter() - start) * 1000)
            try:
                text = data["message"]["content"]
                tokens = (data["prompt_eval_count"], data["eval_count"])
            except KeyError as e:
                raise LLMError(f"Ollama {self.model_id}: 응답에 {e} 필드 없음") from e
            if tokens[0] + max_tokens > self._num_ctx:  # Ollama는 넘치는 입력 앞부분(시스템 규칙)을 조용히 자른다
                log.warning("Ollama %s 입력 %d토큰 + 출력 %d > num_ctx %d: 앞부분이 잘렸을 수 있음",
                            self.model_id, tokens[0], max_tokens, self._num_ctx)  # fmt: skip
            if data.get("done_reason") == "length":
                raise LLMError(f"Ollama {self.model_id}: num_predict {max_tokens}에서 잘림")
            if json_schema is None:
                return LLMResult(text, None, self.model_id, latency_ms, *tokens)
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                log.warning("Ollama %s JSON 파싱 실패 (시도 %d/%d)", self.model_id, attempt + 1, JSON_RETRIES + 1)
                continue
            if isinstance(parsed, dict):
                return LLMResult(text, parsed, self.model_id, latency_ms, *tokens)
            log.warning("Ollama %s JSON이 객체가 아님 (시도 %d/%d)", self.model_id, attempt + 1, JSON_RETRIES + 1)
        raise LLMError(f"Ollama {self.model_id}: 구조화 출력 파싱 {JSON_RETRIES + 1}회 실패")
