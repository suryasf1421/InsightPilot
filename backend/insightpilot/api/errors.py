"""Error envelope {error:{code,message,retryable,details,request_id}} and exception mapping (FR-I01)."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..agent.approvals import ApprovalError
from ..agent.budget import BudgetExceeded
from ..agent.worker import RunBusy, RunError
from ..datasets import DatasetError
from ..ingestion.indexer import BusyError
from ..ingestion.registry import RegistryError
from ..llm.adapter import LLMError
from ..observability.redaction import scrub
from ..retrieval.answer import AskError

LLM_STATUS = {"auth": 503, "invalid_model": 503, "config": 503, "unavailable": 503, "network": 503, "server": 503, "schema_invalid": 502,
              "quota": 429, "rate_limited": 429, "timeout": 504, "safety_blocked": 422, "context_too_long": 422, "budget": 409, "unscripted": 500}
LLM_ACTION = {"auth": "Set a valid GEMINI_API_KEY in .env and restart the API.", "invalid_model": "Check GEMINI_MODEL / EMBEDDING_MODEL in .env and restart.",
              "quota": "Wait for the Gemini quota to reset, then retry.", "rate_limited": "Wait a moment and retry.",
              "timeout": "Retry; if it persists check your network.", "network": "Check network connectivity to the Gemini API and retry.",
              "server": "Gemini is unavailable; retry later."}


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, retryable: bool = False, details: dict | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.retryable, self.details = code, message, status, retryable, details or {}


def envelope(code: str, message: str, status: int, retryable: bool = False, details: dict | None = None, request_id: str | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": scrub(message), "retryable": retryable,
                                                               "details": details or {}, "request_id": request_id}})


def install(app: FastAPI) -> None:
    def rid(req: Request) -> str | None:
        return getattr(req.state, "request_id", None)

    @app.exception_handler(ApiError)
    async def _api(req: Request, e: ApiError):
        return envelope(e.code, e.message, e.status, e.retryable, e.details, rid(req))

    @app.exception_handler(RequestValidationError)
    async def _val(req: Request, e: RequestValidationError):
        errs = [{"loc": [str(x) for x in er.get("loc", [])], "msg": er.get("msg")} for er in e.errors()[:10]]
        return envelope("VALIDATION_ERROR", "request validation failed", 422, False, {"errors": errs}, rid(req))

    @app.exception_handler(LLMError)
    async def _llm(req: Request, e: LLMError):
        code = {"auth": "MODEL_AUTH", "quota": "QUOTA_EXCEEDED", "rate_limited": "RATE_LIMITED", "timeout": "PROVIDER_TIMEOUT"}.get(e.code, "PROVIDER_UNAVAILABLE")
        return envelope(code, e.message + (" " + LLM_ACTION[e.code] if e.code in LLM_ACTION else ""), LLM_STATUS.get(e.code, 503), e.retryable,
                        {"provider_code": e.code}, rid(req))

    for cls in (AskError, RegistryError, DatasetError, RunError, ApprovalError):
        @app.exception_handler(cls)
        async def _domain(req: Request, e, _cls=cls):  # type: ignore[no-untyped-def]
            return envelope(e.code, e.message, getattr(e, "status", 409), getattr(e, "retryable", False), None, rid(req))

    @app.exception_handler(RunBusy)
    async def _busy(req: Request, e: RunBusy):
        return envelope("RUN_BUSY", str(e), 409, True, None, rid(req))

    @app.exception_handler(BusyError)
    async def _ibusy(req: Request, e: BusyError):
        return envelope("INDEX_BUSY", str(e), 409, True, None, rid(req))

    @app.exception_handler(BudgetExceeded)
    async def _budget(req: Request, e: BudgetExceeded):
        return envelope("BUDGET_EXCEEDED", str(e), 409, False, {"reason": e.reason}, rid(req))

    @app.exception_handler(Exception)
    async def _any(req: Request, e: Exception):
        return envelope("INTERNAL_ERROR", f"internal error ({e.__class__.__name__}); restart the API if this persists", 500, False, None, rid(req))
