from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest

from fingraph.db.repo import upsert_company, upsert_disclosure
from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.ingest.chunker import ingest_disclosures, ingest_memos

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
        for _ in range(2):
            count = ingest_disclosures(db_conn, client, embed, date(2026, 10, 8))
            assert count > 0
            result = db_conn.execute(
                "SELECT doc_id, vector_dims(embedding), count(*) FROM chunks WHERE doc_date <= %s GROUP BY 1,2",
                (date(2026, 10, 29),),
            ).fetchall()
            assert result == [("20261008800004", 1024, count)]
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
