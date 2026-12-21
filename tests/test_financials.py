"""확정 재무(fnlttSinglAcntAll) 추출과 4분기 차감. 픽스처는 실제 응답에서 손익 행만 남긴 것이다."""

import json
from pathlib import Path

import pytest

from fingraph.ingest.financials import BasisMismatchError, DartResponseError, parse_report, q4_standalone

FIX = Path(__file__).parent / "fixtures" / "fnltt"


def load(name: str) -> dict:
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def test_picks_by_account_id_not_name():
    # 20261116001715 corp 00164779 3Q26 CFS. "지배기업의 소유주지분"이 포괄손익·순이익 두 번 나온다
    r = parse_report(load("00164779_2026_11014_CFS"), basis="CFS")
    assert (r.rcept_no, r.fiscal_year, r.quarter) == ("20261116001715", 2026, 3)
    assert r.three_month.revenue == 104_615_483_000_000
    assert r.three_month.op_income == 83_333_818_000_000
    assert r.three_month.net_income_ctl == 39_534_392_000_000  # 순이익 쪽(포괄손익 34,196,323,000,000 아님)
    assert r.cumulative.revenue == 236_510_516_000_000


def test_income_statement_in_is_section():
    # 20261116001482 corp 00126380 3Q26 CFS: 손익이 sj_div=IS에 있다
    r = parse_report(load("00126380_2026_11014_CFS"), basis="CFS")
    assert r.three_month.revenue == 195_253_209_000_000
    assert r.three_month.op_income == 107_440_482_000_000
    assert r.three_month.net_income_ctl == 75_208_134_000_000


def test_first_quarter_cumulative_equals_three_month():
    # 20260515001804 corp 00118804 1Q26 CFS
    r = parse_report(load("00118804_2026_11013_CFS"), basis="CFS")
    assert r.quarter == 1
    assert r.three_month == r.cumulative


def test_annual_report_has_no_cumulative_field():
    # 20260317000635 corp 00164779 2025 사업보고서: thstrm_add_amount가 빈 문자열
    r = parse_report(load("00164779_2025_11011_CFS"), basis="CFS")
    assert r.quarter == 4
    assert r.annual.revenue == 97_146_675_000_000
    assert r.annual.op_income == 47_206_319_000_000
    assert r.annual.net_income_ctl == 42_919_287_000_000


def test_q4_is_annual_minus_q3_cumulative():
    # 4Q25 = 20260317000635(연간) − 20251114001805(3Q25 누적)
    annual = parse_report(load("00164779_2025_11011_CFS"), basis="CFS")
    q3 = parse_report(load("00164779_2025_11014_CFS"), basis="CFS")
    q4 = q4_standalone(annual, q3)
    assert q4.revenue == 97_146_675_000_000 - 64_320_022_000_000  # 32,826,653백만원
    assert q4.op_income == 47_206_319_000_000 - 28_036_745_000_000
    assert q4.net_income_ctl == 42_919_287_000_000 - 27_699_504_000_000
    # 참고: 4Q25 잠정(20260128800709) 매출 32,826,654백만원과 1백만원 차이는 잠정치 반올림 때문


def test_q4_rejects_mixed_cfs_and_ofs():
    # 20251114001805 OFS 응답과 CFS 연간을 섞으면 오류
    annual = parse_report(load("00164779_2025_11011_CFS"), basis="CFS")
    q3_ofs = parse_report(load("00164779_2025_11014_OFS"), basis="OFS")
    with pytest.raises(BasisMismatchError):
        q4_standalone(annual, q3_ofs)


def test_ofs_without_controlling_interest_line_is_none():
    # 20251114001805 OFS: 별도에는 지배기업 소유주 귀속 순이익 행이 없다 → "미기재"
    r = parse_report(load("00164779_2025_11014_OFS"), basis="OFS")
    assert r.basis == "OFS"
    assert r.three_month.net_income_ctl is None
    assert r.three_month.revenue is not None


def test_q4_requires_annual_and_q3_of_same_year():
    annual = parse_report(load("00164779_2025_11011_CFS"), basis="CFS")
    q3_next_year = parse_report(load("00164779_2026_11014_CFS"), basis="CFS")
    with pytest.raises(ValueError, match="연도"):
        q4_standalone(annual, q3_next_year)


def test_non_ok_status_raises():
    # 테스트용 값(실제 응답 아님): status가 "000"이 아니면 모두 오류
    with pytest.raises(DartResponseError, match="999"):
        parse_report({"status": "999", "message": "테스트용"}, basis="CFS")


def test_malformed_ok_response_raises_dart_error():
    # 테스트용 값(실제 응답 아님): status는 정상인데 list가 없음
    with pytest.raises(DartResponseError):
        parse_report({"status": "000", "message": "정상"}, basis="CFS")
