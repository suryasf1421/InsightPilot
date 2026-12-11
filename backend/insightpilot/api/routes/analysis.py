"""Datasets, runs, approvals, reports, traces."""
from __future__ import annotations

import hashlib

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from ..errors import ApiError
from ..idem import idempotent
from ..schemas import ApproveReq, RetryWriteReq, RunReq, SimpleReq

router = APIRouter(tags=["analysis"])


def C(req: Request):
    return req.app.state.ctx


@router.get("/datasets")
def list_datasets(request: Request, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    return C(request).datasets.list(offset, limit)


@router.post("/datasets", status_code=201)
async def upload_dataset(request: Request, files: list[UploadFile] = File(...), request_id: str = Form(...)):
    ctx = C(request)
    data = [(f.filename or "upload", await f.read(100 * 1024 * 1024 + 1)) for f in files]
    sig = {"files": [(n, hashlib.sha256(b).hexdigest()) for n, b in data]}

    def run():
        res = ctx.datasets.upload(data)  # one dataset per CSV / Excel file
        return {"items": [{**ds, "validation_summary": ds["validation"]} for ds in res["items"]]}

    return await run_in_threadpool(lambda: idempotent(ctx.db, request_id, "upload_dataset", sig, run, status=201))


@router.post("/run", status_code=202)
def start_run(body: RunReq, request: Request):
    ctx = C(request)
    if ctx.eval_lock.locked():
        raise ApiError("RUN_BUSY", "an evaluation job is running; wait for it to finish", 409, True)

    def run():
        ds = ctx.datasets.combine(body.selected())  # several ticked datasets -> one merged read-only snapshot
        return ctx.worker.start(body.objective, ds["dataset_id"], body.token_budget, body.max_steps, str(body.request_id))

    return idempotent(ctx.db, str(body.request_id), "run", body.model_dump(exclude={"request_id"}), run, status=202)


@router.get("/runs")
def list_runs(request: Request, status: str | None = None, search: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    return C(request).worker.list(status, search, offset, limit)


@router.get("/runs/{run_id}")
def get_run(run_id: str, request: Request):
    return C(request).worker.detail(run_id)


@router.post("/runs/{run_id}/stop")
def stop_run(run_id: str, body: SimpleReq, request: Request):
    ctx = C(request)
    return idempotent(ctx.db, str(body.request_id), f"stop:{run_id}", {}, lambda: ctx.worker.stop(run_id))


@router.post("/runs/{run_id}/resume", status_code=202)
def resume_run(run_id: str, body: SimpleReq, request: Request):
    ctx = C(request)
    return idempotent(ctx.db, str(body.request_id), f"resume:{run_id}", {}, lambda: ctx.worker.resume(run_id), status=202)


@router.get("/approvals")
def list_approvals(request: Request, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    return C(request).approvals.list_pending(offset, limit)


@router.get("/approvals/{run_id}")
def approval_review(run_id: str, request: Request):
    return C(request).approvals.review_payload(run_id)


@router.post("/approve")
async def approve(body: ApproveReq, request: Request):
    ctx = C(request)
    payload = body.model_dump(mode="json", exclude={"request_id"})
    return await run_in_threadpool(lambda: idempotent(ctx.db, str(body.request_id), "approve", payload,
                                                      lambda: ctx.approvals.decide(str(body.run_id), body.draft_version, body.sha256, body.approver, body.decision)))


@router.post("/runs/{run_id}/retry-write")
def retry_write(run_id: str, body: RetryWriteReq, request: Request):
    ctx = C(request)
    return idempotent(ctx.db, str(body.request_id), f"retry:{run_id}", {"v": body.draft_version}, lambda: ctx.approvals.retry_write(run_id, body.draft_version))


@router.get("/runs/{run_id}/report")
def get_report(run_id: str, request: Request, format: str = Query("json", pattern="^(json|md)$")):
    ctx = C(request)
    if format == "md":
        b = ctx.approvals.report_bytes(run_id)
        if b is None:
            raise ApiError("NOT_FOUND", "no approved report saved for this run", 404)
        return Response(content=b, media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{run_id}.md"'})
    rv = ctx.approvals.review_payload(run_id)
    saved = ctx.approvals.report_bytes(run_id)
    rv["saved"] = saved is not None
    if saved is not None:
        rv["markdown"] = saved.decode("utf-8")
        rv["saved_sha256"] = hashlib.sha256(saved).hexdigest()
    rv["run"] = ctx.worker.summary(run_id)
    return rv


@router.get("/runs/{run_id}/trace")
def get_trace(run_id: str, request: Request, format: str = Query("json", pattern="^(json|jsonl)$"), event_type: str | None = None,
              search: str | None = None, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    ctx = C(request)
    if format == "jsonl":
        return Response(content=ctx.events.jsonl(run_id), media_type="application/x-ndjson",
                        headers={"Content-Disposition": f'attachment; filename="{run_id}.jsonl"'})
    return ctx.events.list(run_id, event_type, search, offset, limit)
