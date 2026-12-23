"""FinGraph 파이프라인 노드 (SPEC 6.2). LLM은 signal·key·step·context만 쓰고, 실적표는 render가 SQL 값으로 그린다."""

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from functools import cache
from pathlib import Path
from string import Template
from typing import Any

import psycopg
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from fingraph.agent.state import DraftState
from fingraph.config import AnalystProfile
from fingraph.db.repo import default_as_of, get_company, get_disclosures, get_quarterly, insert_draft
from fingraph.embed.ir_search import MAX_IR_SLOTS, merge_v3
from fingraph.estimates import comparison_for, estimates_enabled
from fingraph.kg.step import STEP_TOPICS, render_step
from fingraph.llm.llm_client import LLMClient, LLMError
from fingraph.render.report import SourceDoc, quarter_label, render_report, render_table
from fingraph.schemas import ChunkRetriever, DraftOutput, KGPath, KGRetriever, RetrievedChunk
from fingraph.verify.attempts import attempt_records, removed_lines
from fingraph.verify.kg_relations import check_kg_relations
from fingraph.verify.quotes import QuotedDraft, check_quotes
from fingraph.verify.rules import VerifyContext, build_report, verify

log = logging.getLogger(__name__)

PROMPT_DIR = Path(__file__).parent / "prompts"
MAX_REGENERATIONS = 2  # SPEC 6.2: 최대 2회 재생성, 넘으면 경고를 붙여 종료
SCHEMA_RETRIES = 1  # 출력이 DraftOutput 스키마와 다르면 같은 프롬프트로 1회 더
MAX_TOKENS = 1500
# Qwen num_ctx 8192 − 출력 1500 ≈ 입력 6,700토큰. 시스템·실적표·관계 20개·재생성 오류에 약 3,200을 빼면
# 청크 6개에 약 3,500. 공시 원문 실측 0.55토큰/글자, 메모 문장은 더 많을 수 있어 1토큰/글자로 잡는다.
MAX_CHUNK_CHARS = 600
WARNING_TEXT_CHARS = 40
_KR_ID = re.compile(r"^KR:(\d{6})$")
QUOTED_PROMPTS = ("draft_v2", "draft_v3", "draft_v3_1", "draft_v3_2")  # 문장별 인용 검증·Step KG 조립을 쓰는 프롬프트
V3_PROMPTS = ("draft_v3", "draft_v3_1", "draft_v3_2")  # IR 원인 우선 배정·IR Key·DART 숫자만
# IR 청크의 항목(줄) 경계를 검증까지 보존하고 여러 항목을 잇는 인용을 막는다
IR_LINE_PROMPTS = ("draft_v3_1", "draft_v3_2")
V3_BASE_EXTRA = 200  # IR 청크를 빼고도 기존 상위 k개를 그대로 얻도록 더 가져오는 후보 수(IR 청크 수보다 크게)


@dataclass(frozen=True)
class Deps:
    conn: psycopg.Connection
    llm: LLMClient
    analysts: dict[str, AnalystProfile]
    retrieve_chunks: ChunkRetriever
    retrieve_kg: KGRetriever
    # 서비스 기본값. 평가(eval/run_eval.py)는 기존 결과 재현을 위해 draft_v1을 명시한다.
    # Step KG 조립·관계 검증·문장별 인용 검증은 draft_v2에만 적용하고 draft_v1은 머지 전 동작을 유지한다.
    prompt_version: str = "draft_v2"
    estimates_enabled: bool = field(default_factory=estimates_enabled)
    # draft_v3 전용(선택): 당분기 IR 원인 청크 검색. None이면 IR 우선 배정 없이 기존 검색 그대로
    retrieve_ir: Callable[[str, str, str, date, int], list[RetrievedChunk]] | None = None


@cache
def load_prompt(version: str) -> tuple[Template, Template]:
    text = (PROMPT_DIR / f"{version}.md").read_text(encoding="utf-8")
    _, system, user = re.split(r"^# (?:system|user)\s*$", text, flags=re.M)
    return Template(system.strip()), Template(user.strip())


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _cur(state: DraftState):
    return next(r for r in state["rows"] if (r.fiscal_year, r.quarter) == (state["fy"], state["q"]))


def load_profile(state: DraftState, deps: Deps) -> DraftState:
    profile = deps.analysts.get(state["analyst_id"])
    if profile is None:
        raise ValueError(f"analyst_id {state['analyst_id']} 없음")
    if state["stock_code"] not in profile.coverage:
        raise ValueError(f"{state['stock_code']}는 {profile.analyst_id} 커버 종목이 아님")
    corp_code, name = get_company(deps.conn, state["stock_code"])
    as_of = state.get("as_of") or default_as_of(deps.conn, corp_code, state["fy"], state["q"])
    return {"profile": profile, "corp_code": corp_code, "company_name": name, "as_of": as_of, "attempt_errors": []}


def fetch_financials(state: DraftState, deps: Deps) -> DraftState:
    rows = get_quarterly(deps.conn, state["corp_code"], state["as_of"])
    cur = next((r for r in rows if (r.fiscal_year, r.quarter) == (state["fy"], state["q"])), None)
    if cur is None:
        raise ValueError(f"as_of {state['as_of']} 시점에 {state['q']}Q{state['fy'] % 100:02d} 실적이 공개되지 않음")
    # 실적표 출처 공시(당기·직전·전년동기). get_quarterly가 as_of로 거른 행이라 as_of 이후 공시는 없다.
    keys = {(state["fy"] - 1, state["q"]), (state["fy"], state["q"]),
            (state["fy"] - 1, 4) if state["q"] == 1 else (state["fy"], state["q"] - 1)}  # fmt: skip
    filings = get_disclosures(deps.conn, [r.rcept_no for r in rows if (r.fiscal_year, r.quarter) in keys])
    result: DraftState = {"rows": rows, "filings": filings}
    if deps.estimates_enabled:
        result["comparison"] = comparison_for(state["analyst_id"], state["stock_code"], cur, state["as_of"])
    return result


def _check_path(p: KGPath, cid: str) -> None:
    a, b = p.edges
    if cid not in (a.source, a.target):
        raise ValueError(f"KG 경로가 {cid}에서 시작하지 않음: {a.source}-{a.target}")
    x = a.target if a.source == cid else a.source
    if x not in (b.source, b.target):
        raise ValueError(f"KG 경로가 이어지지 않음: {x} / {b.source}-{b.target}")
    if (b.target if b.source == x else b.source) == cid:
        raise ValueError(f"KG 경로가 {cid}로 되돌아옴")


def retrieve_kg(state: DraftState, deps: Deps) -> DraftState:
    cid, limit = f"KR:{state['stock_code']}", state["profile"].retrieval.kg_limit
    paths = deps.retrieve_kg(cid, state["as_of"], limit)
    late = [e.source_doc for p in paths for e in p.edges if e.source_date > state["as_of"]]
    if late:  # 불변식 2: 검색 함수가 as_of 필터를 빠뜨렸다. 거르지 않고 멈춘다
        raise ValueError(f"as_of {state['as_of']} 이후 관계가 반환됨: {late}")
    if len(paths) > limit:
        raise ValueError(f"KG 경로 {len(paths)}개 > limit {limit}")
    for p in paths:
        _check_path(p, cid)
    return {"kg_paths": paths}


def _related_corp_codes(conn: psycopg.Connection, paths: list[KGPath]) -> list[str]:
    ids = {cid for p in paths for e in p.edges for cid in (e.source, e.target)}
    stock_codes = sorted({m[1] for cid in ids if (m := _KR_ID.match(cid))})
    if not stock_codes:
        return []
    return [r[0] for r in conn.execute("SELECT corp_code FROM companies WHERE stock_code = ANY(%s)", (stock_codes,))]


def retrieve_chunks(state: DraftState, deps: Deps) -> DraftState:
    profile, as_of, k = state["profile"], state["as_of"], state["profile"].retrieval.chunks_top_k
    corp_codes = list(dict.fromkeys([state["corp_code"], *_related_corp_codes(deps.conn, state["kg_paths"])]))
    # Baseline과 같은 청크를 쓴다(SPEC 9.2). 키워드형 질의가 당기 잠정실적의 영업이익 행 청크까지 가져왔다
    # (평가 스모크 Q20 실측: 문장형 "…실적 배경과 …동인"은 제목 청크만, 키워드형은 표 청크도 상위 6개에 듦).
    label = f"{state['q']}Q{state['fy'] % 100:02d}"
    query = f"{state['company_name']} {label} 실적 매출액 영업이익 순이익 영업이익률 {' '.join(profile.focus_kpis)}"
    selection = None
    if deps.prompt_version in V3_PROMPTS:
        chunks, selection = _v3_chunks(state, deps, query, corp_codes, label, k)
    else:
        chunks = deps.retrieve_chunks(query, corp_codes, as_of, k)
    late = [c.doc_id for c in chunks if c.doc_date > as_of]
    if late:  # 불변식 2
        raise ValueError(f"as_of {as_of} 이후 청크가 반환됨: {late}")
    outside = [c.chunk_id for c in chunks if c.corp_code is not None and c.corp_code not in corp_codes]
    if len(chunks) > k or outside or len({c.chunk_id for c in chunks}) != len(chunks):
        raise ValueError(f"청크 검색 결과가 계약과 다름: {len(chunks)}개(k={k}), 범위 밖 {outside}, 중복 포함 여부")
    # 프롬프트와 Verifier가 같은 텍스트를 보도록 여기서 한 번만 자른다
    keep_lines = deps.prompt_version in IR_LINE_PROMPTS
    trimmed = [c.model_copy(update={"text": _trim(c, keep_lines)}) for c in chunks]
    return {"chunks": trimmed, "query": query, **({"v3_selection": selection} if selection is not None else {})}


def _trim(chunk: RetrievedChunk, keep_ir_lines: bool) -> str:
    """프롬프트·Verifier용 본문. draft_v3_1의 IR 청크만 항목(줄) 경계를 남기고 나머지는 한 줄로 만든다."""
    if keep_ir_lines and chunk.source_type == "ir":
        return "\n".join(_one_line(line) for line in chunk.text.splitlines() if line.strip())[:MAX_CHUNK_CHARS]
    return _one_line(chunk.text)[:MAX_CHUNK_CHARS]


def _v3_chunks(state: DraftState, deps: Deps, query: str, corp_codes: list[str], quarter: str, k: int):
    """기존 검색(IR 제외) 상위 k개에 당분기 IR 원인 청크를 최대 2개 먼저 배정한다(docs/draft_v3_rules.md 2장)."""
    as_of = state["as_of"]
    pool = deps.retrieve_chunks(query, corp_codes, as_of, k + V3_BASE_EXTRA)
    base = [c for c in pool if c.source_type != "ir"][:k]
    ir = deps.retrieve_ir(query, state["corp_code"], quarter, as_of, MAX_IR_SLOTS) if deps.retrieve_ir else []
    cur = _cur(state)

    def is_current(c: RetrievedChunk) -> bool:
        return c.source_type == "dart" and c.corp_code == state["corp_code"] and c.doc_date == cur.available_at

    return merge_v3(base, ir, is_current, k)


def _kg_names(conn: psycopg.Connection, paths: list[KGPath]) -> dict[str, str]:
    """KR:종목코드 → 회사명(companies). 모델이 ID 대신 회사명으로 쓰도록 프롬프트에 함께 보여준다."""
    codes = sorted({m[1] for p in paths for e in p.edges for cid in (e.source, e.target) if (m := _KR_ID.match(cid))})
    if not codes:
        return {}
    rows = conn.execute("SELECT stock_code, name FROM companies WHERE stock_code = ANY(%s)", (codes,)).fetchall()
    return {f"KR:{code}": name for code, name in rows}


def _fmt_paths(paths: list[KGPath], names: dict[str, str]) -> str:
    def label(cid: str) -> str:
        return f"{names[cid]}({cid})" if cid in names else cid

    lines = []
    for p in paths:
        a, b = p.edges
        mark = " (가상)" if a.is_synthetic or b.is_synthetic else ""
        lines.append(f"- {label(a.source)} -{a.relation}-> {label(a.target)} / "
                     f"{label(b.source)} -{b.relation}-> {label(b.target)}{mark}"
                     f" | 근거: {_one_line(a.evidence)} / {_one_line(b.evidence)}")  # fmt: skip
    return "\n".join(lines) or "(없음)"


def _fmt_chunks(chunks: list[RetrievedChunk], *, with_ids: bool = False, ir_lines: bool = False) -> str:
    rows = []
    for c in chunks:
        ids = f"{c.doc_id} | {c.chunk_id}" if with_ids else c.doc_id
        mark = " (가상)" if c.is_synthetic else ""
        text = c.text
        if c.source_type == "ir":  # draft_v3: 모델이 원인과 전망을 구분하도록 IR 구분과 분기를 보여 준다
            mark = f" [IR {c.ir_label} · {c.ir_quarter} · p.{c.ir_page}]"
            if ir_lines:  # draft_v3_1: IR 항목을 한 줄씩 들여 써서 항목 경계를 보여 준다
                text = "\n" + "\n".join(f"    {line}" for line in c.text.split("\n"))
        rows.append(f"- {ids} | {c.doc_name or '-'}{mark} | {c.doc_date} | {text}")
    return "\n".join(rows) or "(없음)"


def _fmt_filings(filings: dict[str, tuple[str, date]]) -> str:
    return "\n".join(f"- {no} | {name} | {filed}" for no, (name, filed) in sorted(filings.items())) or "(없음)"


def _prompts(state: DraftState, deps: Deps) -> tuple[str, str]:
    system_t, user_t = load_prompt(deps.prompt_version)
    profile = state["profile"]
    previous = state["attempt_errors"][-1] if state["attempt_errors"] else []
    retry = ""
    if previous:
        retry = "\n[이전 시도 오류] 아래를 모두 고쳐서 다시 써라.\n" + "\n".join(
            f"- {e.rule} / {e.field} / {e.text or '(빈 값)'}: {e.detail}" for e in previous
        )
    system = system_t.substitute(step_topics=", ".join(STEP_TOPICS),
                                 banned_terms=", ".join(profile.banned_terms), tone=profile.tone,
                                 focus_kpis=", ".join(profile.focus_kpis))  # fmt: skip
    user = user_t.substitute(
        company_name=state["company_name"], stock_code=state["stock_code"],
        quarter_label=quarter_label(state["fy"], state["q"], _cur(state)), as_of=state["as_of"].isoformat(),
        table=render_table(state["rows"], state["fy"], state["q"]), filings=_fmt_filings(state["filings"]),
        kg_paths=_fmt_paths(state["kg_paths"], _kg_names(deps.conn, state["kg_paths"])),
        chunks=_fmt_chunks(state["chunks"], with_ids=deps.prompt_version in QUOTED_PROMPTS,
                           ir_lines=deps.prompt_version in IR_LINE_PROMPTS), retry_errors=retry,
    )  # fmt: skip
    return system, user


def draft(state: DraftState, deps: Deps) -> DraftState:
    system, user = _prompts(state, deps)
    schema = QuotedDraft if deps.prompt_version in QUOTED_PROMPTS else DraftOutput
    for attempt in range(SCHEMA_RETRIES + 1):
        result = deps.llm.generate(system, user, schema.model_json_schema(), temperature=0.0, max_tokens=MAX_TOKENS)
        try:
            output = schema.model_validate(result.parsed_json)
            update: DraftState = {"model_id": result.model_id}
            if isinstance(output, QuotedDraft):
                raw = output
                ir_quarter = f"{state['q']}Q{state['fy'] % 100:02d}" if deps.prompt_version in V3_PROMPTS else None
                output, errors, quotes = check_quotes(raw, state["chunks"], _cur(state).rcept_no, ir_quarter=ir_quarter,
                                                      ir_items=deps.prompt_version in IR_LINE_PROMPTS)  # fmt: skip
                removed = removed_lines(raw, errors, len(state["attempt_errors"]) + 1)
                update.update(quote_errors=errors, quotes=quotes,
                              removed_sentences=[*state.get("removed_sentences", []), *removed])  # fmt: skip
            if comparison := state.get("comparison"):
                output = comparison.with_summary(output)
            update["output"] = output
            return update
        except ValidationError as e:
            log.warning("%s 출력이 %s 스키마와 다름 %d건 (시도 %d/%d)",
                        result.model_id, schema.__name__, e.error_count(), attempt + 1, SCHEMA_RETRIES + 1)  # fmt: skip
    raise LLMError(f"{result.model_id} 출력이 {schema.__name__} 스키마와 {SCHEMA_RETRIES + 1}회 다름")


def _known_ids(state: DraftState) -> frozenset[str]:
    return frozenset(c.doc_id for c in state["chunks"]) | frozenset(state["filings"])


def _number_sources(state: DraftState, deps: Deps) -> tuple[str, ...]:
    """숫자 대조용 청크 원문. draft_v3는 IR 본문을 빼서 숫자를 DART 값(SQL·DART 청크)으로만 인정한다."""
    if deps.prompt_version in V3_PROMPTS:
        return tuple(c.text for c in state["chunks"] if c.source_type != "ir")
    return tuple(c.text for c in state["chunks"])


def verify_node(state: DraftState, deps: Deps) -> DraftState:
    ctx = VerifyContext(
        rows=state["rows"], fy=state["fy"], q=state["q"], chunk_texts=_number_sources(state, deps),
        known_ids=_known_ids(state), banned_terms=state["profile"].banned_terms,
        allow_no_cause=deps.prompt_version in QUOTED_PROMPTS,
        comparison=state.get("comparison"),
    )  # fmt: skip
    errors = verify(state["output"], ctx)
    errors.extend(state.get("quote_errors", []))
    if deps.prompt_version in QUOTED_PROMPTS:
        errors.extend(check_kg_relations(state["output"].step, f"KR:{state['stock_code']}", state["kg_paths"]))
    attempt = len(state["attempt_errors"]) + 1
    records = attempt_records(errors, state["output"], attempt, state.get("removed_sentences", []))
    return {"attempt_errors": [*state["attempt_errors"], errors],
            "attempt_records": [*state.get("attempt_records", []), *records]}  # fmt: skip


def after_verify(state: DraftState) -> str:
    """오류가 있고 재생성 횟수가 남았으면 draft로, 아니면 render로."""
    attempts = state["attempt_errors"]
    return "draft" if attempts[-1] and len(attempts) <= MAX_REGENERATIONS else "render"


def render(state: DraftState, deps: Deps) -> DraftState:
    report = build_report(state["attempt_errors"]).model_copy(
        update={"attempt_errors": state.get("attempt_records", [])}
    )
    warning = None
    if report.final_status == "warning":
        warning = f"재생성 {MAX_REGENERATIONS}회 후에도 남은 오류 {len(report.errors)}건: " + ", ".join(
            f"{e.rule}({_one_line(e.text)[:WARNING_TEXT_CHARS] or e.field})" for e in report.errors
        )
    sources = {no: SourceDoc(no, name, filed, False) for no, (name, filed) in state["filings"].items()}
    sources |= {
        c.doc_id: SourceDoc(c.doc_id, c.doc_name or c.doc_id, c.doc_date, c.is_synthetic) for c in state["chunks"]
    }
    # 검증과 재시도는 모델 원문에 적용한다. 저장·표시할 Step은 마지막에 한 번만 조립한다.
    output = state["output"]
    if deps.prompt_version in QUOTED_PROMPTS:
        step = render_step(output.step, f"KR:{state['stock_code']}", state["kg_paths"])
        output = output.model_copy(update={"step": step})
    md = render_report(state["company_name"], state["stock_code"], state["rows"], state["fy"], state["q"],
                       output, state["profile"].disclaimer, sources, warning,
                       comparison=state.get("comparison"))  # fmt: skip
    return {"report": report, "output": output, "output_md": md}


_IR_FIELDS = frozenset({"ir_quarter", "ir_page", "ir_label", "ir_section"})


def _chunk_record_exclude(chunk: RetrievedChunk) -> set[str]:
    # IR이 아닌 청크는 IR 선택 필드를 빼서 draft_v1·v2 검색 기록 형식을 그대로 둔다.
    return {"text"} if chunk.source_type == "ir" else {"text", *_IR_FIELDS}


def _retrieval_record(state: DraftState) -> dict[str, Any]:
    """평가(SPEC 9.3 출처 일치·2-hop 반영)와 근거 화면용으로 이번 실행에 주입한 자료를 남긴다.

    - chunks: 청크 메타데이터(본문은 chunks 테이블에서 chunk_id로 다시 읽는다)
    - quotes: draft_v2의 최종 Key·맥락 문장과 인용 구절
    - removed_sentences: draft_v2 인용 검증에서 지운 문장(시도·위치·문장·사유). 최종 초안에는 없다
    - kg_paths: [source, rel, target, source, rel, target, is_synthetic] (평가용. 마지막 값: 관계 중 가상 포함)
    - kg_evidence: 경로별 관계 2개 전체(근거 문장·출처 문서·날짜·가상 여부)
    """
    paths = state["kg_paths"]
    return {
        "query": state["query"],
        **({"quotes": state["quotes"]} if "quotes" in state else {}),
        **({"removed_sentences": state["removed_sentences"]} if "removed_sentences" in state else {}),
        **({"v3_selection": state["v3_selection"]} if "v3_selection" in state else {}),
        "filings": sorted(state["filings"]),
        "chunks": [c.model_dump(mode="json", exclude=_chunk_record_exclude(c)) for c in state["chunks"]],
        "kg_paths": [[*(x for e in p.edges for x in (e.source, e.relation, e.target)),
                      any(e.is_synthetic for e in p.edges)] for p in paths],
        "kg_evidence": [p.model_dump(mode="json") for p in paths],
    }  # fmt: skip


def save(state: DraftState, deps: Deps) -> DraftState:
    draft_id = insert_draft(deps.conn, {
        "analyst_id": state["analyst_id"], "corp_code": state["corp_code"], "fiscal_year": state["fy"],
        "quarter": state["q"], "pipeline": "fingraph", "model_id": state["model_id"],
        "prompt_version": deps.prompt_version, "as_of": state["as_of"],
        "output_json": Jsonb(state["output"].model_dump()), "output_md": state["output_md"],
        "attempts": state["report"].attempts, "verifier_report": Jsonb(state["report"].model_dump()),
        "retrieval": Jsonb(_retrieval_record(state)),
        "latency_ms": round((time.perf_counter() - state["started"]) * 1000),
    })  # fmt: skip
    return {"draft_id": draft_id}
