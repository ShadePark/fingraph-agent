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


@pytest.mark.parametrize("receipt,amount", [("20261028800036", "83,333,818"), ("20260128800709", "19,169,573")])
def test_prelim_profit_survives_prompt_limit(receipt, amount):
    # 두 잠정 공시의 영업이익 당해실적, 접수번호는 매개변수에 명시
    from fingraph.agent.nodes import MAX_CHUNK_CHARS

    html = (FIX / "prelim" / f"{receipt}.html").read_text(encoding="utf-8")
    chunks = dart_chunks(receipt, "잠정실적", date.fromisoformat(receipt[:8]), "00164779", html)
    injected = [" ".join(c.text.split())[:MAX_CHUNK_CHARS] for c in chunks]
    assert any(all(s in t for s in ("단위", "영업이익", amount)) for t in injected)
    assert all(len(c.text) <= MAX_CHUNK_CHARS for c in chunks)


# rag-pipeline-reviewer(75ec240 사후 리뷰): CSS·스크립트 제거를 지키는 테스트가 없었다.
# 스모크에서 공시 원문 앞부분 CSS가 그대로 청크에 들어가 수치가 빠진 적이 있다(67a7723).
def test_style_and_script_content_never_reaches_chunks():
    html = (
        "<html><head><style>.a{color:red}</style><title>잠정실적</title></head>"
        "<body><script>x=1</script><p>매출액 1,234 백만원</p><style>td{font-size:9pt}</style><p>끝</p></body></html>"
    )

    texts = [c.text for c in dart_chunks("20261028800036", "잠정실적", date(2026, 10, 28), "00164779", html)]

    joined = "\n".join(texts)
    assert "color" not in joined and "x=1" not in joined and "font-size" not in joined
    assert "매출액 1,234 백만원" in joined


def test_real_disclosure_with_leading_css_yields_body_text_first():
    html = (FIX / "prelim" / "20261028800036.html").read_text(encoding="utf-8")

    chunks = dart_chunks("20261028800036", "잠정실적", date(2026, 10, 28), "00164779", html)

    assert all("{" not in c.text for c in chunks)  # CSS 규칙 블록이 없다
    assert "실적기간" in chunks[0].text or "연결" in chunks[0].text
