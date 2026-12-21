"""app.yaml의 llm.provider 하나로 어댑터를 고른다 (SPEC 6.1). 평가(2×2)는 provider를 직접 넘긴다."""

from typing import Literal

from fingraph.config import AppConfig, ConfigError, require_env
from fingraph.llm.bedrock import BedrockClient
from fingraph.llm.llm_client import LLMClient
from fingraph.llm.ollama import OllamaClient


def make_client(config: AppConfig, provider: Literal["bedrock", "ollama"] | None = None) -> LLMClient:
    chosen = provider or config.llm.provider
    if chosen == "bedrock":
        if not config.llm.bedrock.model_id:
            raise ConfigError("app.yaml llm.bedrock.model_id 없음 (preflight_bedrock.py로 확인한 ID를 넣는다)")
        return BedrockClient(config.llm.bedrock.model_id, require_env("AWS_REGION"))
    return OllamaClient(config.llm.ollama.model, require_env("OLLAMA_HOST"), config.llm.ollama.num_ctx)
