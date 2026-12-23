"""계약 파일이 서로 맞는지 확인: mock_response.json ↔ schemas, get_quarterly 시그니처, 테스트 DB 가드."""

import inspect
import json
from pathlib import Path

import pytest
from conftest import is_test_db
from pydantic import TypeAdapter

from fingraph.db.repo import get_quarterly
from fingraph.schemas import ChunkRetriever, DraftResponse, KGRetriever, RetrievedChunk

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


def test_retriever_signatures_are_fixed():
    assert list(inspect.signature(ChunkRetriever.__call__).parameters) == ["self", "query", "corp_codes", "as_of", "k"]
    assert list(inspect.signature(KGRetriever.__call__).parameters) == ["self", "canonical_id", "as_of", "limit"]


def test_retrieved_chunk_requires_doc_date_for_as_of_filter():
    with pytest.raises(ValueError):
        RetrievedChunk.model_validate({"chunk_id": 1, "doc_id": "x", "source_type": "memo", "doc_name": None,
                                       "corp_code": None, "text": "t", "is_synthetic": True})  # fmt: skip


def test_verifier_report_attempt_errors_is_optional_and_fixed():
    # 2026-12-22 계약 변경(사용자 승인): 시도별 오류. 이전 초안·mock은 이 키 없이도 읽혀야 한다.
    from fingraph.schemas import AttemptError, VerifierReport

    assert not VerifierReport.model_fields["attempt_errors"].is_required()
    assert list(AttemptError.model_fields) == [
        "attempt", "rule", "field", "location", "text", "sentence", "sentences_in_field", "removed", "detail",
    ]  # fmt: skip
    assert all("attempt_errors" not in d["verifier_report"] for d in json.loads(MOCK.read_text(encoding="utf-8")))


def test_ir_chunk_fields_are_optional_and_non_ir_records_keep_old_shape():
    # 2026-12-23 계약 변경(draft_v3): source_type "ir"과 IR 메타 선택 필드, chunks 테이블의 nullable IR 열.
    from datetime import date

    from fingraph.agent.nodes import _chunk_record_exclude

    chunk = RetrievedChunk(chunk_id=1, doc_id="20261028800036", source_type="dart", doc_name="공시",
                           doc_date=date(2026, 10, 28), corp_code="00164779", text="t", is_synthetic=False)  # fmt: skip
    assert (chunk.ir_quarter, chunk.ir_page, chunk.ir_label) == (None, None, None)
    record = chunk.model_dump(mode="json", exclude=_chunk_record_exclude(chunk))
    assert set(record) == {"chunk_id", "doc_id", "source_type", "doc_name", "doc_date", "corp_code", "is_synthetic"}
    sql = (Path(__file__).parents[1] / "src" / "fingraph" / "db" / "schema.sql").read_text(encoding="utf-8")
    assert "'dart', 'concall', 'memo', 'ir'" in sql and "chunks_ir_meta_check" in sql


def test_ir_section_is_optional_nullable_and_left_out_of_non_ir_records():
    # 2026-12-23 계약 변경(draft_v3.2): RetrievedChunk.ir_section 선택 필드와 chunks.ir_section nullable 열.
    from datetime import date

    from fingraph.agent.nodes import _chunk_record_exclude

    base = {"chunk_id": 1, "doc_id": "IR_005930_3Q26_deck", "source_type": "ir", "doc_name": "p.7",
            "doc_date": date(2026, 10, 29), "corp_code": "00126380", "text": "t", "is_synthetic": False,
            "ir_quarter": "3Q26", "ir_page": 7, "ir_label": "원인"}  # fmt: skip
    assert RetrievedChunk.model_validate(base).ir_section is None  # 열이 없는 DB(fingraph_v3·v3_1)의 행
    ir = RetrievedChunk.model_validate({**base, "ir_section": "메모리"})
    assert ir.model_dump(mode="json", exclude=_chunk_record_exclude(ir))["ir_section"] == "메모리"
    dart = RetrievedChunk.model_validate({**base, "source_type": "dart", "doc_id": "20261028800036",
                                          "ir_quarter": None, "ir_page": None, "ir_label": None})  # fmt: skip
    assert "ir_section" not in dart.model_dump(mode="json", exclude=_chunk_record_exclude(dart))
    root = Path(__file__).parents[1] / "src" / "fingraph" / "db"
    assert "ir_section   TEXT," in (root / "schema.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS ir_section TEXT" in (root / "migrations" / "002_ir_section.sql").read_text(
        encoding="utf-8"
    )
