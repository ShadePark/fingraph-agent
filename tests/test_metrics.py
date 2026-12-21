"""SPEC 4.3 단위·반올림, 4.4 증감률(흑전·적전·적지) 규칙.

기대값은 실제 공시값이다. 접수번호를 각 값 옆에 적는다.
잠정실적 원문은 백만원 단위라 원 단위로 바꿔(× 1,000,000) 넣는다.
"""

import pytest

from fingraph.metrics import ChangeKind, compare, opm, opm_change_pp, to_bn

MILLION = 1_000_000


def test_pct_change_when_both_positive():
    # 20261028800036 corp 00164779 3Q26 잠정: 영업이익 83,333,818 vs 2Q26 60,542,608 (백만원), 공시 증감율 37.6
    change = compare(prev=60_542_608 * MILLION, curr=83_333_818 * MILLION)
    assert change.kind is ChangeKind.PCT
    assert round(change.pct, 1) == 37.6


def test_turns_to_profit_when_prev_loss_and_curr_profit():
    # 20261106800652 영업이익 당기 7,765 / 전기 -73,103 (백만원), 공시 "흑자전환"
    change = compare(prev=-73_103 * MILLION, curr=7_765 * MILLION)
    assert change.kind is ChangeKind.TURN_PROFIT
    assert change.pct is None


def test_turns_to_loss_when_prev_profit_and_curr_loss():
    # 20261103900296 법인세비용차감전계속사업이익 당기 -7,864 / 전기 89,946 (백만원), 공시 "적자전환"
    change = compare(prev=89_946 * MILLION, curr=-7_864 * MILLION)
    assert change.kind is ChangeKind.TURN_LOSS
    assert change.pct is None


def test_loss_continues_without_pct_when_both_negative():
    # 20261106800688 영업이익 당기 -1,215 / 전기 -464 (백만원). 공시는 "-161.9%"로 썼지만 SPEC 4.4는 적지
    change = compare(prev=-464 * MILLION, curr=-1_215 * MILLION)
    assert change.kind is ChangeKind.CONT_LOSS
    assert change.pct is None


@pytest.mark.parametrize(
    ("prev", "curr", "kind"),
    [
        (0, 7_765 * MILLION, ChangeKind.TURN_PROFIT),  # 경계값(공시값 아님): 전기 0이면 ≤0 행
        (0, -1_215 * MILLION, ChangeKind.CONT_LOSS),
        (89_946 * MILLION, 0, ChangeKind.TURN_LOSS),  # 당기 0이면 ≤0 행
        (0, 0, ChangeKind.CONT_LOSS),
    ],
)
def test_zero_never_divides(prev, curr, kind):
    assert compare(prev=prev, curr=curr).kind is kind


@pytest.mark.parametrize(("prev", "curr"), [(None, 1), (1, None), (None, None)])
def test_missing_value_is_marked_missing(prev, curr):
    change = compare(prev=prev, curr=curr)
    assert change.kind is ChangeKind.MISSING
    assert change.label() == "미기재"


def test_labels():
    assert compare(prev=-73_103, curr=7_765).label() == "흑전"
    assert compare(prev=89_946, curr=-7_864).label() == "적전"
    assert compare(prev=-464, curr=-1_215).label() == "적지"
    # 20261028800036 매출액 104,615,483 vs 79,318,746 (백만원), 공시 31.9
    assert compare(prev=79_318_746, curr=104_615_483).label() == "31.9%"


def test_opm_uses_won_values_before_rounding():
    # 20261116001715 corp 00164779 3Q26 확정: 영업이익 83,333,818,000,000 / 매출 104,615,483,000,000 → 79.66%
    value = opm(op_income=83_333_818_000_000, revenue=104_615_483_000_000)
    assert round(value, 1) == 79.7


def test_opm_missing_when_revenue_not_positive_or_missing():
    assert opm(op_income=1, revenue=0) is None  # 경계값: 0 나눗셈 경로 없음
    assert opm(op_income=1, revenue=None) is None
    assert opm(op_income=None, revenue=1) is None


def test_opm_change_in_pp():
    # 20261028800036 3Q26 OPM 83,333,818/104,615,483, 2Q26 60,542,608/79,318,746 (백만원)
    curr = opm(op_income=83_333_818, revenue=104_615_483)
    prev = opm(op_income=60_542_608, revenue=79_318_746)
    assert round(opm_change_pp(prev, curr), 1) == 3.3  # 79.657% − 76.328%
    assert opm_change_pp(None, curr) is None


@pytest.mark.parametrize(
    ("won", "bn"),
    [
        (83_333_818_000_000, 83_334),  # 20261116001715 영업이익 → SPEC 7장 예시 83,334십억원
        (27_699_504_000_000, 27_700),  # 20251114001805 지배순이익 누적 .504 → 올림
        (104_615_483_000_000, 104_615),  # 20261116001715 매출 .483 → 내림
        (-1_215 * MILLION, -1),  # 20261106800688 영업이익 -1,215백만원
        (None, None),
    ],
)
def test_to_bn_rounds_half_up_once(won, bn):
    assert to_bn(won) == bn


def test_opm_logs_when_revenue_not_positive(caplog):
    assert opm(op_income=1, revenue=0) is None
    assert "매출" in caplog.text
