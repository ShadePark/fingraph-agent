"""잠정실적 원문(document.xml) 파서. 픽스처는 실제 공시 원문이고 파일명이 접수번호다."""

from datetime import date
from pathlib import Path

import pytest

from fingraph.ingest.prelim_parser import PrelimParseError, parse_prelim

FIX = Path(__file__).parent / "fixtures" / "prelim"


def load(rcept_no: str) -> str:
    return (FIX / f"{rcept_no}.html").read_text(encoding="utf-8")


def test_kospi_form_in_million_won():
    # 20261028800036 corp 00164779 3Q26 잠정, "1. 연결실적내용 | 단위 : 백만원, %"
    r = parse_prelim(load("20261028800036"))
    assert (r.fiscal_year, r.quarter, r.basis, r.unit) == (2026, 3, "CFS", "백만원")
    assert (r.period_start, r.period_end) == (date(2026, 7, 1), date(2026, 9, 30))
    assert r.revenue == 104_615_483_000_000
    assert r.op_income == 83_333_818_000_000
    assert r.net_income_ctl == 39_534_392_000_000


def test_kosdaq_form_with_unit_in_header_cell():
    # 20261109900411 corp 01135941 3Q26 잠정, "구분(단위 : 백만원, %)"
    r = parse_prelim(load("20261109900411"))
    assert (r.fiscal_year, r.quarter, r.unit) == (2026, 3, "백만원")
    assert r.revenue == 337_787_000_000
    assert r.op_income == 66_654_000_000
    assert r.net_income_ctl == 3_330_000_000


def test_hundred_million_won_unit():
    # 20261029800087 corp 00126380 3Q26 월말 잠정, "단위 : 억원, %"
    r = parse_prelim(load("20261029800087"))
    assert r.unit == "억원"
    assert r.revenue == 1_952_532 * 100_000_000
    assert r.op_income == 1_074_405 * 100_000_000
    assert r.net_income_ctl == 752_081 * 100_000_000


def test_trillion_won_with_decimals_and_missing_net_income():
    # 20261008800004 corp 00126380 3Q26 월초 잠정, "단위 : 조원, %", 순이익 칸은 "-"
    r = parse_prelim(load("20261008800004"))
    assert r.unit == "조원"
    assert r.revenue == 195_000_000_000_000
    assert r.op_income == 107_400_000_000_000
    assert r.net_income_ctl is None  # "미기재"


def test_correction_doc_uses_corrected_table():
    # 20261029800099 [기재정정] 매출 195.00 → 195.25 조원, 영업이익 107.40 → 107.44 조원
    r = parse_prelim(load("20261029800099"))
    assert r.revenue == 195_250_000_000_000
    assert r.op_income == 107_440_000_000_000


def test_missing_net_income_is_none():
    # 20261030800184 corp 00161383 3Q26 잠정, 순이익 칸 "-"
    r = parse_prelim(load("20261030800184"))
    assert r.revenue == 181_014_000_000
    assert r.op_income == 90_803_000_000
    assert r.net_income_ctl is None


def test_fourth_quarter_period():
    # 20260128800709 corp 00164779 4Q25 잠정, 실적기간 2025-10-01 ~ 2025-12-31
    r = parse_prelim(load("20260128800709"))
    assert (r.fiscal_year, r.quarter) == (2025, 4)
    assert r.revenue == 32_826_654_000_000


def test_negative_values():
    # 20261106800688 영업이익 당해실적 -1,215 (백만원)
    r = parse_prelim(load("20261106800688"))
    assert r.op_income == -1_215_000_000


def test_unsupported_unit_raises():
    html = load("20261028800036").replace("단위 : 백만원", "단위 : 천원")
    with pytest.raises(PrelimParseError, match="단위"):
        parse_prelim(html)


def test_missing_revenue_row_raises():
    html = load("20261028800036").replace(">매출액<", ">기타<")
    with pytest.raises(PrelimParseError):
        parse_prelim(html)


def test_period_must_end_on_month_end():
    html = load("20261028800036").replace("2026-09-30", "2026-09-05")
    with pytest.raises(PrelimParseError, match="분기"):
        parse_prelim(html)


def test_rows_before_consolidated_marker_are_ignored():
    # 연결실적내용 표시를 지우면 값 행이 연결 표 안에 있다고 볼 수 없다
    html = load("20261028800036").replace("1. 연결실적내용", "1. 실적내용")
    with pytest.raises(PrelimParseError, match="연결"):
        parse_prelim(html)


def test_missing_net_income_logs_reason(caplog):
    # 20261030800184 순이익 칸 "-" → 미기재 로그
    parse_prelim(load("20261030800184"))
    assert "미기재" in caplog.text


def test_absent_net_income_row_logs_reason(caplog):
    html = load("20261028800036").replace(">지배기업 소유주지분 순이익<", ">기타<")
    r = parse_prelim(html)
    assert r.net_income_ctl is None
    assert "행 없음" in caplog.text
