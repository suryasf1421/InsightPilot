"""Gemini Developer API provider (google-genai, API key only) for generation and embeddings (FR-L01, FR-K10)."""
from __future__ import annotations

import math
from typing import Any

from .adapter import LLMError, RawResult


def _map_error(e: Exception) -> LLMError:
    try:
        from google.genai import errors as gerr
    except Exception:  # noqa: BLE001
        gerr = None  # type: ignore
    if gerr is not None and isinstance(e, gerr.APIError):
        code = int(getattr(e, "code", 0) or 0)
        msg = str(getattr(e, "message", "") or e)[:300]
        status = str(getattr(e, "status", "") or "")
        if code in (401, 403):
            return LLMError("auth", "Gemini rejected the API key (401/403). Set a valid GEMINI_API_KEY in .env and restart the API.", http_status=code)
        if code == 404:
            return LLMError("invalid_model", f"Model not found or not available to this key: {msg}. Check GEMINI_MODEL/EMBEDDING_MODEL.", http_status=code)
        if code == 429:
            quota = "quota" in msg.lower() or "RESOURCE_EXHAUSTED" in status
            ra = None
            try:
                ra = float(e.response.headers.get("retry-after")) if getattr(e, "response", None) is not None else None  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                ra = None
            return LLMError("quota" if quota and "per day" in msg.lower() else "rate_limited",
                            "Gemini quota or rate limit reached (429). Wait and retry, or reduce request rate.", retryable=True, retry_after=ra, http_status=429)
        if code == 408:
            return LLMError("timeout", "Gemini request timed out (408).", retryable=True, http_status=408)
        if code >= 500:
            return LLMError("server", f"Gemini server error ({code}).", retryable=True, http_status=code)
        if code == 400 and ("token" in msg.lower() and ("exceed" in msg.lower() or "too long" in msg.lower())):
            return LLMError("context_too_long", "Request exceeds the model context window.", http_status=400)
        return LLMError("config", f"Gemini rejected the request ({code}): {msg}", http_status=code)
    name = e.__class__.__name__.lower()
    if "timeout" in name:
        return LLMError("timeout", "Gemini request timed out.", retryable=True)
    if any(k in name for k in ("connect", "network", "transport", "remoteprotocol")):
        return LLMError("network", "Network error reaching the Gemini API.", retryable=True)
    return LLMError("server", f"Unexpected Gemini client error: {e.__class__.__name__}", retryable=False)


def _http_options(types, timeout: float, force_ipv4: bool):
    """Client HTTP options. SDK retries are disabled (the adapter accounts for every physical attempt).

    force_ipv4 binds connections to an IPv4 local address. On networks that advertise an IPv6 route that does not
    actually reach Google, the sync HTTP client tries the IPv6 address first and waits out the full timeout on every
    call (curl falls back to IPv4 quickly, so the problem is easy to miss)."""
    kw: dict[str, Any] = dict(timeout=int(timeout * 1000), retry_options=types.HttpRetryOptions(attempts=1))
    if force_ipv4:
        try:
            import httpx2 as httpx_lib  # the SDK's preferred client when installed
        except ImportError:  # pragma: no cover
            import httpx as httpx_lib
        kw["client_args"] = {"transport": httpx_lib.HTTPTransport(local_address="0.0.0.0")}
    return types.HttpOptions(**kw)


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str, temperature: float = 0.0, timeout: float = 120.0, force_ipv4: bool = False) -> None:
        if not api_key:
            raise LLMError("auth", "GEMINI_API_KEY is not set. Add it to .env and restart the API.")
        from google import genai
        from google.genai import types

        self.types = types
        self.client = genai.Client(api_key=api_key, http_options=_http_options(types, timeout, force_ipv4))
        self.model = model
        self.temperature = temperature
        self._thinking_mode = "budget0"  # -> "level_low" -> "none" if the model rejects the setting

    def _thinking(self, mode: str):
        t = self.types
        if mode == "budget0":
            return t.ThinkingConfig(thinking_budget=0)
        if mode == "level_low":
            return t.ThinkingConfig(thinking_level="low")
        return None

    def generate(self, op: str, system: str, user: str, json_schema: dict, max_tokens: int, timeout: float, context: dict) -> RawResult:
        t = self.types
        mode = self._thinking_mode
        for _ in range(3):
            cfg: dict[str, Any] = dict(system_instruction=system, temperature=self.temperature, max_output_tokens=max_tokens,
                                       response_mime_type="application/json", response_json_schema=json_schema,
                                       candidate_count=1, automatic_function_calling=t.AutomaticFunctionCallingConfig(disable=True),
                                       http_options=t.HttpOptions(timeout=int(timeout * 1000), retry_options=t.HttpRetryOptions(attempts=1)))
            th = self._thinking(mode)
            if th is not None:
                cfg["thinking_config"] = th
            try:
                resp = self.client.models.generate_content(model=self.model, contents=user, config=t.GenerateContentConfig(**cfg))
                # remember a lower thinking setting only once a request with it has actually succeeded, so an unrelated
                # 400 (bad schema, bad input) cannot permanently downgrade the setting for the whole process
                self._thinking_mode = mode
                break
            except Exception as e:  # noqa: BLE001
                err = _map_error(e)
                # Some models reject thinking_budget=0 with a generic 400 "invalid argument" that never mentions
                # "thinking", so step down on any 400 config error while a thinking setting was sent.
                if err.code == "config" and th is not None and (err.http_status == 400 or "thinking" in err.message.lower()):
                    mode = {"budget0": "level_low", "level_low": "none"}[mode]
                    continue
                raise err from e
        cands = getattr(resp, "candidates", None) or []
        finish = str(getattr(cands[0], "finish_reason", "") or "") if cands else ""
        pf = getattr(resp, "prompt_feedback", None)
        if (pf is not None and getattr(pf, "block_reason", None)) or "SAFETY" in finish:
            raise LLMError("safety_blocked", "Gemini blocked the response for safety reasons.")
        um = getattr(resp, "usage_metadata", None)
        usage = {"prompt_tokens": getattr(um, "prompt_token_count", None) or 0,
                 "completion_tokens": getattr(um, "candidates_token_count", None) or 0,
                 "thinking_tokens": getattr(um, "thoughts_token_count", None) or 0,
                 "total_tokens": getattr(um, "total_token_count", None) or 0,
                 "estimated": um is None}
        text = resp.text or ""
        return RawResult(text=text, usage=usage, finish_reason=finish, model=getattr(resp, "model_version", None) or self.model)

    def count_tokens(self, system: str, user: str) -> int | None:
        try:
            r = self.client.models.count_tokens(model=self.model, contents=system + "\n" + user)
            return int(r.total_tokens)
        except Exception:  # noqa: BLE001
            return None


class GeminiEmbedder:
    offline = False

    def __init__(self, api_key: str, model: str = "gemini-embedding-001", dim: int = 768, timeout: float = 120.0, force_ipv4: bool = False) -> None:
        if not api_key:
            raise LLMError("auth", "GEMINI_API_KEY is not set; embeddings unavailable. Add it to .env and restart the API.")
        from google import genai
        from google.genai import types

        self.types = types
        self.client = genai.Client(api_key=api_key, http_options=_http_options(types, timeout, force_ipv4))
        self.model, self.dim = model, dim

    def embed(self, texts: list[str], task: str) -> tuple[list[list[float]], int | None]:
        t = self.types
        try:
            resp = self.client.models.embed_content(model=self.model, contents=texts,
                                                    config=t.EmbedContentConfig(task_type=task, output_dimensionality=self.dim))
        except Exception as e:  # noqa: BLE001
            raise _map_error(e) from e
        embs = resp.embeddings or []
        if len(embs) != len(texts):
            raise LLMError("server", f"embedding count mismatch ({len(embs)} != {len(texts)})")
        vecs = []
        tokens = 0
        have_tokens = False
        for e in embs:
            v = list(e.values or [])
            if len(v) != self.dim or not all(math.isfinite(x) for x in v):
                raise LLMError("server", "embedding has wrong dimension or non-finite values")
            vecs.append(v)
            st = getattr(e, "statistics", None)
            if st is not None and getattr(st, "token_count", None) is not None:
                tokens += int(st.token_count)
                have_tokens = True
        return vecs, (tokens if have_tokens else None)
