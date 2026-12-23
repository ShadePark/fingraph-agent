"""draft_v3 검색: 기존 6자리 중 최대 2자리를 당분기 IR "원인" 청크에 먼저 준다(docs/draft_v3_rules.md 2장).

- IR 후보는 대상 기업·요청 분기·as_of만으로 고른다. 원인 여부는 IR 자료의 원인 분류(ir_label)로 판단한다.
- 기본 목록은 기존 검색에서 IR 청크만 뺀 것이다. 그 뒤에서부터 당기 실적 공시가 아닌 청크만 빼서
  당기 실적 공시 청크 수가 줄지 않게 한다.
"""

import json
from collections.abc import Callable
from datetime import date

import psycopg
from psycopg.rows import dict_row

from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.schemas import RetrievedChunk

MAX_IR_SLOTS = 2

# ir_section(draft_v3.2 선택 열)은 to_jsonb로 읽는다. 열이 없는 DB(fingraph_v3·fingraph_v3_1)에서는 NULL이 되어
# 같은 SQL이 그대로 돈다.
IR_CAUSE_SEARCH = """
SELECT chunk_id, doc_id, source_type, doc_name, doc_date, corp_code, text, is_synthetic, ir_quarter, ir_page, ir_label,
       to_jsonb(chunks) ->> 'ir_section' AS ir_section
FROM chunks
WHERE source_type = 'ir' AND ir_label = '원인' AND corp_code = %(corp_code)s AND ir_quarter = %(quarter)s
  AND doc_date <= %(as_of)s AND embedding IS NOT NULL
ORDER BY embedding <=> %(q)s::vector, doc_date DESC, chunk_id
LIMIT %(k)s
"""


class IrSearch:
    """대상 기업의 요청 분기 IR 원인 청크를 질의와 가까운 순으로 k개(공개일 <= as_of만)."""

    def __init__(self, conn: psycopg.Connection, embed: OllamaEmbedder):
        self.conn = conn
        self.embed = embed

    def __call__(self, query: str, corp_code: str, quarter: str, as_of: date, k: int) -> list[RetrievedChunk]:
        if k <= 0:
            return []
        (vector,) = self.embed([query])
        params = {"corp_code": corp_code, "quarter": quarter, "as_of": as_of, "q": json.dumps(vector, allow_nan=False),
                  "k": k}  # fmt: skip
        with self.conn.cursor(row_factory=dict_row) as cur:
            return [RetrievedChunk.model_validate(row) for row in cur.execute(IR_CAUSE_SEARCH, params)]


def merge_v3(
    base: list[RetrievedChunk],
    ir: list[RetrievedChunk],
    is_current: Callable[[RetrievedChunk], bool],
    k: int,
    max_ir: int = MAX_IR_SLOTS,
) -> tuple[list[RetrievedChunk], dict]:
    """IR 원인 청크를 앞에 두고, 기본 목록 뒤에서부터 당기 공시가 아닌 청크만 빼서 k개 이하로 맞춘다."""
    free = max(0, k - len(base))
    droppable = [c for c in reversed(base) if not is_current(c)]
    used = min(len(ir), max_ir, free + len(droppable))
    dropped = {c.chunk_id for c in droppable[: max(0, used - free)]}
    kept = [c for c in base if c.chunk_id not in dropped]
    final = [*ir[:used], *kept]
    selection = {
        "ir_candidates": len(ir),
        "ir_used": used,
        "ir_chunk_ids": [c.chunk_id for c in ir[:used]],
        "dropped_chunk_ids": sorted(dropped),
        "current_in_base": sum(map(is_current, base)),
        "current_in_final": sum(map(is_current, final)),
    }
    return final, selection
