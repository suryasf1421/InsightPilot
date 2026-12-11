"""Idempotency keys: identical request_id+payload replays the stored response; different payload => 409."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from fastapi.responses import JSONResponse

from ..persistence.db import Database, utcnow
from .errors import ApiError


def body_hash(body: Any) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def idempotent(db: Database, request_id: str, operation: str, body: Any, fn: Callable[[], Any], status: int = 200) -> JSONResponse:
    h = body_hash(body)
    row = db.one("SELECT * FROM idempotency WHERE request_id=?", (request_id,))
    if row:
        if row["operation"] != operation or row["body_sha256"] != h:
            raise ApiError("IDEMPOTENCY_CONFLICT", "request_id was already used with a different payload", 409)
        return JSONResponse(status_code=row["http_status"], content=json.loads(row["response_json"]))
    result = fn()
    content = json.loads(json.dumps(result, default=str))
    db.execute("INSERT OR IGNORE INTO idempotency(request_id,operation,body_sha256,response_json,http_status,created_at) VALUES (?,?,?,?,?,?)",
               (request_id, operation, h, json.dumps(content), status, utcnow()))
    return JSONResponse(status_code=status, content=content)
