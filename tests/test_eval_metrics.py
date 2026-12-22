"""채점·결과표 (SPEC 9.3). 정답은 data/gold의 Q01·Q20 줄(실제 공시값)을 복사한 tests/fixtures/gold_sample.jsonl.

Q20 = corp 00164779 3Q26P (20261028800036), mock_response.json 실적표와 같은 값. Q01 = 순이익 제외 문항.
"""

import csv
import json
from pathlib import Path

import pytest

from eval.metrics import TAG_FIELDS, hop2_auto, load_gold, score_numbers, tag_rows
from eval.report_table import build_table, report

pytestmark = pytest.mark.unit

FIX = Path(__file__).parent / "fixtures"
GOLD = load_gold(FIX / "gold_sample.jsonl")
MOCK_MD = json.loads((FIX / "mock_response.json").read_text(encoding="utf-8"))[0]["output_md"]


def test_mock_report_built_from_real_values_scores_all_numbers_correct():
    ok, problems = score_numbers(MOCK_MD, GOLD["Q20"])

    assert (ok, problems) == (True, [])


def test_one_wrong_table_cell_fails_and_is_named():
    bad = MOCK_MD.replace("| 영업이익 | 11,383 | 60,543 | 83,334 |", "| 영업이익 | 11,383 | 60,543 | 83,335 |")

    ok, problems = score_numbers(bad, GOLD["Q20"])

    assert not ok and problems == ["표 op[2] '83,335'≠'83,334'"]


def test_baseline_style_formatting_differences_are_not_errors():
    md = MOCK_MD.replace("| 31.9% |", "| +31.9% |").replace("| 104,615 |", "| 104,615십억원 |")

    assert score_numbers(md, GOLD["Q20"]) == (True, [])


def test_wrong_number_in_summary_sentence_fails():
    md = MOCK_MD.replace("영업이익은 83,334십억원", "영업이익은 84,334십억원")

    ok, problems = score_numbers(md, GOLD["Q20"])

    assert not ok and problems == ["요약 84,334십억원"]


def test_missing_output_scores_zero():
    assert score_numbers(None, GOLD["Q20"]) == (False, ["출력 없음"])


def test_hop2_candidate_needs_middle_and_end_entities():
    assert hop2_auto("삼성전자와 원익IPS 장비 반입 점검", GOLD["Q20"]) == "1"
    assert hop2_auto("삼성전자만 언급", GOLD["Q20"]) == "0"
    assert hop2_auto("무엇이든", GOLD["Q01"]) == "해당 없음"  # 정답 경로가 없는 문항


def test_tag_rows_prefill_auto_scores_and_leave_source_for_human():
    rows = tag_rows({"Q20": {"id": "Q20", "output_md": MOCK_MD, "error": None}}, GOLD)

    by_id = {r["id"]: r for r in rows}
    assert by_id["Q20"]["number_ok"] == "1" and by_id["Q20"]["source_ok"] == ""
    assert by_id["Q20"]["cited_sources"] == "20261028800036"
    assert by_id["Q01"]["error"] == "결과 없음" and by_id["Q01"]["number_ok"] == "0"


def write_tags(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TAG_FIELDS)
        w.writeheader()
        w.writerows({k: r.get(k, "") for k in TAG_FIELDS} for r in rows)


def test_report_table_counts_judged_tags_and_marks_the_rest_unmeasured(tmp_path):
    (tmp_path / "results").mkdir()
    (tmp_path / "tags").mkdir()
    report = {"detected": 3, "corrected": 1, "attempts": 3, "final_status": "warning", "errors": []}
    (tmp_path / "results" / "fingraph_bedrock.jsonl").write_text(
        json.dumps({"id": "Q20", "verifier_report": report}) + "\n", encoding="utf-8"
    )
    write_tags(tmp_path / "tags" / "fingraph_bedrock.csv", [
        {"id": "Q01", "number_ok": "1", "hop2": "해당 없음", "source_ok": "1"},
        {"id": "Q20", "number_ok": "0", "hop2": "1", "source_ok": ""},
    ])  # fmt: skip

    table = build_table(FIX / "gold_sample.jsonl", tmp_path / "results", tmp_path / "tags")

    assert "| 조합 (N=2) |" in table
    assert "| FinGraph + Claude | 1/2 | 1/1 | 미측정 (판정 1/2) | 탐지 3 / 보정 1 (결과 1/2건) |" in table
    assert "| Baseline + Claude | 미측정 | 미측정 | 미측정 | 해당 없음 |" in table


def test_percent_sign_in_margin_value_cells_is_formatting_only():
    md = MOCK_MD.replace("| 영업이익률 (%) | 46.6 | 76.3 | 79.7 |", "| 영업이익률 (%) | 46.6% | 76.3% | 79.7% |")

    assert score_numbers(md, GOLD["Q20"]) == (True, [])


def test_report_adds_held_out_table_without_tuning_questions(tmp_path):
    (tmp_path / "results").mkdir()
    (tmp_path / "tags").mkdir()
    write_tags(tmp_path / "tags" / "fingraph_bedrock.csv", [
        {"id": "Q01", "number_ok": "1", "hop2": "해당 없음", "source_ok": "1"},
        {"id": "Q20", "number_ok": "1", "hop2": "1", "source_ok": "1"},  # 튜닝 문항
    ])  # fmt: skip

    text = report(FIX / "gold_sample.jsonl", tmp_path / "results", tmp_path / "tags")

    full, held_out, note = text.split("\n\n")
    assert "| FinGraph + Claude | 2/2 | 1/1 | 2/2 |" in full
    assert "| 조합 (N=1) |" in held_out and "| FinGraph + Claude | 1/1 | 해당 없음 | 1/1 |" in held_out
    assert note.startswith("주: Q06·Q20은 프롬프트·Verifier 튜닝")


def test_source_ok_not_applicable_is_removed_from_denominator_and_counted_separately(tmp_path):
    # 사용자 기준(2026-12-22): LLM이 고른 출처가 없는 문항은 source_ok "해당 없음"으로 분모에서 빼고 개수를 따로 보인다.
    (tmp_path / "results").mkdir()
    (tmp_path / "tags").mkdir()
    write_tags(tmp_path / "tags" / "fingraph_bedrock.csv", [
        {"id": "Q01", "number_ok": "1", "hop2": "해당 없음", "source_ok": "해당 없음"},
        {"id": "Q20", "number_ok": "1", "hop2": "1", "source_ok": "1"},
    ])  # fmt: skip
    write_tags(tmp_path / "tags" / "fingraph_qwen.csv", [
        {"id": "Q01", "number_ok": "1", "hop2": "해당 없음", "source_ok": "해당 없음"},
        {"id": "Q20", "number_ok": "1", "hop2": "1", "source_ok": ""},
    ])  # fmt: skip

    table = build_table(FIX / "gold_sample.jsonl", tmp_path / "results", tmp_path / "tags")

    assert "| FinGraph + Claude | 2/2 | 1/1 | 1/1 (해당 없음 1) |" in table
    assert "| FinGraph + Qwen2.5 7B | 2/2 | 1/1 | 미측정 (판정 0/1, 해당 없음 1) |" in table
