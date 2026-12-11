"""Opt-in LangSmith tracing with explicit, redacted wrappers (FR-O02).

Uncontrolled automatic SDK instrumentation is not used: we create spans manually and only
send summarised inputs/outputs (no raw source text, rows, notes or full prompts).
"""
from __future__ import annotations

import logging
import threading
import uuid
from typing import Any

from ..config import Settings
from .redaction import scrub_obj

log = logging.getLogger(__name__)


class LangSmithTracer:
    def __init__(self, settings: Settings) -> None:
        self.status = settings.langsmith_status()  # enabled | disabled | degraded
        self.project = settings.LANGSMITH_PROJECT
        self.client = None
        self.last_error: str | None = None
        self._lock = threading.Lock()
        if self.status == "enabled":
            try:
                from langsmith import Client

                kw: dict[str, Any] = {"api_key": settings.LANGSMITH_API_KEY}
                if settings.LANGSMITH_ENDPOINT:
                    kw["api_url"] = settings.LANGSMITH_ENDPOINT
                self.client = Client(**kw)
            except Exception as e:  # noqa: BLE001
                self.status, self.last_error = "degraded", f"client init failed: {e.__class__.__name__}"

    def span(self, name: str, run_type: str, inputs: dict, outputs: dict | None = None, parent_id: str | None = None,
             error: str | None = None, extra: dict | None = None, trace_id: str | None = None) -> str | None:
        """Create a completed span; returns remote run id or None. Never raises."""
        if not self.client:
            return None
        rid = str(uuid.uuid4())
        try:
            self.client.create_run(id=rid, name=name, run_type=run_type, inputs=scrub_obj(inputs), outputs=scrub_obj(outputs or {}),
                                   parent_run_id=parent_id, project_name=self.project, error=error, extra=extra or {},
                                   trace_id=trace_id or (parent_id or rid))
            return rid
        except Exception as e:  # noqa: BLE001
            with self._lock:
                self.status, self.last_error = "degraded", f"{e.__class__.__name__}"
            log.warning("LangSmith span failed: %s", e.__class__.__name__)
            return None
