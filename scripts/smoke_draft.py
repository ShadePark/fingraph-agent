"""Phase 4 스모크: 실제 LLM으로 초안 1건을 만들고 drafts에 저장한다 (DB·LLM 필요, 결과 확인용).

사용: python scripts/smoke_draft.py memory 000660 2026 3 [--provider bedrock|ollama] [--pipeline baseline]

knowledge 담당 검색 함수(Phase 3)가 붙기 전 임시 검색:
- 청크: 당기 실적 행의 공시 원문(as_of 이전 실제 공시)을 600자 조각으로 나눠 앞에서 k개를 dart 청크로 쓴다
- KG: 빈 결과
"""

import argparse
import re
import sys
from datetime import date
from html.parser import HTMLParser

import psycopg
from dotenv import load_dotenv

from eval.baseline import run_baseline
from fingraph.agent.graph import run_draft
from fingraph.agent.nodes import Deps
from fingraph.config import db_params, load_analysts, load_app_config, require_env
from fingraph.db.repo import default_as_of, get_company, get_quarterly
from fingraph.ingest.dart_client import DartClient
from fingraph.llm.factory import make_client
from fingraph.schemas import RetrievedChunk

PIECE_CHARS = 600


class _Text(HTMLParser):
    """본문 텍스트만. <style>·<script> 안의 CSS·JS는 버린다(원문 앞부분이 CSS라 그대로 자르면 수치가 빠짐)."""

    SKIP = ("style", "script")

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self._skip += tag in self.SKIP

    def handle_endtag(self, tag: str) -> None:
        self._skip -= tag in self.SKIP and self._skip > 0

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_text(html: str) -> str:
    p = _Text()
    p.feed(html)
    return re.sub(r"\s+", " ", " ".join(p.parts)).strip()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("analyst_id")
    ap.add_argument("stock_code")
    ap.add_argument("fy", type=int)
    ap.add_argument("q", type=int)
    ap.add_argument("--provider", choices=["bedrock", "ollama"])
    ap.add_argument("--pipeline", choices=["fingraph", "baseline"], default="fingraph")
    args = ap.parse_args()

    load_dotenv()
    client = DartClient(require_env("DART_API_KEY"))
    with psycopg.connect(**db_params(), autocommit=True) as conn:

        def retrieve_chunks(query: str, corp_codes: list[str], as_of: date, k: int) -> list[RetrievedChunk]:
            rows = [
                r for r in get_quarterly(conn, corp_codes[0], as_of) if (r.fiscal_year, r.quarter) == (args.fy, args.q)
            ]
            out = []
            for r in rows:
                name, filed = conn.execute("SELECT report_nm, rcept_dt FROM disclosures WHERE rcept_no = %s",
                                           (r.rcept_no,)).fetchone()  # fmt: skip
                text = html_text(client.document_html(r.rcept_no))
                for start in range(0, len(text), PIECE_CHARS):  # 파이프라인 청크 상한(600자)에 맞춘 조각
                    out.append(RetrievedChunk(
                        chunk_id=len(out) + 1, doc_id=r.rcept_no, source_type="dart", doc_name=name, doc_date=filed,
                        corp_code=corp_codes[0], text=text[start : start + PIECE_CHARS], is_synthetic=False,
                    ))  # fmt: skip
            return out[:k]

        deps = Deps(conn=conn, llm=make_client(load_app_config(), args.provider), analysts=load_analysts(),
                    retrieve_chunks=retrieve_chunks, retrieve_kg=lambda canonical_id, as_of, limit: [])  # fmt: skip
        if args.pipeline == "baseline":
            as_of = default_as_of(conn, get_company(conn, args.stock_code)[0], args.fy, args.q)
            result = run_baseline(deps, args.analyst_id, args.stock_code, args.fy, args.q, as_of)
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stdout.write(result["output_md"] + f"\ndraft_id={result['draft_id']} model={result['model_id']}\n")
            return
        state = run_draft(deps, args.analyst_id, args.stock_code, args.fy, args.q)

    sys.stdout.write(state["output_md"] + "\n")
    sys.stdout.write(f"draft_id={state['draft_id']} model={state['model_id']} as_of={state['as_of']}\n")
    sys.stdout.write(f"verifier_report={state['report'].model_dump_json()}\n")
    for i, errors in enumerate(state["attempt_errors"], 1):
        sys.stdout.write(f"attempt {i}: {[(e.rule, e.field, e.text) for e in errors]}\n")


if __name__ == "__main__":
    main()
