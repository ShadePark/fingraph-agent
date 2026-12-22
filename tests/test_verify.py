"""Verifier (SPEC 7장, 14장 오탐 방지). 허용 값은 실제 공시에서 만든 행이다.

- corp 00164779 3Q26P: 3Q25 F 20251114001805, 2Q26 F 20260814003509, 3Q26P 20261028800036
  영업이익 83,333,818백만원, 영업이익률 79.7%, 영업이익 QoQ 37.6%, OPM QoQ 3.3%p, 지배순이익 QoQ -57.9%
- corp 01135941 1Q26P: 1Q25 F 20250515001610 영업이익 -7,381,274,200원 → 1Q26P 20260508900769 10,734백만원 (YoY 흑전)
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fingraph.ingest.financials import parse_report
from fingraph.ingest.prelim_parser import parse_prelim
from fingraph.schemas import DraftOutput, QuarterRow, SourcedLine, VerifierError
from fingraph.verify.numbers import extract_numbers
from fingraph.verify.rules import VerifyContext, build_report, verify

pytestmark = pytest.mark.unit

FIX = Path(__file__).parent / "fixtures"
BANNED = ("매수", "매도", "목표주가", "저평가", "고평가", "상향 여지", "투자의견")


def f_row(name: str, quarter: int, filed: date) -> QuarterRow:
    rep = parse_report(json.loads((FIX / "fnltt" / f"{name}.json").read_text(encoding="utf-8")), "CFS")
    m = rep.three_month
    return QuarterRow(fiscal_year=rep.fiscal_year, quarter=quarter, status="F", basis="CFS", available_at=filed,
                      revenue=m.revenue, op_income=m.op_income, net_income_ctl=m.net_income_ctl,
                      rcept_no=rep.rcept_no)  # fmt: skip


def p_row(rcept_no: str, filed: date) -> QuarterRow:
    p = parse_prelim((FIX / "prelim" / f"{rcept_no}.html").read_text(encoding="utf-8"))
    return QuarterRow(fiscal_year=p.fiscal_year, quarter=p.quarter, status="P", basis="CFS", available_at=filed,
                      revenue=p.revenue, op_income=p.op_income, net_income_ctl=p.net_income_ctl,
                      rcept_no=rcept_no)  # fmt: skip


@pytest.fixture
def sk_ctx() -> VerifyContext:
    rows = [
        f_row("00164779_2025_11014_CFS", 3, date(2025, 11, 14)),
        f_row("00164779_2026_11012_CFS", 2, date(2026, 8, 14)),
        p_row("20261028800036", date(2026, 10, 28)),
    ]
    return VerifyContext(rows=rows, fy=2026, q=3, chunk_texts=("HBM 매출 비중은 40%를 넘었다.",),
                         known_ids=frozenset({"20261028800036", "SYN_memo_01.md"}), banned_terms=BANNED)  # fmt: skip


def draft(signal: str = "", key: str = "", step: str = "", key_ids=("20261028800036",), ctx_ids=("SYN_memo_01.md",)):
    return DraftOutput(signal=signal, key=key, key_source_ids=list(key_ids), step=step,
                       context=[SourcedLine(text="맥락", source_ids=list(ctx_ids))])  # fmt: skip


# --- 추출·오탐 방지 (SPEC 14)
def test_product_period_and_ordinal_expressions_are_not_extracted():
    text = (
        "HBM4 12단 적층과 HBM3E, 1c 공정, 321단 NAND, DDR5 수요로 3Q26 실적이 2026년 3분기에 개선됐다."
        " 3줄 요약, 2회 재생성."
    )

    assert extract_numbers(text) == []


def test_extracts_money_and_ratio_with_precision_tolerance():
    nums = extract_numbers("영업이익 83.3조원, 매출 104,615십억원, 영업이익률 79.7%, OPM 3.3%p 상승")

    assert [(n.text, n.kind) for n in nums] == [("83.3조원", "money"), ("104,615십억원", "money"),
                                                ("79.7%", "pct"), ("3.3%p", "pp")]  # fmt: skip
    assert nums[0].value == Decimal("83.3") * 10**12 and nums[0].tolerance == Decimal("0.05") * 10**12
    assert nums[1].tolerance == Decimal("0.5") * 10**9


def test_compound_trillion_and_hundred_million_is_one_value():
    nums = extract_numbers("영업이익 1조 2,000억원")

    assert [(n.text, n.value) for n in nums] == [("1조 2,000억원", Decimal(1_200_000_000_000))]


# --- 규칙 1: 수치 대조
@pytest.mark.parametrize("text", ["83조원", "83,334십억원", "83.3조원", "83,333,818백만원"])
def test_same_operating_income_in_any_unit_and_precision_passes(sk_ctx, text):
    assert verify(draft(signal=f"3Q26P 영업이익은 {text}이다."), sk_ctx) == []


@pytest.mark.parametrize("text", ["83.5조원", "84조원", "83,400십억원"])
def test_operating_income_outside_written_precision_fails(sk_ctx, text):
    errors = verify(draft(signal=f"3Q26P 영업이익은 {text}이다."), sk_ctx)

    assert [(e.rule, e.field, e.text) for e in errors] == [("number", "signal", text)]


def test_ratios_from_sql_pass_and_unknown_ratio_fails(sk_ctx):
    ok = draft(signal="영업이익률 79.7%, 영업이익 QoQ 37.6%, OPM 3.3%p 상승, 지배순이익은 57.9% 감소.")
    bad = draft(signal="영업이익률 79.8%다.")

    assert verify(ok, sk_ctx) == []
    assert [e.text for e in verify(bad, sk_ctx)] == ["79.8%"]


def test_numbers_in_injected_chunks_are_allowed(sk_ctx):
    no_chunk = VerifyContext(**{**sk_ctx.__dict__, "chunk_texts": ()})
    out = draft(key="컨콜에서 HBM 매출 비중이 40%라고 밝혔다.")

    assert verify(out, sk_ctx) == []
    assert [e.text for e in verify(out, no_chunk)] == ["40%"]


# --- 규칙 2: 흑전·적전·적지에 % 금지
@pytest.fixture
def turnaround_ctx() -> VerifyContext:
    rows = [f_row("01135941_2025_11013_CFS", 1, date(2025, 5, 15)), p_row("20260508900769", date(2026, 5, 8))]
    return VerifyContext(rows=rows, fy=2026, q=1, chunk_texts=(), known_ids=frozenset({"20261028800036",
                         "SYN_memo_01.md"}), banned_terms=BANNED)  # fmt: skip


def test_percent_change_on_turnaround_metric_is_transition_error(turnaround_ctx):
    errors = verify(draft(signal="1Q26P 영업이익은 YoY 245.4% 증가했다."), turnaround_ctx)

    assert [(e.rule, e.text) for e in errors] == [("transition", "245.4%")]


def test_turnaround_wording_without_percent_passes(turnaround_ctx):
    assert verify(draft(signal="1Q26P 영업이익은 전년동기 대비 흑자전환했다."), turnaround_ctx) == []


# --- 규칙 3: Step 금지어
def test_banned_terms_in_step_are_errors(sk_ctx):
    errors = verify(draft(step="목표주가 상향 여지가 있다."), sk_ctx)

    assert sorted((e.rule, e.text) for e in errors) == [("banned_term", "목표주가"), ("banned_term", "상향 여지")]


# --- 규칙 4: 출처 존재
def test_missing_or_unknown_sources_are_errors(sk_ctx):
    errors = verify(draft(key_ids=(), ctx_ids=("20990101000000",)), sk_ctx)

    assert sorted((e.rule, e.field, e.text) for e in errors) == [
        ("source", "context", "20990101000000"),
        ("source", "key", ""),
    ]


# --- 리포트 (SPEC 7.5)
NUM = VerifierError(rule="number", field="signal", text="83.5조원", detail="x")
BAN = VerifierError(rule="banned_term", field="step", text="목표주가", detail="x")


def test_report_counts_all_attempts_and_corrections():
    fixed = build_report([[NUM, BAN], []])
    stuck = build_report([[BAN], [BAN], [BAN]])

    assert fixed.model_dump() == {"detected": 2, "corrected": 2, "attempts": 2, "final_status": "pass", "errors": [],
                                 "attempt_errors": []}  # fmt: skip
    assert (stuck.detected, stuck.corrected, stuck.attempts, stuck.final_status) == (3, 0, 3, "warning")
    assert stuck.errors == [BAN]


# --- silent-failure 리뷰(1d904e3) 반영: 추출 누락·부호
@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        ("영업이익 8,300억 증가", "money", Decimal(830_000_000_000)),
        ("영업이익 8,300억 원", "money", Decimal(830_000_000_000)),
        ("매출 1.2천억원", "money", Decimal(120_000_000_000)),
        ("영업이익률 79.7％", "pct", Decimal("79.7")),
        ("영업이익률 12.3퍼센트", "pct", Decimal("12.3")),
        ("OPM 5.2%포인트 상승", "pp", Decimal("5.2")),
        ("OPM 120bp 상승", "pp", Decimal("1.2")),
    ],
)
def test_extracts_units_written_in_other_common_forms(text, kind, value):
    nums = extract_numbers(text)

    assert [(n.kind, n.value) for n in nums] == [(kind, value)]


def test_extracts_number_right_after_comma_and_both_range_ends():
    assert [n.text for n in extract_numbers("12.3%,4.1%")] == ["12.3%", "4.1%"]
    assert [(n.value, n.kind) for n in extract_numbers("50~83조원")] == [
        (Decimal(50 * 10**12), "money"),
        (Decimal(83 * 10**12), "money"),
    ]


@pytest.mark.parametrize(("text", "value"), [("△57.9%", Decimal("-57.9")), ("-57.9%", Decimal("-57.9"))])
def test_explicit_negative_sign_is_kept(text, value):
    (num,) = extract_numbers(text)

    assert (num.value, num.signed) == (value, True)


def test_explicit_sign_must_match_sql_change_but_unsigned_wording_passes(sk_ctx):
    # 영업이익 QoQ +37.6%, 지배순이익 QoQ -57.9% (20261028800036 vs 20260814003509)
    ok = draft(signal="영업이익 QoQ 37.6% 증가, 지배순이익 QoQ -57.9%, 지배순이익은 57.9% 감소.")
    flipped = draft(signal="영업이익 QoQ -37.6%였다.")

    assert verify(ok, sk_ctx) == []
    assert [(e.rule, e.text) for e in verify(flipped, sk_ctx)] == [("number", "-37.6%")]


# --- 평가 스모크(Q06, Bedrock)에서 나온 오탐: 흑전 지표와 같은 문장의 다른 지표 % 를 전환 오류로 잡음
def test_percent_belongs_to_nearest_preceding_metric_not_to_turnaround_metric(turnaround_ctx):
    # 매출 YoY +32.8% = (164,901백만원 − 124,198,201,773원) / 124,198,201,773원
    # 영업이익은 흑전 (20250515001610 → 20260508900769)
    out = draft(
        signal="1Q26P 매출액 165십억원(YoY +32.8%), 영업이익 11십억원(YoY 흑자전환)을 기록했다.",
        key="영업이익은 전년동기 대비 흑자전환했고 영업이익률은 6.5%였다.",
    )

    assert verify(out, turnaround_ctx) == []


# --- 평가 스모크(Q20, Bedrock): 공시 표 숫자는 단위 없이 쓰이고 단위는 표 머리에만 있어 허용 값에서 빠짐
SK_TABLE_CHUNK = (  # chunk 254 원문 일부 (20261028800036, 단위 : 백만원)
    "1. 연결실적내용 | 단위 : 백만원, %\n"
    "영업이익 | 당해실적 | 83,333,818 | 60,542,608 | 37.6 | - | 11,383,390 | 632.1 | -\n"
    "누계실적 | 181,486,709 | - | - | - | 28,036,745 | 547.3 | -"
)


def test_unitless_table_numbers_count_in_the_unit_declared_by_the_chunk(sk_ctx):
    ctx = VerifyContext(**{**sk_ctx.__dict__, "chunk_texts": (SK_TABLE_CHUNK,)})

    assert verify(draft(key="잠정 공시 기준 누계 영업이익은 181,487십억원이다."), ctx) == []


def test_table_numbers_without_unit_declaration_are_not_allowed(sk_ctx):
    no_unit = SK_TABLE_CHUNK.replace("단위 : 백만원, %", "")
    ctx = VerifyContext(**{**sk_ctx.__dict__, "chunk_texts": (no_unit,)})

    assert [e.text for e in verify(draft(key="누계 영업이익은 181,487십억원이다."), ctx)] == ["181,487십억원"]


def test_unitless_percent_column_counts_when_unit_declaration_includes_percent(sk_ctx):
    # 같은 청크 254: 누계 영업이익 전년동기대비 547.3 (표 머리 "단위 : 백만원, %")
    ctx = VerifyContext(**{**sk_ctx.__dict__, "chunk_texts": (SK_TABLE_CHUNK,)})
    no_percent = VerifyContext(**{**sk_ctx.__dict__, "chunk_texts": (SK_TABLE_CHUNK.replace("백만원, %", "백만원"),)})
    out = draft(key="누계 영업이익은 181,487십억원(YoY +547.3%)이다.")

    assert verify(out, ctx) == []
    assert [e.text for e in verify(out, no_percent)] == ["+547.3%"]
