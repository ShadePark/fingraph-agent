"""FinGraph LangGraph 파이프라인 (SPEC 6.2):

load_profile → fetch_financials → retrieve_kg → retrieve_chunks → draft → verify
  → (오류 있고 재생성 2회 이내면 draft로) → render → save
"""

import time
from datetime import date
from functools import partial

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from fingraph.agent import nodes
from fingraph.agent.nodes import Deps
from fingraph.agent.state import DraftState


def build_graph(deps: Deps) -> CompiledStateGraph:
    g = StateGraph(DraftState)
    for name, fn in [
        ("load_profile", nodes.load_profile),
        ("fetch_financials", nodes.fetch_financials),
        ("retrieve_kg", nodes.retrieve_kg),
        ("retrieve_chunks", nodes.retrieve_chunks),
        ("draft", nodes.draft),
        ("verify", nodes.verify_node),
        ("render", nodes.render),
        ("save", nodes.save),
    ]:
        g.add_node(name, partial(fn, deps=deps))
    g.add_edge(START, "load_profile")
    g.add_edge("load_profile", "fetch_financials")
    g.add_edge("fetch_financials", "retrieve_kg")
    g.add_edge("retrieve_kg", "retrieve_chunks")
    g.add_edge("retrieve_chunks", "draft")
    g.add_edge("draft", "verify")
    g.add_conditional_edges("verify", nodes.after_verify, {"draft": "draft", "render": "render"})
    g.add_edge("render", "save")
    g.add_edge("save", END)
    return g.compile()


def run_draft(deps: Deps, analyst_id: str, stock_code: str, fy: int, q: int, as_of: date | None = None) -> DraftState:
    state = {"analyst_id": analyst_id, "stock_code": stock_code, "fy": fy, "q": q, "as_of": as_of,
             "started": time.perf_counter()}  # fmt: skip
    return build_graph(deps).invoke(state)
