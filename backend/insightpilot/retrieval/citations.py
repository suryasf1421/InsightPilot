"""Citation DTOs and historical chunk viewer (FR-K09)."""
from __future__ import annotations

import json

from ..persistence.db import Database


def norm_ws(s: str) -> str:
    return " ".join((s or "").split())


def chunk_meta(db: Database, chunk_id: str, generation: int) -> dict | None:
    r = db.one("SELECT * FROM chunks WHERE chunk_id=? AND generation=?", (chunk_id, generation))
    if not r:
        return None
    m = json.loads(r["metadata_json"])
    return {**r, "meta": m}


def citation_dto(marker: int, row: dict, score: float, quote: str) -> dict:
    m = row["meta"]
    return {"marker": marker, "chunk_id": row["chunk_id"], "generation": row["generation"], "doc_id": row["doc_id"],
            "filename": m["filename"], "title": m["title"], "section": row["section"], "page": row["page"] or None,
            "type": m["type"], "product": m["product"], "version": m["version"], "effective_date": m.get("effective_date") or None,
            "score": round(float(score), 4), "quote": quote, "source_hash": m.get("source_hash")}


def copy_citation(c: dict) -> str:
    s = f"{c['filename']} §{c['section']}"
    if c.get("page"):
        s += f", p.{c['page']}"
    return s + f", v{c['version']}"


def get_chunk_view(db: Database, chunk_id: str, generation: int) -> dict | None:
    r = chunk_meta(db, chunk_id, generation)
    if not r:
        return None
    m = r["meta"]
    return {"chunk_id": r["chunk_id"], "generation": r["generation"], "doc_id": r["doc_id"], "ordinal": r["ordinal"], "text": r["text"],
            "section": r["section"], "page": r["page"] or None, "filename": m["filename"], "title": m["title"], "type": m["type"],
            "product": m["product"], "version": m["version"], "effective_date": m.get("effective_date") or None,
            "source_hash": m.get("source_hash"), "chars": len(r["text"]), "overlap": m.get("overlap", 150),
            "prev_id": r["prev_id"], "next_id": r["next_id"]}
