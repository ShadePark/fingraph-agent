"""draft_v3.2 Key 원인 판정 시트(HTML 하나). 판정 칸은 비워 두고 AI 의견은 넣지 않는다(docs/draft_v3_2_rules.md 5장).

- 대상: draft_v3_2 결과 중 원인을 쓴 문항. 20문항과 holdout_2024(결과 파일이 있을 때)를 나눠 보인다.
- 문항마다 보이는 것: Key 문장(코드가 붙인 "회사 설명(…)에 따르면" 포함), 인용 구절을 【】로 표시한 원문과 앞뒤 원문,
  쪽, 쪽 첫 줄과 섹션 제목 후보(eval/cause_sheet_v3_1.py와 같음), 청크에 저장된 ir_section.
- IR 원본은 --raw-root(여러 번 가능, 앞의 폴더부터 찾음)에서 읽기만 한다.
- 출력 eval/tags/cause_review_v3_2.html 은 IR 원문 일부가 들어 있어 Git에 넣지 않는다.

사용: PYTHONPATH="src;." python -m eval.cause_sheet_v3_2 --raw-root <IR 작업 폴더> --raw-root <이 저장소>
"""

import argparse
import html
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from eval.cause_sheet_v3_1 import FIELDS, SCRIPT, STYLE, RawPages, _evidence
from eval.compare_prompts import ALL_FILES, HOLDOUT_SETS, _wrote_cause
from eval.metrics import RESULTS_DIR, load_results
from fingraph.config import db_params

VERSION = "draft_v3_2"
SOURCE_DB = "fingraph_v3_2"
HOLDOUT_TAG = "holdout_2024"
OUT = Path("eval/tags/cause_review_v3_2.html")


class MultiRootPages(RawPages):
    """RawPages와 같되 manifest local_file이 있는 첫 원본 폴더에서 읽는다."""

    def __init__(self, roots: list[Path]) -> None:
        super().__init__(roots[0])
        self.roots = roots

    def page(self, doc_id: str, page: int) -> str | None:
        row = self.rows.get(doc_id)
        if doc_id not in self.cache and row and row.local_file:
            self.root = next((r for r in self.roots if (r / row.local_file).exists()), self.roots[0])
        return super().page(doc_id, page)


def _section_line(conn: psycopg.Connection, q: dict) -> str:
    row = conn.execute(
        "SELECT source_type, ir_section FROM chunks WHERE chunk_id = %s AND doc_id = %s", (q["chunk_id"], q["doc_id"])
    ).fetchone()
    if row is None or row[0] != "ir":
        return ""
    return f"<p class='sec'>청크의 ir_section(Key 접두 괄호): {html.escape(row[1] or '(없음)')}</p>"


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
            *(_section_line(conn, q) + _evidence(conn, raw, rec, q) for q in quotes),
            "" if quotes else "<p>근거 인용 없음</p>",
            f"<div class='judge'>{cells}</div></section>",
        ]
    if n == 0:
        parts.append("<p>원인을 쓴 문항 없음</p>")
    return "\n".join(parts), n


def build(roots: list[Path]) -> tuple[int, int]:
    main = load_results(RESULTS_DIR / f"{ALL_FILES[VERSION]}.jsonl")
    holdout_path = RESULTS_DIR / f"{HOLDOUT_SETS[HOLDOUT_TAG][0][VERSION]}.jsonl"
    holdout = load_results(holdout_path) if holdout_path.exists() else {}
    raw = MultiRootPages(roots)
    with psycopg.connect(**{**db_params(), "dbname": SOURCE_DB}) as conn:
        body_main, n_main = _section(conn, raw, "20문항", main)
        hold_title = "holdout_2024 (3Q24·4Q24, 정답지 없음)"
        body_hold, n_hold = _section(conn, raw, hold_title, holdout) if holdout else ("", 0)
    doc = (
        "<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'><title>draft_v3.2 Key 원인 판정 시트</title>"
        f"<style>{STYLE}</style><script>{SCRIPT.replace('v3_1', 'v3_2')}</script></head><body>"
        "<h1>draft_v3.2 Key 원인 판정 시트</h1>"
        "<p>판정 칸은 비어 있다. 【】는 Key 인용 구절의 원문 위치다."
        " 쪽 제목·섹션 제목 후보는 원문 줄을 그대로 옮긴 것이다. Key 앞 괄호는 청크의 ir_section을 코드가 붙인 것이다."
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
    ap.add_argument("--raw-root", type=Path, action="append", required=True, help="manifest local_file 기준 폴더")
    n_main, n_hold = build(ap.parse_args().raw_root)
    print(f"원인을 쓴 문항: 20문항 {n_main}, holdout_2024 {n_hold} → {OUT}")
