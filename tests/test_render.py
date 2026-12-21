"""SPEC 8장 출력 양식. 실적표 기대값은 corp 00164779 실제 공시(mock_response.json과 같은 값)다.

3Q25 F 20251114001805, 2Q26 F 20260814003509, 3Q26P 20261028800036 (as_of 2026-10-28)
"""

import json
from datetime import date
from pathlib import Path

import pytest

from fingraph.ingest.financials import parse_report
from fingraph.ingest.prelim_parser import parse_prelim
from fingraph.render.report import SourceDoc, render_report, render_table
from fingraph.schemas import DraftOutput, QuarterRow, SourcedLine

pytestmark = pytest.mark.unit

FIX = Path(__file__).parent / "fixtures"
MOCK_TABLE = """| 구분 | 3Q25 | 2Q26 | 3Q26P | QoQ | YoY |
| :--- | ---: | ---: | ---: | ---: | ---: |
| 매출액 | 24,449 | 79,319 | 104,615 | 31.9% | 327.9% |
| 영업이익 | 11,383 | 60,543 | 83,334 | 37.6% | 632.1% |
| 영업이익률 (%) | 46.6 | 76.3 | 79.7 | 3.3%p | 33.1%p |
| 지배순이익 | 12,595 | 93,820 | 39,534 | -57.9% | 213.9% |
자료: 전자공시(접수번호 20261028800036)"""


def f_row(name: str, quarter: int, filed: date, basis: str = "CFS") -> QuarterRow:
    rep = parse_report(json.loads((FIX / "fnltt" / f"{name}.json").read_text(encoding="utf-8")), basis)
    m = rep.three_month
    return QuarterRow(fiscal_year=rep.fiscal_year, quarter=quarter, status="F", basis=basis, available_at=filed,
                      revenue=m.revenue, op_income=m.op_income, net_income_ctl=m.net_income_ctl,
                      rcept_no=rep.rcept_no)  # fmt: skip


@pytest.fixture
def rows() -> list[QuarterRow]:
    p = parse_prelim((FIX / "prelim" / "20261028800036.html").read_text(encoding="utf-8"))
    prelim = QuarterRow(fiscal_year=2026, quarter=3, status="P", basis="CFS", available_at=date(2026, 10, 28),
                        revenue=p.revenue, op_income=p.op_income, net_income_ctl=p.net_income_ctl,
                        rcept_no="20261028800036")  # fmt: skip
    return [
        f_row("00164779_2025_11014_CFS", 3, date(2025, 11, 14)),
        f_row("00164779_2026_11012_CFS", 2, date(2026, 8, 14)),
        prelim,
    ]


@pytest.fixture
def output() -> DraftOutput:
    return DraftOutput(
        signal="시그널 문장",
        key="키 문장",
        key_source_ids=["20261028800036"],
        step="스텝 문장",
        context=[
            SourcedLine(text="맥락 1", source_ids=["20261028800036"]),
            SourcedLine(text="맥락 2", source_ids=["SYN_memo_01.md"]),
        ],
    )


SOURCES = {
    "20261028800036": SourceDoc("20261028800036", "영업(잠정)실적(공정공시)", date(2026, 10, 28), False),
    "SYN_memo_01.md": SourceDoc("SYN_memo_01.md", "탐방 메모", date(2026, 11, 2), True),
}


def test_table_matches_mock_built_from_real_disclosures(rows):
    assert render_table(rows, 2026, 3) == MOCK_TABLE


def test_table_marks_missing_values_and_missing_base_quarter(rows):
    no_net = rows[2].model_copy(update={"net_income_ctl": None})

    table = render_table([rows[1], no_net], 2026, 3)  # 전년동기(3Q25) 행 없음

    assert "| 3Q25 | 2Q26 | 3Q26P |" in table
    assert "| 매출액 | 미기재 | 79,319 | 104,615 | 31.9% | 미기재 |" in table
    assert "| 지배순이익 | 미기재 | 93,820 | 미기재 | 미기재 | 미기재 |" in table


def test_table_source_line_says_separate_basis_for_ofs():
    ofs = f_row("00164779_2025_11014_OFS", 3, date(2025, 11, 14), basis="OFS")

    table = render_table([ofs], 2025, 3)

    assert table.endswith("자료: 전자공시(접수번호 20251114001805, 별도 기준)")


def test_table_requires_current_quarter_row(rows):
    with pytest.raises(ValueError, match="4Q26"):
        render_table(rows, 2026, 4)


def test_report_follows_spec_layout_with_disclaimer_and_synthetic_mark(rows, output):
    md = render_report("회사", "000660", rows, 2026, 3, output, "AI 초안 면책", SOURCES)

    assert md.startswith("# 회사 (000660) 3Q26P 실적 코멘트 초안\n> AI 초안 면책\n")
    assert "- **Signal:** 시그널 문장\n- **Key:** 키 문장\n- **Step:** 스텝 문장" in md
    assert MOCK_TABLE in md
    assert "- 맥락 1\n- 맥락 2\n자료: 영업(잠정)실적(공정공시)(2026-10-28), 탐방 메모(가상, 2026-11-02)" in md
    assert "Verifier 경고" not in md


def test_report_puts_verifier_warning_under_disclaimer(rows, output):
    md = render_report("회사", "000660", rows, 2026, 3, output, "AI 초안 면책", SOURCES, warning="금지어 남음")

    assert "> AI 초안 면책\n\n> Verifier 경고: 금지어 남음\n" in md
