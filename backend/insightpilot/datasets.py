"""Dataset registry + immutable snapshots for bundled SQLite, uploaded CSV/Excel file(s) and uploaded SQLite (SRS §4.2)."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import re
import shutil
import sqlite3
import zipfile
from tempfile import TemporaryFile
from typing import BinaryIO
from pathlib import Path

from .persistence.db import Database, dumps, new_id, utcnow
from .tools.sql import list_tables, open_readonly

MAX_UPLOAD = 50 * 1024 * 1024
MAX_ROWS = 500_000          # per CSV file / Excel sheet
MAX_TABLES = 20             # per uploaded file (Excel workbooks can hold many sheets)
MAX_COMBINE = 10            # datasets selectable together for one run
SQLITE_HEADER = b"SQLite format 3\x00"
ZIP_HEADER = b"PK\x03\x04"  # .xlsx is a zip container
TABULAR = {".csv", ".xlsx"}


class DatasetError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _table_name(fname: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_]", "_", fname.lower()).strip("_") or "table"
    if base[0].isdigit():
        base = "t_" + base
    if base.startswith("sqlite_"):
        base = "t_" + base
    name, i = base, 2
    while name in taken:
        name, i = f"{base}_{i}", i + 1
    return name


def _qi(ident: str) -> str:
    """Quote an SQL identifier (column headers come from uploaded files and may contain double quotes)."""
    return '"' + ident.replace('"', '""') + '"'


# Numbers with a leading zero ("007", "02134") are identifiers or ZIP codes: keep them as TEXT so they are not changed.
_INT = re.compile(r"[+-]?(0|[1-9]\d{0,17})")
_REAL = re.compile(r"[+-]?((0|[1-9]\d*)(\.\d*)?|\.\d+)([eE][+-]?\d+)?")


def _widen(kind: str | None, value: str) -> str | None:
    """Infer the type across the complete column without retaining earlier rows."""
    if not value or kind == "TEXT":
        return kind
    if _INT.fullmatch(value):
        return kind or "INTEGER"
    if _REAL.fullmatch(value):
        return "REAL"
    return "TEXT"


def _cell_text(v) -> str:
    """Excel cell value -> the same string form a CSV export would hold."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time(0) else v.isoformat(sep=" ")
    if isinstance(v, (dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return str(int(v))
    return str(v).strip()


def prepare_upload(files: list[tuple[str, BinaryIO]]) -> list[tuple[str, BinaryIO, str]]:
    """Bound the combined upload while hashing the already spooled multipart streams."""
    if not 1 <= len(files) <= 10:
        raise DatasetError("VALIDATION_ERROR", "upload 1-10 files")
    remaining = MAX_UPLOAD
    prepared = []
    for name, stream in files:
        digest = hashlib.sha256()
        stream.seek(0)
        while chunk := stream.read(min(1 << 20, remaining + 1)):
            remaining -= len(chunk)
            if remaining < 0:
                raise DatasetError("PAYLOAD_TOO_LARGE", "upload exceeds 50 MB combined", 413)
            if name.lower().endswith(".csv") and b"\x00" in chunk:
                raise DatasetError("UNSUPPORTED_FORMAT", f"{name}: binary/NUL data is not allowed", 415)
            digest.update(chunk)
        stream.seek(0)
        prepared.append((name, stream, digest.hexdigest()))
    return prepared


def _sheets(name: str, stream: BinaryIO):
    stem = Path(name).stem
    if name.lower().endswith(".csv"):
        text = io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")
        try:
            yield stem, csv.reader(text, strict=True)
        finally:
            text.detach()
        return

    from openpyxl import load_workbook

    if stream.read(4) != ZIP_HEADER:
        raise DatasetError("UNSUPPORTED_FORMAT", f"{name}: not an .xlsx workbook", 415)
    stream.seek(0)
    try:
        wb = load_workbook(stream, read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as e:
        raise DatasetError("VALIDATION_ERROR", f"{name}: unreadable Excel workbook") from e
    try:
        sheets = [ws for ws in wb.worksheets if ws.sheet_state == "visible"]
        for ws in sheets:
            base = stem if len(sheets) == 1 else f"{stem}_{ws.title}"
            yield base, ([_cell_text(v) for v in r] for r in ws.iter_rows(values_only=True))
    finally:
        wb.close()


class DatasetService:
    def __init__(self, db: Database, root: Path, state_dir: Path) -> None:
        self.db, self.root = db, root
        self.snap_dir = state_dir / "snapshots"
        self.snap_dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, ds: dict) -> Path:
        return self.snap_dir / Path(ds["relpath"]).name

    def describe(self, path: Path) -> tuple[dict, dict]:
        con = open_readonly(path)
        try:
            schema, counts = {}, {}
            for t in list_tables(con):
                cols = con.execute(f"PRAGMA table_info({_qi(t)})").fetchall()
                schema[t] = [{"name": c[1], "type": c[2]} for c in cols]
                counts[t] = con.execute(f"SELECT COUNT(*) FROM {_qi(t)}").fetchone()[0]
            return schema, counts
        finally:
            con.close()

    def _register(self, display: str, kind: str, snap: Path, source_hashes: dict, validation: dict, describe: bool = False) -> dict:
        sha = sha256_file(snap)
        existing = self.db.one("SELECT * FROM datasets WHERE sha256=? AND kind=? AND display_name=?", (sha, kind, display))
        final = self.snap_dir / f"{sha}.db"
        if existing or final.exists():
            snap.unlink(missing_ok=True)  # content-addressed snapshot already stored; never leave the temp copy behind
        else:
            snap.replace(final)
        if existing:
            return self.get(existing["dataset_id"])
        final.chmod(0o444)
        schema, counts = self.describe(final)
        did = new_id()
        description = None
        if describe:
            # Describe locally so merely uploading a spreadsheet never calls a remote model.
            description = "; ".join(
                f"{table} ({counts[table]:,} rows) — " + ", ".join(col["name"] for col in cols[:6])
                for table, cols in list(schema.items())[:4]
            )[:600]
        self.db.execute("INSERT INTO datasets(dataset_id,display_name,kind,relpath,sha256,created_at,schema_json,row_counts,source_hashes,validation_json,description) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (did, display, kind, f"state/snapshots/{final.name}", sha, utcnow(), dumps(schema), dumps(counts), dumps(source_hashes),
                         dumps(validation), description))
        return self.get(did)

    def ensure_bundled(self) -> dict:
        src = self.root / "data" / "sales.db"
        if not src.exists():
            raise DatasetError("NOT_FOUND", "bundled data/sales.db missing; run python -m insightpilot.seed --seed 42", 404)
        sha = sha256_file(src)
        ex = self.db.one("SELECT * FROM datasets WHERE kind='bundled' AND sha256=?", (sha,))
        if ex:
            path = self.path_for(ex)
            if not path.exists():
                # Registry row without its snapshot file (e.g. app.db copied into an isolated eval root, or the
                # snapshot was deleted). The source has the same SHA-256, so restore the immutable snapshot from it.
                tmp = self.snap_dir / f"tmp_{new_id()}.db"
                shutil.copyfile(src, tmp)
                if sha256_file(tmp) != sha:
                    tmp.unlink(missing_ok=True)
                    raise DatasetError("HASH_MISMATCH", "bundled data/sales.db changed while restoring its snapshot; retry", 409)
                tmp.replace(path)
                path.chmod(0o444)
            return self.get(ex["dataset_id"])
        tmp = self.snap_dir / f"tmp_{new_id()}.db"
        shutil.copyfile(src, tmp)
        return self._register("SQLite · data/sales.db", "bundled", tmp, {"sales.db": sha}, {"ok": True, "notes": ["bundled fixture"]})

    def get(self, dataset_id: str) -> dict:
        r = self.db.one("SELECT * FROM datasets WHERE dataset_id=?", (dataset_id,))
        if not r:
            raise DatasetError("NOT_FOUND", "dataset not found", 404)
        r["schema"] = json.loads(r.pop("schema_json"))
        r["row_counts"] = json.loads(r["row_counts"])
        r["source_hashes"] = json.loads(r["source_hashes"])
        r["validation"] = json.loads(r.pop("validation_json"))
        r["tables"] = sorted(r["schema"])
        return r

    def list(self, offset: int = 0, limit: int = 20) -> dict:
        # 'combined' snapshots are built per run from several selected datasets; they are not offered for selection
        total = self.db.scalar("SELECT COUNT(*) FROM datasets WHERE kind != 'combined'")
        ids = [r["dataset_id"] for r in self.db.all("SELECT dataset_id FROM datasets WHERE kind != 'combined' "
                                                    "ORDER BY kind='bundled' DESC, created_at DESC, dataset_id DESC LIMIT ? OFFSET ?", (limit, offset))]
        return {"items": [self.get(i) for i in ids], "total": total, "offset": offset, "limit": limit}

    def verify_hash(self, ds: dict) -> bool:
        p = self.path_for(ds)
        return p.exists() and sha256_file(p) == ds["sha256"]

    # ---------------- selection for a run
    def combine(self, dataset_ids: list[str]) -> dict:
        """Resolve the datasets ticked for a run to ONE read-only snapshot the agent can query.

        A single id is returned as is. Several ids are merged into a 'combined' snapshot holding every table of every
        source (the original CREATE TABLE and its indexes are kept, so e.g. sales.db keeps its row_id primary key and
        order indexes; a table whose name is already taken gets a _2 suffix). The same selection reuses its snapshot.
        """
        ids = list(dict.fromkeys(dataset_ids))
        if not 1 <= len(ids) <= MAX_COMBINE:
            raise DatasetError("VALIDATION_ERROR", f"select 1-{MAX_COMBINE} datasets")
        sources = [self.get(i) for i in ids]
        if len(sources) == 1:
            return sources[0]
        for ds in sources:
            if not self.verify_hash(ds):
                raise DatasetError("HASH_MISMATCH", f"{ds['display_name']}: snapshot is missing or changed", 409)
        # deterministic order -> deterministic table names and a stable identity for reuse
        sources.sort(key=lambda d: (d["kind"] != "bundled", d["display_name"].lower(), d["sha256"]))
        key = dumps({d["dataset_id"]: d["sha256"] for d in sources})
        prior = self.db.one("SELECT dataset_id FROM datasets WHERE kind='combined' AND source_hashes=?", (key,))
        if prior:
            ds = self.get(prior["dataset_id"])
            if self.verify_hash(ds):
                return ds
        tmp = self.snap_dir / f"tmp_{new_id()}.db"
        con = sqlite3.connect(f"file:{tmp.as_posix()}", uri=True)
        tables, taken, taken_idx = [], set(), set()
        try:
            for ds in sources:
                con.execute("ATTACH DATABASE ? AS src", (f"file:{self.path_for(ds).as_posix()}?mode=ro",))
                objs = con.execute("SELECT type, name, tbl_name, sql FROM src.sqlite_master "
                                   "WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL ORDER BY rowid").fetchall()
                renamed = set()
                for typ, name, _, sql in objs:
                    if typ != "table":
                        continue
                    new = _table_name(name, taken) if name.lower() in taken else name
                    taken.add(new.lower())
                    if new == name and sql.lstrip().upper().startswith("CREATE TABLE"):
                        con.execute(sql)
                    else:
                        cols = con.execute(f"PRAGMA src.table_info({_qi(name)})").fetchall()
                        con.execute(f"CREATE TABLE {_qi(new)} ({', '.join((_qi(c[1]) + ' ' + (c[2] or '')).strip() for c in cols)})")
                        renamed.add(name)
                    con.execute(f"INSERT INTO main.{_qi(new)} SELECT * FROM src.{_qi(name)}")
                    tables.append({"dataset": ds["display_name"], "source_table": name, "table": new})
                for typ, name, tbl, sql in objs:
                    if typ == "index" and tbl not in renamed and name.lower() not in taken_idx:
                        con.execute(sql)
                        taken_idx.add(name.lower())
                con.commit()
                con.execute("DETACH DATABASE src")
            con.commit()
        except Exception:
            con.close()
            tmp.unlink(missing_ok=True)
            raise
        con.close()
        names = " + ".join(d["display_name"] for d in sources)
        display = names if len(names) <= 200 else names[:199] + "…"
        hashes = {d["dataset_id"]: d["sha256"] for d in sources}
        ds = self._register(display, "combined", tmp, hashes, {"ok": True, "sources": [d["dataset_id"] for d in sources], "tables": tables})
        if ds["source_hashes"] != hashes:  # same bytes already registered under this name for another selection
            self.db.execute("UPDATE datasets SET source_hashes=? WHERE dataset_id=?", (key, ds["dataset_id"]))
        return ds

    # ---------------- uploads
    def upload(self, files: list[tuple[str, bytes]]) -> dict:
        return self.upload_prepared(prepare_upload([(name, io.BytesIO(data)) for name, data in files]))

    def upload_prepared(self, files: list[tuple[str, BinaryIO, str]]) -> dict:
        exts = {Path(n).suffix.lower() for n, _, _ in files}
        if exts <= {".db", ".sqlite", ".sqlite3"}:
            if len(files) != 1:
                raise DatasetError("VALIDATION_ERROR", "upload exactly one SQLite file")
            return {"items": [self._upload_sqlite(*files[0])]}
        if exts <= TABULAR:
            return {"items": self._upload_tabular(files)}
        if ".xls" in exts:
            raise DatasetError("UNSUPPORTED_FORMAT", "legacy .xls workbooks are not supported; save as .xlsx or CSV", 415)
        raise DatasetError("UNSUPPORTED_FORMAT", "upload one SQLite file or 1-10 CSV / Excel (.xlsx) files", 415)

    def _upload_sqlite(self, name: str, stream: BinaryIO, digest: str) -> dict:
        if stream.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
            raise DatasetError("UNSUPPORTED_FORMAT", "file is not a SQLite database", 415)
        stream.seek(0)
        tmp = self.snap_dir / f"tmp_{new_id()}.db"
        try:
            with tmp.open("wb") as dest:
                shutil.copyfileobj(stream, dest)
            con = sqlite3.connect(f"file:{tmp.as_posix()}?mode=ro", uri=True)
            try:
                if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise DatasetError("VALIDATION_ERROR", "SQLite integrity check failed")
                objs = con.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
            finally:
                con.close()
            bad = [n for t, n, s in objs if t in ("view", "trigger") or (t == "table" and s and "VIRTUAL TABLE" in s.upper())]
            if bad:
                raise DatasetError("VALIDATION_ERROR", f"views, triggers and virtual tables are not allowed: {bad[:5]}")
            if not any(t == "table" for t, _, _ in objs):
                raise DatasetError("VALIDATION_ERROR", "database has no tables")
            return self._register(f"SQLite · {Path(name).name}", "sqlite_upload", tmp, {Path(name).name: digest},
                                  {"ok": True, "tables": len([o for o in objs if o[0] == 'table'])})
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def _upload_tabular(self, files: list[tuple[str, BinaryIO, str]]) -> list[dict]:
        # Validate every file before registering the first snapshot.
        built = []
        try:
            for name, stream, digest in files:
                tmp, report = self._build_tabular(name, stream)
                built.append((name, digest, tmp, report))
            out = []
            for name, digest, tmp, report in built:
                kind = "xlsx_upload" if name.lower().endswith(".xlsx") else "csv_upload"
                display = Path(name).name
                if len(display) > 120:
                    display = display[:119] + "…"
                out.append(self._register(display, kind, tmp, {Path(name).name: digest}, report, describe=True))
            return out
        finally:
            for _, _, tmp, _ in built:
                tmp.unlink(missing_ok=True)

    def _build_tabular(self, name: str, stream: BinaryIO) -> tuple[Path, dict]:
        tmp = self.snap_dir / f"tmp_{new_id()}.db"
        taken: set[str] = set()
        report = {"ok": True, "tables": [], "invalid_rows": 0}
        excel = name.lower().endswith(".xlsx")
        try:
            con = sqlite3.connect(tmp)
            try:
                for base, rows in _sheets(name, stream):
                    header = next((r for r in rows if not excel or any(r)), [])
                    if excel:
                        while header and not header[-1]:
                            header.pop()
                        if not header:
                            continue
                    if len(taken) >= MAX_TABLES:
                        raise DatasetError("VALIDATION_ERROR", f"{name}: at most {MAX_TABLES} sheets per file")
                    label = name if base == Path(name).stem else f"{name} / {base[len(Path(name).stem) + 1:]}"
                    header = [h.strip() for h in header]
                    if not header or not all(header):
                        raise DatasetError("VALIDATION_ERROR", f"{label}: non-empty column headers required")
                    if len({h.lower() for h in header}) != len(header):
                        raise DatasetError("VALIDATION_ERROR", f"{label}: duplicate column headers")
                    table = _table_name(base, taken)
                    taken.add(table)
                    info = self._load_rows(con, table, label, header, rows, excel)
                    report["tables"].append(info)
                    report["invalid_rows"] += info["invalid_rows"]
                if not taken:
                    raise DatasetError("VALIDATION_ERROR", f"{name}: no non-empty sheets")
                con.commit()
            finally:
                con.close()
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            if isinstance(exc, (csv.Error, UnicodeDecodeError, zipfile.BadZipFile, sqlite3.Error)):
                raise DatasetError("VALIDATION_ERROR", f"{name}: cannot parse table ({exc})") from exc
            raise
        return tmp, report

    @staticmethod
    def _load_rows(con, table, label, header, rows, excel) -> dict:
        width = len(header)
        types = [None] * width
        count = invalid = 0
        # A second pass is necessary to preserve identifiers and late mixed-type values.
        with TemporaryFile(mode="w+", encoding="utf-8", newline="") as spool:
            writer = csv.writer(spool)
            for i, row in enumerate(rows, 1):
                if i > MAX_ROWS:
                    raise DatasetError("PAYLOAD_TOO_LARGE", f"{label}: more than {MAX_ROWS:,} rows", 413)
                if not row or (excel and not any(row)):
                    continue
                if excel:
                    if any(row[width:]):
                        raise DatasetError("VALIDATION_ERROR", f"{label}: data beyond column headers")
                    row = row[:width] + [""] * max(0, width - len(row))
                if len(row) != width:
                    invalid += 1
                    continue
                types = [_widen(ty, v) for ty, v in zip(types, row)]
                writer.writerow(row)
                count += 1
            types = [ty or "TEXT" for ty in types]
            cols = ", ".join(f"{_qi(h)} {ty}" for h, ty in zip(header, types))
            con.execute(f"CREATE TABLE {_qi(table)} ({cols})")
            spool.seek(0)
            # sqlite applies the declared affinity as each row is consumed.
            values = ([v or None for v in row] for row in csv.reader(spool))
            con.executemany(f'INSERT INTO {_qi(table)} VALUES ({",".join("?" * width)})', values)
        return {"file": label, "table": table, "rows": count, "invalid_rows": invalid, "columns": dict(zip(header, types))}
