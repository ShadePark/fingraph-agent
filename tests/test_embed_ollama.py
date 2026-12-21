from unittest.mock import Mock, patch

import pytest

from fingraph.embed.ollama_embed import OllamaEmbedder


def test_embedding_dimension_is_1024():
    # SYN_001.md, 실제 /api/embed 응답의 모양만 모사
    response = Mock()
    response.json.return_value = {"embeddings": [[1.0] * 1024]}
    with patch("requests.post", return_value=response) as post:
        vectors = OllamaEmbedder("http://localhost")(["HBM"])
    assert len(vectors[0]) == 1024
    assert post.call_args.kwargs["json"]["truncate"] is False


@pytest.mark.parametrize("vectors", [[], [[1.0]], [[0.0] * 1024], [[float("nan")] * 1024], [[1.0] * 1024] * 2])
def test_embedding_rejects_invalid_response(vectors):
    with patch("requests.post") as post, pytest.raises(ValueError):
        post.return_value.json.return_value = {"embeddings": vectors}
        OllamaEmbedder("http://localhost")(["HBM"])
