"""draft_v3용 IR 청크 계획(순수 함수). 적재는 eval/experiments/ir_materials/load_v3.py가 한다.

규칙(docs/draft_v3_rules.md 1장):
- holdout 행, 원본 파일이 없는 행, 공개일이 날짜가 아닌 행(없음·미확인·빈 값)은 넣지 않는다.
- usability·eval_question_id·eval_as_of는 정답지에서 나온 값이라 판단에 쓰지 않는다(holdout 표시만 본다).
- 같은 문서·페이지·구분(원인/전망)의 항목을 줄바꿈으로 잇고, 최대 글자 수를 넘으면 항목 경계에서 나눈다.
- 항목 앞 글머리표(•, ·, ▪, ➢, - 등과 PDF 기호 글꼴의 U+F000~F0FF)는 지운다.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal

IrLabel = Literal["원인", "전망"]
MAX_CHUNK_CHARS = 600  # 프롬프트에서 청크를 자르는 길이(agent.nodes.MAX_CHUNK_CHARS)와 같게 둔다
HOLDOUT = "holdout"
DOC_KIND = {"IR발표자료": "deck", "보도자료": "press"}
# 항목 앞 글머리표. Key 앞에 붙는 "회사 설명에 따르면"과 섞이지 않게 지운다.
# PDF 기호 글꼴(Wingdings 등)의 글머리표는 사용자 정의 영역 U+F000~F0FF로 추출된다(예: U+F0D8 화살표).
_BULLET = re.compile(r"^[•·▪▫■□●○◆◇▶▷►➢➤✓\-\uf000-\uf0ff]+\s*")


@dataclass(frozen=True)
class IrItem:
    page: int
    label: IrLabel
    text: str


@dataclass(frozen=True)
class IrChunk:
    doc_id: str
    doc_name: str
    doc_date: date  # 공개일. 검색에서 doc_date <= as_of로 차단한다
    stock_code: str
    quarter: str
    page: int
    label: IrLabel
    doc_type: str
    text: str


def is_holdout(row: dict[str, str]) -> bool:
    return HOLDOUT in (row.get("usability", "").strip(), row.get("eval_question_id", "").strip())


def skip_reason(row: dict[str, str], include_holdout: bool = False) -> str | None:
    """적재하지 않을 이유. 넣을 행이면 None. holdout은 include_holdout일 때만 넣는다(규칙 고정 뒤 1회)."""
    if is_holdout(row) and not include_holdout:
        return "holdout"
    if not row.get("local_file", "").strip():
        return "원본 파일 없음"
    try:
        date.fromisoformat(row.get("published_date", "").strip())
    except ValueError:
        return "공개일 미확인"
    if row.get("doc_type") not in DOC_KIND:
        return "문서 종류 미지원"
    return None


def plan_chunks(
    row: dict[str, str], items: Iterable[IrItem], max_chars: int = MAX_CHUNK_CHARS, include_holdout: bool = False
) -> list[IrChunk]:
    """한 문서의 원인·전망 항목을 (페이지, 구분)별 청크로 묶는다. 넣지 않을 행이면 ValueError."""
    if reason := skip_reason(row, include_holdout):
        raise ValueError(f"적재 대상이 아님: {reason}")
    published = date.fromisoformat(row["published_date"].strip())
    doc_id = f"IR_{row['stock_code']}_{row['quarter']}_{DOC_KIND[row['doc_type']]}"
    groups: dict[tuple[int, str], list[str]] = {}
    for item in items:
        text = _BULLET.sub("", item.text.strip()).strip()
        if text:
            groups.setdefault((item.page, item.label), []).append(text)

    chunks = []
    for (page, label), texts in sorted(groups.items()):
        buf: list[str] = []
        for text in texts:
            if buf and len("\n".join([*buf, text])) > max_chars:
                chunks.append(_chunk(row, doc_id, published, page, label, buf))
                buf = []
            buf.append(text)
        if buf:
            chunks.append(_chunk(row, doc_id, published, page, label, buf))
    return chunks


def _chunk(row: dict[str, str], doc_id: str, published: date, page: int, label: str, texts: list[str]) -> IrChunk:
    return IrChunk(
        doc_id=doc_id, doc_name=f"{row['title']} p.{page}", doc_date=published, stock_code=row["stock_code"],
        quarter=row["quarter"], page=page, label=label, doc_type=row["doc_type"], text="\n".join(texts),
    )  # fmt: skip
