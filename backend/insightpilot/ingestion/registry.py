"""Document registry: manifest import, uploads, metadata edits, removals (FR-K02)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

from ..fixtures.generate import doc_id_for
from ..persistence.db import Database, dumps, utcnow
from ..persistence.paths import PathError, safe_join, sanitize_filename
from .loaders import SUPPORTED, LoadError, load_document, sniff_content

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_ACTIVE_DOCS = 100
MAX_VIEW_CHARS = 1_000_000  # text returned by the document viewer
EDITABLE = ("title", "type", "product", "version", "effective_date")
ACTIVE_STATUSES = ("indexed", "pending_add", "pending_update", "error")


class RegistryError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def metadata_hash(d: dict) -> str:
    return hashlib.sha256(dumps({k: d.get(k) for k in EDITABLE}).encode()).hexdigest()


def content_hash(d: dict) -> str:
    return hashlib.sha256(f"{d['source_hash']}|{metadata_hash(d)}".encode()).hexdigest()


def display_status(row: dict) -> str:
    s = row["status"]
    if s == "indexed":
        return {"added": "Added", "updated": "Updated"}.get(row.get("last_change") or "", "Indexed")
    return {"pending_add": "Pending", "pending_update": "Pending", "pending_removal": "Pending", "removed": "Removed",
            "error": "Error"}.get(s, s)


class Registry:
    def __init__(self, db: Database, root: Path) -> None:
        self.db, self.root = db, root
        self.corpus = root / "corpus"

    def _validate_meta(self, m: dict) -> dict:
        out = {}
        for k in EDITABLE:
            if k in m and m[k] is not None:
                v = str(m[k]).strip()
                if k == "effective_date" and v:
                    try:
                        dt.date.fromisoformat(v)
                    except ValueError as e:
                        raise RegistryError("VALIDATION_ERROR", "effective_date must be YYYY-MM-DD") from e
                if k != "effective_date" and not (1 <= len(v) <= 120):
                    raise RegistryError("VALIDATION_ERROR", f"{k} must be 1-120 characters")
                out[k] = v or None
        return out

    def register_manifest(self) -> dict:
        manifest = json.loads((self.corpus / "manifest.json").read_text(encoding="utf-8"))
        added = updated = unchanged = 0
        now = utcnow()
        with self.db.tx() as t:
            for d in manifest["documents"]:
                row = t.one("SELECT * FROM documents WHERE relpath=?", (d["relpath"],))
                meta = {k: d.get(k) for k in EDITABLE}
                if row is None:
                    t.execute("INSERT INTO documents(doc_id,relpath,filename,title,type,format,product,version,effective_date,source_hash,"
                              "metadata_hash,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (d["doc_id"], d["relpath"], d["filename"], d["title"], d["type"], d["format"], d["product"], d["version"],
                               d["effective_date"], d["sha256"], metadata_hash(meta), "pending_add", now, now))
                    added += 1
                elif row["source_hash"] != d["sha256"] and row["status"] != "removed":
                    t.execute("UPDATE documents SET revision=revision+1, source_hash=?, status='pending_update', updated_at=? WHERE doc_id=?", (d["sha256"], now, row["doc_id"]))
                    updated += 1
                else:
                    unchanged += 1
        return {"added": added, "updated": updated, "unchanged": unchanged}

    def get(self, doc_id: str) -> dict | None:
        return self.db.one("SELECT * FROM documents WHERE doc_id=?", (doc_id,))

    def list(self, filename=None, type=None, format=None, product=None, version=None, status=None, offset=0, limit=20) -> dict:
        where, params = ["1=1"], []
        if filename:
            where.append("LOWER(filename) LIKE ?")
            params.append(f"%{filename.lower()}%")
        for col, v in (("type", type), ("format", format), ("product", product), ("version", version)):
            if v:
                where.append(f"LOWER({col})=?")
                params.append(v.lower())
        if status:
            st = {"indexed": ("indexed",), "pending": ("pending_add", "pending_update", "pending_removal"), "error": ("error",),
                  "removed": ("removed",)}.get(status.lower(), (status,))
            where.append(f"status IN ({','.join('?' * len(st))})")
            params += list(st)
        w = " AND ".join(where)
        total = self.db.scalar(f"SELECT COUNT(*) FROM documents WHERE {w}", params)
        rows = self.db.all(f"SELECT * FROM documents WHERE {w} ORDER BY filename, doc_id LIMIT ? OFFSET ?", params + [limit, offset])
        for r in rows:
            r["display_status"] = display_status(r)
        facets = {c: [r[c] for r in self.db.all(f"SELECT DISTINCT {c} FROM documents ORDER BY {c}")] for c in ("type", "format", "product", "version")}
        return {"items": rows, "total": total, "offset": offset, "limit": limit, "facets": facets,
                "active_documents": self.db.scalar("SELECT COUNT(*) FROM documents WHERE status='indexed'"),
                "pending": self.db.scalar("SELECT COUNT(*) FROM documents WHERE status IN ('pending_add','pending_update','pending_removal')")}

    def _readable(self, doc_id: str) -> tuple[dict, Path]:
        row = self.get(doc_id)
        if not row or row["status"] == "removed":
            raise RegistryError("NOT_FOUND", "document not found", 404)
        try:
            path = safe_join(self.root, row["relpath"])
        except PathError as e:
            raise RegistryError("NOT_FOUND", f"document file unavailable: {e}", 404) from e
        if not path.is_file():
            raise RegistryError("NOT_FOUND", "document file is missing on disk", 404)
        return row, path

    def content(self, doc_id: str) -> dict:
        """Full extracted text of a document, by section and page (the same extraction the indexer uses)."""
        row, path = self._readable(doc_id)
        try:
            secs = load_document(path)
        except LoadError as e:
            raise RegistryError("UNREADABLE", f"{row['filename']}: {e}", 422) from e
        sections, used, truncated = [], 0, False
        for sec in secs:
            if used + len(sec.text) > MAX_VIEW_CHARS:
                sections.append({"section": sec.section, "page": sec.page or None, "text": sec.text[: max(0, MAX_VIEW_CHARS - used)]})
                truncated = True
                break
            sections.append({"section": sec.section, "page": sec.page or None, "text": sec.text})
            used += len(sec.text)
        return {"doc": {**row, "display_status": display_status(row)}, "sections": sections,
                "chars": sum(len(x["text"]) for x in sections), "truncated": truncated}

    def file_bytes(self, doc_id: str) -> tuple[dict, bytes]:
        """Original uploaded/bundled bytes of a document, for download."""
        row, path = self._readable(doc_id)
        return row, path.read_bytes()

    def active_count(self) -> int:
        return self.db.scalar(f"SELECT COUNT(*) FROM documents WHERE status IN ({','.join('?' * len(ACTIVE_STATUSES))})", ACTIVE_STATUSES)

    def upload(self, files: list[tuple[str, bytes]], metadata: dict | None, replace: bool) -> list[dict]:
        results = []
        metadata = metadata or {}
        for name, data in files:
            res = {"filename": name, "doc_id": None, "status": None, "error": None}
            try:
                base = Path(name.replace("\\", "/")).name if "/" in name.replace("\\", "/") else name  # directory uploads send relative paths
                fname = sanitize_filename(base)
                ext = Path(fname).suffix.lower()
                if ext not in SUPPORTED:
                    raise RegistryError("UNSUPPORTED_FORMAT", f"unsupported file type {ext or '(none)'}", 415)
                if len(data) > MAX_FILE_BYTES:
                    raise RegistryError("PAYLOAD_TOO_LARGE", "file exceeds 20 MB", 413)
                if not data:
                    raise RegistryError("VALIDATION_ERROR", "file is empty")
                err = sniff_content(data, ext)
                if err:
                    raise RegistryError("UNSUPPORTED_FORMAT", err, 415)
                sha = hashlib.sha256(data).hexdigest()
                relpath = f"corpus/{fname}"
                existing = self.db.one("SELECT * FROM documents WHERE LOWER(filename)=LOWER(?)", (fname,))
                meta = self._validate_meta(metadata.get(fname, metadata.get("*", {})) if isinstance(metadata, dict) else {})
                now = utcnow()
                if existing and existing["status"] != "removed":
                    if existing["source_hash"] == sha and not meta:
                        res.update(doc_id=existing["doc_id"], status="unchanged")
                        results.append(res)
                        continue
                    if not replace:
                        raise RegistryError("DUPLICATE_NAME", "a document with this name exists; confirm replace to update it", 409)
                    # names match case-insensitively, so write to the row's own file (not corpus/<new casing>) or the
                    # indexer would keep reading the old bytes and silently undo the replacement
                    safe_join(self.root, existing["relpath"]).write_bytes(data)
                    sets = {"source_hash": sha, "status": "pending_update", "updated_at": now, "error": None, **meta}
                    self.db.execute(f"UPDATE documents SET revision=revision+1, {', '.join(f'{k}=?' for k in sets)} WHERE doc_id=?", list(sets.values()) + [existing["doc_id"]])
                    res.update(doc_id=existing["doc_id"], status="pending_update")
                else:
                    if self.active_count() >= MAX_ACTIVE_DOCS:
                        raise RegistryError("LIMIT_EXCEEDED", "maximum of 100 active documents reached", 409)
                    safe_join(self.root, existing["relpath"] if existing else relpath).write_bytes(data)
                    m = {"title": Path(fname).stem, "type": "unclassified", "product": "All", "version": "unversioned", "effective_date": None, **meta}
                    if existing:  # previously removed -> revive
                        sets = {"source_hash": sha, "status": "pending_add", "updated_at": now, "deleted_at": None, "error": None, **m}
                        self.db.execute(f"UPDATE documents SET revision=revision+1, {', '.join(f'{k}=?' for k in sets)} WHERE doc_id=?", list(sets.values()) + [existing["doc_id"]])
                        did = existing["doc_id"]
                    else:
                        taken = {r["doc_id"] for r in self.db.all("SELECT doc_id FROM documents")}
                        did = doc_id_for(relpath, taken)
                        self.db.execute("INSERT INTO documents(doc_id,relpath,filename,title,type,format,product,version,effective_date,source_hash,"
                                        "metadata_hash,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                        (did, relpath, fname, m["title"], m["type"], SUPPORTED[ext], m["product"], m["version"], m["effective_date"],
                                         sha, metadata_hash(m), "pending_add", now, now))
                    res.update(doc_id=did, status="pending_add")
            except PathError as e:
                res.update(status="rejected", error=str(e))
            except RegistryError as e:
                res.update(status="rejected", error=e.message)
            results.append(res)
        return results

    def patch(self, doc_id: str, changes: dict) -> dict:
        row = self.get(doc_id)
        if not row or row["status"] == "removed":
            raise RegistryError("NOT_FOUND", "document not found", 404)
        meta = self._validate_meta(changes)
        if not meta:
            return row
        meta["status"] = "pending_update" if row["status"] in ("indexed", "error") else row["status"]
        meta["updated_at"] = utcnow()
        self.db.execute(f"UPDATE documents SET revision=revision+1, {', '.join(f'{k}=?' for k in meta)} WHERE doc_id=?", list(meta.values()) + [doc_id])
        return self.get(doc_id)  # type: ignore[return-value]

    def remove(self, doc_id: str) -> dict:
        row = self.get(doc_id)
        if not row or row["status"] == "removed":
            raise RegistryError("NOT_FOUND", "document not found", 404)
        if row["status"] == "pending_add" and row["index_generation"] is None:
            self.db.execute("UPDATE documents SET revision=revision+1, status='removed', deleted_at=?, updated_at=? WHERE doc_id=?", (utcnow(), utcnow(), doc_id))
        else:
            self.db.execute("UPDATE documents SET revision=revision+1, status='pending_removal', updated_at=? WHERE doc_id=?", (utcnow(), doc_id))
        return self.get(doc_id)  # type: ignore[return-value]
