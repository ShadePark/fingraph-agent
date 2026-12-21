"""pgvector 코사인 거리 순으로 기준일에 공개된 청크를 검색한다."""

import json
from datetime import date

import psycopg
from psycopg.rows import dict_row

from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.schemas import RetrievedChunk

SEARCH = """
SELECT chunk_id, doc_id, source_type, doc_name, doc_date, corp_code, text, is_synthetic
FROM chunks
WHERE doc_date <= %(as_of)s AND (corp_code = ANY(%(corp_codes)s) OR corp_code IS NULL)
  AND embedding IS NOT NULL
ORDER BY embedding <=> %(q)s::vector, doc_date DESC, chunk_id
LIMIT %(k)s
"""


class VectorSearch:
    def __init__(self, conn: psycopg.Connection, embed: OllamaEmbedder):
        self.conn = conn
        self.embed = embed

    def __call__(self, query: str, corp_codes: list[str], as_of: date, k: int) -> list[RetrievedChunk]:
        if k <= 0:
            return []
        (vector,) = self.embed([query])
        params = {"as_of": as_of, "corp_codes": corp_codes, "q": json.dumps(vector, allow_nan=False), "k": k}
        with self.conn.cursor(row_factory=dict_row) as cur:
            return [RetrievedChunk.model_validate(row) for row in cur.execute(SEARCH, params)]
