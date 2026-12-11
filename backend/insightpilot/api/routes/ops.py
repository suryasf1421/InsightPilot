"""Health, config, evaluation endpoints."""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from ...evaluation.runner import EvalRunner
from ...llm.adapter import LLMError
from ...services import source_tree_sha
from ..errors import ApiError
from ..idem import idempotent
from ..schemas import EvalReq

router = APIRouter(tags=["operations"])
_probe_cache: dict = {"generation": None, "embedding": None, "checked_at": None}


def C(req: Request):
    return req.app.state.ctx


def _probe(ctx) -> dict:
    out = {}
    t0 = time.monotonic()
    try:
        r = ctx.llm.call("probe", "Return {\"ok\": true}.", "ping", node="probe")
        out["generation"] = {"status": "ok" if r.parsed.ok else "error", "model": r.model, "latency_ms": int((time.monotonic() - t0) * 1000)}
    except LLMError as e:
        out["generation"] = {"status": "error", "code": e.code, "message": e.message}
    t1 = time.monotonic()
    try:
        vecs, _ = ctx.embeddings.embedder.embed(["connection probe"], "RETRIEVAL_QUERY")
        out["embedding"] = {"status": "ok", "model": ctx.embeddings.model, "dim": len(vecs[0]), "latency_ms": int((time.monotonic() - t1) * 1000)}
    except LLMError as e:
        out["embedding"] = {"status": "error", "code": e.code, "message": e.message}
    out["checked_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _probe_cache.update(out)
    return out


@router.get("/health")
async def health(request: Request, deep: bool = False):
    ctx = C(request)
    s = ctx.settings
    probe = await run_in_threadpool(_probe, ctx) if deep else dict(_probe_cache)
    gen = ctx.search.active_generation()
    docs = ctx.db.scalar("SELECT COUNT(*) FROM documents WHERE status='indexed'")
    chunks = ctx.db.scalar("SELECT COUNT(*) FROM chunks WHERE generation=?", (gen,)) if gen else 0
    key_state = "offline" if s.offline else ("set" if s.key_present() else "missing")
    return {"api": "ok", "offline": s.offline, "app_env": s.APP_ENV, "provider": "gemini" if not s.offline else "fake (OFFLINE / TEST)",
            "model": ctx.llm.provider.model, "embedding_model": ctx.embeddings.model, "key": key_state,
            "generation": probe.get("generation") or {"status": "not_checked" if key_state != "missing" else "unavailable"},
            "embedding": probe.get("embedding") or {"status": "not_checked" if key_state != "missing" else "unavailable"},
            "probe_checked_at": probe.get("checked_at"),
            "index": {"status": ctx.db.get_meta("index_status", "empty"), "generation": gen, "documents": docs, "chunks": chunks,
                      "pending": ctx.db.scalar("SELECT COUNT(*) FROM documents WHERE status IN ('pending_add','pending_update','pending_removal')")},
            "cache": ctx.embeddings.cache.status() if ctx.embeddings.cache is not None else {"backend": "off"},
            "langsmith": {"status": ctx.tracer.status, "project": s.LANGSMITH_PROJECT, "error": ctx.tracer.last_error},
            "worker_busy": ctx.worker.busy, "current_run": ctx.worker.current, "eval_running": ctx.eval_lock.locked(),
            "index_job_running": ctx.indexer.busy, "pending_approvals": ctx.approvals.list_pending(0, 100)["total"]}


@router.get("/config")
def config(request: Request):
    ctx = C(request)
    d = ctx.settings.redacted()
    d["build_hash"] = source_tree_sha(ctx.settings.root)[:12]
    d["embedding_fingerprint"] = ctx.embeddings.fingerprint()
    d["calibration"] = json.loads(ctx.db.get_meta("calibration", "null") or "null")
    return d


@router.post("/eval/smoke", status_code=202)
def eval_smoke(body: EvalReq, request: Request):
    ctx = C(request)
    return idempotent(ctx.db, str(body.request_id), "eval_smoke", {"mode": body.mode},
                      lambda: {"job_id": EvalRunner(ctx).start("smoke", body.mode), "status": "running", "suite": "smoke", "mode": body.mode}, status=202)


@router.post("/eval/full", status_code=202)
def eval_full(body: EvalReq, request: Request):
    ctx = C(request)
    return idempotent(ctx.db, str(body.request_id), "eval_full", {"mode": body.mode},
                      lambda: {"job_id": EvalRunner(ctx).start("full", body.mode), "status": "running", "suite": "full", "mode": body.mode}, status=202)


def _results(ctx, suite: str | None, mode: str | None) -> list[dict]:
    root = ctx.settings.evaluations_dir
    out = []
    if root.exists():
        for d in sorted(root.iterdir(), reverse=True):
            p = d / "results.json"
            if p.exists() and (suite is None or f"_{suite}_" in d.name) and (mode is None or d.name.endswith(f"_{mode}")):
                out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


@router.get("/eval/latest")
def eval_latest(request: Request, suite: str | None = Query(None, pattern="^(smoke|full)$"), mode: str | None = Query(None, pattern="^(live|offline)$")):
    ctx = C(request)
    res = _results(ctx, suite, mode)
    job = ctx.db.one("SELECT * FROM jobs WHERE kind='eval' ORDER BY created_at DESC LIMIT 1")
    current = None
    if job:
        current = {"job_id": job["job_id"], "status": job["status"], "progress": json.loads(job["progress_json"]), "error": job["error"],
                   "started_at": job["started_at"], "ended_at": job["ended_at"]}
    return {"result": res[0] if res else None, "current": current, "history": [{"eval_id": r["eval_id"], "suite": r["suite"], "mode": r["mode"], "date": r["date"]} for r in res[:10]]}


@router.get("/eval/report")
def eval_report(request: Request, eval_id: str = Query(..., pattern=r"^[0-9TZ]+_(smoke|full)_(live|offline)$")):
    ctx = C(request)
    p = ctx.settings.evaluations_dir / eval_id / "report.md"
    if not p.exists():
        raise ApiError("NOT_FOUND", "evaluation report not found", 404)
    return Response(content=p.read_bytes(), media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{eval_id}_report.md"'})


@router.get("/eval/results")
def eval_results_json(request: Request, eval_id: str = Query(..., pattern=r"^[0-9TZ]+_(smoke|full)_(live|offline)$")):
    ctx = C(request)
    p = ctx.settings.evaluations_dir / eval_id / "results.json"
    if not p.exists():
        raise ApiError("NOT_FOUND", "evaluation results not found", 404)
    return Response(content=p.read_bytes(), media_type="application/json", headers={"Content-Disposition": f'attachment; filename="{eval_id}_results.json"'})
