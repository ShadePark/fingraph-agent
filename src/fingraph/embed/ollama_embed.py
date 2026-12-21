"""로컬 /api/embed의 embeddings 배열을 입력 순서대로 검증한다."""

import math

import requests

from fingraph.config import load_app_config, require_env


class OllamaEmbedder:
    def __init__(self, host: str | None = None):
        self.url = (host or require_env("OLLAMA_HOST")).rstrip("/") + "/api/embed"
        self.config = load_app_config().embed
        if self.config.dim != 1024:
            raise ValueError("chunks.embedding은 1024차원이어야 합니다")

    def __call__(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for start in range(0, len(texts), 16):
            batch = texts[start : start + 16]
            response = requests.post(
                self.url, json={"model": self.config.model, "input": batch, "truncate": False}, timeout=300
            )
            response.raise_for_status()
            data = response.json()
            result = data.get("embeddings") if isinstance(data, dict) else None
            if not isinstance(result, list) or len(result) != len(batch):
                raise ValueError("Ollama 임베딩 응답 건수 오류")
            for vector in result:
                if (
                    not isinstance(vector, list)
                    or len(vector) != self.config.dim
                    or not all(type(x) in (float, int) and math.isfinite(x) for x in vector)
                    or not any(vector)
                ):
                    raise ValueError("잘못된 임베딩 차원 또는 값")
                vectors.append(vector)
        return vectors
