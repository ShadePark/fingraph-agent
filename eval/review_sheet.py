"""사람 판정용 문항별 검토 시트와 오답 유형 분류 (docs/eval_io.md 5절의 태깅 CSV를 채우는 데 쓴다).

- eval/tags/{name}_review.md: 문항마다 생성 문장(출처 표시), 인용 출처의 원문(모델이 본 600자),
  정답 출처, 2-hop 정답과 자동 후보, 수치 자동 채점과 오답 유형. source_ok는 비워 둔다(사람이 CSV에 채움).
- 오답 유형: 수치 오답을 칸·숫자 단위로 "답 없음 / 틀린 숫자 / 단위 오류"로 나눈다.
  단위 오류 = 값은 맞는데 단위만 다름(10의 거듭제곱 배, %와 %p 혼동).

원문은 chunks·disclosures를 as_of 이하 조건으로 읽는다(불변식 2). 기준일 이후 문서는 "찾지 못함"으로 보인다.
사용: PYTHONPATH="src;." python -m eval.review_sheet fingraph_qwen [...]
"""

import argparse
import csv
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from dotenv import load_dotenv

from eval.metrics import (
    HALF_BN,
    MISSING,
    NOT_APPLICABLE,
    RESULTS_DIR,
    TAGS_DIR,
    _allowed,
    _norm,
    expected_table,
    load_gold,
    load_results,
    parse_table,
)
from fingraph.agent.nodes import MAX_CHUNK_CHARS, _one_line
from fingraph.config import db_params
from fingraph.verify.numbers import extract_numbers

NO_ANSWER, WRONG, UNIT = "답 없음", "틀린 숫자", "단위 오류"
TYPES = (NO_ANSWER, WRONG, UNIT)
SCALES = [Decimal(10) ** k for k in range(1, 7)]
PCT_TOL = Decimal("0.05")
_SOURCE_ID = re.compile(r"\b\d{14}\b|\bSYN_[\w-]+\.md\b")
_NUM = re.compile(r"^(-?\d+(?:\.\d+)?)(%p|%)?$")
QUOTE_WINDOW = 200  # 판정 시트에 인용 구절과 함께 보일 청크 원문 앞뒤 글자 수
MIN_NAME_CHARS = 4  # 이보다 짧은 문서명은 우연히 겹치기 쉬워 언급 후보로 보지 않는다

CRITERIA = """\
## source_ok 판정 기준 (SPEC 9.3 "출처 일치")

입력값은 `1` 또는 `0`만 쓴다. `eval/tags/{name}.csv`의 `source_ok` 칸에 넣고, 0이면 `note`에 이유를 한 줄 적는다.

- **1**: 아래 세 가지를 모두 만족한다.
  1. 인용한 접수번호·메모 파일명이 실제 문서이고 기준일(as_of) 이전 문서다. (아래 "인용 출처 원문"에 원문이 보이면 충족)
  2. 출처를 붙인 문장(Key, 맥락 각 줄)의 내용을 그 원문이 뒷받침한다.
     숫자는 원문과 같고, 사실관계는 원문에 있는 내용이다.
  3. 실적표 "자료:" 줄의 접수번호가 당기 실적 공시(아래 "정답 출처"의 당기)와 같다.
     같은 분기 실적을 담은 잠정실적 공시(예: 정답은 분기보고서인데 같은 분기 잠정실적 공시)를 인용했고
     그 원문 숫자가 표와 맞으면 인정한다(1). (2026-12-22 사용자 기준, 모든 조합 동일)
- **0**: 하나라도 어긋난다. 예: 없는 ID, 기준일 이후 문서, 원문에 없는 내용을 그 출처로 인용,
  실적표 출처 접수번호가 다름, 출처 줄이 비었거나 "미기재".
- 일부 줄만 맞으면 0이다(수치 정확도처럼 문항 단위 전부 맞음 = 1).
- Key가 "자료에서 확인되지 않음"(draft_v1) 또는 "공시에서 원인 확인 불가"(draft_v2)이고 출처가 없으면
  그 줄은 감점하지 않는다(프롬프트가 허용한 표현). 나머지 줄로 판정한다.
- "ID 없이 언급된 출처"(날짜·문서명·KG 관계로만 가리킨 문서)도 2번 기준으로 함께 본다.
  자동 후보라서 우연히 날짜만 겹친 문서가 섞일 수 있다. 문장이 그 문서를 가리키지 않으면 무시한다.
- **`해당 없음`**: LLM이 고른 출처가 하나도 없는 문항(FinGraph는 Key 출처 ID와 맥락 출처 ID가 모두 없음,
  Baseline은 초안에 출처 ID가 없음). 실적표 "자료:" 줄(코드 작성)만 남은 문항이다. 결과표는 이 문항을
  분모에서 빼고 개수를 따로 적는다(2026-12-22 사용자 기준). 이 규칙에 맞는 행은 CSV에 미리 채워 두었다.

참고: FinGraph의 실적표와 그 "자료:" 줄은 코드가 SQL 값으로 그린다(3번은 구조상 항상 맞음).
LLM이 고른 출처는 Key·맥락 줄이다. draft_v2의 Key·맥락은 문장마다 원문 인용 구절을 검증해
통과한 문장만 남고, 그 구절을 "문장별 인용 구절"에 싣는다. draft_v2 Step은 KG 경로를 코드가 문장으로 바꾼다.
Baseline은 실적표와 "자료:" 줄 전체를 LLM이 쓴다.
"""


# ---------- 오답 유형 ----------


def _split(cell: str) -> tuple[Decimal, str] | None:
    m = _NUM.match(cell)
    return (Decimal(m[1]), m[2] or "") if m else None


def _scaled(got: Decimal, want: Decimal, tol: Decimal) -> bool:
    return any(abs(got * s - want) <= tol or abs(got / s - want) <= tol for s in SCALES)


def classify_cell(got_raw: str, want_raw: str, row: str, i: int) -> str | None:
    got, want = _norm(got_raw), _norm(want_raw)
    if row == "opm" and i < 3:
        got = got.removesuffix("%")
    if got == want:
        return None
    if got in ("", MISSING):
        return NO_ANSWER
    g, w = _split(got), _split(want)
    if g is None or w is None:  # 예: 흑전 자리에 %, % 자리에 흑전
        return WRONG
    if g[0] == w[0]:  # 값은 같고 %·%p 표기만 다름
        return UNIT
    tol = Decimal("0.5") if (row != "opm" and i < 3) else PCT_TOL
    return UNIT if _scaled(g[0], w[0], tol) else WRONG


def _summary(md: str) -> str:
    return md.split("### 핵심 요약", 1)[-1].split("###", 1)[0] if "### 핵심 요약" in md else ""


def classify(md: str | None, gold: dict[str, Any]) -> list[tuple[str, str]]:
    """(유형, 설명) 목록. 비어 있으면 수치 정답."""
    if not md:
        return [(NO_ANSWER, "출력 없음")]
    out: list[tuple[str, str]] = []
    actual = parse_table(md)
    for row, cells in expected_table(gold).items():
        got = actual.get(row)
        if got is None or len(got) < len(cells):
            out.append((NO_ANSWER, f"표 {row} 행 없음"))
            continue
        for i, (w, g) in enumerate(zip(cells, got, strict=False)):
            if kind := classify_cell(g, w, row, i):
                out.append((kind, f"표 {row}[{i}] {g!r}≠{w!r}"))
    allowed = _allowed(gold)
    for n in extract_numbers(_summary(md)):
        tol = max(n.tolerance, HALF_BN) if n.kind == "money" else n.tolerance
        if any(abs(abs(n.value) - abs(v)) <= tol for v in allowed[n.kind]):
            continue
        other = {"pct": "pp", "pp": "pct"}.get(n.kind)
        swapped = other is not None and any(abs(abs(n.value) - abs(v)) <= tol for v in allowed[other])
        scaled = n.kind == "money" and any(_scaled(abs(n.value), abs(v), tol) for v in allowed["money"])
        out.append((UNIT if swapped or scaled else WRONG, f"요약 {n.text}"))
    return out


# ---------- 원문 조회 (as_of 이하) ----------


def _chunk_texts(
    conn: psycopg.Connection, chunk_ids: list[int], as_of: date, limit: int | None = MAX_CHUNK_CHARS
) -> dict[int, str]:
    rows = conn.execute(
        "SELECT chunk_id, text FROM chunks WHERE chunk_id = ANY(%s) AND doc_date <= %s", (chunk_ids, as_of)
    ).fetchall()
    return {r[0]: _one_line(r[1])[:limit] for r in rows}


def _lookup_docs(conn: psycopg.Connection, ids: list[str], as_of: date) -> dict[str, str]:
    """모델에 주입되지 않은 ID가 기준일 이전 문서로 존재하는지."""
    found = {
        r[0]: f"[공시] {r[1]} ({r[2]})"
        for r in conn.execute(
            "SELECT rcept_no, report_nm, rcept_dt FROM disclosures WHERE rcept_no = ANY(%s) AND rcept_dt <= %s",
            (ids, as_of),
        )
    }
    for r in conn.execute(
        "SELECT DISTINCT doc_id, doc_name, doc_date FROM chunks WHERE doc_id = ANY(%s) AND doc_date <= %s",
        (ids, as_of),
    ):
        found.setdefault(r[0], f"[청크 문서] {r[1]} ({r[2]})")
    return found


def _doc_chunks(conn: psycopg.Connection, doc_id: str, as_of: date) -> list[tuple[int, str]]:
    """모델에 청크로 주입되지 않은 문서(예: KG 관계의 메모)의 원문."""
    rows = conn.execute(
        "SELECT chunk_id, text FROM chunks WHERE doc_id = %s AND doc_date <= %s ORDER BY chunk_id", (doc_id, as_of)
    ).fetchall()
    return [(r[0], _one_line(r[1])[:MAX_CHUNK_CHARS]) for r in rows]


def _filing_meta(conn: psycopg.Connection, ids: list[str], as_of: date) -> dict[str, tuple[str, date]]:
    rows = conn.execute(
        "SELECT rcept_no, report_nm, rcept_dt FROM disclosures WHERE rcept_no = ANY(%s) AND rcept_dt <= %s",
        (ids, as_of),
    ).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def _names(conn: psycopg.Connection) -> dict[str, str]:
    return {code: name for code, name in conn.execute("SELECT stock_code, name FROM companies")}


# ---------- 시트 ----------


def _cited(rec: dict[str, Any]) -> list[str]:
    ids = _SOURCE_ID.findall(rec["output_md"] or "")
    out = rec.get("output_json")
    if out:  # FinGraph 맥락 "자료:" 줄은 문서명으로 렌더링되므로 JSON의 ID를 함께 본다
        ids += out.get("key_source_ids", []) + [s for line in out.get("context", []) for s in line["source_ids"]]
    return list(dict.fromkeys(ids))


def _sentences(rec: dict[str, Any]) -> list[str]:
    out = rec.get("output_json")
    md = rec["output_md"] or ""
    table_src = [ln for ln in md.splitlines() if ln.startswith("자료: 전자공시")]
    if out:
        lines = [f"- **Signal:** {out['signal']}",
                 f"- **Key:** {out['key']}  \n  ↳ 출처 ID: {', '.join(out['key_source_ids']) or '(없음)'}",
                 f"- **Step:** {out['step']}"]  # fmt: skip
        lines += [f"- **맥락:** {c['text']}  \n  ↳ 출처 ID: {', '.join(c['source_ids']) or '(없음)'}"
                  for c in out["context"]]  # fmt: skip
        return lines + [f"- **실적표 출처 줄(코드):** {s}" for s in table_src]
    body = _summary(md).strip().splitlines()
    if "### 분기" in md:  # Baseline은 실적표도 LLM이 쓴다
        body += ["", *md.split("### 분기", 1)[1].split("###", 1)[0].splitlines()[1:], ""]
    ctx = md.split("### 밸류체인 영향 및 주요 맥락", 1)[-1].strip().splitlines() if "### 밸류체인" in md else []
    return body + ctx + [f"- **실적표 출처 줄(LLM):** {s}" for s in table_src]


def _model_text(rec: dict[str, Any]) -> str:
    """LLM이 쓴 문장. FinGraph 맥락 "자료:" 줄은 코드가 ID로 그리므로 JSON 문장만 본다."""
    out = rec.get("output_json")
    if out:
        return "\n".join([out["signal"], out["key"], out["step"], *(c["text"] for c in out["context"])])
    return rec["output_md"] or ""


def _date_patterns(d: date) -> list[re.Pattern[str]]:
    forms = [f"{d:%Y-%m-%d}", f"{d:%Y.%m.%d}", f"{d.year}년 {d.month}월 {d.day}일", f"{d.month}월 {d.day}일",
             f"{d.month}/{d.day}"]  # fmt: skip
    return [re.compile(rf"(?<!\d){re.escape(f)}(?!\d)") for f in forms]


def _mentioned(rec: dict[str, Any], docs: dict[str, tuple[str, date]], label: Any) -> dict[str, str]:
    """ID 없이 날짜·문서명·KG 관계로만 가리킨 문서 후보 {doc_id: 이유}."""
    text = _model_text(rec)
    compact = "".join(text.split())
    found: dict[str, str] = {}
    for sid, (name, d) in docs.items():
        hit = next((m[0] for pat in _date_patterns(d) if (m := pat.search(text))), None)
        if hit:
            found[sid] = f"날짜 언급 '{hit}'"
        elif name and len(name) >= MIN_NAME_CHARS and "".join(name.split()) in compact:
            found[sid] = f"문서명 언급 '{name}'"
    for p in rec["retrieval"].get("kg_evidence", []):
        for e in p["edges"]:
            a, b = label(e["source"]), label(e["target"])
            if a in text and b in text:
                found.setdefault(e["source_doc"], f"KG 관계 언급 ({a} –{e['relation']}→ {b}): {e['evidence']}")
    return found


def _doc_lines(sid: str, chunks: list[dict[str, Any]], texts: dict[int, str], filings: set[str],
               other: str) -> list[str]:  # fmt: skip
    hits = [c for c in chunks if c["doc_id"] == sid]
    if hits:
        return [f"- **{sid}** {c['doc_name']}{' (가상)' if c['is_synthetic'] else ''} {c['doc_date']} · "
                f"chunk {c['chunk_id']}  \n  > {texts.get(c['chunk_id'], '원문 없음')}" for c in hits]  # fmt: skip
    if sid in filings:
        return [f"- **{sid}** [실적표 출처 공시] 본문 없음. 실적표 수치와 대조"]
    return [f"- **{sid}** {other}"]


def _around(body: str, quote: str) -> str:
    """인용 구절 앞뒤 QUOTE_WINDOW자. 공백 차이로 위치를 못 찾으면 앞부분을 보인다."""
    pos = body.find(quote)
    if pos == -1:
        return body[:MAX_CHUNK_CHARS] + " (인용 위치를 공백 그대로는 찾지 못함)"
    start, end = max(0, pos - QUOTE_WINDOW), pos + len(quote) + QUOTE_WINDOW
    return ("…" if start else "") + body[start:end] + ("…" if end < len(body) else "")


def _quote_lines(rec: dict[str, Any], texts: dict[int, str]) -> list[str]:
    quotes = rec["retrieval"].get("quotes")
    if quotes is None:
        return []
    out = ["", "### 문장별 인용 구절 (draft_v2, 검증 통과 문장만 저장)"]
    if not quotes:
        return [*out, "- (없음) Key·맥락에 검증을 통과한 문장이 없다."]
    for q in quotes:
        around = _around(texts.get(q["chunk_id"], "원문 없음"), q["quote"])
        out.append(f"- **{q['field']}** {q['doc_id']} · chunk {q['chunk_id']}  \n"
                   f"  > 인용: {q['quote']}  \n  > 청크 원문(인용 앞뒤 {QUOTE_WINDOW}자): {around}")  # fmt: skip
    return out


def _section(qid: str, g: dict[str, Any], rec: dict[str, Any], tag: dict[str, str], conn: psycopg.Connection,
             names: dict[str, str]) -> str:  # fmt: skip
    as_of = date.fromisoformat(g["as_of"])
    name = names.get(g["stock_code"], g["stock_code"])
    out = [f"## {qid} · {name}({g['stock_code']}) {g['q']}Q{g['fy'] % 100:02d} · as_of {as_of}", ""]
    if rec.get("error"):
        return "\n".join([*out, f"실행 오류: {rec['error']}", ""])

    kinds = classify(rec["output_md"], g)
    counts = Counter(k for k, _ in kinds)
    out += [f"- 수치 자동 채점 number_ok = **{tag['number_ok']}**"
            + (f" · 오답 유형: {', '.join(f'{k} {counts[k]}' for k in TYPES if counts[k])}" if kinds else ""),
            *(f"  - {k}: {d}" for k, d in kinds)]  # fmt: skip
    cur = g["sources_detail"].get("cur", {})
    out.append(f"- 정답 출처: 당기 {cur.get('label', '')} 접수번호 {cur.get('rcept_no', MISSING)}"
               f" · expected_sources {', '.join(g['expected_sources'])}")  # fmt: skip
    if g["expected_2hop"]:
        paths = "; ".join(" → ".join(p) for p in g["expected_2hop"])
        auto = f"자동 후보 hop2 = **{tag['hop2']}** (중간·끝 엔티티 이름이 초안에 있으면 1)"
        out.append(f"- 2-hop 정답: {paths} · {auto}")
    else:
        out.append("- 2-hop 정답: 없음 (hop2 = 해당 없음)")

    def label(cid: str) -> str:
        return f"{names[cid[3:]]}({cid})" if cid.startswith("KR:") and cid[3:] in names else cid

    for p in rec["retrieval"].get("kg_evidence", []):
        edges = " / ".join(f"{label(e['source'])} -{e['relation']}-> {label(e['target'])} "
                           f"[{e['source_doc']} {e['source_date']}]" for e in p["edges"])  # fmt: skip
        out.append(f"  - 주입된 KG 경로: {edges}")

    out += ["", "### 생성 문장", *_sentences(rec), "", "### 인용 출처 원문 (모델이 본 텍스트, 600자)"]
    chunks = rec["retrieval"]["chunks"]
    quotes = rec["retrieval"].get("quotes") or []
    texts = _chunk_texts(conn, [c["chunk_id"] for c in chunks], as_of)
    filings = set(rec["retrieval"].get("filings", []))
    cited = _cited(rec)
    missing = [i for i in cited if i not in filings and i not in {c["doc_id"] for c in chunks}]
    lookup = _lookup_docs(conn, missing, as_of) if missing else {}
    for sid in cited:
        out += _doc_lines(sid, chunks, texts, filings,
                          f"모델에 주입되지 않은 ID · {lookup.get(sid, '기준일 이전 문서에서 찾지 못함')}")  # fmt: skip
    out += _quote_lines(rec, _chunk_texts(conn, [q["chunk_id"] for q in quotes], as_of, None) if quotes else {})

    docs = {c["doc_id"]: (c["doc_name"], date.fromisoformat(str(c["doc_date"]))) for c in chunks}
    docs.update(_filing_meta(conn, sorted(filings), as_of))
    plain = {f"KR:{code}": nm for code, nm in names.items()}
    mentioned = {k: v for k, v in _mentioned(rec, docs, lambda cid: plain.get(cid, cid)).items() if k not in cited}
    out += ["", "### ID 없이 언급된 출처 (날짜·문서명·KG 관계, 자동 후보)"]
    if not mentioned:
        out.append("- (없음)")
    for sid, why in mentioned.items():
        out.append(f"- 근거: {why}")
        if any(c["doc_id"] == sid for c in chunks) or sid in filings:
            out += _doc_lines(sid, chunks, texts, filings, "")
            continue
        body = _doc_chunks(conn, sid, as_of)
        out += [f"- **{sid}** · chunk {cid}  \n  > {t}" for cid, t in body] or [
            f"- **{sid}** 기준일 이전 문서에서 찾지 못함"
        ]
    given = ", ".join(dict.fromkeys(c["doc_id"] for c in chunks))
    todo = ("- source_ok = 해당 없음 (LLM이 고른 출처 없음, CSV에 미리 채움)" if tag["source_ok"] == NOT_APPLICABLE
            else "- [ ] source_ok = ___ (CSV에 입력)")  # fmt: skip
    out += ["", f"모델에 준 청크 문서: {given}", "", todo, "", "---", ""]
    return "\n".join(out)


def write_sheet(name: str, conn: psycopg.Connection) -> tuple[Path, tuple[int, Counter, Counter]]:
    gold, results = load_gold(), load_results(RESULTS_DIR / f"{name}.jsonl")
    with (TAGS_DIR / f"{name}.csv").open(encoding="utf-8-sig", newline="") as f:
        tags = {t["id"]: t for t in csv.DictReader(f)}
    names = _names(conn)
    by_question: Counter = Counter()
    by_item: Counter = Counter()
    n_wrong = 0
    sections = []
    for qid, g in gold.items():
        rec = results[qid]
        kinds = classify(rec.get("output_md"), g)
        n_wrong += bool(kinds)
        by_item.update(k for k, _ in kinds)
        by_question.update({k for k, _ in kinds})
        sections.append(_section(qid, g, rec, tags[qid], conn, names))
    stats = (n_wrong, by_question, by_item)
    head = [f"# {name} 판정 시트", "", CRITERIA.replace("{name}", name), summary_table({name: stats}), ""]
    path = TAGS_DIR / f"{name}_review.md"
    path.write_text("\n".join(head + sections), encoding="utf-8")
    return path, stats


def summary_table(stats: dict[str, tuple[int, Counter, Counter]]) -> str:
    """유형별 '문항 수 (칸·숫자 수)'. 한 문항에 유형이 여러 개면 각 유형에 한 번씩 센다."""
    lines = ["| 조합 | 수치 오답 문항 | 답 없음 | 틀린 숫자 | 단위 오류 |", "| --- | --- | --- | --- | --- |"]
    n = len(load_gold())
    for name, (n_wrong, q, i) in stats.items():
        cells = [f"{q[k]}문항 ({i[k]}개)" for k in TYPES]
        lines.append(f"| {name} | {n_wrong}/{n} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="+", help="예: fingraph_qwen baseline_qwen")
    args = ap.parse_args()
    stats = {}
    with psycopg.connect(**db_params()) as conn:
        for name in args.names:
            path, stats[name] = write_sheet(name, conn)
            print(path)
    print(summary_table(stats))


if __name__ == "__main__":
    load_dotenv()
    main()
