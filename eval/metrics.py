"""SPEC 9.3 채점과 사람 판정용 태깅 CSV (docs/eval_io.md 5절).

- 수치 정확도: 실적표 칸(전년동기·직전·당기 값, QoQ·YoY, OPM %p, 순이익 증감)과 핵심 요약 문장의 숫자가
  모두 정답과 맞으면 1. excluded 항목은 채점하지 않는다.
- 2-hop 반영: 정답 경로의 중간·끝 엔티티 이름이 초안에 모두 나오면 자동 후보 1(최종 판정은 사람).
- 출처 일치: 사람이 CSV에 채운다.

사용: PYTHONPATH="src;." python -m eval.metrics make-tags fingraph_bedrock [--force]
"""

import argparse
import csv
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

from fingraph.verify.numbers import extract_numbers

GOLD = Path("data/gold/eval_set.jsonl")
RESULTS_DIR = Path("eval/results")
TAGS_DIR = Path("eval/tags")
MISSING = "미기재"
NOT_APPLICABLE = "해당 없음"
BN = Decimal(10**9)
HALF_BN = Decimal("0.5") * BN  # 정답 정밀도(십억원 반올림)
SYNONYMS = {"흑자전환": "흑전", "적자전환": "적전", "적자지속": "적지", "-": MISSING, "N/A": MISSING, "n/a": MISSING}
TABLE_ROWS = {"매출액": "revenue", "영업이익": "op", "영업이익률 (%)": "opm", "지배순이익": "net"}
TAG_FIELDS = ["id", "error", "number_ok", "number_detail", "hop2", "cited_sources", "source_ok", "note"]
_SOURCE_ID = re.compile(r"\b\d{14}\b|\bSYN_[\w-]+\.md\b")


def load_gold(path: Path = GOLD) -> dict[str, dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return {g["id"]: g for g in map(json.loads, filter(None, lines))}


def load_results(path: Path) -> dict[str, dict[str, Any]]:
    """id별 마지막 줄 (재실행으로 덧붙인 줄이 이긴다)."""
    out: dict[str, dict[str, Any]] = {}
    for line in filter(None, path.read_text(encoding="utf-8").splitlines()):
        rec = json.loads(line)
        out[rec["id"]] = rec
    return out


def _bn(v: int | None) -> str:
    return MISSING if v is None else f"{v:,}"


def _pct(v: float | None) -> str:
    return MISSING if v is None else str(v)


def expected_table(gold: dict[str, Any]) -> dict[str, list[str]]:
    e, ref = gold["expected"], gold["reference"]
    yago, prev = ref["yago"] or {}, ref["prev"] or {}
    table = {
        "revenue": [_bn(yago.get("revenue_bn")), _bn(prev.get("revenue_bn")), _bn(e["revenue_bn"]),
                    e["qoq"]["revenue"], e["yoy"]["revenue"]],
        "op": [_bn(yago.get("op_bn")), _bn(prev.get("op_bn")), _bn(e["op_bn"]), e["qoq"]["op"], e["yoy"]["op"]],
        "opm": [_pct(yago.get("opm_pct")), _pct(prev.get("opm_pct")), _pct(e["opm_pct"]),
                ref["opm_pp"]["qoq"], ref["opm_pp"]["yoy"]],
    }  # fmt: skip
    if "net_ctl_bn" not in gold["excluded"]:
        table["net"] = [_bn(yago.get("net_ctl_bn")), _bn(prev.get("net_ctl_bn")), _bn(e["net_ctl_bn"]),
                        ref["net"]["qoq"], ref["net"]["yoy"]]  # fmt: skip
    return table


def parse_table(md: str) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for line in md.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.lstrip().startswith("|") and cells[0] in TABLE_ROWS:
            rows[TABLE_ROWS[cells[0]]] = cells[1:]
    return rows


def _norm(cell: str) -> str:
    """표기 차이만 없앤다: 공백·쉼표·앞의 +·십억원 단위·동의어."""
    s = cell.replace(" ", "").replace(",", "").removesuffix("십억원")
    s = SYNONYMS.get(s, s)
    return s[1:] if s.startswith("+") else s


def table_mismatches(md: str, gold: dict[str, Any]) -> list[str]:
    actual = parse_table(md)
    out = []
    for row, cells in expected_table(gold).items():
        got = actual.get(row)
        if got is None or len(got) < len(cells):
            out.append(f"표 {row} 행 없음")
            continue
        for i, (w, g) in enumerate(zip(cells, got, strict=False)):
            got_norm = _norm(g)
            if row == "opm" and i < 3:  # 머리에 (%)가 있어 값 칸의 % 표기는 차이가 아니다
                got_norm = got_norm.removesuffix("%")
            if _norm(w) != got_norm:
                out.append(f"표 {row}[{i}] {g!r}≠{w!r}")
    return out


def _allowed(gold: dict[str, Any]) -> dict[str, list[Decimal]]:
    """요약 문장 숫자가 맞을 수 있는 값: 정답·reference의 모든 금액(원)·비율(%)·변화폭(%p)."""
    allowed: dict[str, list[Decimal]] = {"money": [], "pct": [], "pp": []}

    def walk(node: Any, key: str = "") -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, int | float) and key.endswith("_bn"):
            allowed["money"].append(Decimal(node) * BN)
        elif isinstance(node, int | float) and key == "opm_pct":
            allowed["pct"].append(Decimal(str(node)))
        elif isinstance(node, str) and node.endswith("%p"):
            allowed["pp"].append(Decimal(node.removesuffix("%p")))
        elif isinstance(node, str) and node.endswith("%"):
            allowed["pct"].append(Decimal(node.removesuffix("%")))

    walk({"expected": gold["expected"], "reference": gold["reference"]})
    return allowed


def summary_mismatches(md: str, gold: dict[str, Any]) -> list[str]:
    summary = md.split("### 핵심 요약", 1)[-1].split("###", 1)[0] if "### 핵심 요약" in md else ""
    allowed = _allowed(gold)
    out = []
    for n in extract_numbers(summary):
        tol = max(n.tolerance, HALF_BN) if n.kind == "money" else n.tolerance
        if not any(abs(abs(n.value) - abs(v)) <= tol for v in allowed[n.kind]):
            out.append(f"요약 {n.text}")
    return out


def score_numbers(md: str | None, gold: dict[str, Any]) -> tuple[bool, list[str]]:
    if not md:
        return False, ["출력 없음"]
    problems = table_mismatches(md, gold) + summary_mismatches(md, gold)
    return not problems, problems


def hop2_auto(md: str | None, gold: dict[str, Any]) -> str:
    if not gold["expected_2hop"]:
        return NOT_APPLICABLE
    if not md:
        return "0"
    return "1" if any(p[2] in md and p[4] in md for p in gold["expected_2hop"]) else "0"


def tag_rows(results: dict[str, dict[str, Any]], gold: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    rows = []
    for qid, g in gold.items():
        rec = results.get(qid)
        md = rec.get("output_md") if rec else None
        ok, problems = score_numbers(md, g)
        rows.append({
            "id": qid, "error": (rec or {}).get("error") or ("결과 없음" if rec is None else ""),
            "number_ok": "1" if ok else "0", "number_detail": "; ".join(problems), "hop2": hop2_auto(md, g),
            "cited_sources": " ".join(dict.fromkeys(_SOURCE_ID.findall(md or ""))), "source_ok": "", "note": "",
        })  # fmt: skip
    return rows


def make_tags(name: str, force: bool = False) -> Path:
    out = TAGS_DIR / f"{name}.csv"
    if out.exists() and not force:
        raise FileExistsError(f"{out}가 이미 있음(사람 판정이 들어 있을 수 있음). 덮어쓰려면 --force")
    rows = tag_rows(load_results(RESULTS_DIR / f"{name}.jsonl"), load_gold())
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8-sig", newline="") as f:  # Excel에서 한글이 깨지지 않게 BOM
        writer = csv.DictWriter(f, fieldnames=TAG_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make-tags")
    mk.add_argument("name", help="예: fingraph_bedrock")
    mk.add_argument("--force", action="store_true")
    args = ap.parse_args()
    print(make_tags(args.name, args.force))


if __name__ == "__main__":
    main()
