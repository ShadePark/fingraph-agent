import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from fingraph.ingest.memos import load_memo
from fingraph.kg.extract import ReviewItem, approved_triples, extract_triples, save_review
from fingraph.llm.llm_client import LLMClient, LLMResult

# SYN_001.md 첫 공급 문장. 빈 줄을 뺀 본문에서 두 번째 줄이다.
SOURCE = Path(__file__).resolve().parents[1] / "data" / "memos" / "SYN_001.md"
MEMO = load_memo(SOURCE)
SUPPLY = {
    "subject": "042700",
    "subject_type": "Company",
    "relation": "SUPPLIES_TO",
    "object": "000660",
    "object_type": "Company",
    "evidence_line": 2,
}


def mock_llm(*triples):
    client = Mock(spec=LLMClient)
    data = {"triples": list(triples)}
    client.generate.return_value = LLMResult(json.dumps(data), data, "mock", 0, 0, 0)
    return client


def test_extract_triples_with_mock_llm():
    client = mock_llm(SUPPLY)
    (item,) = extract_triples(MEMO, client)
    assert item.subject == SUPPLY["subject"] and item.object == SUPPLY["object"]
    assert item.relation == SUPPLY["relation"]
    assert item.evidence == "042700은 000660에 HBM 적층용 본딩 장비를 공급한다."
    client.generate.assert_called_once()
    assert item.evidence in client.generate.call_args.kwargs["user"]
    assert client.generate.call_args.kwargs["temperature"] == 0


def test_preserve_source_metadata():
    (item,) = extract_triples(MEMO, mock_llm(SUPPLY))
    assert item.source_doc == MEMO.doc_id
    assert item.source_date == MEMO.doc_date
    assert item.is_synthetic is True


def test_reject_unknown_relation():
    with pytest.raises(ValueError, match="relation"):
        extract_triples(MEMO, mock_llm(dict(SUPPLY, relation="UNKNOWN")))


@pytest.mark.parametrize("field", ["subject_type", "object_type"])
def test_reject_unknown_entity_type(field):
    with pytest.raises(ValueError, match=field):
        extract_triples(MEMO, mock_llm({**SUPPLY, field: "Unknown"}))


@pytest.mark.parametrize("line", [0, 1, 99])
def test_reject_unsupported_evidence(line):
    with pytest.raises(ValueError, match="evidence"):
        extract_triples(MEMO, mock_llm(dict(SUPPLY, evidence_line=line)))


@pytest.mark.parametrize("field,value", [("status", "approved"), ("is_synthetic", False), ("source_doc", "")])
def test_llm_cannot_set_review_or_source_fields(field, value):
    with pytest.raises(ValidationError):
        extract_triples(MEMO, mock_llm({**SUPPLY, field: value}))


def test_unreviewed_triples_are_not_loadable(tmp_path):
    items = extract_triples(MEMO, mock_llm(SUPPLY))
    path = tmp_path / "triples.json"
    save_review(path, items)
    (row,) = json.loads(path.read_text(encoding="utf-8"))
    assert row["status"] == "pending"
    assert approved_triples([ReviewItem.model_validate(row)]) == []
    assert approved_triples([ReviewItem.model_validate(dict(row, status="rejected"))]) == []
    accepted = ReviewItem.model_validate(dict(row, status="approved"))
    assert approved_triples([accepted]) == [accepted]


def test_save_review_does_not_overwrite_decisions(tmp_path):
    path = tmp_path / "triples.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(FileExistsError):
        save_review(path, extract_triples(MEMO, mock_llm(SUPPLY)))
    assert path.read_text(encoding="utf-8") == "[]"


def test_duplicate_triples_have_one_review_id():
    (item,) = extract_triples(MEMO, mock_llm(SUPPLY, SUPPLY))
    assert item.review_id.startswith(SOURCE.stem)


def test_review_matches_source_memos():
    # 검토 대상 원문 SYN_001.md, SYN_002.md, SYN_003.md
    folder = SOURCE.parent
    rows = json.loads((folder / "review" / "triples.json").read_text(encoding="utf-8"))
    items = [ReviewItem.model_validate(row) for row in rows]
    assert len({item.review_id for item in items}) == len(items)
    assert {item.source_doc for item in items} == {"SYN_001.md", "SYN_002.md", "SYN_003.md"}
    for item in items:
        memo = load_memo(folder / item.source_doc)
        assert item.evidence in memo.text.splitlines()
        assert item.subject in item.evidence and item.object in item.evidence
        assert item.source_date == memo.doc_date
        assert item.is_synthetic == memo.is_synthetic
