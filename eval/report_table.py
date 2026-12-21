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
HEADER = "| 조합 (N={n}) | 수치 정확도 | 2-hop 반영 | 출처 일치 | Verifier 탐지/보정 |\n| --- | --- | --- | --- | --- |"


def _count(tags: list[dict[str, str]], column: str, denominator: int) -> str:
    values = [t[column].strip() for t in tags if t[column].strip() != NOT_APPLICABLE]
    if not values or len(values) < denominator:
        judged = len([v for v in values if v])
        return NOT_MEASURED if judged == 0 else f"{NOT_MEASURED} (판정 {judged}/{denominator})"
    if any(not v for v in values):
        return f"{NOT_MEASURED} (판정 {len([v for v in values if v])}/{denominator})"
    return f"{sum(v == '1' for v in values)}/{denominator}"


def _verifier(pipeline: str, results: dict[str, dict[str, Any]] | None) -> str:
    if pipeline == "baseline":
        return NOT_APPLICABLE
    if not results:
        return NOT_MEASURED
    reports = [r["verifier_report"] for r in results.values() if r.get("verifier_report")]
    return f"탐지 {sum(r['detected'] for r in reports)} / 보정 {sum(r['corrected'] for r in reports)}"


def build_table(gold_path: Path = GOLD, results_dir: Path = RESULTS_DIR, tags_dir: Path = TAGS_DIR) -> str:
    gold = load_gold(gold_path)
    n, n_hop = len(gold), sum(1 for g in gold.values() if g["expected_2hop"])
    lines = [HEADER.format(n=n)]
    for pipeline, model, label in COMBOS:
        name = f"{pipeline}_{model}"
        results_file, tags_file = results_dir / f"{name}.jsonl", tags_dir / f"{name}.csv"
        results = load_results(results_file) if results_file.exists() else None
        if tags_file.exists():
            with tags_file.open(encoding="utf-8-sig", newline="") as f:
                tags = list(csv.DictReader(f))
            cells = [_count(tags, "number_ok", n), _count(tags, "hop2", n_hop), _count(tags, "source_ok", n)]
        else:
            cells = [NOT_MEASURED] * 3
        lines.append(f"| {label} | " + " | ".join([*cells, _verifier(pipeline, results)]) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    print(build_table())
