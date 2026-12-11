"""Strict structured-output contracts for every model operation (FR-L01). extra=forbid everywhere."""
from __future__ import annotations

from typing import Any, Literal

import json
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


Operation = Literal["rewrite", "answer", "citation_check", "plan", "action", "replan", "verify", "judge", "probe", "final",
                    "describe_dataset"]


class RewriteOut(Strict):
    query: str = Field(min_length=1, max_length=2000)


class Quote(Strict):
    chunk_id: str
    exact_quote: str = Field(min_length=1, max_length=1000)


class Claim(Strict):
    text: str = Field(min_length=1, max_length=1000)
    citations: list[str] = Field(min_length=1, max_length=5)
    quotes: list[Quote] = Field(min_length=1, max_length=5)


class AnswerOut(Strict):
    claims: list[Claim] = Field(default_factory=list, max_length=8)
    abstain_reason: str | None = None


class ClaimVerdict(Strict):
    index: int
    supported: bool
    reason: str = Field(default="", max_length=300)


class CitationCheckOut(Strict):
    verdicts: list[ClaimVerdict]


class JudgeOut(Strict):
    verdicts: list[ClaimVerdict]


ToolName = Literal["inspect_schema", "run_sql_readonly", "pandas_query", "calculate", "retrieve_docs"]


class PlanStep(Strict):
    id: str = Field(min_length=1, max_length=16)
    goal: str = Field(min_length=1, max_length=300)
    tool: ToolName
    expected_output: str = Field(min_length=1, max_length=300)


class PlanOut(Strict):
    steps: list[PlanStep] = Field(min_length=1, max_length=8)
    assumptions: list[str] = Field(default_factory=list, max_length=10)
    success_criteria: list[str] = Field(default_factory=list, max_length=10)


_FENCE = re.compile(r"^```(?:json|sql)?\s*|\s*```$", re.I)


def normalize_args_json(raw: str, tool: str | None = None) -> str:
    """Return args_json as a canonical JSON object string, or raise ValueError with a message the model can act on.

    Tolerates the common near-misses of smaller models (code fences, prose around the object, a bare SQL string for
    run_sql_readonly). Anything else is rejected so the adapter's schema-repair loop re-asks the model.
    """
    t = _FENCE.sub("", (raw or "").strip()).strip()
    if not t:
        raise ValueError("args_json is empty; it must be a JSON object string with the tool arguments, e.g. {\"sql\": \"SELECT ...\"}")
    candidates = [t]
    if "{" in t and "}" in t:
        candidates.append(t[t.index("{"): t.rindex("}") + 1])
    for c in candidates:
        try:
            v = json.loads(c)
        except ValueError:
            continue
        if isinstance(v, str):  # double-encoded object
            try:
                v = json.loads(v)
            except ValueError:
                pass
        if isinstance(v, dict):
            return json.dumps(v, ensure_ascii=False)
    if tool == "run_sql_readonly" and re.match(r"(?is)^\s*(select|with)\b", t):
        return json.dumps({"sql": t}, ensure_ascii=False)
    raise ValueError(f"args_json is not a JSON object string (starts with {t[:40]!r}); "
                     "return the tool arguments as a JSON object string, e.g. {\"sql\": \"SELECT ...\"}")


class ActionOut(Strict):
    step_id: str
    tool: ToolName
    args_json: str = Field(description="JSON object with the tool arguments", max_length=12000)

    @model_validator(mode="after")
    def _args_object(self) -> "ActionOut":
        self.args_json = normalize_args_json(self.args_json, self.tool)
        return self


class VerifyOut(Strict):
    verified: bool
    finding_refs: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    next: Literal["continue", "replan", "finalize"]


class FinalSentence(Strict):
    text: str = Field(min_length=1, max_length=600)
    refs: list[str] = Field(min_length=1, max_length=6, description="evidence refs like S1, C2, D1")


class FinalOut(Strict):
    title: str = Field(min_length=1, max_length=120)
    sentences: list[FinalSentence] = Field(min_length=1, max_length=6)


class ProbeOut(Strict):
    ok: bool


class DatasetDescriptionOut(Strict):
    description: str = Field(min_length=1, max_length=600, description="2-4 plain sentences describing what the dataset contains")


SCHEMAS: dict[str, type[Strict]] = {
    "rewrite": RewriteOut, "answer": AnswerOut, "citation_check": CitationCheckOut, "judge": JudgeOut, "plan": PlanOut,
    "replan": PlanOut, "action": ActionOut, "verify": VerifyOut, "final": FinalOut, "probe": ProbeOut,
    "describe_dataset": DatasetDescriptionOut,
}

DEFAULT_CAPS = {"rewrite": 1024, "action": 1024, "verify": 1024, "citation_check": 1024, "probe": 64,
                "plan": 2048, "replan": 2048, "answer": 2048, "judge": 2048, "final": 2048, "describe_dataset": 512}


def gemini_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Inline $refs and drop keys unsupported by Gemini structured output; local validation stays strict."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(n: Any, field_map: bool = False) -> Any:
        if isinstance(n, dict):
            if "$ref" in n:
                return walk(defs[n["$ref"].split("/")[-1]])
            out = {}
            for k, v in n.items():
                # keys of a "properties" map are field names, not schema keywords: a field called "title"
                # (FinalOut.title) must survive, or Gemini rejects the schema as requiring an unspecified property
                if not field_map and k in ("title", "additionalProperties", "default", "examples"):
                    continue
                out[k] = walk(v, field_map=(k == "properties" and not field_map))
            if "anyOf" in out:  # Optional[str] -> nullable string
                variants = [v for v in out["anyOf"] if v.get("type") != "null"]
                if len(variants) == 1 and len(out["anyOf"]) == 2:
                    merged = {**variants[0], "nullable": True}
                    out.pop("anyOf")
                    out.update(merged)
            return out
        if isinstance(n, list):
            return [walk(x) for x in n]
        return n

    return walk(raw)
