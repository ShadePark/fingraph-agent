"""Offline unit tests for IR materials manifest, PDF text extractor, and classification."""

from __future__ import annotations

import zlib
from pathlib import Path
from urllib.parse import urlparse

import pytest

from eval.experiments.ir_materials.extractor import (
    evaluate_usability,
    extract_html_press_release,
    extract_ir_summary,
    load_eval_cutoffs,
    load_manifest,
)
from eval.experiments.ir_materials.pdf_text import PageText, extract_pdf_pages

pytestmark = pytest.mark.unit

OFFICIAL_HOSTS = {
    "news.samsung.com",
    "images.samsung.com",
    "www.samsung.com",
    "news.skhynix.co.kr",
    "www.skhynix.com",
    "mis-prod-koce-homepage-cdn-01-blob-ep.azureedge.net",
    "www.hanmisemi.com",
    "www.ips.co.kr",
    "www.dongjin.com",
}


def _build_minimal_pdf(content_stream: bytes, cmap_stream: bytes) -> bytes:
    """Build a valid 1-page PDF with FlateDecode content and ToUnicode CMap."""
    z_content = zlib.compress(content_stream)
    z_cmap = zlib.compress(cmap_stream)
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> /Contents 6 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type0 /Encoding /Identity-H /ToUnicode 5 0 R >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(z_cmap)} /Filter /FlateDecode >>\nstream\n".encode()
            + z_cmap
            + b"\nendstream\nendobj\n"
        ),
        (
            f"6 0 obj\n<< /Length {len(z_content)} /Filter /FlateDecode >>\nstream\n".encode()
            + z_content
            + b"\nendstream\nendobj\n"
        ),
    ]
    return b"%PDF-1.7\n" + b"".join(objs) + b"%%EOF\n"


def test_manifest_covers_all_five_companies_and_holdout_on_official_hosts():
    rows = load_manifest()
    assert len(rows) == 60
    eval_keys = {(r.company, r.quarter, r.doc_type) for r in rows if not r.eval_question_id.startswith("holdout")}
    expected_eval = {
        (company, quarter, doc_type)
        for company in ("삼성전자", "SK하이닉스", "한미반도체", "원익IPS", "동진쎄미켐")
        for quarter in ("4Q25", "1Q26", "2Q26", "3Q26")
        for doc_type in ("보도자료", "IR발표자료")
    }
    assert eval_keys == expected_eval
    holdout_keys = {(r.company, r.quarter, r.doc_type) for r in rows if r.eval_question_id == "holdout"}
    expected_holdout = {
        (company, quarter, doc_type)
        for company in ("삼성전자", "SK하이닉스")
        for quarter in ("1Q25", "2Q25", "3Q25")
        for doc_type in ("보도자료", "IR발표자료")
    }
    assert holdout_keys == expected_holdout
    # draft_v3.2 holdout_2024(규칙 고정 뒤 수집, docs/draft_v3_2_rules.md 4장)
    holdout_2024 = {(r.company, r.quarter, r.doc_type) for r in rows if r.eval_question_id == "holdout_2024"}
    assert holdout_2024 == {
        (company, quarter, doc_type)
        for company in ("삼성전자", "SK하이닉스")
        for quarter in ("3Q24", "4Q24")
        for doc_type in ("보도자료", "IR발표자료")
    }
    for row in rows:
        assert urlparse(row.source_url).netloc in OFFICIAL_HOSTS


def test_manifest_usability_matches_eval_set_as_of():
    cutoffs = load_eval_cutoffs()
    rows = load_manifest()
    unusable = []
    for row in rows:
        if row.eval_question_id.startswith("holdout"):  # holdout, holdout_2024
            assert row.eval_as_of == ""
            assert row.usability == row.eval_question_id
            continue
        qid, as_of = cutoffs[(row.stock_code, row.quarter)]
        assert row.eval_question_id == qid
        assert row.eval_as_of == as_of
        assert row.usability == evaluate_usability(row.published_date, as_of)
        if row.usability == "사용 불가":
            unusable.append((row.company, row.quarter, row.doc_type))
    assert ("SK하이닉스", "4Q25", "IR발표자료") in unusable
    assert {("동진쎄미켐", q, "IR발표자료") for q in ("4Q25", "1Q26", "2Q26", "3Q26")}.issubset(set(unusable))


def test_evaluate_usability_handles_boundaries_and_unconfirmed_dates():
    assert evaluate_usability("2026-01-28", "2026-01-28") == "사용 가능"
    assert evaluate_usability("2026-01-29", "2026-01-28") == "사용 불가"
    assert evaluate_usability("미확인", "2026-01-28") == "사용 불가(공개일 미확인)"
    assert evaluate_usability("없음", "2026-01-28") == "없음"
    assert evaluate_usability("2025-04-30", "") == "holdout"


def test_pdf_text_extracts_unicode_and_splits_two_column_slide(tmp_path: Path):
    # Map CIDs 0x0001..0x000A to Korean characters for "경영실적", "전망", "원인", "계획"
    chars = ["경", "영", "실", "적", "전", "망", "원", "인", "계", "획"]
    bf_lines = [f"<{i:04X}> <{ord(ch):04X}>" for i, ch in enumerate(chars, start=1)]
    cmap = (
        "begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
        f"{len(bf_lines)} beginbfchar\n" + "\n".join(bf_lines) + "\nendbfchar\n"
    ).encode("ascii")
    # Left column (x=50): 경영실적 / 원인, Right column (x=520): 전망 / 계획
    content = (
        b"BT /F1 12 Tf 1 0 0 1 50 500 Tm <0001000200030004> Tj ET\n"
        b"BT /F1 12 Tf 1 0 0 1 520 500 Tm <00050006> Tj ET\n"
        b"BT /F1 12 Tf 1 0 0 1 50 460 Tm <00070008> Tj ET\n"
        b"BT /F1 12 Tf 1 0 0 1 520 460 Tm <0009000A> Tj ET\n"
    )
    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(_build_minimal_pdf(content, cmap))

    pages = extract_pdf_pages(pdf_path)
    assert len(pages) == 1
    assert pages[0].page == 1
    lines = pages[0].text.splitlines()
    assert lines == ["경영실적", "원인", "전망", "계획"]


def test_html_press_release_extraction_and_classification():
    html = """
    <html><head>
      <meta property="article:published_time" content="2026-04-23T07:34:38+09:00" />
    </head><body>
      <div class="entry-content">
        <p>AI 인프라 투자 확대로 고부가가치 제품 판매를 확대하며 역대 최대 실적을 기록했다.</p>
        <p>앞으로 우호적인 가격 환경이 지속될 것으로 전망했다.</p>
        <p>■ 2026년 1분기 경영실적 비교표 (K-IFRS 기준)</p>
        <table><tr><td>매출액</td><td>525,763</td></tr></table>
        <p>※ 외부 감사인의 회계검토가 완료되지 않았습니다.</p>
      </div>
    </body></html>
    """
    pub_date, pages = extract_html_press_release(html)
    assert pub_date == "2026-04-23"
    summary = extract_ir_summary(pages, "보도자료")
    assert any("AI 인프라 투자 확대" in x.text and x.page == 1 for x in summary.change_reasons)
    assert any("지속될 것으로 전망" in x.text for x in summary.outlook)
    assert any("매출액 | 525,763" in x.text for x in summary.segment_results)
    assert all("전망" not in x.text for x in summary.change_reasons)


def test_ir_pdf_classification_separates_causes_from_outlook_and_skips_disclaimer():
    pages = [
        PageText(page=1, text="삼성전자\n2026년 3분기 실적발표"),
        PageText(page=2, text="유의사항\n본 자료는 미래에 대한 예측정보를 포함하고 있습니다."),
        PageText(
            page=7,
            text=(
                "메모리\n"
                "경영실적\n"
                "• 제한된 가용량 하 AI향 제품 중심의 Product Mix 운영으로 실적 상승폭 확대에 기여\n"
                "전망\n"
                "• AI 서버 인프라 투자 가속화로 공급 부족 현상이 심화될 것으로 전망"
            ),
        ),
    ]
    summary = extract_ir_summary(pages, "IR발표자료")
    assert len(summary.change_reasons) == 1
    assert summary.change_reasons[0].page == 7
    assert "실적 상승폭 확대에 기여" in summary.change_reasons[0].text
    assert len(summary.outlook) == 1
    assert summary.outlook[0].page == 7
    assert "공급 부족 현상이 심화될 것으로 전망" in summary.outlook[0].text
