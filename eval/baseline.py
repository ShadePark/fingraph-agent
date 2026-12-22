"""Baseline 파이프라인 (SPEC 9.2): FinGraph와 같은 pgvector 청크(doc_date <= as_of)와 같은 8장 양식을 쓰되,
SQL 값 주입·KG·Verifier 없이 LLM이 청크만 보고 실적표와 요약을 직접 쓴다. 프롬프트는 baseline_v1.md.

호출 형식은 docs/eval_io.md 3절.
"""

import re
import time
from datetime import date
from typing import Any

from psycopg.types.json import Jsonb

from fingraph.agent import nodes
from fingraph.agent.nodes import Deps, load_prompt
from fingraph.db.repo import get_quarterly, insert_draft
from fingraph.render.report import quarter_label

PROMPT_VERSION = "baseline_v1"
# Baseline은 실적표를 포함한 보고서 전체를 쓴다. 1500에서는 잘렸다(평가 스모크 Q20 Bedrock "maxTokens 1500에서 잘림").
# Qwen num_ctx 8192 기준: 입력(청크 6개×600자 + 양식) 약 3천 토큰 + 출력 3천.
MAX_TOKENS = 3000
_FENCE = re.compile(r"^```(?:markdown|md)?\s*\n(.*?)\n```\s*$", re.S)


def _template(state: dict[str, Any], labels: list[str]) -> str:
    """제목·면책·표 머리만 코드가 채운다. 표 머리의 P 표시는 as_of 시점 공시 상태(값은 넣지 않는다)."""
    rows = "\n".join(f"| {name} | | | | | |" for name in ("매출액", "영업이익", "영업이익률 (%)", "지배순이익"))
    return (
        f"# {state['company_name']} ({state['stock_code']}) {labels[2]} 실적 코멘트 초안\n"
        f"> {state['profile'].disclaimer}\n\n"
        "### 핵심 요약\n- **Signal:** (실적 수치 팩트 1~2문장)\n- **Key:** (실적 배경·동인 1~2문장)\n"
        "- **Step:** (밸류체인 점검 포인트 1~2문장)\n\n"
        "### 분기 연결 실적 추이 (단위: 십억원)\n"
        f"| 구분 | {labels[0]} | {labels[1]} | {labels[2]} | QoQ | YoY |\n| :--- | ---: | ---: | ---: | ---: | ---: |\n"
        f"{rows}\n자료: 전자공시(접수번호 )\n\n"
        "### 밸류체인 영향 및 주요 맥락\n- (맥락 1~3줄)\n자료: (문서명, 날짜)"
    )


def run_baseline(deps: Deps, analyst_id: str, stock_code: str, fy: int, q: int, as_of: date) -> dict[str, Any]:
    started = time.perf_counter()
    state: dict[str, Any] = {"analyst_id": analyst_id, "stock_code": stock_code, "fy": fy, "q": q, "as_of": as_of}
    state |= nodes.load_profile(state, deps)
    by_q = {(r.fiscal_year, r.quarter): r for r in get_quarterly(deps.conn, state["corp_code"], state["as_of"])}
    keys = [(fy - 1, q), (fy - 1, 4) if q == 1 else (fy, q - 1), (fy, q)]
    labels = [quarter_label(*k, by_q.get(k)) for k in keys]
    state |= {"kg_paths": []}  # Baseline은 KG를 쓰지 않는다
    state |= nodes.retrieve_chunks(state, deps)

    system_t, user_t = load_prompt(PROMPT_VERSION)
    profile = state["profile"]
    system = system_t.substitute(banned_terms=", ".join(profile.banned_terms), tone=profile.tone,
                                 focus_kpis=", ".join(profile.focus_kpis))  # fmt: skip
    user = user_t.substitute(template=_template(state, labels), chunks=nodes._fmt_chunks(state["chunks"]))
    result = deps.llm.generate(system, user, None, temperature=0.0, max_tokens=MAX_TOKENS)
    fenced = _FENCE.match(result.text.strip())
    text = (fenced.group(1) if fenced else result.text).strip()
    title = text.find("\n# ") + 1 if not text.startswith("# ") else 0  # 제목 앞 머리말은 버린다
    md = text[title:].strip() + "\n"

    retrieval = {"query": state["query"], "filings": [], "kg_paths": [],
                 "chunks": [c.model_dump(mode="json", exclude={"text"}) for c in state["chunks"]]}  # fmt: skip
    draft_id = insert_draft(deps.conn, {
        "analyst_id": analyst_id, "corp_code": state["corp_code"], "fiscal_year": fy, "quarter": q,
        "pipeline": "baseline", "model_id": result.model_id, "prompt_version": PROMPT_VERSION,
        "as_of": state["as_of"], "output_json": None, "output_md": md, "attempts": 1, "verifier_report": None,
        "retrieval": Jsonb(retrieval), "latency_ms": round((time.perf_counter() - started) * 1000),
    })  # fmt: skip
    return {"draft_id": draft_id, "model_id": result.model_id, "as_of": state["as_of"], "output_md": md,
            "output": None, "report": None}  # fmt: skip
