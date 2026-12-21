"""Phase 2 점검: 평가 문항별 get_quarterly 결과를 잠정실적 원문과 대조한다 (스모크, DB 필요).

사용: python scripts/check_quarterly.py 2025Q4 2026Q1 2026Q2 2026Q3
- as_of = 그 분기 P 행의 available_at (SPEC 4.6 기본값: 잠정실적 공시일)
- 당기 행이 P이고 원 단위 값이 원문 재파싱 값과 같으면 "일치"
- 직전분기·전년동기 행이 as_of 시점에 있어야 QoQ/YoY를 낼 수 있다
"""

import argparse
import sys

import psycopg
from dotenv import load_dotenv

from fingraph.config import db_params, load_analysts, require_env
from fingraph.db.repo import get_quarterly
from fingraph.ingest.dart_client import DartClient
from fingraph.ingest.prelim_parser import parse_prelim
from fingraph.metrics import compare, opm, round_half_up, to_bn

FIELDS = ("revenue", "op_income", "net_income_ctl")


def parse_quarter(text: str) -> tuple[int, int]:
    year, q = text.upper().split("Q")
    return int(year), int(q)


def prev_quarter(y: int, q: int) -> tuple[int, int]:
    return (y - 1, 4) if q == 1 else (y, q - 1)


def fmt(v: int | None) -> str:
    return "미기재" if v is None else f"{to_bn(v):,}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("quarters", nargs="+", type=parse_quarter)
    args = ap.parse_args()

    load_dotenv()
    client = DartClient(require_env("DART_API_KEY"))
    coverage = [code for p in load_analysts().values() for code in p.coverage]
    header = [
        "종목",
        "분기",
        "as_of",
        "접수번호",
        "매출",
        "영업이익",
        "지배순이익",
        "OPM",
        "영업이익 QoQ",
        "영업이익 YoY",
        "원문 대조",
    ]
    out = [
        "| " + " | ".join(header) + " |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    ok = not_compared = 0
    with psycopg.connect(**db_params()) as conn:
        corp = dict(conn.execute("SELECT stock_code, corp_code FROM companies").fetchall())
        for stock_code in coverage:
            for y, q in args.quarters:
                as_of = conn.execute(
                    "SELECT available_at FROM financials WHERE corp_code = %s AND fiscal_year = %s AND quarter = %s"
                    " AND status = 'P'",
                    (corp[stock_code], y, q),
                ).fetchone()
                if as_of is None:
                    out.append(f"| {stock_code} | {q}Q{y % 100} | - | - | | | | | | | P 행 없음 |")
                    continue
                rows = {(r.fiscal_year, r.quarter): r for r in get_quarterly(conn, corp[stock_code], as_of[0])}
                cur, prev, yago = rows.get((y, q)), rows.get(prev_quarter(y, q)), rows.get((y - 1, q))
                if cur is None:
                    out.append(f"| {stock_code} | {q}Q{y % 100} | {as_of[0]} | - | | | | | | | 당기 행 없음 |")
                    continue
                has_base = prev is not None and yago is not None
                if cur.status == "P":
                    src = parse_prelim(client.document_html(cur.rcept_no))
                    same = all(getattr(cur, f) == getattr(src, f) for f in FIELDS)
                    verdict = "일치" if same else "불일치"
                    ok += same and has_base
                else:  # 확정 보고서가 잠정실적과 같은 날 접수돼 F가 우선 (SPEC 4.5). 잠정 원문과 비교하지 않는다
                    verdict = "비교 안 함: F 우선(같은 날 확정 공시, fnltt 값)"
                    not_compared += 1
                margin = opm(cur.op_income, cur.revenue)
                out.append(
                    f"| {stock_code} | {q}Q{y % 100}{cur.status} | {as_of[0]} | {cur.rcept_no} | {fmt(cur.revenue)} "
                    f"| {fmt(cur.op_income)} | {fmt(cur.net_income_ctl)} "
                    f"| {'미기재' if margin is None else round_half_up(margin)} "
                    f"| {compare(prev.op_income if prev else None, cur.op_income).label()} "
                    f"| {compare(yago.op_income if yago else None, cur.op_income).label()} "
                    f"| {verdict}{'' if has_base else ', 비교 분기 없음'} |"
                )
    total = len(coverage) * len(args.quarters)
    out.append(f"\n잠정 원문 일치 + 비교 분기 있음: {ok}/{total}, 원문 비교 안 함(F 우선): {not_compared}/{total}")
    sys.stdout.write("\n".join(out) + "\n")


if __name__ == "__main__":
    main()
