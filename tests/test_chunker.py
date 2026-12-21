from datetime import date
from pathlib import Path

import pytest

from fingraph.ingest.chunker import dart_chunks, memo_chunks
from fingraph.ingest.memos import load_memo

FIX = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    "receipt,unit,amount",
    [
        ("20261008800004", "조원", "195.00"),  # 월초 잠정실적
        ("20261029800087", "억원", "1,952,532"),  # 월말 잠정실적
    ],
)
def test_chunk_dart_preserves_receipt_date_amount_and_unit(receipt, unit, amount):
    html = (FIX / "prelim" / f"{receipt}.html").read_text(encoding="utf-8")
    filed = date.fromisoformat(receipt[:8])
    chunks = dart_chunks(receipt, "잠정실적", filed, "00126380", html)
    assert all(c.source_type == "dart" and c.doc_date == filed and c.doc_id == receipt for c in chunks)
    assert any(all(word in c.text for word in (unit, "매출액", amount)) for c in chunks)


def test_quarterly_xml_preserves_table_context():
    # 20260515001572 연결 포괄손익계산서 제목~첫 매출 행 발췌
    xml = (FIX / "knowledge/20260515001572.fragment.xml").read_text(encoding="utf-8")
    chunks = dart_chunks("20260515001572", "분기보고서", date(2026, 5, 15), "00161383", xml)
    assert any(
        all(s in c.text for s in ("연결 포괄손익계산서", "단위 : 원", "수익(매출액)", "50,902,076,570", "3개월"))
        for c in chunks
    )


def test_chunk_memo_preserves_synthetic_flag():
    memo = load_memo(Path("data/memos/SYN_001.md"))
    (chunk,) = memo_chunks(memo, "00161383")
    assert chunk.is_synthetic and chunk.doc_date == memo.doc_date
    assert chunk.doc_id == memo.doc_id and chunk.text == memo.text


def test_reject_undated_document():
    with pytest.raises(ValueError):
        dart_chunks("20261008800004", "잠정실적", None, "00126380", "매출액")
