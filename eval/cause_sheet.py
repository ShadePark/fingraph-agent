"""Key 원인 판정 시트(v1·v2·v3 나란히). 판정 칸은 비워 둔다(docs/draft_v3_rules.md 4장).

출력(Git 미포함, IR 원문 일부가 들어 있음):
- eval/tags/cause_review_v1_v2_v3.md: 문항마다 세 버전의 Key 문장과 근거 원문(as_of 이하 청크)을 나란히
- eval/tags/cause_review_v1_v2_v3.csv: (문항, 버전) 한 행. cause_ok·fabricated·note는 빈칸

사용: PYTHONPATH="src;." python -m eval.cause_sheet
"""

import csv
import re

import psycopg
from dotenv import load_dotenv

from eval.compare_prompts import FILES
from eval.metrics import RESULTS_DIR, TAGS_DIR, load_gold, load_results
from fingraph.config import db_params

MAX_SOURCE_CHARS = 600
# 원문은 모두 fingraph_v3에서 읽는다. IR이 아닌 청크는 운영 DB 복사본이라 같고, IR 메타 열은 이 DB에만 있다.
SOURCE_DB = "fingraph_v3"


def _compact(text: str) -> str:
    return "".join(text.split())


def _chunks(conn: psycopg.Connection, ids: list[tuple[int, str]], as_of: str) -> dict[tuple[int, str], tuple]:
    out = {}
    for cid, doc in ids:
        row = conn.execute(
            "SELECT text, doc_name, doc_date, source_type, ir_label, ir_page FROM chunks"
            " WHERE chunk_id = %s AND doc_id = %s AND doc_date <= %s", (cid, doc, as_of),
        ).fetchone()  # fmt: skip
        if row:
            out[(cid, doc)] = row
    return out


def _mark(body: str, quote: str) -> str:
    """원문 안의 인용 구절을 【】로 표시한다(공백 차이는 무시하고 위치를 찾는다)."""
    target = _compact(quote)
    pos = [i for i, ch in enumerate(body) if not ch.isspace()]
    start = "".join(body[i] for i in pos).find(target)
    if start == -1:
        return body[:MAX_SOURCE_CHARS] + " (인용 구절을 찾지 못함)"
    a, b = pos[start], pos[start + len(target) - 1] + 1
    return (body[:a] + "【" + body[a:b] + "】" + body[b:])[: MAX_SOURCE_CHARS + 2]


def _one(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def build() -> None:
    gold = load_gold()
    results = {v: load_results(RESULTS_DIR / f"{f}.jsonl") for v, f in FILES.items()}
    conn = psycopg.connect(**{**db_params(), "dbname": SOURCE_DB})
    md = [
        "# Key 원인 판정 시트 (v1·v2·v3)",
        "",
        "판정 칸은 비어 있다. CSV `cause_ok`(1: 원문이 그 분기 실적의 원인을 말함, 0: 아님,",
        "해당 없음: 원인을 쓰지 않음), `fabricated`(1: 원문에 없는 원인을 지어냄, 0: 아님)를 채운다.",
        "【】는 v3·v2 인용 구절의 원문 위치다.",
        "",
    ]
    rows = []
    try:
        for qid, g in gold.items():
            v3 = results["draft_v3"][qid]
            sel = v3["retrieval"].get("v3_selection") or {}
            md += [f"## {qid} · {g['stock_code']} {g['q']}Q{g['fy'] % 100:02d} · as_of {g['as_of']} · "
                   f"IR 원인 배정 {sel.get('ir_used', 0)}개", ""]  # fmt: skip
            for version in FILES:
                rec = results[version][qid]
                key = rec["output_json"]["key"]
                md.append(f"**{version} Key:** {_one(key)}")
                quotes = [q for q in (rec["retrieval"].get("quotes") or []) if q["field"] == "key"]
                if quotes:
                    found = _chunks(conn, [(q["chunk_id"], q["doc_id"]) for q in quotes], rec["as_of"])
                    for q in quotes:
                        row = found.get((q["chunk_id"], q["doc_id"]))
                        if row is None:
                            md.append(f"- 근거 {q['doc_id']} · chunk {q['chunk_id']}: 원문을 찾지 못함")
                            continue
                        text, name, day, kind, label, page = row
                        tag = f"IR {label} p.{page}" if kind == "ir" else kind
                        md.append(f"- 근거 {q['doc_id']} · chunk {q['chunk_id']} · {name} · {day} · {tag}  \n"
                                  f"  > {_one(_mark(text, q['quote']))}")  # fmt: skip
                elif version == "draft_v1" and rec["output_json"]["key_source_ids"]:
                    ids = rec["output_json"]["key_source_ids"]
                    pairs = [(c["chunk_id"], c["doc_id"]) for c in rec["retrieval"]["chunks"] if c["doc_id"] in ids]
                    for (cid, doc), row in _chunks(conn, pairs, rec["as_of"]).items():
                        md.append(f"- 근거(문서 단위) {doc} · chunk {cid} · {row[1]} · {row[2]}  \n"
                                  f"  > {_one(row[0])[:MAX_SOURCE_CHARS]}")  # fmt: skip
                else:
                    md.append("- 근거: (인용 없음)")
                removed = [a for a in (rec["verifier_report"].get("attempt_errors") or [])
                           if a["removed"] and a["field"] == "key"]  # fmt: skip
                for a in removed:
                    sentence = _one(a["sentence"] or "(문장 없음)")
                    md.append(f"- 제외된 Key 후보(시도 {a['attempt']}): {sentence} — {a['detail']}")
                rows.append(
                    {"id": qid, "version": version, "key": _one(key), "cause_ok": "", "fabricated": "", "note": ""}
                )
                md.append("")
            md += ["---", ""]
    finally:
        conn.close()
    TAGS_DIR.mkdir(parents=True, exist_ok=True)
    (TAGS_DIR / "cause_review_v1_v2_v3.md").write_text("\n".join(md), encoding="utf-8")
    with (TAGS_DIR / "cause_review_v1_v2_v3.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    load_dotenv()
    build()
