"""계약 파일이 서로 맞는지 확인: mock_response.json ↔ schemas, get_quarterly 시그니처, 테스트 DB 가드."""

import inspect
from pathlib import Path

import pytest
from conftest import is_test_db
from pydantic import TypeAdapter

from fingraph.db.repo import get_quarterly
from fingraph.schemas import DraftResponse

pytestmark = pytest.mark.unit

MOCK = Path(__file__).parent / "fixtures" / "mock_response.json"


@pytest.fixture(scope="module")
def mock_drafts() -> list[DraftResponse]:
    return TypeAdapter(list[DraftResponse]).validate_json(MOCK.read_text(encoding="utf-8"))


def test_mock_has_one_pass_and_one_warning(mock_drafts):
    statuses = [d.verifier_report.final_status for d in mock_drafts]

    assert sorted(statuses) == ["pass", "warning"]


def test_mock_pass_has_no_errors_and_warning_is_shown_in_markdown(mock_drafts):
    by_status = {d.verifier_report.final_status: d for d in mock_drafts}

    assert by_status["pass"].verifier_report.errors == []
    assert by_status["warning"].verifier_report.errors
    assert "Verifier 경고" in by_status["warning"].output_md
    assert "Verifier 경고" not in by_status["pass"].output_md


def test_mock_table_uses_real_disclosure_values(mock_drafts):
    # 20261028800036 잠정: 영업이익 83,333,818백만원 → 83,334십억원, 영업이익률 79.7%
    md = mock_drafts[0].output_md

    assert "| 영업이익 | 11,383 | 60,543 | 83,334 | 37.6% | 632.1% |" in md
    assert "| 영업이익률 (%) | 46.6 | 76.3 | 79.7 | 3.3%p | 33.1%p |" in md


def test_get_quarterly_signature_is_fixed():
    params = list(inspect.signature(get_quarterly).parameters)

    assert params == ["conn", "corp_code", "as_of"]


@pytest.mark.parametrize(("name", "ok"), [("fingraph_test", True), ("fingraph", False), ("test_fingraph", False)])
def test_only_db_names_ending_with_test_are_allowed(name, ok):
    assert is_test_db(name) is ok


def test_get_quarterly_rejects_missing_as_of_instead_of_returning_empty():
    with pytest.raises(ValueError, match="as_of"):
        get_quarterly(None, "00164779", None)  # type: ignore[arg-type]
