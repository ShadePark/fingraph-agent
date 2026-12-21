"""분기당 잠정실적 1건 선택 규칙. 기대값은 corp 00126380의 3Q26 실제 공시 3건이다.

- 20261008800004 (2026-10-08) 월초 원공시, 조원 단위
- 20261029800087 (2026-10-29) 월말 원공시, 억원 단위 ← P로 쓴다 (사용자 결정, docs/troubleshooting.md)
- 20261029800099 (2026-10-29) [기재정정] (월초 공시 정정)
"""

from datetime import date
from pathlib import Path

import pytest

from fingraph.ingest.dart_ingest import PrelimCandidate, choose_prelims
from fingraph.ingest.prelim_parser import parse_prelim

pytestmark = pytest.mark.unit

FIX = Path(__file__).parent / "fixtures" / "prelim"
NAME = "연결재무제표기준영업(잠정)실적(공정공시)"


def cand(rcept_no: str, filed: date, corrected: bool = False) -> PrelimCandidate:
    return PrelimCandidate(
        rcept_no=rcept_no,
        rcept_dt=filed,
        report_nm=("[기재정정]" if corrected else "") + NAME,
        result=parse_prelim((FIX / f"{rcept_no}.html").read_text(encoding="utf-8")),
    )


EARLY = ("20261008800004", date(2026, 10, 8))
MONTH_END = ("20261029800087", date(2026, 10, 29))
CORRECTION = ("20261029800099", date(2026, 10, 29))


def test_picks_latest_original_filing_over_early_one_and_correction():
    cands = [cand(*EARLY), cand(*CORRECTION, corrected=True), cand(*MONTH_END)]

    chosen = choose_prelims(cands)

    assert set(chosen) == {(2026, 3)}
    assert chosen[(2026, 3)].rcept_no == "20261029800087"


def test_warns_when_a_correction_is_filed_after_the_chosen_one(caplog):
    cands = [cand(*MONTH_END), cand(*CORRECTION, corrected=True)]

    with caplog.at_level("WARNING", logger="fingraph.ingest.dart_ingest"):
        choose_prelims(cands)

    assert "20261029800099" in caplog.text


def test_uses_correction_with_warning_when_no_original_exists(caplog):
    with caplog.at_level("WARNING", logger="fingraph.ingest.dart_ingest"):
        chosen = choose_prelims([cand(*CORRECTION, corrected=True)])

    assert chosen[(2026, 3)].rcept_no == "20261029800099"
    assert "원공시 없음" in caplog.text
