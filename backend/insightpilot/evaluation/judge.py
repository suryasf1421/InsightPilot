"""Independent LLM judge for groundedness (FR-E01): same configured Gemini, separate prompt."""
from __future__ import annotations

import re

from ..llm import prompts
from ..llm.adapter import LLMService


def split_claims(answer: str) -> list[str]:
    parts = re.split(r"(?<=\])\s+(?=[A-Z0-9])", answer)
    return [p.strip() for p in parts if p.strip()]


def judge(llm: LLMService, answer: str, citations: list[dict], chunk_texts: dict[str, str], scope: str) -> tuple[int, int]:
    claims = split_claims(answer)
    if not claims:
        return 0, 0
    payload, ctx_claims = [], []
    for i, c in enumerate(claims):
        markers = [int(m) for m in re.findall(r"\[(\d+)\]", c)]
        cited = [x for x in citations if x["marker"] in markers]
        passages = [{"chunk_id": x["chunk_id"], "text": chunk_texts.get(x["chunk_id"], "")} for x in cited]
        text = re.sub(r"\s*\[\d+\]", "", c)
        payload.append({"index": i, "claim": text, "passages": passages})
        ctx_claims.append({"quotes": [x["quote"] for x in cited], "passages": passages})
    r = llm.call("judge", prompts.JUDGE, prompts.data({"claims": payload}), context={"claims": ctx_claims}, node="judge", scope_id=scope)
    supported = sum(1 for v in r.parsed.verdicts if v.supported)
    return supported, len(claims)
