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

# agent.nodes.MAX_CHUNK_CHARS와 일치해야 한다 (test_prelim_profit_survives_prompt_limit).
TARGET_CHARS = 600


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
    """주입 상한을 제목·단위·열 머리글과 함께 적용한다. 표의 숫자 행은 통째로 옮긴다."""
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
                lines = []
                if tag in {"tr", "header"}:
                    remaining = TARGET_CHARS - len(line)
                    for part in (unit, title, *headers):
                        if part and part != line and len(part) + 1 <= remaining:
                            lines.append(part)
                            remaining -= len(part) + 1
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
    first = chunks[0]
    if any(c.doc_date != first.doc_date for c in chunks):
        raise ValueError("한 문서에 접수일이 여러 개입니다")
    vectors = embed([c.text for c in chunks])
    rows = [dict(c.model_dump(), vector=json.dumps(v, allow_nan=False)) for c, v in zip(chunks, vectors, strict=True)]
    with conn.transaction(), conn.cursor() as cur:
        key = (first.source_type, first.doc_id, first.doc_date)
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (first.doc_id,))
        existing = cur.execute(
            """SELECT chunk_id, doc_name, corp_code, text, is_synthetic
               FROM chunks WHERE source_type = %s AND doc_id = %s AND doc_date = %s
               ORDER BY chunk_id FOR UPDATE""",
            key,
        ).fetchall()
        if existing:
            if [r[1:] for r in existing] == [(c.doc_name, c.corp_code, c.text, c.is_synthetic) for c in chunks]:
                cur.executemany(
                    "UPDATE chunks SET embedding = %s::vector WHERE chunk_id = %s",
                    [(new["vector"], old[0]) for new, old in zip(rows, existing, strict=True)],
                )
                return len(rows)
            referenced = cur.execute(
                """SELECT 1 FROM drafts d
                   CROSS JOIN LATERAL jsonb_array_elements(d.retrieval->'chunks') AS item
                   WHERE item->>'chunk_id' = ANY(%s) LIMIT 1""",
                ([str(r[0]) for r in existing],),
            ).fetchone()
            if referenced:
                raise ValueError(f"{first.doc_id}: 초안에서 참조한 청크는 교체할 수 없습니다")
            cur.execute("DELETE FROM chunks WHERE source_type = %s AND doc_id = %s AND doc_date = %s", key)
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
        try:
            chunks = dart_chunks(receipt, name, filed, corp_code, client.document_html(receipt))
            count += replace_chunks(conn, chunks, embed)
        except Exception as e:  # 문서마다 따로 커밋되므로 어디서 멈췄는지 남기고 그대로 올린다
            raise RuntimeError(
                f"{receipt}: 청크 적재 실패({type(e).__name__}: {e}). "
                f"앞 문서 {count}개 청크는 커밋됨, 같은 명령으로 재실행"
            ) from e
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
