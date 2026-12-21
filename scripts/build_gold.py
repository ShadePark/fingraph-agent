"""Phase 5: 정답셋 초안(data/gold/eval_set.jsonl)과 사람 검토표(data/gold/review.md)를 SQL에서 만든다.

사용: python scripts/build_gold.py 2025Q4 2026Q1 2026Q2 2026Q3 --exclude-net 042700
- 정답 수치는 get_quarterly(as_of) 결과를 metrics로 계산한다. 파이프라인 출력은 쓰지 않는다(SPEC 9.1).
- as_of는 SPEC 4.6 기본값(해당 분기 가장 이른 실적 공시 접수일).
- 원문 자동 대조: P 행은 잠정실적 원문 재파싱, F 행은 fnltt 응답(4분기는 연간 − 3분기 누적)과 원 단위 비교.
- expected_2hop은 data/gold/expected_2hop.json(메모 원문만 보고 손으로 쓴 초안)에서 합친다.
- 사람 확인 전까지는 초안이다. 확인 결과는 data/gold/review.md에 남긴다.
"""

import argparse
import json
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from fingraph.config import db_params, load_analysts, require_env
from fingraph.db.repo import default_as_of, get_company, get_quarterly
from fingraph.ingest.dart_client import DartClient
from fingraph.ingest.financials import ANNUAL, Q3, parse_report, q4_standalone
from fingraph.ingest.prelim_parser import parse_prelim
from fingraph.metrics import compare, opm, opm_change_pp, round_half_up, to_bn
from fingraph.schemas import QuarterRow

GOLD_DIR = Path("data/gold")
FIELDS = ("revenue", "op_income", "net_income_ctl")
DART_VIEW = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="
REPRT = {1: "11013", 2: "11012", 3: Q3}


def parse_quarter(text: str) -> tuple[int, int]:
    year, q = text.upper().split("Q")
    return int(year), int(q)


def prev_q(fy: int, q: int) -> tuple[int, int]:
    return (fy - 1, 4) if q == 1 else (fy, q - 1)


def pct(value: float | None) -> float | None:
    return None if value is None else float(round_half_up(value))


def source_values(client: DartClient, corp_code: str, row: QuarterRow) -> tuple[int | None, ...]:
    """DB 값과 독립적으로 원문에서 다시 읽은 원 단위 값."""
    if row.status == "P":
        p = parse_prelim(client.document_html(row.rcept_no))
        return tuple(getattr(p, f) for f in FIELDS)
    if row.quarter == 4:
        annual = parse_report(client.fnltt(corp_code, row.fiscal_year, ANNUAL, row.basis), row.basis)
        q3 = parse_report(client.fnltt(corp_code, row.fiscal_year, Q3, row.basis), row.basis)
        amounts = q4_standalone(annual, q3)
    else:
        amounts = parse_report(
            client.fnltt(corp_code, row.fiscal_year, REPRT[row.quarter], row.basis), row.basis
        ).three_month
    return tuple(getattr(amounts, f) for f in FIELDS)


def values(row: QuarterRow | None, excluded: bool) -> dict | None:
    if row is None:
        return None
    return {
        "revenue_bn": to_bn(row.revenue),
        "op_bn": to_bn(row.op_income),
        "opm_pct": pct(opm(row.op_income, row.revenue)),
        "net_ctl_bn": None if excluded else to_bn(row.net_income_ctl),
    }


def margin(row: QuarterRow | None) -> float | None:
    return None if row is None else opm(row.op_income, row.revenue)


def pp(base: QuarterRow | None, cur: QuarterRow) -> str:
    change = opm_change_pp(margin(base), margin(cur))
    return "미기재" if change is None else f"{round_half_up(change)}%p"


def label(fy: int, q: int, row: QuarterRow | None) -> str:
    return f"{q}Q{fy % 100:02d}" + ("P" if row is not None and row.status == "P" else "")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("quarters", nargs="+", type=parse_quarter)
    ap.add_argument("--exclude-net", nargs="*", default=[], help="지배순이익을 평가에서 뺄 종목코드")
    args = ap.parse_args()

    load_dotenv()
    client = DartClient(require_env("DART_API_KEY"))
    hops = {
        (h["stock_code"], h["fy"], h["q"]): h
        for h in json.loads((GOLD_DIR / "expected_2hop.json").read_text(encoding="utf-8"))["questions"]
    }
    lines, review, hop_review = [], [], []
    with psycopg.connect(**db_params()) as conn:
        for analyst_id, profile in load_analysts().items():
            for stock_code in profile.coverage:
                corp_code, name = get_company(conn, stock_code)
                for fy, q in args.quarters:
                    as_of = default_as_of(conn, corp_code, fy, q)
                    rows = {(r.fiscal_year, r.quarter): r for r in get_quarterly(conn, corp_code, as_of)}
                    cur, prev, yago = rows[(fy, q)], rows.get(prev_q(fy, q)), rows.get((fy - 1, q))
                    excluded = stock_code in args.exclude_net
                    qid = f"Q{len(lines) + 1:02d}"
                    gold = {
                        "id": qid, "analyst_id": analyst_id, "stock_code": stock_code, "fy": fy, "q": q,
                        "as_of": as_of.isoformat(),
                        "expected": {
                            "revenue_bn": to_bn(cur.revenue), "op_bn": to_bn(cur.op_income),
                            "opm_pct": pct(opm(cur.op_income, cur.revenue)),
                            "net_ctl_bn": None if excluded else to_bn(cur.net_income_ctl),
                            "qoq": {"revenue": compare(prev and prev.revenue, cur.revenue).label(),
                                    "op": compare(prev and prev.op_income, cur.op_income).label()},
                            "yoy": {"revenue": compare(yago and yago.revenue, cur.revenue).label(),
                                    "op": compare(yago and yago.op_income, cur.op_income).label()},
                        },
                        # 채점용 실적표 나머지 칸(SPEC 9.1 형식 밖 추가 필드): 직전·전년동기 값, OPM %p, 순이익 증감
                        "reference": {
                            "prev": values(prev, excluded), "yago": values(yago, excluded),
                            "opm_pp": {"qoq": pp(prev, cur), "yoy": pp(yago, cur)},
                            "net": None if excluded else {
                                "qoq": compare(prev and prev.net_income_ctl, cur.net_income_ctl).label(),
                                "yoy": compare(yago and yago.net_income_ctl, cur.net_income_ctl).label(),
                            },
                        },
                        "expected_2hop": hops[(stock_code, fy, q)]["paths"],
                        "expected_sources": [cur.rcept_no, *hops[(stock_code, fy, q)]["sources"]],
                        "sources_detail": {
                            k: None if r is None else {"label": label(*key, r), "rcept_no": r.rcept_no,
                                                       "available_at": r.available_at.isoformat()}
                            for k, key, r in (("cur", (fy, q), cur), ("prev", prev_q(fy, q), prev),
                                              ("yago", (fy - 1, q), yago))
                        },
                        "excluded": ["net_ctl_bn"] if excluded else [],
                    }  # fmt: skip
                    lines.append(gold)
                    hop = hops[(stock_code, fy, q)]
                    paths = "<br>".join(" — ".join(p) for p in hop["paths"]) or "없음"
                    hop_review.append(
                        f"| {qid} | {name} | {label(fy, q, cur)} | {as_of} | {paths} "
                        f"| {', '.join(hop['sources']) or '-'} | {hop.get('why', '')} | [ ] |"
                    )
                    checks = []
                    for tag, r in (("당기", cur), ("직전", prev), ("전년", yago)):
                        if r is None:
                            checks.append(f"{tag} 없음")
                            continue
                        same = source_values(client, corp_code, r) == tuple(getattr(r, f) for f in FIELDS)
                        checks.append(f"{tag} {'일치' if same else '불일치'}")
                    e = gold["expected"]
                    net = e["net_ctl_bn"]
                    net_cell = "제외" if excluded else ("미기재" if net is None else f"{net:,}")
                    review.append(
                        f"| {qid} | {name} ({stock_code}) | {label(fy, q, cur)} | {as_of} "
                        f"| [{cur.rcept_no}]({DART_VIEW}{cur.rcept_no}) | {e['revenue_bn']:,} | {e['op_bn']:,} "
                        f"| {e['opm_pct']} | {net_cell} "
                        f"| {e['qoq']['revenue']} / {e['qoq']['op']} | {e['yoy']['revenue']} / {e['yoy']['op']} | "
                        + " | ".join(f"[{r.rcept_no}]({DART_VIEW}{r.rcept_no})" if r else "-" for r in (prev, yago))
                        + f" | {', '.join(checks)} | [ ] |"
                    )

    GOLD_DIR.mkdir(parents=True, exist_ok=True)
    (GOLD_DIR / "eval_set.jsonl").write_text(
        "".join(json.dumps(g, ensure_ascii=False) + "\n" for g in lines), encoding="utf-8"
    )
    num_header = (
        "| id | 종목 | 분기 | as_of | 당기 공시 | 매출 | 영업이익 | OPM(%) | 지배순이익 | QoQ 매출/영업이익 "
        "| YoY 매출/영업이익 | 직전분기 공시 | 전년동기 공시 | 원문 자동 대조(원 단위) | 사람 확인 |\n"
        "| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | --- | --- | --- | --- | --- | --- |\n"
    )
    hop_header = (
        "| id | 종목 | 분기 | as_of | 2-hop 정답 경로 | 근거 메모 | 비고 | 사람 확인 |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
    )
    intro = (GOLD_DIR / "review_intro.md").read_text(encoding="utf-8")
    (GOLD_DIR / "review.md").write_text(
        intro + "\n## 1. 수치 정답 (단위: 십억원)\n\n" + num_header + "\n".join(review)
        + "\n\n## 2. 2-hop 정답 (초안)\n\n" + hop_header + "\n".join(hop_review) + "\n",
        encoding="utf-8",
    )  # fmt: skip
    print(f"{len(lines)}문항 → {GOLD_DIR}/eval_set.jsonl, review.md")


if __name__ == "__main__":
    main()
