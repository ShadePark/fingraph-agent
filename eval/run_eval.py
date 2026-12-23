"""SPEC §9 평가 한 조합 실행. 저장소 루트에서 docs/eval_io.md의 CLI를 사용한다.

접속 정보는 .env에서 읽는다(load_dotenv는 이 파일의 __main__ 진입점에서만 호출한다).
FinGraph는 fingraph.db.graph.open_driver()로 Aura에 연결한다(NEO4J_URI·NEO4J_USERNAME·NEO4J_PASSWORD).
문항마다 DB 연결과 Aura 드라이버를 새로 연다. Aura 연결이 잠깐 끊기면 그 문항만 error 줄이 되고 재실행으로 복구한다.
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
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from eval.baseline import PROMPT_VERSION as BASELINE_VERSION
from eval.baseline import run_baseline
from eval.metrics import GOLD, RESULTS_DIR, load_results
from fingraph.agent.graph import run_draft
from fingraph.agent.nodes import Deps
from fingraph.config import db_params, load_analysts, load_app_config
from fingraph.db.graph import open_driver
from fingraph.embed.ir_search import IrSearch
from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.embed.search import VectorSearch
from fingraph.kg.query import GraphSearch
from fingraph.llm.factory import make_client
from fingraph.schemas import KGPath, KGRetriever, Quarter, StockCode

Pipeline = Literal["fingraph", "baseline"]
Provider = Literal["bedrock", "ollama"]
KST = timezone(timedelta(hours=9))
MODEL_NAMES = {"bedrock": "bedrock", "ollama": "qwen"}
# 기존 평가 결과(eval/results/{pipeline}_{model}.jsonl)는 draft_v1로 만들었다. 서비스 기본값(Deps)은 draft_v2이므로
# 평가는 프롬프트를 명시하고, draft_v1이 아닌 결과는 {pipeline}_{model}_{prompt}.jsonl로 따로 저장한다.
EVAL_PROMPT = "draft_v1"
PROMPTS = ("draft_v1", "draft_v2", "draft_v3", "draft_v3_1", "draft_v3_2")
# IR 청크가 있는 복사본 DB에서만 도는 프롬프트(docs/draft_v3_rules.md, draft_v3_1_rules.md, draft_v3_2_rules.md).
PROMPT_DB = {"draft_v3": "fingraph_v3", "draft_v3_1": "fingraph_v3_1", "draft_v3_2": "fingraph_v3_2"}
# holdout 태그별 프롬프트와 문항 ID 접두(규칙 고정 뒤 1회). --holdout은 "holdout" 태그(draft_v3.1)다.
HOLDOUT_PROMPTS = {"holdout": "draft_v3_1", "holdout_2024": "draft_v3_2"}
HOLDOUT_ID_PREFIX = {"holdout": "H", "holdout_2024": "H24"}
HOLDOUT_PROMPT = HOLDOUT_PROMPTS["holdout"]


class Question(BaseModel):
    """채점용 필드는 무시하고 파이프라인에 전달할 입력만 보관한다."""

    id: str
    analyst_id: str
    stock_code: StockCode
    fy: int
    q: Quarter
    as_of: date


def holdout_questions(ids: str | None = None, tag: str = "holdout") -> list[Question]:
    """holdout 문항: manifest에서 그 태그 행(종목·분기 메타만 읽고 자료 본문은 열지 않음)의 (종목, 분기)마다 1문항.

    as_of는 기존 20문항과 같이 DB financials의 default_as_of(해당 분기 실적 공시 접수일)다.
    실적 행이 없으면 누락 사유를 출력하고 건너뛴다. 분석 프로필은 그 종목을 커버하는 애널리스트다.
    """
    from eval.experiments.ir_materials.extractor import load_manifest
    from fingraph.db.repo import default_as_of
    from fingraph.ingest.ir_chunks import holdout_tag

    pairs = sorted({(r.stock_code, r.quarter) for r in load_manifest() if holdout_tag(r.__dict__) == tag},
                   key=lambda x: (x[0], int(x[1][2:]), int(x[1][0])))  # fmt: skip
    analysts = load_analysts()
    wanted = set(ids.split(",")) if ids else None
    out = []
    with psycopg.connect(**db_params()) as conn:
        corp = dict(conn.execute("SELECT stock_code, corp_code FROM companies").fetchall())
        for n, (stock, quarter) in enumerate(pairs, 1):
            qid = f"{HOLDOUT_ID_PREFIX[tag]}{n:02d}"
            if wanted and qid not in wanted:
                continue
            fy, q = 2000 + int(quarter[2:]), int(quarter[0])
            analyst = next(a for a, prof in analysts.items() if stock in prof.coverage)
            try:
                as_of = default_as_of(conn, corp[stock], fy, q)
            except (KeyError, ValueError) as exc:
                print(qid, stock, quarter, "누락:", _safe_error(exc), flush=True)
                continue
            out.append(Question(id=qid, analyst_id=analyst, stock_code=stock, fy=fy, q=q, as_of=as_of))
    return out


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


def _evaluate(item: Question, pipeline: Pipeline, provider: Provider, prompt: str = EVAL_PROMPT) -> dict[str, Any]:
    # 문항별 연결을 닫을 때 성공은 커밋하고 예외는 롤백한다.
    with ExitStack() as stack:
        conn = stack.enter_context(psycopg.connect(**db_params()))
        kg: KGRetriever = _no_kg
        if pipeline == "fingraph":
            # neo4j+s:// 기본 검증은 이 PC에서 실패한다. open_driver가 certifi CA로 검증한다(docs/troubleshooting.md).
            driver = stack.enter_context(open_driver())
            kg = GraphSearch(stack.enter_context(driver.session()))

        deps = Deps(
            conn=conn,
            llm=make_client(load_app_config(), provider),
            analysts=load_analysts(),
            retrieve_chunks=VectorSearch(conn, OllamaEmbedder()),
            retrieve_kg=kg,
            prompt_version=prompt,
            estimates_enabled=False,  # 실행 환경의 플래그와 무관하게 기존 평가 입력·출력 고정
            retrieve_ir=IrSearch(conn, OllamaEmbedder()) if prompt in PROMPT_DB else None,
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


def _record(item: Question, pipeline: Pipeline, provider: Provider, prompt: str = EVAL_PROMPT) -> dict[str, Any]:
    try:
        data = _evaluate(item, pipeline, provider, prompt)
    except Exception as exc:
        fields = (
            "pipeline provider model_id prompt_version as_of draft_id output_json output_md "
            "verifier_report retrieval latency_ms finished_at"
        )
        return {"id": item.id, **dict.fromkeys(fields.split()), "error": _safe_error(exc)}
    return {"id": item.id, **data, "error": None, "finished_at": datetime.now(KST).isoformat(timespec="seconds")}


def _drop_broken_tail(path: Path) -> None:
    """강제 종료로 마지막 줄이 잘렸으면 그 줄을 .bad로 옮긴다. 그 문항은 결과가 없는 것으로 보고 다시 돈다."""
    lines = path.read_text(encoding="utf-8").splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return
    try:
        json.loads(lines[-1])
    except json.JSONDecodeError:
        bad = path.with_suffix(path.suffix + ".bad")
        with bad.open("a", encoding="utf-8") as f:
            f.write(lines[-1] + "\n")
        path.write_text("".join(line + "\n" for line in lines[:-1]), encoding="utf-8")
        print(f"잘린 마지막 줄을 {bad.name}로 옮기고 해당 문항을 다시 실행합니다.", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FinGraph 2×2 평가 중 한 조합 실행")
    parser.add_argument("--pipeline", required=True, choices=["fingraph", "baseline"])
    parser.add_argument("--provider", required=True, choices=MODEL_NAMES)
    parser.add_argument("--ids", help="실행할 문항 ID 목록 (예: Q01,Q02). 생략하면 전체")
    parser.add_argument("--prompt", choices=PROMPTS, default=EVAL_PROMPT, help="FinGraph 프롬프트 (기본 draft_v1)")
    parser.add_argument("--holdout", action="store_true", help=f"holdout 문항({HOLDOUT_PROMPT} 전용, 결과 파일 분리)")
    parser.add_argument("--holdout-tag", choices=HOLDOUT_PROMPTS, help="이 태그의 holdout 문항(예: holdout_2024)")
    args = parser.parse_args(argv)
    tag = args.holdout_tag or ("holdout" if args.holdout else None)
    if args.pipeline == "baseline" and args.prompt != EVAL_PROMPT:
        parser.error("--prompt는 fingraph에만 쓴다 (Baseline은 baseline_v1 고정)")
    dbname = db_params().get("dbname")
    if dbname != PROMPT_DB.get(args.prompt, dbname) or (args.prompt not in PROMPT_DB and dbname in PROMPT_DB.values()):
        parser.error("draft_v3·v3_1·v3_2는 각각 fingraph_v3·v3_1·v3_2에서만, 다른 프롬프트는 그 밖에서만 실행한다")
    if tag and (args.pipeline != "fingraph" or args.prompt != HOLDOUT_PROMPTS[tag]):
        parser.error(f"{tag} 문항은 fingraph · {HOLDOUT_PROMPTS[tag]}에서만 쓴다")
    try:
        items = holdout_questions(args.ids, tag) if tag else _questions(GOLD, args.ids)
    except ValueError as exc:
        parser.error(_safe_error(exc))

    suffix = ("" if args.prompt == EVAL_PROMPT else f"_{args.prompt}") + (f"_{tag.replace('_', '')}" if tag else "")
    path = RESULTS_DIR / f"{args.pipeline}_{MODEL_NAMES[args.provider]}{suffix}.jsonl"
    if path.exists():
        _drop_broken_tail(path)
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
            record = _record(item, args.pipeline, args.provider, args.prompt)
            line = json.dumps(record, ensure_ascii=False, allow_nan=False)
            out.write((line + "\n").encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
            if record["error"] is not None:
                failures += 1
            print(item.id, record["error"] or "완료", flush=True)
    return int(failures > 0)


if __name__ == "__main__":
    load_dotenv()
    raise SystemExit(main())
