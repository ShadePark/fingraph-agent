"""draft_v3용 IR 청크 계획(순수 함수). 적재는 eval/experiments/ir_materials/load_v3.py가 한다.

규칙(docs/draft_v3_rules.md 1장):
- holdout 행, 원본 파일이 없는 행, 공개일이 날짜가 아닌 행(없음·미확인·빈 값)은 넣지 않는다.
- usability·eval_question_id·eval_as_of는 정답지에서 나온 값이라 판단에 쓰지 않는다(holdout 표시만 본다).
- 같은 문서·페이지·구분(원인/전망)의 항목을 줄바꿈으로 잇고, 최대 글자 수를 넘으면 항목 경계에서 나눈다.
- 항목 앞 글머리표(•, ·, ▪, ➢, - 등과 PDF 기호 글꼴의 U+F000~F0FF)는 지운다.
- draft_v3.2(docs/draft_v3_2_rules.md 2장): IR발표자료 슬라이드 첫 줄이 사업부·섹션 제목이면 ir_section으로 남긴다.
- holdout 표시는 "holdout"으로 시작하는 태그다(holdout, holdout_2024). 태그를 지정했을 때만 그 태그의 행을 넣는다.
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
# ir_section: 회사별 사업부 사전 없이 슬라이드 첫 줄만 본다. 길이 상한, 숫자 없음, 일반 표지·요약 제목이 아닐 것
SECTION_MAX_CHARS = 25
_GENERIC_TITLE = re.compile(
    r"사업\s*부문별\s*(?:실적|매출)|재무\s*실적|경영\s*실적|실적\s*요약|요약\s*(?:재무|손익)|"
    r"목차|Contents|Disclaimer|유의\s*사항|Appendix|별첨|감사합니다",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class IrItem:
    page: int
    label: IrLabel
    text: str
    ir_section: str | None = None  # draft_v3.2: 슬라이드 사업부·섹션 제목(section_title). 없으면 None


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
    ir_section: str | None = None


def section_title(first_line: str, doc_type: str) -> str | None:
    """IR발표자료 슬라이드 첫 줄(원문 그대로)을 사업부·섹션 제목으로 쓸 수 있으면 돌려준다. 아니면 None."""
    title = first_line.strip()
    if doc_type != "IR발표자료" or not title or len(title) > SECTION_MAX_CHARS:
        return None
    if re.search(r"\d", title) or _GENERIC_TITLE.search(title):
        return None
    return title


def holdout_tag(row: dict[str, str]) -> str | None:
    """usability나 eval_question_id가 holdout 태그(holdout, holdout_2024 등)면 그 태그."""
    for key in ("usability", "eval_question_id"):
        value = row.get(key, "").strip()
        if value.startswith(HOLDOUT):
            return value
    return None


def is_holdout(row: dict[str, str]) -> bool:
    return holdout_tag(row) is not None


def skip_reason(row: dict[str, str], include_holdout: bool | str = False) -> str | None:
    """적재하지 않을 이유. 넣을 행이면 None.

    holdout 행은 include_holdout이 그 태그(문자열)일 때만 넣는다. True는 draft_v3.1의 "holdout" 태그다.
    """
    tag = holdout_tag(row)
    wanted = HOLDOUT if include_holdout is True else include_holdout
    if tag is not None and tag != wanted:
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
    row: dict[str, str], items: Iterable[IrItem], max_chars: int = MAX_CHUNK_CHARS, include_holdout: bool | str = False
) -> list[IrChunk]:
    """한 문서의 원인·전망 항목을 (페이지, 구분)별 청크로 묶는다. 넣지 않을 행이면 ValueError."""
    if reason := skip_reason(row, include_holdout):
        raise ValueError(f"적재 대상이 아님: {reason}")
    published = date.fromisoformat(row["published_date"].strip())
    doc_id = f"IR_{row['stock_code']}_{row['quarter']}_{DOC_KIND[row['doc_type']]}"
    groups: dict[tuple[int, str], list[str]] = {}
    sections: dict[int, str | None] = {}  # 한 쪽의 항목은 모두 같은 슬라이드 첫 줄에서 나온다
    for item in items:
        text = _BULLET.sub("", item.text.strip()).strip()
        if text:
            groups.setdefault((item.page, item.label), []).append(text)
            sections.setdefault(item.page, item.ir_section)

    chunks = []
    for (page, label), texts in sorted(groups.items()):
        buf: list[str] = []
        for text in texts:
            if buf and len("\n".join([*buf, text])) > max_chars:
                chunks.append(_chunk(row, doc_id, published, page, label, buf, sections[page]))
                buf = []
            buf.append(text)
        if buf:
            chunks.append(_chunk(row, doc_id, published, page, label, buf, sections[page]))
    return chunks


def _chunk(
    row: dict[str, str], doc_id: str, published: date, page: int, label: str, texts: list[str], section: str | None
) -> IrChunk:
    return IrChunk(
        doc_id=doc_id, doc_name=f"{row['title']} p.{page}", doc_date=published, stock_code=row["stock_code"],
        quarter=row["quarter"], page=page, label=label, doc_type=row["doc_type"], text="\n".join(texts),
        ir_section=section,
    )  # fmt: skip
