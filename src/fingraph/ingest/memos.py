"""탐방 메모의 YAML 머리말과 본문을 검증한다. doc_id는 원본 파일명이다."""

from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from fingraph.schemas import StockCode


class Memo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    doc_id: str
    doc_name: str = Field(pattern=r"\S")
    doc_date: date
    stock_code: StockCode
    is_synthetic: bool
    text: str


def load_memo(path: Path) -> Memo:
    raw = path.read_text(encoding="utf-8-sig")
    header, sep, body = raw.removeprefix("---\n").partition("\n---\n")
    if not raw.startswith("---\n") or not sep:
        raise ValueError(f"{path.name}: YAML 머리말 구분자 누락")
    if not body.strip():
        raise ValueError(f"{path.name}: 메모 본문 누락")
    metadata = yaml.safe_load(header)
    if not isinstance(metadata, dict) or {"doc_id", "text"} & metadata.keys():
        raise ValueError(f"{path.name}: 잘못된 메모 메타데이터")
    memo = Memo.model_validate({**metadata, "doc_id": path.name, "text": body.strip()})
    if memo.is_synthetic != path.name.startswith("SYN_"):
        raise ValueError(f"{path.name}: SYN_ 접두사와 is_synthetic 불일치")
    return memo
