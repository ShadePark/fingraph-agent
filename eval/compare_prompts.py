"""draft_v1·v2·v3 비교(docs/draft_v3_rules.md 4장). 저장된 결과와 DB 원문만 읽는다(LLM 호출 없음).

- 문항 구분: draft_v3에서 IR 원인 청크가 실제로 배정된 문항(retrieval.v3_selection.ir_used > 0)과 아닌 문항.
  같은 구분을 v1·v2에도 적용한다.
- 인용이 원문에 있는 문항: 저장된 인용(quotes)이 하나 이상 있고 모두 해당 청크 원문(doc_date <= as_of)의
  연속 구절(공백 무시)인 문항. v1은 인용을 저장하지 않아 해당 없음.
- 원인을 쓴 문항: Key가 "공시에서 원인 확인 불가"(v2·v3)나 "자료에서 확인되지 않음"으로 시작하지 않는 문항.

draft_v3.1(docs/draft_v3_1_rules.md 5장): --versions로 비교할 버전을, --group-by로 문항 구분 기준 버전을 고른다.
--holdout은 holdout 결과(정답지 없음)를 따로 집계한다. 수치 정확도는 정답지가 없어 "미측정"이다.
draft_v3.2(docs/draft_v3_2_rules.md 5장): --holdout-tag holdout_2024로 draft_v3_2의 2024 holdout 결과를 집계한다.

사용: PYTHONPATH="src;." python -m eval.compare_prompts
      PYTHONPATH="src;." python -m eval.compare_prompts --versions draft_v2,draft_v3,draft_v3_1 --group-by draft_v3_1
      PYTHONPATH="src;." python -m eval.compare_prompts --holdout
      PYTHONPATH="src;." python -m eval.compare_prompts --versions draft_v2,draft_v3,draft_v3_1,draft_v3_2 \
          --group-by draft_v3_2
      PYTHONPATH="src;." python -m eval.compare_prompts --holdout-tag holdout_2024
"""

import argparse

import psycopg
from dotenv import load_dotenv

from eval.metrics import RESULTS_DIR, load_gold, load_results, score_numbers
from fingraph.config import db_params
from fingraph.verify.quotes import NO_CAUSE

FILES = {
    "draft_v1": "fingraph_bedrock",
    "draft_v2": "fingraph_bedrock_draft_v2",
    "draft_v3": "fingraph_bedrock_draft_v3",
}  # eval/cause_sheet.py(v1·v2·v3 판정 시트)가 쓰는 목록. 그대로 둔다
ALL_FILES = {**FILES, "draft_v3_1": "fingraph_bedrock_draft_v3_1", "draft_v3_2": "fingraph_bedrock_draft_v3_2"}
HOLDOUT_FILES = {"draft_v3_1": "fingraph_bedrock_draft_v3_1_holdout"}
HOLDOUT_SETS = {  # 태그 → (버전 → 결과 파일, 문항 구분 기준 버전)
    "holdout": (HOLDOUT_FILES, "draft_v3_1"),
    "holdout_2024": ({"draft_v3_2": "fingraph_bedrock_draft_v3_2_holdout2024"}, "draft_v3_2"),
}
DBS = {"draft_v1": "fingraph", "draft_v2": "fingraph", "draft_v3": "fingraph_v3", "draft_v3_1": "fingraph_v3_1",
       "draft_v3_2": "fingraph_v3_2"}  # fmt: skip
NO_CAUSE_V1 = "자료에서 확인되지 않음"


def _compact(text: str) -> str:
    return "".join(text.split())


def _quotes_in_source(conn: psycopg.Connection, rec: dict) -> bool | None:
    quotes = rec["retrieval"].get("quotes")
    if not quotes:
        return None
    for q in quotes:
        row = conn.execute("SELECT text FROM chunks WHERE chunk_id = %s AND doc_id = %s AND doc_date <= %s",
                           (q["chunk_id"], q["doc_id"], rec["as_of"])).fetchone()  # fmt: skip
        if row is None or _compact(q["quote"]) not in _compact(row[0]):
            return False
    return True


def _wrote_cause(key: str) -> bool:
    return not (key.strip() == NO_CAUSE or key.strip().startswith(NO_CAUSE_V1))


def collect(files: dict[str, str] = FILES, group_by: str = "draft_v3", gold: dict | None = None) -> tuple[dict, dict]:
    """files: 버전 → 결과 파일 이름. gold가 None이면 정답지(20문항)를 읽고, 빈 dict면 수치 정확도를 재지 않는다."""
    gold = load_gold() if gold is None else gold
    results = {v: load_results(RESULTS_DIR / f"{f}.jsonl") for v, f in files.items()}
    ir_ids = {q for q, r in results[group_by].items() if (r["retrieval"].get("v3_selection") or {}).get("ir_used")}
    rows = {}
    for version, recs in results.items():
        with psycopg.connect(**{**db_params(), "dbname": DBS[version]}) as conn:
            for qid, rec in recs.items():
                out = rec["output_json"]
                rows[(version, qid)] = {
                    "number_ok": score_numbers(rec["output_md"], gold[qid])[0] if gold else None,
                    "cause": _wrote_cause(out["key"]),
                    "no_cause": out["key"].strip() == NO_CAUSE,
                    "quotes_ok": None if version == "draft_v1" else _quotes_in_source(conn, rec),
                    "context": len(out["context"]),
                }
    qids = sorted(gold or results[group_by])
    return rows, {"ir": sorted(ir_ids), "no_ir": [q for q in qids if q not in ir_ids], "versions": list(files)}


def table(rows: dict, groups: dict) -> str:
    head = ("| 문항 구분 | 프롬프트 | 수치 정확도 | 원인을 쓴 문항 | 인용이 원문에 있는 문항 (인용 있는 문항 중) "
            "| \"원인 확인 불가\" | 맥락 문장 |\n|---|---|---:|---:|---:|---:|---:|")  # fmt: skip
    lines = [head]
    for name, ids in (("IR 원인 배정", groups["ir"]), ("IR 없음", groups["no_ir"])):
        for version in groups["versions"]:
            rs = [rows[(version, q)] for q in ids]
            n = len(rs)
            with_quotes = [r for r in rs if r["quotes_ok"] is not None]
            quote_cell = (
                "해당 없음"
                if version == "draft_v1"
                else f"{sum(r['quotes_ok'] for r in with_quotes)}/{len(with_quotes)}"
            )
            cause = sum(r["cause"] for r in rs)
            measured = [r["number_ok"] for r in rs if r["number_ok"] is not None]
            number = f"{sum(measured)}/{n}" if len(measured) == n else "미측정"
            lines.append(
                f"| {name} ({n}) | {version} | {number} | {cause}/{n} "
                f"| {quote_cell} | {sum(r['no_cause'] for r in rs)}/{n} | {sum(r['context'] for r in rs)} |"
            )
    return "\n".join(lines)


if __name__ == "__main__":
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--versions", default=",".join(FILES), help="비교할 버전(쉼표 구분)")
    ap.add_argument("--group-by", default="draft_v3", help="IR 원인 배정 문항을 정하는 버전")
    ap.add_argument("--holdout", action="store_true", help="draft_v3_1 holdout 결과(정답지 없음)")
    ap.add_argument("--holdout-tag", choices=HOLDOUT_SETS, help="태그별 holdout 결과(정답지 없음)")
    args = ap.parse_args()
    tag = args.holdout_tag or ("holdout" if args.holdout else None)
    if tag:
        files, group_by = HOLDOUT_SETS[tag]
        rows, groups = collect(files, group_by, gold={})
    else:
        rows, groups = collect({v: ALL_FILES[v] for v in args.versions.split(",")}, args.group_by)
    print("IR 원인 배정 문항:", ", ".join(groups["ir"]) or "(없음)")
    print(table(rows, groups))
