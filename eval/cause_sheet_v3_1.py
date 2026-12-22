"""draft_v3.1 Key 원인 판정 시트(HTML 하나). 판정 칸은 비워 두고 AI 의견은 넣지 않는다(docs/draft_v3_1_rules.md 5장).

- 대상: draft_v3_1 결과 중 원인을 쓴 문항. 20문항과 holdout(결과 파일이 있을 때)을 나눠 보인다.
- 문항마다 Key 문장, 인용 구절을 【】로 표시한 원문과 앞뒤 원문, 쪽을 보인다.
- IR 인용은 원본 파일을 읽기만 해서 그 쪽의 추출 텍스트에서 위치를 찾는다. 쪽의 첫 줄(쪽 제목)과,
  인용 앞쪽의 짧은 줄(사업부·섹션 제목 후보, 원문 그대로)도 함께 보인다.
- 출력 eval/tags/cause_review_v3_1.html 은 IR 원문 일부가 들어 있어 Git에 넣지 않는다.

사용: PYTHONPATH="src;." python -m eval.cause_sheet_v3_1 --raw-root <IR 원본이 있는 작업 폴더>
"""

import argparse
import html
import re
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from eval.compare_prompts import ALL_FILES, HOLDOUT_FILES, _wrote_cause
from eval.experiments.ir_materials.extractor import extract_html_press_release, load_manifest
from eval.experiments.ir_materials.pdf_text import extract_pdf_pages
from eval.metrics import RESULTS_DIR, load_results
from fingraph.config import db_params
from fingraph.ingest.ir_chunks import DOC_KIND

VERSION = "draft_v3_1"
SOURCE_DB = "fingraph_v3_1"
OUT = Path("eval/tags/cause_review_v3_1.html")
AROUND = 300  # 인용 앞뒤로 보일 원문 글자 수
HEADING_MAX = 30  # 이 길이 이하의 줄을 섹션 제목 후보로 본다
HEADINGS = 3
_LETTERS = re.compile(r"[가-힣A-Za-z]")
FIELDS = ("원인 맞음(1/0)", "사업부 설명을 전사 원인으로 씀(1/0)", "원문에 없는 원인(1/0)", "메모")


def _compact_pos(body: str, quote: str) -> tuple[int, int] | None:
    """공백을 무시하고 body에서 quote의 [시작, 끝) 위치를 찾는다."""
    target = "".join(quote.split())
    pos = [i for i, ch in enumerate(body) if not ch.isspace()]
    start = "".join(body[i] for i in pos).find(target)
    if not target or start == -1:
        return None
    return pos[start], pos[start + len(target) - 1] + 1


def _marked(body: str, span: tuple[int, int]) -> str:
    a, b = span
    before, quote, after = body[max(0, a - AROUND) : a], body[a:b], body[b : b + AROUND]
    return (
        ("…" if a > AROUND else "")
        + html.escape(before)
        + "<mark>【"
        + html.escape(quote)
        + "】</mark>"
        + html.escape(after)
        + ("…" if b + AROUND < len(body) else "")
    )


def _headings(body: str, a: int) -> list[str]:
    lines = [ln.strip() for ln in body[:a].splitlines() if ln.strip()]
    short = [
        ln
        for ln in lines[:-1]
        if len(ln) <= HEADING_MAX
        and not ln.endswith("다.")
        and not ln.startswith("(단위")
        and len(_LETTERS.findall(ln)) >= 2  # 숫자·단위만 있는 표 줄은 제목이 아니다
    ]
    return short[-HEADINGS:]


class RawPages:
    """IR doc_id → 원본 파일의 쪽별 추출 텍스트(읽기만 하고 한 번씩만 연다)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.rows = {f"IR_{r.stock_code}_{r.quarter}_{DOC_KIND[r.doc_type]}": r for r in load_manifest()}
        self.cache: dict[str, dict[int, str]] = {}

    def page(self, doc_id: str, page: int) -> str | None:
        if doc_id not in self.cache:
            row = self.rows.get(doc_id)
            path = self.root / row.local_file if row and row.local_file else None
            if path is None or not path.exists():
                self.cache[doc_id] = {}
            elif path.suffix.lower() == ".pdf":
                self.cache[doc_id] = {p.page: p.text for p in extract_pdf_pages(path)}
            else:
                _, pages = extract_html_press_release(path.read_text(encoding="utf-8", errors="replace"))
                self.cache[doc_id] = {p.page: p.text for p in pages}
        return self.cache[doc_id].get(page)


def _evidence(conn: psycopg.Connection, raw: RawPages, rec: dict, q: dict) -> str:
    row = conn.execute(
        "SELECT text, doc_name, doc_date, source_type, ir_label, ir_page, ir_quarter FROM chunks"
        " WHERE chunk_id = %s AND doc_id = %s AND doc_date <= %s",
        (q["chunk_id"], q["doc_id"], rec["as_of"]),
    ).fetchone()
    if row is None:
        return f"<p>근거 {html.escape(q['doc_id'])} · chunk {q['chunk_id']}: 원문을 찾지 못함</p>"
    text, name, day, kind, label, page, quarter = row
    meta = f"{q['doc_id']} · chunk {q['chunk_id']} · {name} · {day}"
    if kind != "ir":
        span = _compact_pos(text, q["quote"])
        body = _marked(text, span) if span else html.escape(text) + " (인용 구절을 찾지 못함)"
        return f"<div class='ev'><p class='meta'>{html.escape(meta)} · DART 청크(쪽 없음)</p><pre>{body}</pre></div>"
    meta += f" · IR {label} · {quarter} · p.{page}"
    page_text = raw.page(q["doc_id"], page)
    span = _compact_pos(page_text, q["quote"]) if page_text else None
    if span is None:  # 원본 쪽에서 못 찾으면 적재된 청크 본문을 대신 보인다
        span_c = _compact_pos(text, q["quote"])
        body = _marked(text, span_c) if span_c else html.escape(text)
        return (
            f"<div class='ev'><p class='meta'>{html.escape(meta)}</p>"
            f"<p class='warn'>원본 쪽 텍스트에서 인용을 찾지 못해 적재된 청크 본문을 보인다</p><pre>{body}</pre></div>"
        )
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    title = " / ".join(lines[:2])
    heads = " · ".join(_headings(page_text, span[0])) or "(없음)"
    return (
        f"<div class='ev'><p class='meta'>{html.escape(meta)}</p>"
        f"<p class='sec'>쪽 첫 줄(쪽 제목): {html.escape(title)}<br>"
        f"인용 앞쪽의 짧은 줄(사업부·섹션 제목 후보, 원문 그대로): {html.escape(heads)}</p>"
        f"<pre>{_marked(page_text, span)}</pre></div>"
    )


def _section(conn: psycopg.Connection, raw: RawPages, title: str, recs: dict) -> tuple[str, int]:
    parts, n = [f"<h2>{html.escape(title)}</h2>"], 0
    for qid, rec in sorted(recs.items()):
        out = rec.get("output_json")
        if not out or not _wrote_cause(out["key"]):
            continue
        n += 1
        heading = (rec.get("output_md") or "").splitlines()[0].lstrip("# ").strip()
        sel = rec["retrieval"].get("v3_selection") or {}
        quotes = [q for q in (rec["retrieval"].get("quotes") or []) if q["field"] == "key"]
        cells = "".join(
            f"<label>{html.escape(f)} <input data-q='{qid}' data-f='{html.escape(f)}'></label>" for f in FIELDS
        )
        parts += [
            f"<section><h3>{html.escape(qid)} · {html.escape(heading)} · as_of {rec['as_of']}"
            f" · IR 원인 배정 {sel.get('ir_used', 0)}개</h3>",
            f"<p class='key'><b>Key:</b> {html.escape(out['key'])}</p>",
            *(_evidence(conn, raw, rec, q) for q in quotes),
            "" if quotes else "<p>근거 인용 없음</p>",
            f"<div class='judge'>{cells}</div></section>",
        ]
    if n == 0:
        parts.append("<p>원인을 쓴 문항 없음</p>")
    return "\n".join(parts), n


STYLE = """body{font-family:sans-serif;max-width:1100px;margin:auto;padding:1em;line-height:1.5}
pre{white-space:pre-wrap;background:#f6f6f6;padding:.6em;border:1px solid #ddd}
mark{background:#ffe066}.meta{color:#555;font-size:.9em}.sec{font-size:.9em;color:#234}
.warn{color:#a00}.judge label{display:inline-block;margin:.3em 1em .3em 0}
.judge input{width:5em}.judge label:last-child input{width:24em}section{border-top:2px solid #999;margin-top:1.5em}"""

SCRIPT = """function exportCsv(){const rows=[["문항","항목","값"]];
document.querySelectorAll('.judge input').forEach(i=>rows.push([i.dataset.q,i.dataset.f,i.value]));
const csv=rows.map(r=>r.map(c=>'"'+String(c).replace(/"/g,'""')+'"').join(',')).join('\\n');
const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\\ufeff'+csv],{type:'text/csv'}));
a.download='cause_review_v3_1_판정.csv';a.click();}"""


def build(raw_root: Path) -> tuple[int, int]:
    main = load_results(RESULTS_DIR / f"{ALL_FILES[VERSION]}.jsonl")
    holdout_path = RESULTS_DIR / f"{HOLDOUT_FILES[VERSION]}.jsonl"
    holdout = load_results(holdout_path) if holdout_path.exists() else {}
    raw = RawPages(raw_root)
    with psycopg.connect(**{**db_params(), "dbname": SOURCE_DB}) as conn:
        body_main, n_main = _section(conn, raw, "20문항", main)
        body_hold, n_hold = _section(conn, raw, "holdout (1Q25~3Q25, 정답지 없음)", holdout) if holdout else ("", 0)
    doc = (
        "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'><title>draft_v3.1 Key 원인 판정 시트</title>"
        f"<style>{STYLE}</style><script>{SCRIPT}</script></head><body>"
        "<h1>draft_v3.1 Key 원인 판정 시트</h1>"
        "<p>판정 칸은 비어 있다. 【】는 Key 인용 구절의 원문 위치다."
        " 쪽 제목·섹션 제목 후보는 원문 줄을 그대로 옮긴 것이다."
        " 입력한 값은 저장되지 않으므로 아래 버튼으로 CSV를 내려받는다.</p>"
        "<button onclick='exportCsv()'>판정 CSV 내려받기</button>"
        f"{body_main}{body_hold}</body></html>"
    )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(doc, encoding="utf-8")
    return n_main, n_hold


if __name__ == "__main__":
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-root", type=Path, required=True, help="manifest local_file 기준 폴더(읽기만 함)")
    n_main, n_hold = build(ap.parse_args().raw_root)
    print(f"원인을 쓴 문항: 20문항 {n_main}, holdout {n_hold} → {OUT}")
