"""retrieve_docs tool: ranked chunks from the pinned index generation, no answer generation."""
from __future__ import annotations

from ..retrieval.citations import chunk_meta
from ..retrieval.search import SearchService
from .schema import RetrieveDocsIn


def retrieve_docs(search: SearchService, inp: RetrieveDocsIn, generation: int | None, ledger=None, deadline=None) -> dict:
    hits, info = search.search(inp.query, inp.filters.model_dump(), inp.k, generation=generation, ledger=ledger, deadline=deadline)
    out = []
    for h in hits:
        row = chunk_meta(search.db, h.chunk_id, h.generation)
        if not row:
            continue
        m = row["meta"]
        out.append({"chunk_id": h.chunk_id, "generation": h.generation, "doc_id": h.doc_id, "score": h.score, "filename": m["filename"],
                    "section": row["section"], "page": row["page"] or None, "version": m["version"], "effective_date": m.get("effective_date"),
                    "source_hash": m.get("source_hash"), "text": row["text"][:1000]})
    return {"query": inp.query, "generation": info.get("generation"), "chunks": out, "returned_count": len(out)}
