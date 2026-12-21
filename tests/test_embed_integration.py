from datetime import date
from pathlib import Path

import pytest

from fingraph.db.repo import upsert_company
from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.embed.search import VectorSearch
from fingraph.ingest.chunker import ingest_memos
from fingraph.ingest.memos import load_memo


@pytest.mark.integration
def test_pgvector_as_of_integration(db_conn):
    # SYN_001~003.md, corpCode.xml. 나중에 공개된 원문 자체를 질의해 거리 0에 가까운 후보를 만든다.
    with db_conn.transaction(force_rollback=True):
        db_conn.execute("TRUNCATE companies CASCADE")
        db_conn.execute("TRUNCATE chunks")
        for code, stock in [("00161383", "042700"), ("01135941", "240810"), ("00118804", "005290")]:
            upsert_company(db_conn, code, stock, stock)
        embed = OllamaEmbedder("http://127.0.0.1:11434")
        later = load_memo(Path("data/memos/SYN_003.md"))
        assert ingest_memos(db_conn, embed, later.doc_date) == 3
        search = VectorSearch(db_conn, embed)
        codes = ["00161383", "00118804"]
        early = date(2026, 3, 18)
        assert not search(later.text, codes, date(2026, 3, 17), 1)
        (first,) = search(later.text, codes, early, 1)
        assert first.doc_id == "SYN_001.md" and first.doc_date == early
        (match,) = search(later.text, codes, later.doc_date, 1)
        assert match.doc_id == later.doc_id and match.chunk_id != first.chunk_id
        assert match.text == later.text and match.is_synthetic
        assert len(search(later.text, codes, later.doc_date, 10)) == 2
        db_conn.execute("UPDATE chunks SET corp_code = NULL WHERE doc_id = %s", (later.doc_id,))
        assert not search(later.text, [], early, 1)
        assert search(later.text, [], later.doc_date, 1)[0].doc_id == later.doc_id
