"""Offline tests for the periodic-report experiment."""

import pytest

from eval.experiments.periodic_reports import db, loader
from eval.experiments.periodic_reports.compare import metrics, reviewed
from fingraph.embed.periodic_reports import extract, priority, useful

pytestmark = pytest.mark.unit
# 발췌 20260515001572. 회사명과 첨부를 배제하고 본문의 TITLE만 인식한다.
BUSINESS = "당사의 연결 기준 매출액은 2026년 반기(누계) 131조 8,950억원을 기록하였습니다."  # 20260814003509
OMITTED = "기업공시서식 작성 지침에 따라 분기보고서의 경우 본 항목의 기재를 생략합니다."


def test_titles_and_disclaimer_do_not_create_chunks():
    xml = f"""
    <TD>II. 사업의 내용</TD>
    <SECTION-1><TITLE>II. 사업의 내용</TITLE><P>{BUSINESS}</P></SECTION-1>
    <SECTION-1><TITLE>III. 재무에 관한 사항</TITLE><P>{BUSINESS}</P></SECTION-1>
    <SECTION-1><TITLE>IV. 이사의 경영진단 및 분석의견</TITLE>
    <P>{OMITTED}</P><TITLE>3. 재무상태 및 영업실적</TITLE></SECTION-1>"""
    assert extract(xml) == [("II", BUSINESS)]
    assert extract(xml.replace(OMITTED, BUSINESS)) == [("II", BUSINESS), ("IV", BUSINESS)]
    with pytest.raises(ValueError):
        extract(xml.split("<SECTION-1><TITLE>IV")[0])


def test_cleanup_preserves_amounts():
    # 20260806900323 연락처·빈 행, 20250807900187 실적 행
    assert not useful("2. 정보제공내역 | 정보제공자 | 재무팀")
    assert not useful("영업이익 | 당해실적 | - | - | - | -")
    assert not useful(OMITTED)
    assert useful("영업이익 | 당해실적 | 36,451 | -7,381 | +43,833 (흑자전환)")


@pytest.mark.parametrize(
    "notice",
    [
        "※ 자산 손상의 상세 내용은 Ⅲ. 재무에 관한 사항의 3.연결재무제표 주석을참고하십시오.",  # 20260316001453
        # 20250814002985
        "※ 상기 수주 건은 공시대상기간 내 공시한 '단일판매ㆍ공급계약체결'의 계약 내용을 기재하였습니다."
        "※ 납기일은 고객사와의 협의에 따라 변경될 수 있습니다.",
        "본 자료는 미래에 대한 예측정보를 포함하고 있습니다.",  # 20250319000665
    ],
)
def test_standalone_notice_not_mixed_content(notice):
    xml = f"""<SECTION-1><TITLE>II. 사업의 내용</TITLE><P>{notice}</P></SECTION-1>
    <SECTION-1><TITLE>IV. 이사의 경영진단 및 분석의견</TITLE><P>{OMITTED}</P></SECTION-1>"""
    assert not extract(xml)
    assert BUSINESS in extract(xml.replace(notice, notice + "</P><P>" + BUSINESS))[0][1]


def test_latest_per_question_including_same_day():
    # 20251114003005, 20260312001230, 20260515001572 및 Q01·Q02
    docs = [
        ("20251114003005", "2025-11-14", "042700"),
        ("20260312001230", "2026-03-12", "042700"),
        ("20260515001572", "2026-05-15", "042700"),
    ]
    inputs = {q: dict(stock_code="042700", as_of=d) for q, d in [("Q01", "2026-02-06"), ("Q02", "2026-05-15")]}
    assert priority(docs, inputs) == {"Q01": "20251114003005", "Q02": "20260515001572"}


def test_as_of_precedes_limit_and_rejects_future_result(monkeypatch):
    # Q01, 20260206802414. Simulate a SQL regression that returns a future filing.
    assert db.SEARCH.index("c.doc_date <= q.cutoff") < db.SEARCH.index("LIMIT 6")
    key = "Q01"
    ids = [160, 99, 186, 53, 30, 29]
    monkeypatch.setattr(db, "eval_inputs", lambda: ({key: {"as_of": "2026-02-06"}}, {key: ids}, []))
    rows = [dict(id=key, arm=a, chunk_id=i, date="2026-02-06") for a in ("before", "after") for i in ids]
    monkeypatch.setattr(db, "sql", lambda statement: rows)
    assert db.retrieve() == rows
    rows[-1]["date"] = "2026-03-12"
    with pytest.raises(ValueError, match="after"):
        db.retrieve()


def test_displacement_distinguishes_chunk_and_document():
    # Q09: 20260226900456 appears twice in the original six.
    both = [dict(current=1, chunk_id=i, doc_id="20260226900456") for i in (192, 196)]
    partial = metrics(both, both[:1])
    assert partial["lost_chunks"] == 1 and partial["lost_docs"] == 0
    assert metrics(both, [])["all_current_lost"] == 1
    assert metrics([], [])["all_current_lost"] == 0


def test_annual_amounts_alone_are_not_a_cause():
    # 20260319000264 IV. 2025년 연간 영업손익, Q10.
    hit = dict(
        id="Q10",
        doc_id="20260319000264",
        date="2026-03-19",
        section="IV",
        rank=5,
        chunk_id=1086,
        text="Ⅲ. 영업손익 | 172,448,889,381 | 175,412,739,519 | (2,963,850,138) | (1.69%)",
    )
    assert reviewed([hit]) == {("Q10", 1086): "제외"}
    with pytest.raises(ValueError, match="review required"):
        reviewed([{**hit, "text": BUSINESS}])


def test_resume_uses_partial_vector_cache_and_publishes_once(monkeypatch):
    # 20260814003509. Simulate a stop between vector cache and publication.
    rid = "20260814003509"
    work = {rid: {loader.sha(BUSINESS): ("II", BUSINESS)}}
    monkeypatch.setattr(loader, "baseline", lambda: None)
    monkeypatch.setattr(loader, "prepare", lambda cache: ([], {}, set(), work))
    published = {}

    def fake_sql(statement, rows=()):
        if statement == loader.CACHE:
            return list(work[rid])
        if "SELECT stats" in statement:
            return [{}]
        if "SELECT json_build_array(doc_id,content_hash)" in statement:
            return list(published.items())
        assert statement == loader.PUBLISH and rid not in published
        published[rid] = rows[0]["fingerprint"]

    monkeypatch.setattr(loader, "sql", fake_sql)
    monkeypatch.setattr(loader.OllamaEmbedder, "__call__", lambda *_: pytest.fail("unexpected embedding"))
    loader.run(None, 0)
    assert not published
    loader.run(None, float("inf"))
    assert rid in published
    loader.run(None, float("inf"))
    assert len(published) == 1
