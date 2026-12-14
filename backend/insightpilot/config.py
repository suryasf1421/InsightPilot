"""Validated backend settings (SRS §3.1). Secrets are never exposed by value."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(RuntimeError):
    """Raised when configuration is invalid; the service fails closed."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(PROJECT_ROOT / ".env"), env_file_encoding="utf-8", extra="ignore")

    APP_ENV: Literal["local", "test", "demo_offline"] = "local"
    DATA_ROOT: str = ""
    LLM_BACKEND: Literal["gemini", "fake"] = "gemini"

    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_TIMEOUT_SECONDS: int = Field(120, ge=1, le=600)
    GEMINI_MAX_CONCURRENCY: int = Field(2, ge=1, le=2)
    GEMINI_MAX_OUTPUT_TOKENS: int = Field(2048, ge=64, le=8192)
    GEMINI_TEMPERATURE: float = Field(0.0, ge=0.0, le=2.0)
    # Connect to Gemini over IPv4 only (for networks whose IPv6 route does not reach Google; calls otherwise hang).
    GEMINI_FORCE_IPV4: bool = False

    LANGSMITH_TRACING: bool = False
    LANGSMITH_API_KEY: str = ""
    LANGSMITH_PROJECT: str = "insightpilot-capstone"
    LANGSMITH_ENDPOINT: str = ""

    APPROVAL_HMAC_KEY: str = ""

    EMBEDDING_MODEL: str = "gemini-embedding-001"
    CHROMA_DIR: str = "state/chroma"
    EMBEDDING_DIM: int = Field(768, ge=8, le=3072)
    EMBEDDING_BATCH_SIZE: int = Field(16, ge=1, le=16)

    HYBRID_SEARCH: bool = False
    TOP_K: int = Field(5, ge=1, le=20)
    # Cache for query embeddings and repeated Ask answers. Empty -> in-process memory cache.
    REDIS_URL: str = ""
    ANSWER_CACHE_TTL_SECONDS: int = Field(86400, ge=0, le=30 * 86400)
    MIN_SCORE: float = Field(0.45, ge=0.0, le=1.0)

    TOKEN_BUDGET: int = Field(60000, ge=1, le=60000)
    MAX_STEPS: int = Field(15, ge=1, le=15)
    MAX_REPLANS: int = Field(2, ge=0, le=2)
    MAX_MODEL_CALLS: int = Field(15, ge=1, le=15)
    RUN_TIMEOUT_SECONDS: int = Field(600, ge=1, le=3600)
    SQL_TIMEOUT_SECONDS: int = Field(5, ge=1, le=60)

    API_HOST: str = "127.0.0.1"
    API_PORT: int = 8000
    # Mutating requests (POST/PUT/PATCH/DELETE) per client per minute, with a short burst allowance. 0 disables.
    WRITE_RATE_LIMIT_PER_MINUTE: int = Field(60, ge=0, le=10000)
    WRITE_RATE_LIMIT_BURST: int = Field(20, ge=1, le=1000)

    @field_validator("APPROVAL_HMAC_KEY")
    @classmethod
    def _hmac(cls, v: str) -> str:
        return v.strip()

    @model_validator(mode="after")
    def _check(self) -> "Settings":
        if self.LLM_BACKEND == "fake" and self.APP_ENV not in ("test", "demo_offline"):
            raise ConfigError("LLM_BACKEND=fake is only permitted with APP_ENV=test or demo_offline")
        return self

    # ---- derived -------------------------------------------------------
    @property
    def offline(self) -> bool:
        return self.LLM_BACKEND == "fake"

    @property
    def root(self) -> Path:
        r = Path(self.DATA_ROOT) if self.DATA_ROOT else PROJECT_ROOT
        if not r.is_absolute():
            r = PROJECT_ROOT / r
        return r.resolve()

    @property
    def state_dir(self) -> Path:
        return self.root / ("state_offline" if self.offline and not self.DATA_ROOT else "state")

    @property
    def chroma_dir(self) -> Path:
        p = Path(self.CHROMA_DIR)
        if self.offline and not self.DATA_ROOT and self.CHROMA_DIR == "state/chroma":
            p = Path("state_offline/chroma")
        return (self.root / p).resolve()

    @property
    def reports_dir(self) -> Path:
        return self.root / ("reports_offline" if self.offline and not self.DATA_ROOT else "reports")

    @property
    def traces_dir(self) -> Path:
        return self.state_dir / "traces" if self.offline and not self.DATA_ROOT else self.root / "traces"

    @property
    def corpus_dir(self) -> Path:
        return self.root / "corpus"

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def evaluations_dir(self) -> Path:
        return self.root / ("evaluations_offline" if self.offline and not self.DATA_ROOT else "evaluations")

    def hmac_key_bytes(self) -> bytes:
        """Return the approval HMAC key; fail closed if missing/invalid (SRS §3.1)."""
        k = self.APPROVAL_HMAC_KEY
        if not k or not re.fullmatch(r"[0-9a-fA-F]{64,}", k) or len(k) % 2:
            raise ConfigError(
                "APPROVAL_HMAC_KEY must be set to 32+ random bytes encoded as hex. Generate with: "
                'python -c "import secrets; print(secrets.token_hex(32))"'
            )
        return bytes.fromhex(k)

    def key_present(self) -> bool:
        return bool(self.GEMINI_API_KEY.strip())

    def langsmith_status(self) -> str:
        if not self.LANGSMITH_TRACING:
            return "disabled"
        return "enabled" if self.LANGSMITH_API_KEY.strip() else "degraded"

    def redacted(self) -> dict:
        return {
            "app_env": self.APP_ENV,
            "llm_backend": self.LLM_BACKEND,
            "gemini_model": self.GEMINI_MODEL,
            "gemini_key": "Set" if self.key_present() else "Not set",
            "gemini_timeout_seconds": self.GEMINI_TIMEOUT_SECONDS,
            "gemini_max_concurrency": self.GEMINI_MAX_CONCURRENCY,
            "gemini_max_output_tokens": self.GEMINI_MAX_OUTPUT_TOKENS,
            "gemini_temperature": self.GEMINI_TEMPERATURE,
            "gemini_force_ipv4": self.GEMINI_FORCE_IPV4,
            "embedding_model": self.EMBEDDING_MODEL,
            "embedding_dim": self.EMBEDDING_DIM,
            "embedding_batch_size": self.EMBEDDING_BATCH_SIZE,
            "chroma_dir": _display(self.chroma_dir, self.root),
            "top_k": self.TOP_K,
            "hybrid_search": self.HYBRID_SEARCH,
            "min_score": self.MIN_SCORE,
            "cache": "redis" if self.REDIS_URL.strip() else "memory",
            "answer_cache_ttl_seconds": self.ANSWER_CACHE_TTL_SECONDS,
            "token_budget": self.TOKEN_BUDGET,
            "max_steps": self.MAX_STEPS,
            "max_replans": self.MAX_REPLANS,
            "max_model_calls": self.MAX_MODEL_CALLS,
            "run_timeout_seconds": self.RUN_TIMEOUT_SECONDS,
            "sql_timeout_seconds": self.SQL_TIMEOUT_SECONDS,
            "langsmith": self.langsmith_status(),
            "langsmith_project": self.LANGSMITH_PROJECT,
            "langsmith_key": "Set" if self.LANGSMITH_API_KEY.strip() else "Not set",
            "approval_key": "Set" if _hmac_ok(self) else "Not set",
            "api_binding": f"{self.API_HOST}:{self.API_PORT}",
            "write_rate_limit_per_minute": self.WRITE_RATE_LIMIT_PER_MINUTE,
            "write_rate_limit_burst": self.WRITE_RATE_LIMIT_BURST,
            "data_root": ".",
            "state_dir": _display(self.state_dir, self.root),
            "reports_dir": _display(self.reports_dir, self.root),
            "offline": self.offline,
        }


def _display(p: Path, root: Path) -> str:
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.name


def _hmac_ok(s: Settings) -> bool:
    try:
        s.hmac_key_bytes()
        return True
    except ConfigError:
        return False


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
