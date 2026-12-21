"""Amazon Bedrock Converse 어댑터 (SPEC 6.1). 응답 필드는 2026-12-21 실제 호출로 확인했다.

- 텍스트: output.message.content[].text
- 구조화 출력: 도구 1개를 강제 호출(toolChoice)하고 inputSchema에 JSON 스키마를 넣는다.
  결과는 output.message.content[].toolUse.input (dict), stopReason "tool_use"
- usage.inputTokens / usage.outputTokens
"""

import json
import time
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from fingraph.llm.llm_client import LLMError, LLMResult

TOOL_NAME = "structured_output"


class BedrockClient:
    def __init__(self, model_id: str, region: str, client: Any = None) -> None:
        self.model_id = model_id
        self._client = client if client is not None else boto3.client("bedrock-runtime", region_name=region)

    def generate(
        self,
        system: str,
        user: str,
        json_schema: dict[str, Any] | None,
        temperature: float = 0.0,
        max_tokens: int = 1500,
    ) -> LLMResult:
        kwargs: dict[str, Any] = {
            "modelId": self.model_id,
            "system": [{"text": system}],
            "messages": [{"role": "user", "content": [{"text": user}]}],
            "inferenceConfig": {"maxTokens": max_tokens, "temperature": temperature},
        }
        if json_schema is not None:
            spec = {"name": TOOL_NAME, "description": "응답을 이 스키마로 반환", "inputSchema": {"json": json_schema}}
            kwargs["toolConfig"] = {"tools": [{"toolSpec": spec}], "toolChoice": {"tool": {"name": TOOL_NAME}}}

        start = time.perf_counter()
        try:
            resp = self._client.converse(**kwargs)
        except ClientError as e:
            err = e.response.get("Error", {})
            raise LLMError(f"Bedrock {self.model_id}: {err.get('Code')} {err.get('Message')}") from e
        except BotoCoreError as e:
            raise LLMError(f"Bedrock {self.model_id}: {type(e).__name__}") from e
        latency_ms = round((time.perf_counter() - start) * 1000)

        stop = resp.get("stopReason")
        if stop == "max_tokens":
            raise LLMError(f"Bedrock {self.model_id}: maxTokens {max_tokens}에서 잘림")
        try:
            content = resp["output"]["message"]["content"]
            tokens = (resp["usage"]["inputTokens"], resp["usage"]["outputTokens"])
        except (KeyError, TypeError) as e:
            raise LLMError(f"Bedrock {self.model_id}: 응답 형식이 다름 ({type(e).__name__} {e})") from e
        parsed: dict[str, Any] | None = None
        if json_schema is not None:
            uses = [c["toolUse"]["input"] for c in content if "toolUse" in c]
            if len(uses) != 1 or not isinstance(uses[0], dict):
                raise LLMError(f"Bedrock {self.model_id}: 구조화 출력 toolUse 없음 (stopReason={stop})")
            parsed = uses[0]
            text = json.dumps(parsed, ensure_ascii=False)
        else:
            text = "".join(c.get("text", "") for c in content)
        return LLMResult(text, parsed, self.model_id, latency_ms, *tokens)
