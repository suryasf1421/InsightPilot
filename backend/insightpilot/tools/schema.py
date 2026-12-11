"""Strict tool request/response contracts (FR-A06)."""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

Scalar = Union[str, int, float, None]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolError(Strict):
    code: str
    message: str
    retryable: bool = False


class ToolResult(Strict):
    call_id: str
    tool: str
    ok: bool
    payload: dict | None = None
    evidence_id: str | None = None
    error: ToolError | None = None
    latency_ms: int = 0


class InspectSchemaIn(Strict):
    table: str | None = None
    sample_count: int = Field(3, ge=0, le=5)


class RunSqlIn(Strict):
    sql: str = Field(min_length=1, max_length=8000)
    params: list[Scalar] = Field(default_factory=list, max_length=50)
    row_limit: int = Field(200, ge=1, le=1000)


class FilterOp(Strict):
    op: Literal["filter"]
    column: str
    operator: Literal["eq", "ne", "lt", "le", "gt", "ge", "in", "is_null"]
    value: Any = None


class SelectOp(Strict):
    op: Literal["select"]
    columns: list[str] = Field(min_length=1)


class Aggregate(Strict):
    column: str
    func: Literal["sum", "count", "nunique", "mean", "min", "max"]
    alias: str


class GroupByOp(Strict):
    op: Literal["groupby"]
    columns: list[str] = Field(min_length=1)
    aggregates: list[Aggregate] = Field(min_length=1)


class SortOp(Strict):
    op: Literal["sort"]
    column: str
    ascending: bool = True


class HeadOp(Strict):
    op: Literal["head"]
    n: int = Field(ge=1, le=1000)


PandasOp = Union[FilterOp, SelectOp, GroupByOp, SortOp, HeadOp]


class PandasQueryIn(Strict):
    source_sql: str = Field(min_length=1, max_length=8000)
    params: list[Scalar] = Field(default_factory=list, max_length=50)
    operations: list[PandasOp] = Field(default_factory=list, max_length=20)


class CalculateIn(Strict):
    op: Literal["change", "share", "difference", "ratio", "cagr", "sum", "mean"]
    operands: list[Decimal] = Field(min_length=1, max_length=100)
    periods: int | None = None
    label: str = Field("", max_length=120)

    @field_validator("operands")
    @classmethod
    def _finite(cls, v: list[Decimal]) -> list[Decimal]:
        for d in v:
            if not d.is_finite():
                raise ValueError("operands must be finite numbers")
        return v


class Filters(Strict):
    type: str | None = None
    product: str | None = None
    version: str | None = None


class RetrieveDocsIn(Strict):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(5, ge=1, le=20)
    filters: Filters = Field(default_factory=Filters)


TOOL_INPUTS: dict[str, type[Strict]] = {
    "inspect_schema": InspectSchemaIn, "run_sql_readonly": RunSqlIn, "pandas_query": PandasQueryIn,
    "calculate": CalculateIn, "retrieve_docs": RetrieveDocsIn,
}

TOOL_DOCS = """Tools (arguments are a JSON object):
- inspect_schema {"table": str|null, "sample_count": 0-5}: tables, columns, types, row counts, samples.
- run_sql_readonly {"sql": str, "params": [scalars], "row_limit": 1-1000}: ONE SQLite SELECT (CTEs allowed). Read-only.
- pandas_query {"source_sql": str, "params": [], "operations": [ {"op":"filter","column","operator":"eq|ne|lt|le|gt|ge|in|is_null","value"} | {"op":"select","columns":[..]} | {"op":"groupby","columns":[..],"aggregates":[{"column","func":"sum|count|nunique|mean|min|max","alias"}]} | {"op":"sort","column","ascending"} | {"op":"head","n"} ]}
- calculate {"op": "change|share|difference|ratio|cagr|sum|mean", "operands": [numbers from observed evidence], "periods": int|null, "label": str}. change=(b-a)/a*100 with operands [prior, current]; share=part/total*100 with [part,total]; difference=b-a; ratio=a/b; cagr needs [start,end] and periods. Copy operands exactly from earlier query results or calculate values: a derived number (a delta, a total) must first be computed with its own calculate step, otherwise the result is not verified and cannot be cited.
- retrieve_docs {"query": str, "k": 1-20, "filters": {"type":null,"product":null,"version":null}}: ranked knowledge-base chunks with citations.
There is NO tool to write files, modify data, run code, access the network or the filesystem."""
