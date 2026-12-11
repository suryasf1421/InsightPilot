"""FastAPI application (FR-I01). Run: python -m uvicorn insightpilot.api.main:app --host 127.0.0.1 --port 8000"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from ..config import ConfigError, get_settings
from ..services import build_context, startup
from . import errors
from .routes import analysis, knowledge, ops

log = logging.getLogger("insightpilot")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    try:
        ctx = build_context(settings)
    except ConfigError as e:
        log.error("Configuration error: %s", e)
        raise
    app.state.ctx = ctx
    app.state.startup = startup(ctx)
    log.info("InsightPilot API ready: %s", app.state.startup)
    yield
    # graceful shutdown: stop accepting work, flag active run to stop at its next safe checkpoint
    w = ctx.worker
    if w.current:
        ctx.runtime.cancel_flag(w.current).set()
    w.pool.shutdown(wait=True, cancel_futures=True)


def create_app() -> FastAPI:
    app = FastAPI(title="InsightPilot API", version="2.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None,
                  lifespan=lifespan, description="Local knowledge assistant + bounded analysis agent. Loopback only; no CORS.")
    errors.install(app)

    @app.middleware("http")
    async def request_id_mw(request: Request, call_next):
        request.state.request_id = request.headers.get("x-request-id")
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    app.include_router(knowledge.router, prefix="/api")
    app.include_router(analysis.router, prefix="/api")
    app.include_router(ops.router, prefix="/api")
    return app


app = create_app()
