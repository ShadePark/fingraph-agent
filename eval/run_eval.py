"""SPEC §9 평가 한 조합 실행. 저장소 루트에서 docs/eval_io.md의 CLI를 사용한다.

접속 정보는 프로세스 환경변수로 받는다. FinGraph는 NEO4J_URI, NEO4J_USERNAME
(또는 NEO4J_USER), NEO4J_PASSWORD를 사용한다. NEO4J_DATABASE는 선택 사항이다.
"""

import argparse
import json
import os
import re
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import psycopg
from neo4j import GraphDatabase
from pydantic import BaseModel, ValidationError

from eval.baseline import PROMPT_VERSION as BASELINE_VERSION
from eval.baseline import run_baseline
from eval.metrics import GOLD, RESULTS_DIR, load_results
from fingraph.agent.graph import run_draft
from fingraph.agent.nodes import Deps
from fingraph.config import db_params, load_analysts, load_app_config, require_env
from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.embed.search import VectorSearch
from fingraph.kg.query import GraphSearch
from fingraph.llm.factory import make_client
from fingraph.schemas import KGPath, KGRetriever, Quarter, StockCode

Pipeline = Literal["fingraph", "baseline"]
Provider = Literal["bedrock", "ollama"]
KST = timezone(timedelta(hours=9))
MODEL_NAMES = {"bedrock": "bedrock", "ollama": "qwen"}


class Question(BaseModel):
    """채점용 필드는 무시하고 파이프라인에 전달할 입력만 보관한다."""

    id: str
    analyst_id: str
    stock_code: StockCode
    fy: int
    q: Quarter
    as_of: date


def _questions(path: Path, ids: str | None) -> list[Question]:
    questions = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            item = Question.model_validate_json(line)
            if item.id in questions:
                raise ValueError("정답셋에 중복 ID가 있습니다")
            questions[item.id] = item
    if ids is None:
        return list(questions.values())
    selected = dict.fromkeys(part.strip() for part in ids.split(","))
    if not selected.keys() <= questions.keys():
        raise ValueError("--ids에 비어 있거나 정답셋에 없는 ID가 있습니다")
    return [questions[key] for key in selected]


def _no_kg(canonical_id: str, as_of: date, limit: int) -> list[KGPath]:
    raise RuntimeError("Baseline에서는 KG를 조회할 수 없습니다")


def _evaluate(item: Question, pipeline: Pipeline, provider: Provider) -> dict[str, Any]:
    # 문항별 연결을 닫을 때 성공은 커밋하고 예외는 롤백한다.
    with ExitStack() as stack:
        conn = stack.enter_context(psycopg.connect(**db_params()))
        kg: KGRetriever = _no_kg
        if pipeline == "fingraph":
            username = os.getenv("NEO4J_USERNAME") or require_env("NEO4J_USER")
            driver = stack.enter_context(
                GraphDatabase.driver(require_env("NEO4J_URI"), auth=(username, require_env("NEO4J_PASSWORD")))
            )
            kg = GraphSearch(stack.enter_context(driver.session(database=os.getenv("NEO4J_DATABASE") or None)))

        deps = Deps(
            conn=conn,
            llm=make_client(load_app_config(), provider),
            analysts=load_analysts(),
            retrieve_chunks=VectorSearch(conn, OllamaEmbedder()),
            retrieve_kg=kg,
            estimates_enabled=False,  # 실행 환경의 플래그와 무관하게 기존 평가 입력·출력 고정
        )
        run = run_draft if pipeline == "fingraph" else run_baseline
        result = run(deps, item.analyst_id, item.stock_code, item.fy, item.q, item.as_of)
        if result["as_of"] != item.as_of:
            raise ValueError("반환된 기준일이 정답셋과 다릅니다")
        row = conn.execute(
            "SELECT retrieval, latency_ms FROM drafts WHERE draft_id = %s AND as_of = %s",
            (result["draft_id"], item.as_of),
        ).fetchone()
        if row is None:
            raise RuntimeError("저장한 초안의 검색 기록을 찾을 수 없습니다")
        return {
            "pipeline": pipeline,
            "provider": provider,
            "model_id": result["model_id"],
            "prompt_version": deps.prompt_version if pipeline == "fingraph" else BASELINE_VERSION,
            "as_of": item.as_of.isoformat(),
            "draft_id": str(result["draft_id"]),
            "output_json": result["output"].model_dump(mode="json") if pipeline == "fingraph" else None,
            "output_md": result["output_md"],
            "verifier_report": result["report"].model_dump(mode="json") if pipeline == "fingraph" else None,
            "retrieval": row[0],
            "latency_ms": row[1],
        }


def _safe_error(exc: Exception) -> str:
    # 드라이버 예외에는 URI, 인증 정보, SQL 상세, Pydantic 예외에는 원문이 들어갈 수 있다.
    message = str(exc).strip()
    for name in (
        "POSTGRES_PASSWORD",
        "NEO4J_PASSWORD",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "DART_API_KEY",
        "DEMO_ACCESS_CODE",
    ):
        if value := os.getenv(name):
            message = message.replace(value, "[가림]")
    if isinstance(exc, ValidationError):
        message = "응답 형식 검증 실패"
    elif isinstance(exc, psycopg.Error):
        message = "데이터베이스 처리 실패"
    elif not message or re.search(
        r"[/\\@=]|\s{2,}|[\r\n]|password|secret|token|credential|authorization|bearer|api.?key|"
        r"access.?key|비밀번호|비밀|인증키|(?:AKIA|ASIA)[A-Z0-9]{16}|[a-z0-9_-]{24,}",
        message,
        re.I,
    ):
        message = "문항 실행 실패 (민감 정보 포함 가능성이 있어 상세 생략)"
    return f"{type(exc).__name__}: {message[:240]}"


def _record(item: Question, pipeline: Pipeline, provider: Provider) -> dict[str, Any]:
    try:
        data = _evaluate(item, pipeline, provider)
    except Exception as exc:
        fields = (
            "pipeline provider model_id prompt_version as_of draft_id output_json output_md "
            "verifier_report retrieval latency_ms finished_at"
        )
        return {"id": item.id, **dict.fromkeys(fields.split()), "error": _safe_error(exc)}
    return {"id": item.id, **data, "error": None, "finished_at": datetime.now(KST).isoformat(timespec="seconds")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FinGraph 2×2 평가 중 한 조합 실행")
    parser.add_argument("--pipeline", required=True, choices=["fingraph", "baseline"])
    parser.add_argument("--provider", required=True, choices=MODEL_NAMES)
    parser.add_argument("--ids", help="실행할 문항 ID 목록 (예: Q01,Q02). 생략하면 전체")
    args = parser.parse_args(argv)
    try:
        items = _questions(GOLD, args.ids)
    except ValueError as exc:
        parser.error(_safe_error(exc))

    path = RESULTS_DIR / f"{args.pipeline}_{MODEL_NAMES[args.provider]}.jsonl"
    previous = load_results(path) if path.exists() else {}
    pending = [q for q in items if q.id not in previous or previous[q.id]["error"] is not None]
    if not pending:
        print("선택한 문항은 모두 완료됐습니다.")
        return 0

    path.parent.mkdir(parents=True, exist_ok=True)
    failures = 0
    with path.open("a+b") as out:
        # 기존 마지막 줄이 유효한 JSON이지만 개행이 없을 때도 두 결과를 분리한다.
        if out.tell():
            out.seek(-1, os.SEEK_END)
            if out.read(1) != b"\n":
                out.write(b"\n")
        for item in pending:
            record = _record(item, args.pipeline, args.provider)
            line = json.dumps(record, ensure_ascii=False, allow_nan=False)
            out.write((line + "\n").encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
            if record["error"] is not None:
                failures += 1
            print(item.id, record["error"] or "완료", flush=True)
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
