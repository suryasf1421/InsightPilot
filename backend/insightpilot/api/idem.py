"""Idempotency keys: identical request_id+payload replays the stored response; different payload => 409."""
from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Callable

from fastapi.responses import JSONResponse

from ..persistence.db import Database, utcnow
from .errors import ApiError


def body_hash(body: Any) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


# Per-request_id locks so two concurrent requests with the same id cannot both run `fn` (check-then-insert race);
# the second waits and then replays the stored response.
_locks: dict[str, list] = {}  # request_id -> [lock, number of requests holding or waiting for it]
_locks_guard = threading.Lock()


def idempotent(db: Database, request_id: str, operation: str, body: Any, fn: Callable[[], Any], status: int = 200) -> JSONResponse:
    with _locks_guard:
        entry = _locks.setdefault(request_id, [threading.Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            return _idempotent(db, request_id, operation, body, fn, status)
    finally:
        with _locks_guard:
            entry[1] -= 1
            if entry[1] == 0:
                del _locks[request_id]


def _idempotent(db: Database, request_id: str, operation: str, body: Any, fn: Callable[[], Any], status: int) -> JSONResponse:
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
