"""오답 유형 분류 (eval/review_sheet.py). 정답 값은 data/gold/eval_set.jsonl Q02(1Q26, 접수번호 20260515001572)."""

import pytest

from eval.review_sheet import NO_ANSWER, UNIT, WRONG, classify_cell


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
