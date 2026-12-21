from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest
from psycopg.types.json import Jsonb

from fingraph.db.repo import upsert_company, upsert_disclosure
from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.ingest.chunker import ingest_disclosures, ingest_memos, memo_chunks, replace_chunks
from fingraph.ingest.memos import load_memo

pytestmark = pytest.mark.integration


def test_chunk_reload_is_idempotent(db_conn):
    # 20261008800004 월초 공시와 20261029800087 월말 공시
    client = Mock()
    client.document_html.side_effect = lambda doc: Path(f"tests/fixtures/prelim/{doc}.html").read_text(encoding="utf-8")
    embed = OllamaEmbedder("http://127.0.0.1:11434")
    with db_conn.transaction(force_rollback=True):
        db_conn.execute("TRUNCATE companies CASCADE")
        upsert_company(db_conn, "00126380", "005930", "005930")
        for doc in ("20261008800004", "20261029800087"):
            upsert_disclosure(db_conn, doc, "00126380", "잠정실적", date.fromisoformat(doc[:8]), "prelim")
        ids = []
        for _ in range(2):
            count = ingest_disclosures(db_conn, client, embed, date(2026, 10, 8))
            assert count > 0
            result = db_conn.execute(
                "SELECT doc_id, vector_dims(embedding), count(*) FROM chunks WHERE doc_date <= %s GROUP BY 1,2",
                (date(2026, 10, 29),),
            ).fetchall()
            assert result == [("20261008800004", 1024, count)]
            ids.append(
                db_conn.execute(
                    "SELECT chunk_id FROM chunks WHERE doc_date <= %s ORDER BY chunk_id", (date(2026, 10, 8),)
                ).fetchall()
            )
        assert ids[0] == ids[1]
        assert all(call.args == ("20261008800004",) for call in client.document_html.call_args_list)


def test_memos_preserve_date_and_synthetic_flag(db_conn):
    # SYN_001.md와 SYN_002.md 사이의 기준일. 종목 매핑은 DART corpCode.xml 확인.
    with db_conn.transaction(force_rollback=True):
        db_conn.execute("TRUNCATE companies CASCADE")
        upsert_company(db_conn, "00161383", "042700", "042700")
        embed = OllamaEmbedder("http://127.0.0.1:11434")
        as_of = date(2026, 3, 18)
        assert ingest_memos(db_conn, embed, as_of) == 1
        assert db_conn.execute(
            "SELECT doc_id, is_synthetic, doc_date FROM chunks WHERE doc_date <= %s", (as_of,)
        ).fetchall() == [("SYN_001.md", True, as_of)]


def test_existing_draft_keeps_original_evidence(db_conn):
    # SYN_001.md의 실제 문장으로 청크 경계를 바꿔 재적재하는 상황을 재현한다.
    memo = load_memo(Path("data/memos/SYN_001.md"))
    (original,) = memo_chunks(memo, "00161383")
    embed = Mock(return_value=[[1.0] * 1024])
    with db_conn.transaction(force_rollback=True):
        db_conn.execute("TRUNCATE companies CASCADE")
        upsert_company(db_conn, "00161383", memo.stock_code, memo.stock_code)
        replace_chunks(db_conn, [original], embed)
        sql = "SELECT chunk_id, text FROM chunks WHERE doc_id = %s AND doc_date <= %s"
        params = (memo.doc_id, memo.doc_date)
        row = db_conn.execute(sql, params).fetchone()
        db_conn.execute(
            """INSERT INTO drafts (analyst_id,corp_code,fiscal_year,quarter,pipeline,
                                  model_id,prompt_version,as_of,retrieval)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                "equipment",
                original.corp_code,
                memo.doc_date.year,
                1,
                "fingraph",
                "mock",
                "draft_v1",
                memo.doc_date,
                Jsonb({"chunks": [{"chunk_id": row[0], "doc_id": memo.doc_id}]}),
            ),
        )
        changed = original.model_copy(update={"text": memo.text.splitlines()[0]})
        with pytest.raises(ValueError, match="초안에서 참조"):
            replace_chunks(db_conn, [changed], embed)
        assert db_conn.execute(sql, params).fetchone() == row
