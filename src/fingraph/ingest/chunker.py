"""공시 원문과 탐방 메모를 문서별로 교체한다. 월초 잠정실적도 disclosures에서 읽는다."""

import json
import re
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from textwrap import wrap
from typing import Literal

import psycopg
from pydantic import BaseModel, ConfigDict

from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.ingest.dart_client import DartClient
from fingraph.ingest.memos import Memo, load_memo

# 표의 문맥(제목·단위·열 이름)을 별도로 덧붙일 수 있는 본문 목표 길이.
TARGET_CHARS = 1200


class NewChunk(BaseModel):
    """DB가 chunk_id를 부여하기 전의 입력 행."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    doc_id: str
    source_type: Literal["dart", "memo", "concall"]
    doc_name: str
    doc_date: date
    corp_code: str | None
    text: str
    is_synthetic: bool


class _Body(HTMLParser):
    """잠정 HTML과 정기보고서 XML에서 행·문단을 구분하고 표 단위와 열 제목을 보존한다."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.rows = []
        self.skip = False
        self.in_row = False
        self.header = False

    def flush(self, tag: str):
        text = " ".join("".join(self.parts).split()).strip(" |")
        if text:
            self.rows.append((tag, text))
        self.parts.clear()

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "head"}:
            self.skip = True
        elif tag == "tr":
            self.flush("p")
            self.in_row = True
        elif tag == "thead":
            self.header = True
        elif tag == "br":
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "head"}:
            self.skip = False
        elif tag == "thead":
            self.header = False
        elif tag == "tr":
            self.flush("header" if self.header else "tr")
            self.in_row = False
        elif tag in {"td", "th", "te"}:
            self.parts.append(" | ")
        elif tag in {"title", "p", "div", "table"}:
            if self.in_row:
                self.parts.append(" ")
            else:
                self.flush(tag)

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def _split(rows: list[tuple[str, str]]) -> list[str]:
    result, lines, headers = [], [], []
    title = unit = ""
    for tag, text in rows:
        if tag == "title":
            title, unit, headers = text, "", []
        if re.search(r"단위\s*[:：]", text):
            unit, headers = text, []
        if tag == "header":
            headers.append(text)
        elif tag != "tr":
            headers = []
        for line in [text] if len(text) <= TARGET_CHARS else wrap(text, TARGET_CHARS, break_on_hyphens=False):
            if lines and (tag == "title" or sum(len(s) + 1 for s in lines) + len(line) > TARGET_CHARS):
                result.append("\n".join(lines))
                lines = [s for s in (title, unit, *headers) if s and s != line] if tag in {"tr", "header"} else []
            lines.append(line)
    if lines:
        result.append("\n".join(lines))
    return result


def dart_chunks(receipt: str, name: str, filed: date, corp_code: str, html: str) -> list[NewChunk]:
    parser = _Body()
    parser.feed(html)
    parser.close()
    parser.flush("p")
    texts = _split(parser.rows)
    if not texts:
        raise ValueError(f"{receipt}: 공시 본문 없음")
    return [
        NewChunk(
            doc_id=receipt,
            source_type="dart",
            doc_name=name,
            doc_date=filed,
            corp_code=corp_code,
            text=text,
            is_synthetic=False,
        )
        for text in texts
    ]


def memo_chunks(memo: Memo, corp_code: str) -> list[NewChunk]:
    texts = _split([("p", line) for line in memo.text.splitlines()])
    return [
        NewChunk(
            doc_id=memo.doc_id,
            source_type="memo",
            doc_name=memo.doc_name,
            doc_date=memo.doc_date,
            corp_code=corp_code,
            text=text,
            is_synthetic=memo.is_synthetic,
        )
        for text in texts
    ]


def replace_chunks(conn: psycopg.Connection, chunks: list[NewChunk], embed: OllamaEmbedder) -> int:
    if not chunks or any((c.doc_id, c.source_type) != (chunks[0].doc_id, chunks[0].source_type) for c in chunks):
        raise ValueError("교체할 문서 한 건이 필요합니다")
    vectors = embed([c.text for c in chunks])
    rows = [dict(c.model_dump(), vector=json.dumps(v, allow_nan=False)) for c, v in zip(chunks, vectors, strict=True)]
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "DELETE FROM chunks WHERE source_type = %s AND doc_id = %s", (chunks[0].source_type, chunks[0].doc_id)
        )
        cur.executemany(
            """
            INSERT INTO chunks (doc_id,source_type,doc_name,doc_date,corp_code,text,is_synthetic,embedding)
            VALUES (%(doc_id)s,%(source_type)s,%(doc_name)s,%(doc_date)s,%(corp_code)s,%(text)s,
                    %(is_synthetic)s,%(vector)s::vector)
        """,
            rows,
        )
    return len(rows)


def ingest_disclosures(conn: psycopg.Connection, client: DartClient, embed: OllamaEmbedder, as_of: date) -> int:
    rows = conn.execute(
        """
        SELECT rcept_no, report_nm, rcept_dt, corp_code
        FROM disclosures WHERE rcept_dt <= %s ORDER BY rcept_dt, rcept_no
    """,
        (as_of,),
    ).fetchall()
    count = 0
    for receipt, name, filed, corp_code in rows:
        chunks = dart_chunks(receipt, name, filed, corp_code, client.document_html(receipt))
        count += replace_chunks(conn, chunks, embed)
    return count


def ingest_memos(
    conn: psycopg.Connection, embed: OllamaEmbedder, as_of: date, folder: Path = Path("data/memos")
) -> int:
    count = 0
    for path in sorted(folder.glob("*.md")):
        memo = load_memo(path)
        if memo.doc_date > as_of:
            continue
        company = conn.execute("SELECT corp_code FROM companies WHERE stock_code = %s", (memo.stock_code,)).fetchone()
        if not company:
            raise ValueError(f"{memo.doc_id}: 종목코드 미등록")
        count += replace_chunks(conn, memo_chunks(memo, company[0]), embed)
    return count
