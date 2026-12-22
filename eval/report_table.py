"""SPEC 9.3 2×2 결과표 (PDF에 붙일 마크다운). 결과·판정이 없는 칸은 "미측정".

입력: eval/results/{pipeline}_{model}.jsonl, eval/tags/{pipeline}_{model}.csv, data/gold/eval_set.jsonl
사용: PYTHONPATH="src;." python -m eval.report_table
"""

import csv
from pathlib import Path
from typing import Any

from eval.metrics import GOLD, NOT_APPLICABLE, RESULTS_DIR, TAGS_DIR, load_gold, load_results

COMBOS = [
    ("baseline", "bedrock", "Baseline + Claude"),
    ("baseline", "qwen", "Baseline + Qwen2.5 7B"),
    ("fingraph", "bedrock", "FinGraph + Claude"),
    ("fingraph", "qwen", "FinGraph + Qwen2.5 7B"),
]
NOT_MEASURED = "미측정"
# 평가 스모크로 프롬프트·Verifier를 고칠 때 쓴 문항(docs/eval_io.md 7절). 같은 답을 보고 고쳤으므로 따로 뺀 점수도 낸다.
TUNING_IDS = frozenset({"Q06", "Q20"})
TUNING_NOTE = "주: Q06·Q20은 프롬프트·Verifier 튜닝(평가 스모크)에 쓴 문항이다. 두 문항을 뺀 N={n} 표를 함께 싣는다."
HEADER = "| 조합 (N={n}) | 수치 정확도 | 2-hop 반영 | 출처 일치 | Verifier 탐지/보정 |\n| --- | --- | --- | --- | --- |"


def _count(tags: list[dict[str, str]], column: str, denominator: int) -> str:
    if denominator == 0:  # 예: 튜닝 문항을 빼자 2-hop 정답이 있는 문항이 없음
        return NOT_APPLICABLE
    values = [t[column].strip() for t in tags if t[column].strip() != NOT_APPLICABLE]
    if not values or len(values) < denominator:
        judged = len([v for v in values if v])
        return NOT_MEASURED if judged == 0 else f"{NOT_MEASURED} (판정 {judged}/{denominator})"
    if any(not v for v in values):
        return f"{NOT_MEASURED} (판정 {len([v for v in values if v])}/{denominator})"
    return f"{sum(v == '1' for v in values)}/{denominator}"


def _source_cell(tags: list[dict[str, str]], n: int) -> str:
    """LLM이 고른 출처가 없는 문항(source_ok "해당 없음")은 분모에서 빼고 개수를 따로 보인다(2026-12-22 사용자 기준)"""
    n_na = sum(t["source_ok"].strip() == NOT_APPLICABLE for t in tags)
    cell = _count(tags, "source_ok", n - n_na)
    if not n_na:
        return cell
    note = f"{NOT_APPLICABLE} {n_na}"
    return f"{cell[:-1]}, {note})" if cell.endswith(")") else f"{cell} ({note})"


def _verifier(pipeline: str, results: dict[str, dict[str, Any]] | None, n: int) -> str:
    if pipeline == "baseline":
        return NOT_APPLICABLE
    if not results:
        return NOT_MEASURED
    reports = [r["verifier_report"] for r in results.values() if r.get("verifier_report")]
    cell = f"탐지 {sum(r['detected'] for r in reports)} / 보정 {sum(r['corrected'] for r in reports)}"
    return (
        cell if len(reports) == n else f"{cell} (결과 {len(reports)}/{n}건)"
    )  # 일부만 실행된 조합을 완료처럼 보이지 않게


def build_table(
    gold_path: Path = GOLD,
    results_dir: Path = RESULTS_DIR,
    tags_dir: Path = TAGS_DIR,
    exclude: frozenset[str] = frozenset(),
) -> str:
    gold = {qid: g for qid, g in load_gold(gold_path).items() if qid not in exclude}
    n, n_hop = len(gold), sum(1 for g in gold.values() if g["expected_2hop"])
    lines = [HEADER.format(n=n)]
    for pipeline, model, label in COMBOS:
        name = f"{pipeline}_{model}"
        results_file, tags_file = results_dir / f"{name}.jsonl", tags_dir / f"{name}.csv"
        results = None
        if results_file.exists():
            results = {qid: r for qid, r in load_results(results_file).items() if qid in gold}
        if tags_file.exists():
            with tags_file.open(encoding="utf-8-sig", newline="") as f:
                tags = [t for t in csv.DictReader(f) if t["id"] in gold]
            cells = [_count(tags, "number_ok", n), _count(tags, "hop2", n_hop), _source_cell(tags, n)]
        else:
            cells = [NOT_MEASURED] * 3
        lines.append(f"| {label} | " + " | ".join([*cells, _verifier(pipeline, results, n)]) + " |")
    return "\n".join(lines)


def report(gold_path: Path = GOLD, results_dir: Path = RESULTS_DIR, tags_dir: Path = TAGS_DIR) -> str:
    """전체 문항 표 + 튜닝 문항을 뺀 표 + 주석."""
    full = build_table(gold_path, results_dir, tags_dir)
    held_out = build_table(gold_path, results_dir, tags_dir, exclude=TUNING_IDS)
    n_held_out = len([q for q in load_gold(gold_path) if q not in TUNING_IDS])
    return f"{full}\n\n{held_out}\n\n{TUNING_NOTE.format(n=n_held_out)}"


if __name__ == "__main__":
    print(report())
