"""FinGraph LangGraph 파이프라인 (SPEC 6.2):

load_profile → fetch_financials → retrieve_kg → retrieve_chunks → draft → verify
  → (오류 있고 재생성 2회 미만이면 draft로) → render → save
"""

import time
from datetime import date
from functools import partial

from langgraph.graph import END, START, StateGraph

from fingraph.agent import nodes
from fingraph.agent.nodes import Deps
from fingraph.agent.state import DraftState


def build_graph(deps: Deps):
    started = time.perf_counter()
    g = StateGraph(DraftState)
    steps = [
        ("load_profile", nodes.load_profile),
        ("fetch_financials", nodes.fetch_financials),
        ("retrieve_kg", nodes.retrieve_kg),
        ("retrieve_chunks", nodes.retrieve_chunks),
        ("draft", nodes.draft),
        ("verify", nodes.verify_node),
        ("render", nodes.render),
    ]
    for name, fn in steps:
        g.add_node(name, partial(fn, deps=deps))
    g.add_node("save", partial(nodes.save, deps=deps, started=started))
    g.add_edge(START, "load_profile")
    for (a, _), (b, _) in zip(steps[:5], steps[1:6], strict=True):
        g.add_edge(a, b)
    g.add_conditional_edges("verify", nodes.after_verify, {"draft": "draft", "render": "render"})
    g.add_edge("render", "save")
    g.add_edge("save", END)
    return g.compile()


def run_draft(deps: Deps, analyst_id: str, stock_code: str, fy: int, q: int, as_of: date | None = None) -> DraftState:
    return build_graph(deps).invoke(
        {"analyst_id": analyst_id, "stock_code": stock_code, "fy": fy, "q": q, "as_of": as_of}
    )
