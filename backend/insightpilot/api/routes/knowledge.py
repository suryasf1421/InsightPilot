"""Ask, sessions, documents, re-index, jobs, chunks."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from ...retrieval.citations import get_chunk_view
from ..errors import ApiError
from ..idem import idempotent
from ..schemas import AskReq, DeleteReq, PatchDocReq, ReindexReq, SessionReq

router = APIRouter(tags=["knowledge"])


def C(req: Request):
    return req.app.state.ctx


@router.post("/ask")
async def ask(body: AskReq, request: Request):
    ctx = C(request)
    rid = str(body.request_id)

    def run():
        if ctx.indexer.busy:
            with ctx.indexer.swap_lock:
                pass
        return ctx.ask.ask(body.question, str(body.session_id) if body.session_id else None, body.filters.model_dump(), body.k, rid)

    return await run_in_threadpool(lambda: idempotent(ctx.db, rid, "ask", body.model_dump(mode="json", exclude={"request_id"}), run))


@router.get("/sessions")
def list_sessions(request: Request, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    return C(request).ask.list_sessions(offset, limit)


@router.post("/sessions", status_code=201)
def create_session(body: SessionReq, request: Request):
    ctx = C(request)
    return idempotent(ctx.db, str(body.request_id), "create_session", {}, lambda: ctx.ask.create_session(), status=201)


@router.get("/sessions/{session_id}")
def get_session(session_id: str, request: Request):
    return C(request).ask.get_session(session_id)


@router.get("/documents")
def list_documents(request: Request, filename: str | None = None, type: str | None = None, format: str | None = None, product: str | None = None,
                   version: str | None = None, status: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    ctx = C(request)
    res = ctx.registry.list(filename, type, format, product, version, status, offset, limit)
    gen = ctx.search.active_generation()
    last = ctx.db.get_meta("last_reindex")
    res.update(active_chunks=ctx.db.scalar("SELECT COUNT(*) FROM chunks WHERE generation=?", (gen,)) if gen else 0, active_generation=gen,
               embedding={"model": ctx.embeddings.model, "dim": ctx.embeddings.dim, "offline": ctx.settings.offline},
               last_reindex=json.loads(last) if last else None, index_status=ctx.db.get_meta("index_status", "empty"),
               job_running=ctx.indexer.busy)
    return res


@router.post("/documents", status_code=201)
async def upload_documents(request: Request, files: list[UploadFile] = File(...), request_id: str = Form(...), metadata_json: str | None = Form(None),
                           replace: bool = Form(False)):
    ctx = C(request)
    try:
        import uuid

        uuid.UUID(request_id)
    except ValueError as e:
        raise ApiError("VALIDATION_ERROR", "request_id must be a UUID", 422) from e
    if len(files) > 100:
        raise ApiError("VALIDATION_ERROR", "at most 100 files per upload", 422)
    data = []
    for f in files:
        b = await f.read(20 * 1024 * 1024 + 1)
        data.append((f.filename or "", b))
    try:
        meta = json.loads(metadata_json) if metadata_json else {}
    except json.JSONDecodeError as e:
        raise ApiError("VALIDATION_ERROR", "metadata_json is not valid JSON", 422) from e
    sig = {"files": [(n, hashlib.sha256(b).hexdigest()) for n, b in data], "meta": meta, "replace": replace}

    def run():
        results = ctx.registry.upload(data, meta, replace)
        return {"items": results, "accepted": sum(1 for r in results if r["status"] in ("pending_add", "pending_update", "unchanged")),
                "rejected": sum(1 for r in results if r["status"] == "rejected")}

    return await run_in_threadpool(lambda: idempotent(ctx.db, request_id, "upload_documents", sig, run, status=201))


@router.get("/documents/{doc_id}/content")
def document_content(doc_id: str, request: Request):
    return C(request).registry.content(doc_id)


DOC_MEDIA = {".pdf": "application/pdf", ".md": "text/markdown; charset=utf-8", ".markdown": "text/markdown; charset=utf-8",
             ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8", ".txt": "text/plain; charset=utf-8"}


@router.get("/documents/{doc_id}/file")
def document_file(doc_id: str, request: Request):
    row, data = C(request).registry.file_bytes(doc_id)
    name = row["filename"].replace('"', "")
    # always an attachment (never rendered inline), so an uploaded HTML file cannot run in the API's origin
    return Response(content=data, media_type=DOC_MEDIA.get(Path(name).suffix.lower(), "application/octet-stream"),
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.patch("/documents/{doc_id}")
def patch_document(doc_id: str, body: PatchDocReq, request: Request):
    ctx = C(request)
    changes = body.model_dump(exclude={"request_id"}, exclude_none=True)
    return idempotent(ctx.db, str(body.request_id), f"patch:{doc_id}", changes, lambda: ctx.registry.patch(doc_id, changes))


@router.delete("/documents/{doc_id}")
def delete_document(doc_id: str, body: DeleteReq, request: Request):
    ctx = C(request)
    return idempotent(ctx.db, str(body.request_id), f"delete:{doc_id}", {}, lambda: ctx.registry.remove(doc_id))


@router.post("/reindex", status_code=202)
def reindex(body: ReindexReq, request: Request):
    ctx = C(request)
    if body.mode == "full" and not body.confirm_full:
        raise ApiError("CONFIRMATION_REQUIRED", "full rebuild requires confirm_full=true", 409)

    def run():
        jid = ctx.indexer.create_job(body.mode)
        threading.Thread(target=ctx.indexer.run_job, args=(jid, body.mode), daemon=True, name="indexer").start()
        return {"job_id": jid, "status": "queued", "mode": body.mode}

    return idempotent(ctx.db, str(body.request_id), "reindex", body.model_dump(exclude={"request_id"}), run, status=202)


@router.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request):
    ctx = C(request)
    j = ctx.db.one("SELECT * FROM jobs WHERE job_id=?", (job_id,))
    if not j:
        raise ApiError("NOT_FOUND", "job not found", 404)
    res = json.loads(j["result_json"])
    return {"job_id": job_id, "kind": j["kind"], "status": j["status"], "progress": json.loads(j["progress_json"]),
            "counts": {k: res.get(k) for k in ("added", "updated", "removed", "unchanged")}, "errors": res.get("errors", []),
            "started_at": j["started_at"], "ended_at": j["ended_at"], "result": res, "error": j["error"]}


@router.get("/chunks/{chunk_id}")
def get_chunk(chunk_id: str, request: Request, generation: int = Query(...)):
    v = get_chunk_view(C(request).db, chunk_id, generation)
    if not v:
        raise ApiError("NOT_FOUND", "chunk not found for that generation", 404)
    return v
