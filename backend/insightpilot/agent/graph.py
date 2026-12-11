"""LangGraph StateGraph wiring with durable SQLite checkpointer (FR-A01-A04)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from .nodes import Runtime, make_nodes
from .state import RunState


def _route(state: RunState) -> str:
    return state.get("next", "end")


def build_graph(rt: Runtime, checkpoint_path: Path):
    nodes = make_nodes(rt)
    g = StateGraph(RunState)
    for name, fn in nodes.items():
        g.add_node(name, fn)
    g.add_edge(START, "validate_input")
    routes = {
        "validate_input": ["inspect_schema", "stop_handler"],
        "inspect_schema": ["planner", "stop_handler"],
        "planner": ["guard", "stop_handler"],
        "guard": ["executor", "finalizer", "stop_handler"],
        "executor": ["observer", "stop_handler"],
        "observer": ["verifier", "stop_handler"],
        "verifier": ["guard", "replan", "finalizer", "stop_handler"],
        "replan": ["guard", "stop_handler"],
        "finalizer": ["persist_draft", "stop_handler"],
        "stop_handler": ["partial_finalizer", "end"],
        "partial_finalizer": ["persist_draft", "end"],
        "persist_draft": ["review", "end"],
        "review": ["approved_write", "end"],
        "approved_write": ["end"],
    }
    for src, dsts in routes.items():
        g.add_conditional_edges(src, _route, {d: (END if d == "end" else d) for d in dsts})
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(checkpoint_path), check_same_thread=False)
    saver = SqliteSaver(conn)
    saver.setup()
    return g.compile(checkpointer=saver), saver
