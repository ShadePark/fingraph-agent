from datetime import date
from pathlib import Path

import pytest

from fingraph.ingest.memos import load_memo

MEMOS = Path(__file__).resolve().parents[1] / "data" / "memos"
SOURCE = MEMOS / "SYN_001.md"


@pytest.mark.parametrize("path", sorted(MEMOS.glob("SYN_*.md")), ids=lambda path: path.name)
def test_load_synthetic_memo(path):
    memo = load_memo(path)
    assert memo.is_synthetic is True
    assert isinstance(memo.doc_date, date)
    assert memo.doc_name and memo.text
    assert memo.stock_code in memo.text


def test_memo_doc_id_matches_filename():
    # doc_id SYN_001.md
    assert load_memo(SOURCE).doc_id == SOURCE.name


def test_reject_synthetic_without_prefix(tmp_path):
    path = tmp_path / SOURCE.name.removeprefix("SYN_")
    path.write_bytes(SOURCE.read_bytes())
    with pytest.raises(ValueError, match="SYN_"):
        load_memo(path)


@pytest.mark.parametrize("flag", ["false", '"true"', "1"])
def test_reject_inconsistent_synthetic_flag(tmp_path, flag):
    path = tmp_path / SOURCE.name
    path.write_text(
        SOURCE.read_text(encoding="utf-8").replace("is_synthetic: true", f"is_synthetic: {flag}"), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="is_synthetic"):
        load_memo(path)


def test_reject_missing_doc_date(tmp_path):
    path = tmp_path / SOURCE.name
    lines = SOURCE.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(line for line in lines if not line.startswith("doc_date:")), encoding="utf-8")
    with pytest.raises(ValueError, match="doc_date"):
        load_memo(path)


def test_reject_empty_body(tmp_path):
    path = tmp_path / SOURCE.name
    header, _ = SOURCE.read_text(encoding="utf-8").rsplit("---", 1)
    path.write_text(header + "---\n  ", encoding="utf-8")
    with pytest.raises(ValueError, match="본문"):
        load_memo(path)
