"""Pydantic v2 request contracts (extra=forbid) for mutation endpoints (FR-I01)."""
from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Req(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: uuid.UUID


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str | None = None
    product: str | None = None
    version: str | None = None


class AskReq(Req):
    question: str = Field(min_length=1, max_length=2000)
    session_id: uuid.UUID | None = None
    filters: Filters = Field(default_factory=Filters)
    k: int = Field(5, ge=1, le=20)

    @field_validator("question")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("question must not be blank")
        return v


class SessionReq(Req):
    pass


class PatchDocReq(Req):
    title: str | None = Field(None, min_length=1, max_length=120)
    type: str | None = Field(None, min_length=1, max_length=120)
    product: str | None = Field(None, min_length=1, max_length=120)
    version: str | None = Field(None, min_length=1, max_length=120)
    effective_date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class DeleteReq(Req):
    pass


class ReindexReq(Req):
    mode: Literal["incremental", "full"] = "incremental"
    confirm_full: bool = False


class RunReq(Req):
    objective: str = Field(min_length=1, max_length=2000)
    dataset_id: str = Field(min_length=1, max_length=64)
    token_budget: int = Field(60000, ge=1, le=60000)
    max_steps: int = Field(15, ge=1, le=15)


class SimpleReq(Req):
    pass


class ApproveReq(Req):
    run_id: uuid.UUID
    draft_version: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    approver: str = Field(min_length=1, max_length=80)
    decision: Literal["approve", "reject"]

    @field_validator("approver")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("approver required")
        return v


class RetryWriteReq(Req):
    draft_version: int = Field(ge=1)


class EvalReq(Req):
    mode: Literal["live", "offline"] = "offline"
