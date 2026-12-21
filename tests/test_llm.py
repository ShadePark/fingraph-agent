"""LLM 어댑터 응답 처리 (네트워크 없음). 응답 형태는 2026-12-21 실제 호출에서 확인한 필드만 쓴다."""

import json

import pytest
from botocore.exceptions import ClientError

from fingraph.llm import ollama
from fingraph.llm.bedrock import BedrockClient
from fingraph.llm.llm_client import LLMError
from fingraph.llm.ollama import OllamaClient

pytestmark = pytest.mark.unit

SCHEMA = {"type": "object", "properties": {"signal": {"type": "string"}}, "required": ["signal"]}
USAGE = {"inputTokens": 942, "outputTokens": 133, "totalTokens": 1075}


class FakeBedrock:
    def __init__(self, resp=None, error=None):
        self.resp, self.error, self.kwargs = resp, error, None

    def converse(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.resp


def tool_resp(payload: dict, stop: str = "tool_use") -> dict:
    content = [{"toolUse": {"toolUseId": "t1", "name": "structured_output", "input": payload, "type": "tool_use"}}]
    return {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": stop, "usage": USAGE}


def test_bedrock_forces_tool_and_returns_tool_input_as_json():
    fake = FakeBedrock(tool_resp({"signal": "테스트"}))

    result = BedrockClient("model-x", "us-east-1", client=fake).generate("sys", "user", SCHEMA)

    assert fake.kwargs["toolConfig"]["toolChoice"] == {"tool": {"name": "structured_output"}}
    assert fake.kwargs["toolConfig"]["tools"][0]["toolSpec"]["inputSchema"] == {"json": SCHEMA}
    assert result.parsed_json == {"signal": "테스트"}
    assert (result.input_tokens, result.output_tokens) == (942, 133)


def test_bedrock_text_mode_joins_text_blocks():
    resp = {"output": {"message": {"content": [{"text": "서울"}]}}, "stopReason": "end_turn", "usage": USAGE}

    result = BedrockClient("model-x", "us-east-1", client=FakeBedrock(resp)).generate("sys", "user", None)

    assert (result.text, result.parsed_json) == ("서울", None)


@pytest.mark.parametrize(
    "fake",
    [
        FakeBedrock(tool_resp({"signal": "x"}, stop="max_tokens")),
        FakeBedrock({"output": {"message": {"content": [{"text": "x"}]}}, "stopReason": "end_turn", "usage": USAGE}),
        FakeBedrock(
            error=ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "Legacy"}}, "Converse")
        ),
    ],
    ids=["truncated", "no-tool-use", "client-error"],
)
def test_bedrock_failures_raise_llm_error(fake):
    with pytest.raises(LLMError):
        BedrockClient("model-x", "us-east-1", client=fake).generate("sys", "user", SCHEMA)


def ollama_resp(content: str, done_reason: str = "stop") -> dict:
    return {"message": {"role": "assistant", "content": content}, "done": True, "done_reason": done_reason,
            "prompt_eval_count": 42, "eval_count": 81}  # fmt: skip


def patch_post(monkeypatch, responses: list[dict]) -> list[dict]:
    bodies: list[dict] = []

    class Resp:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            return None

        def json(self):
            return self.data

    def post(url, json, timeout):
        bodies.append(json)
        return Resp(responses[len(bodies) - 1])

    monkeypatch.setattr(ollama.requests, "post", post)
    return bodies


def test_ollama_sends_schema_and_num_ctx_and_parses_json(monkeypatch):
    bodies = patch_post(monkeypatch, [ollama_resp(json.dumps({"signal": "테스트"}))])

    result = OllamaClient("qwen2.5:7b", "http://localhost:11434", 8192).generate("sys", "user", SCHEMA)

    assert bodies[0]["format"] == SCHEMA and bodies[0]["options"]["num_ctx"] == 8192
    assert result.parsed_json == {"signal": "테스트"} and (result.input_tokens, result.output_tokens) == (42, 81)


def test_ollama_retries_once_on_bad_json_then_fails(monkeypatch):
    bodies = patch_post(monkeypatch, [ollama_resp("{not json"), ollama_resp("{still")])

    with pytest.raises(LLMError, match="2회"):
        OllamaClient("qwen2.5:7b", "http://h", 8192).generate("sys", "user", SCHEMA)
    assert len(bodies) == 2


def test_ollama_retry_succeeds_on_second_attempt(monkeypatch):
    patch_post(monkeypatch, [ollama_resp("{not json"), ollama_resp('{"signal": "ok"}')])

    assert OllamaClient("q", "http://h", 8192).generate("s", "u", SCHEMA).parsed_json == {"signal": "ok"}


def test_ollama_truncated_output_raises(monkeypatch):
    patch_post(monkeypatch, [ollama_resp('{"signal": "잘', done_reason="length")])  # 실측: 잘리면 done_reason "length"

    with pytest.raises(LLMError, match="잘림"):
        OllamaClient("q", "http://h", 8192).generate("s", "u", SCHEMA)
