from pathlib import Path
from unittest.mock import MagicMock, Mock

from fingraph.embed.search import VectorSearch
from fingraph.ingest.memos import load_memo


def test_sql_filters_before_top_k_and_returns_metadata():
    # SYN_001.md, corpCode.xml
    memo = load_memo(Path("data/memos/SYN_001.md"))
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.execute.return_value = [
        dict(
            chunk_id=1,
            doc_id=memo.doc_id,
            doc_date=memo.doc_date,
            doc_name=memo.doc_name,
            source_type="memo",
            text=memo.text,
            corp_code="00161383",
            is_synthetic=True,
        )
    ]
    embed = Mock(return_value=[[1.0] * 1024])
    (result,) = VectorSearch(conn, embed)("HBM", ["00161383"], memo.doc_date, 1)
    sql, params = cursor.execute.call_args.args
    assert "doc_date <= %(as_of)s" in sql
    assert "(corp_code = ANY(%(corp_codes)s) OR corp_code IS NULL)" in sql
    assert sql.index("doc_date <=") < sql.index("ORDER BY embedding <=>") < sql.index("LIMIT %(k)s")
    assert params["as_of"] == memo.doc_date
    assert result.doc_id == memo.doc_id and result.is_synthetic
    embed.assert_called_once_with(["HBM"])
