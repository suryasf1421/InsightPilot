"""Server-side HTTP client from Streamlit to FastAPI over loopback (browser never talks to the API)."""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import Any

import httpx

API_BASE_URL = os.environ.get("API_BASE_URL", "http://127.0.0.1:8000/api").rstrip("/")


@dataclass
class ApiErr(Exception):
    code: str
    message: str
    status: int = 0
    retryable: bool = False
    details: dict | None = None

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


def rid() -> str:
    return str(uuid.uuid4())


class Client:
    def __init__(self, base: str = API_BASE_URL, timeout: float = 180.0) -> None:
        self.base = base
        self.http = httpx.Client(base_url=base, timeout=timeout, trust_env=False)

    def _do(self, method: str, path: str, **kw) -> Any:
        try:
            r = self.http.request(method, path, **kw)
        except httpx.TimeoutException as e:
            raise ApiErr("API_TIMEOUT", "The API did not respond in time.", 504, True) from e
        except httpx.HTTPError as e:
            raise ApiErr("API_UNAVAILABLE", f"Cannot reach the InsightPilot API at {self.base}.", 0, True) from e
        if r.status_code >= 400:
            try:
                err = r.json()["error"]
                raise ApiErr(err["code"], err["message"], r.status_code, err.get("retryable", False), err.get("details"))
            except (ValueError, KeyError) as e:
                raise ApiErr("HTTP_ERROR", f"HTTP {r.status_code}", r.status_code) from e
        if r.headers.get("content-type", "").startswith("application/json"):
            return r.json()
        return r.content

    def get(self, path: str, **params) -> Any:
        return self._do("GET", path, params={k: v for k, v in params.items() if v is not None and v != ""})

    def post(self, path: str, body: dict | None = None, request_id: str | None = None) -> Any:
        return self._do("POST", path, json={**(body or {}), "request_id": request_id or rid()})

    def patch(self, path: str, body: dict, request_id: str | None = None) -> Any:
        return self._do("PATCH", path, json={**body, "request_id": request_id or rid()})

    def delete(self, path: str, request_id: str | None = None) -> Any:
        return self._do("DELETE", path, json={"request_id": request_id or rid()})

    def upload(self, path: str, files: list[tuple[str, bytes]], data: dict | None = None, request_id: str | None = None) -> Any:
        mp = [("files", (name, content)) for name, content in files]
        return self._do("POST", path, files=mp, data={**(data or {}), "request_id": request_id or rid()})


_client: Client | None = None


def api() -> Client:
    global _client
    if _client is None:
        _client = Client()
    return _client
