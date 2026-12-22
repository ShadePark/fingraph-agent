"""run_eval 재개·연결 규칙 (docs/eval_io.md 4절). 네트워크·DB 없이 _evaluate와 연결만 가짜로 바꾼다."""

import json
from pathlib import Path

import pytest

from eval import run_eval

pytestmark = pytest.mark.unit

GOLD = Path(__file__).parent / "fixtures" / "gold_sample.jsonl"  # Q01, Q20


@pytest.fixture
def results(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(run_eval, "GOLD", GOLD)
    monkeypatch.setattr(run_eval, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run_eval, "load_dotenv", lambda: pytest.fail("main()이 .env를 읽음"))
    return tmp_path / "fingraph_bedrock.jsonl"


def fake_evaluate(calls: list[str]):
    def evaluate(item, pipeline, provider, prompt):
        calls.append(item.id)
        return {"pipeline": pipeline, "provider": provider, "prompt_version": prompt, "output_md": f"초안 {item.id}"}

    return evaluate


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_skips_done_items_and_reruns_error_lines_without_reading_dotenv(results, monkeypatch):
    results.write_text(
        json.dumps({"id": "Q01", "error": None}) + "\n" + json.dumps({"id": "Q20", "error": "X: 실패"}),  # 개행 없음
        encoding="utf-8",
    )
    calls: list[str] = []
    monkeypatch.setattr(run_eval, "_evaluate", fake_evaluate(calls))

    code = run_eval.main(["--pipeline", "fingraph", "--provider", "bedrock"])

    assert (code, calls) == (0, ["Q20"])
    lines = read(results)
    assert [(r["id"], r["error"]) for r in lines] == [("Q01", None), ("Q20", "X: 실패"), ("Q20", None)]


def test_truncated_last_line_is_moved_aside_and_rerun(results, monkeypatch):
    results.write_text(json.dumps({"id": "Q01", "error": None}) + '\n{"id": "Q20", "outp', encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(run_eval, "_evaluate", fake_evaluate(calls))

    run_eval.main(["--pipeline", "fingraph", "--provider", "bedrock"])

    assert calls == ["Q20"]
    assert [r["id"] for r in read(results)] == ["Q01", "Q20"]
    assert results.with_suffix(".jsonl.bad").read_text(encoding="utf-8") == '{"id": "Q20", "outp\n'


class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class DriverOpened(RuntimeError):
    pass


def test_fingraph_connects_to_aura_through_open_driver(results, monkeypatch):
    monkeypatch.setattr(run_eval.psycopg, "connect", lambda **kwargs: _Conn())
    monkeypatch.setattr(run_eval, "db_params", lambda: {})

    def open_driver():
        raise DriverOpened("open_driver 호출됨")

    monkeypatch.setattr(run_eval, "open_driver", open_driver)

    code = run_eval.main(["--pipeline", "fingraph", "--provider", "bedrock", "--ids", "Q20"])

    assert code == 1
    assert read(results)[0]["error"].startswith("DriverOpened")


def test_default_prompt_is_draft_v1_and_v2_goes_to_separate_file(results, monkeypatch):
    # 기존 결과 파일은 draft_v1 재현용. draft_v2는 덮어쓰지 않고 _draft_v2 파일로 간다.
    calls: list[str] = []
    monkeypatch.setattr(run_eval, "_evaluate", fake_evaluate(calls))

    run_eval.main(["--pipeline", "fingraph", "--provider", "bedrock", "--ids", "Q01"])
    run_eval.main(["--pipeline", "fingraph", "--provider", "bedrock", "--ids", "Q01", "--prompt", "draft_v2"])

    assert calls == ["Q01", "Q01"]
    assert read(results)[0]["prompt_version"] == "draft_v1"
    assert read(results.with_name("fingraph_bedrock_draft_v2.jsonl"))[0]["prompt_version"] == "draft_v2"


def test_baseline_rejects_other_prompt(results):
    with pytest.raises(SystemExit):
        run_eval.main(["--pipeline", "baseline", "--provider", "bedrock", "--prompt", "draft_v2"])
