"""Read-only SQL execution with parser guard + SQLite authorizer + deadline (FR-G01, §7.2)."""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import sqlglot
from sqlglot import exp

ALLOWED_FUNCTIONS = {
    "abs", "avg", "cast", "coalesce", "count", "date", "datetime", "group_concat", "ifnull", "instr", "julianday", "length",
    "lower", "ltrim", "max", "min", "nullif", "printf", "format", "replace", "round", "rtrim", "strftime", "substr", "substring", "sum",
    "total", "trim", "upper", "iif", "sign", "like", "glob", "typeof", "quote", "floor", "ceil", "ceiling", "char", "unicode", "time",
}
DENIED_TABLE_PREFIXES = ("sqlite_",)
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]")


class SqlGuardError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class SqlResult:
    columns: list[str]
    rows: list[list]
    returned_count: int
    truncated: bool
    exact_sql: str
    params: list


def validate_sql(sql: str, allowed_tables: set[str]) -> str:
    """Parse with SQLGlot (SQLite dialect); allow exactly one SELECT/CTE-SELECT over allowed tables."""
    s = sql.strip().rstrip(";").strip()
    if not s:
        raise SqlGuardError("guard_block", "empty SQL")
    # keyword screen runs on the SQL with literals/quoted identifiers blanked, so WHERE notes LIKE '%release%' is not
    # rejected; the parser checks below and the SQLite authorizer still enforce read-only access
    bare = _QUOTED.sub(" ", s)
    if re.search(r"(?i)\b(pragma|attach|detach|vacuum|reindex|analyze|begin|commit|rollback|savepoint|release|load_extension)\b", bare):
        raise SqlGuardError("guard_block", "statement type is not allowed (read-only SELECT only)")
    try:
        stmts = [x for x in sqlglot.parse(s, read="sqlite") if x is not None]
    except sqlglot.errors.ParseError as e:
        raise SqlGuardError("sql_parse_error", f"SQL parse error: {str(e).splitlines()[0][:200]}") from e
    if len(stmts) != 1:
        raise SqlGuardError("guard_block", "exactly one statement is allowed")
    root = stmts[0]
    if not isinstance(root, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise SqlGuardError("guard_block", f"only SELECT is allowed, got {root.key.upper()}")
    for bad in (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter, exp.Command, exp.Merge):
        if root.find(bad) is not None:
            raise SqlGuardError("guard_block", "write/DDL constructs are not allowed")
    cte_names = set()
    for w in root.find_all(exp.With):
        if w.args.get("recursive"):
            raise SqlGuardError("guard_block", "recursive CTEs are not allowed")
        for cte in w.expressions:
            cte_names.add(cte.alias_or_name.lower())
    for t in root.find_all(exp.Table):
        name = (t.name or "").lower()
        if t.args.get("db") or t.args.get("catalog"):
            raise SqlGuardError("guard_block", "schema-qualified tables are not allowed")
        if name.startswith(DENIED_TABLE_PREFIXES):
            raise SqlGuardError("guard_block", "system tables are not allowed")
        if name not in allowed_tables and name not in cte_names:
            raise SqlGuardError("unknown_table", f"no such table: {name}")
    for f in root.find_all(exp.Anonymous):
        if str(f.name).lower() not in ALLOWED_FUNCTIONS:
            raise SqlGuardError("guard_block", f"function not allowed: {f.name}")
    return s


def open_readonly(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, check_same_thread=False)
    con.execute("PRAGMA query_only=ON")
    try:
        con.enable_load_extension(False)
    except AttributeError:
        pass
    return con


def _authorizer(allowed_tables: set[str]):
    A = sqlite3

    def auth(action, arg1, arg2, dbname, source):
        if action == A.SQLITE_SELECT:
            return A.SQLITE_OK
        if action == A.SQLITE_READ:
            t = (arg1 or "").lower()
            if t in allowed_tables or t == "":
                return A.SQLITE_OK
            return A.SQLITE_DENY
        if action == A.SQLITE_FUNCTION:
            return A.SQLITE_OK if (arg2 or "").lower() in ALLOWED_FUNCTIONS else A.SQLITE_DENY
        if action == getattr(A, "SQLITE_RECURSIVE", -999):
            return A.SQLITE_DENY
        return A.SQLITE_DENY

    return auth


def list_tables(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def run_readonly(db_path: Path, sql: str, params: list, row_limit: int, timeout_s: float,
                 cancel_check=None, deadline: float | None = None) -> SqlResult:
    con = open_readonly(db_path)
    try:
        allowed = {t.lower() for t in list_tables(con)}
        clean = validate_sql(sql, allowed)
        wrapped = f"SELECT * FROM ({clean}) LIMIT {int(row_limit) + 1}"
        start = time.monotonic()
        hard = start + timeout_s
        if deadline is not None:
            hard = min(hard, deadline)

        def progress():
            if time.monotonic() > hard:
                return 1
            if cancel_check and cancel_check():
                return 1
            return 0

        con.set_progress_handler(progress, 10_000)
        con.set_authorizer(_authorizer(allowed))
        try:
            cur = con.execute(wrapped, list(params))
            rows = cur.fetchmany(int(row_limit) + 1)
        except sqlite3.OperationalError as e:
            msg = str(e)
            if "interrupted" in msg:
                raise SqlGuardError("timeout", f"query exceeded {timeout_s:.0f}s or run was cancelled") from e
            if "not authorized" in msg or "prohibited" in msg:
                raise SqlGuardError("guard_block", f"denied by SQLite authorizer: {msg}") from e
            code = "unknown_column" if "no such column" in msg else "sql_error"
            raise SqlGuardError(code, f"SQL error: {msg}") from e
        except sqlite3.DatabaseError as e:
            raise SqlGuardError("guard_block", f"denied: {e}") from e
        cols = [d[0] for d in cur.description]
        truncated = len(rows) > row_limit
        rows = [list(r) for r in rows[:row_limit]]
        return SqlResult(cols, rows, len(rows), truncated, clean, list(params))
    finally:
        con.close()
