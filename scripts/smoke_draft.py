"""스모크: 실제 LLM과 실제 검색기로 초안 1건을 만들고 drafts에 저장한다 (DB·Ollama·Aura·LLM 필요, 결과 확인용).

사용: python scripts/smoke_draft.py memory 000660 2026 3 [--provider bedrock|ollama] [--pipeline baseline]

검색기 (knowledge 담당 구현, SPEC 6.2):
- 청크: VectorSearch(conn, OllamaEmbedder()) — pgvector exact search, doc_date <= as_of
- KG: GraphSearch(session) — Aura 2-hop, 두 관계 모두 source_date <= as_of
"""

import argparse
import sys

import psycopg
from dotenv import load_dotenv

from eval.baseline import run_baseline
from fingraph.agent.graph import run_draft
from fingraph.agent.nodes import Deps
from fingraph.config import db_params, load_analysts, load_app_config
from fingraph.db.graph import open_driver
from fingraph.db.repo import default_as_of, get_company
from fingraph.embed.ollama_embed import OllamaEmbedder
from fingraph.embed.search import VectorSearch
from fingraph.kg.query import GraphSearch
from fingraph.llm.factory import make_client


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
    sys.stdout.reconfigure(encoding="utf-8")
    with psycopg.connect(**db_params(), autocommit=True) as conn, open_driver() as driver, driver.session() as session:
        deps = Deps(
            conn=conn, llm=make_client(load_app_config(), args.provider), analysts=load_analysts(),
            retrieve_chunks=VectorSearch(conn, OllamaEmbedder()), retrieve_kg=GraphSearch(session),
        )  # fmt: skip
        if args.pipeline == "baseline":
            as_of = default_as_of(conn, get_company(conn, args.stock_code)[0], args.fy, args.q)
            result = run_baseline(deps, args.analyst_id, args.stock_code, args.fy, args.q, as_of)
            sys.stdout.write(result["output_md"] + f"\ndraft_id={result['draft_id']} model={result['model_id']}\n")
            return
        state = run_draft(deps, args.analyst_id, args.stock_code, args.fy, args.q)

    sys.stdout.write(state["output_md"] + "\n")
    sys.stdout.write(f"draft_id={state['draft_id']} model={state['model_id']} as_of={state['as_of']}\n")
    sys.stdout.write(f"verifier_report={state['report'].model_dump_json()}\n")
    sys.stdout.write(f"chunks={[(c.doc_id, c.chunk_id) for c in state['chunks']]}\n")
    paths = [[f"{e.source}-{e.relation}-{e.target}" for e in p.edges] for p in state["kg_paths"]]
    sys.stdout.write(f"kg_paths={paths}\n")
    for i, errors in enumerate(state["attempt_errors"], 1):
        sys.stdout.write(f"attempt {i}: {[(e.rule, e.field, e.text) for e in errors]}\n")


if __name__ == "__main__":
    main()
