"""오답 유형 분류 (eval/review_sheet.py). 정답 값은 data/gold/eval_set.jsonl Q02(1Q26, 접수번호 20260515001572)."""

from datetime import date

import pytest

from eval.review_sheet import NO_ANSWER, UNIT, WRONG, _mentioned, classify_cell


@pytest.mark.parametrize(
    ("got", "want", "row", "i", "expected"),
    [
        ("51", "51", "revenue", 2, None),
        ("16.6%", "16.6", "opm", 2, None),  # 영업이익률 값 칸의 % 표기는 차이가 아니다
        ("미기재", "51", "revenue", 2, NO_ANSWER),
        ("", "-38.7%", "revenue", 3, NO_ANSWER),
        ("51,000", "51", "revenue", 2, UNIT),  # 십억원 대신 백만원
        ("5.1", "51", "revenue", 2, UNIT),
        ("-16.7%", "-16.7%p", "opm", 3, UNIT),  # %p를 %로
        ("50", "51", "revenue", 2, WRONG),
        ("흑전", "-38.7%", "revenue", 3, WRONG),
        ("-38.7%", "-65.5%", "revenue", 4, WRONG),
    ],
)
def test_classify_cell_splits_no_answer_wrong_number_and_unit_error(got, want, row, i, expected):
    assert classify_cell(got, want, row, i) == expected


def _rec(step: str, context: str = "") -> dict:
    # 날짜·문서명·KG 값은 eval/results Q19(as_of 2026-07-29)의 retrieval과 같은 형태다.
    edge = {"source": "KR:000660", "target": "KR:005930", "relation": "COMPETES_WITH", "source_doc": "SYN_001.md",
            "source_date": "2026-03-18", "evidence": "000660은 HBM 공급 계약을 두고 005930과 경쟁한다."}  # fmt: skip
    return {
        "output_json": {"signal": "", "key": "", "step": step, "context": [{"text": context, "source_ids": []}]},
        "retrieval": {"kg_evidence": [{"edges": [edge]}]},
    }


def test_mentioned_finds_docs_cited_only_by_date_name_or_kg_relation():
    docs = {
        "20260729800013": ("연결재무제표기준영업(잠정)실적(공정공시)", date(2026, 7, 29)),
        "20250128800001": ("분기보고서 (2024.12)", date(2025, 1, 28)),
    }
    names = {"KR:000660": "SK하이닉스", "KR:005930": "삼성전자"}
    rec = _rec("SK하이닉스와 경쟁하는 삼성전자 점검.", "7월 29일 잠정실적 공시 기준. 분기보고서 (2024.12) 참고.")
    found = _mentioned(rec, docs, lambda cid: names.get(cid, cid))
    assert found["20260729800013"] == "날짜 언급 '7월 29일'"
    assert found["20250128800001"].startswith("문서명 언급")
    assert found["SYN_001.md"].startswith("KG 관계 언급 (SK하이닉스 –COMPETES_WITH→ 삼성전자)")


def test_mentioned_does_not_match_longer_date_or_one_side_of_relation():
    docs = {"20250128800001": ("공시", date(2025, 1, 28))}  # 짧은 문서명은 후보로 보지 않는다
    names = {"KR:000660": "SK하이닉스", "KR:005930": "삼성전자"}
    rec = _rec("SK하이닉스 수요 점검.", "11월 28일 공시 참고.")
    assert _mentioned(rec, docs, lambda cid: names.get(cid, cid)) == {}
