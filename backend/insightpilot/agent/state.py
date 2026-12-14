"""Typed graph state (FR-A01). Holds structured facts and refs only - never private reasoning."""
from __future__ import annotations

from typing import Any, TypedDict


class RunState(TypedDict, total=False):
    run_id: str
    thread_id: str
    objective: str
    dataset_id: str
    dataset_hash: str
    profile: str
    index_generation: int | None
    limits: dict
    schema_summary: dict
    plan: list[dict]
    cursor: int
    assumptions: list[str]
    success_criteria: list[str]
    observations: list[dict]       # ToolResultRef: call_id, step_id, tool, ok, evidence_id, ref, summary, error
    scratchpad: list[dict]         # concise verified evidence summaries
    verified_findings: list[str]   # evidence refs
    evidence_ids: list[str]
    warnings: list[str]
    refusals: list[str]
    step_count: int
    model_call_count: int
    replan_count: int
    consecutive_tool_errors: int
    repeated_call_counts: dict[str, int]
    ledger: dict
    active_ms: int
    status: str
    stop_reason: str | None
    stop_detail: str | None
    draft_version: int | None
    draft_hash: str | None
    approval_decision: str | None
    timeline: list[dict]
    last_result: dict | None
    next: str
    partial: bool
    summarise_mode: bool
    final: dict | None
    extra: dict[str, Any]
