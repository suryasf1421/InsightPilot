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
from pathlib import Path

from .persistence.db import Database, dumps, new_id, utcnow
from .tools.sql import list_tables, open_readonly

MAX_UPLOAD = 50 * 1024 * 1024
MAX_TOTAL = 100 * 1024 * 1024
MAX_ROWS = 500_000          # per CSV file / Excel sheet
MAX_TABLES = 20             # per uploaded file (Excel workbooks can hold many sheets)
MAX_COMBINE = 10            # datasets selectable together for one run
SQLITE_HEADER = b"SQLite format 3\x00"
ZIP_HEADER = b"PK\x03\x04"  # .xlsx is a zip container
TABULAR = {".csv", ".xlsx"}
DESCRIBE_SAMPLE_ROWS = 5


class DatasetError(Exception):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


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
    name, i = base, 2
    while name in taken or name.startswith("sqlite_"):
        name, i = f"{base}_{i}", i + 1
    return name


def _qi(ident: str) -> str:
    """Quote an SQL identifier (column headers come from uploaded files and may contain double quotes)."""
    return '"' + ident.replace('"', '""') + '"'


# Numbers with a leading zero ("007", "02134") are identifiers or ZIP codes: keep them as TEXT so they are not changed.
_INT = re.compile(r"[+-]?(0|[1-9]\d{0,17})")
_REAL = re.compile(r"[+-]?((0|[1-9]\d*)(\.\d*)?|\.\d+)([eE][+-]?\d+)?")


def _infer(values: list[str]) -> str:
    non = [v for v in values if v != ""]
    if not non:
        return "TEXT"
    if all(_INT.fullmatch(v) for v in non):
        return "INTEGER"
    if all(_REAL.fullmatch(v) for v in non):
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


def _csv_sheets(name: str, data: bytes) -> list[tuple[str, list[list[str]]]]:
    if b"\x00" in data:
        raise DatasetError("UNSUPPORTED_FORMAT", f"{name}: binary/NUL data is not allowed", 415)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise DatasetError("UNSUPPORTED_FORMAT", f"{name}: file is not UTF-8") from e
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as e:
        raise DatasetError("VALIDATION_ERROR", f"{name}: malformed CSV ({e})") from e
    return [(Path(name).stem, rows)]


def _xlsx_sheets(name: str, data: bytes) -> list[tuple[str, list[list[str]]]]:
    if not data.startswith(ZIP_HEADER):
        raise DatasetError("UNSUPPORTED_FORMAT", f"{name}: not an .xlsx workbook", 415)
    try:
        from openpyxl import load_workbook
    except ImportError as e:  # pragma: no cover - listed in requirements.txt
        raise DatasetError("UNSUPPORTED_FORMAT", "Excel support requires openpyxl (pip install -r backend/requirements.txt)", 415) from e
    try:
        # read_only streams rows; data_only returns cached formula results instead of formula text
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as e:
        raise DatasetError("VALIDATION_ERROR", f"{name}: unreadable Excel workbook ({e.__class__.__name__})") from e
    try:
        out = []
        sheets = [ws for ws in wb.worksheets if ws.sheet_state == "visible"]
        for ws in sheets:
            rows: list[list[str]] = []
            for r in ws.iter_rows(values_only=True):
                if len(rows) > MAX_ROWS:
                    raise DatasetError("PAYLOAD_TOO_LARGE", f"{name} / {ws.title}: more than {MAX_ROWS:,} rows", 413)
                rows.append([_cell_text(v) for v in r])
            # trailing empty columns are common in Excel exports
            width = max((max((i + 1 for i, v in enumerate(r) if v != ""), default=0) for r in rows), default=0)
            rows = [r[:width] + [""] * (width - len(r)) for r in rows if any(v != "" for v in r)]
            if not rows:
                continue
            base = Path(name).stem if len(sheets) == 1 else f"{Path(name).stem}_{ws.title}"
            out.append((base, rows))
        if not out:
            raise DatasetError("VALIDATION_ERROR", f"{name}: workbook has no non-empty sheets")
        return out
    finally:
        wb.close()


class DatasetService:
    def __init__(self, db: Database, root: Path, state_dir: Path, llm=None, events=None) -> None:
        self.db, self.root = db, root
        self.llm, self.events = llm, events  # LLMService used to describe uploaded CSV/Excel datasets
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
            # same content uploaded under another name: reuse its description instead of paying for another model call
            prior = self.db.one("SELECT description FROM datasets WHERE sha256=? AND description IS NOT NULL LIMIT 1", (sha,))
            description = prior["description"] if prior else self._llm_description(did, display, final, schema, counts, validation)
        self.db.execute("INSERT INTO datasets(dataset_id,display_name,kind,relpath,sha256,created_at,schema_json,row_counts,source_hashes,validation_json,description) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (did, display, kind, f"state/snapshots/{final.name}", sha, utcnow(), dumps(schema), dumps(counts), dumps(source_hashes),
                         dumps(validation), description))
        return self.get(did)

    def _llm_description(self, did: str, display: str, path: Path, schema: dict, counts: dict, validation: dict) -> str | None:
        """One model call summarising what the uploaded data contains. Failure never blocks the upload."""
        if self.llm is None:
            return None
        from .llm import prompts
        from .llm.adapter import LLMError
        from .observability.redaction import sanitize_untrusted

        con = open_readonly(path)
        try:
            tables = []
            for t, cols in schema.items():
                cur = con.execute(f"SELECT * FROM {_qi(t)} LIMIT ?", (DESCRIBE_SAMPLE_ROWS,))
                samples = [[sanitize_untrusted(v, 80) if isinstance(v, str) else v for v in r] for r in cur.fetchall()]
                tables.append({"table": t, "row_count": counts.get(t, 0), "columns": [f"{c['name']} {c['type']}" for c in cols], "sample_rows": samples})
        finally:
            con.close()
        payload = {"name": display, "tables": tables}
        try:
            r = self.llm.call("describe_dataset", prompts.DESCRIBE_DATASET, prompts.data(payload), context=payload, node="describe_dataset",
                              scope_id=f"dataset:{did}", max_repairs=1)
            return r.parsed.description.strip()
        except LLMError as e:
            validation.setdefault("notes", []).append(f"Description not generated ({e.code}).")
            if self.events:
                self.events.emit(f"dataset:{did}", "describe_dataset", "error", f"description failed: {e.code}", {"code": e.code})
            return None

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
        """Register uploaded files. Each CSV / Excel file becomes its own dataset; returns {"items": [datasets]}."""
        if not files:
            raise DatasetError("VALIDATION_ERROR", "no files")
        total = sum(len(b) for _, b in files)
        if total > MAX_TOTAL:
            raise DatasetError("PAYLOAD_TOO_LARGE", "upload exceeds 100 MB total", 413)
        exts = {Path(n).suffix.lower() for n, _ in files}
        if exts <= {".db", ".sqlite", ".sqlite3"}:
            if len(files) != 1:
                raise DatasetError("VALIDATION_ERROR", "upload exactly one SQLite file")
            return {"items": [self._upload_sqlite(*files[0])]}
        if exts <= TABULAR:
            return {"items": self._upload_tabular(files)}
        if ".xls" in exts:
            raise DatasetError("UNSUPPORTED_FORMAT", "legacy .xls workbooks are not supported; save as .xlsx or CSV", 415)
        raise DatasetError("UNSUPPORTED_FORMAT", "upload one SQLite file or 1-10 CSV / Excel (.xlsx) files", 415)

    def _upload_sqlite(self, name: str, data: bytes) -> dict:
        if len(data) > MAX_UPLOAD:
            raise DatasetError("PAYLOAD_TOO_LARGE", "SQLite upload exceeds 50 MB", 413)
        if not data.startswith(SQLITE_HEADER):
            raise DatasetError("UNSUPPORTED_FORMAT", "file is not a SQLite database", 415)
        tmp = self.snap_dir / f"tmp_{new_id()}.db"
        tmp.write_bytes(data)
        try:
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
            return self._register(f"SQLite · {Path(name).name}", "sqlite_upload", tmp, {Path(name).name: sha256_bytes(data)},
                                  {"ok": True, "tables": len([o for o in objs if o[0] == 'table'])})
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def _upload_tabular(self, files: list[tuple[str, bytes]]) -> list[dict]:
        """CSV and/or .xlsx files -> one dataset per file (one table per CSV file or Excel sheet), named after the file.

        Every file is parsed and validated before any is registered, so one bad file rejects the whole upload instead of
        leaving half of it behind."""
        if not 1 <= len(files) <= 10:
            raise DatasetError("VALIDATION_ERROR", "upload 1-10 CSV / Excel files")
        if sum(len(b) for _, b in files) > MAX_UPLOAD:
            raise DatasetError("PAYLOAD_TOO_LARGE", "CSV / Excel upload exceeds 50 MB combined", 413)
        built: list[tuple[str, bytes, Path, dict]] = []
        try:
            for name, data in files:
                tmp, report = self._build_tabular(name, data)
                built.append((name, data, tmp, report))
        except Exception:
            for *_, tmp, _ in built:
                tmp.unlink(missing_ok=True)
            raise
        out = []
        for i, (name, data, tmp, report) in enumerate(built):
            try:
                kind = "xlsx_upload" if Path(name).suffix.lower() == ".xlsx" else "csv_upload"
                display = Path(name).name if len(Path(name).name) <= 120 else Path(name).name[:119] + "…"
                out.append(self._register(display, kind, tmp, {Path(name).name: sha256_bytes(data)}, report, describe=True))
            except Exception:
                for _, _, rest, _ in built[i:]:
                    rest.unlink(missing_ok=True)
                raise
        return out

    def _build_tabular(self, name: str, data: bytes) -> tuple[Path, dict]:
        """Parse one CSV / .xlsx file into a temporary SQLite snapshot; returns (tmp path, validation report)."""
        tmp = self.snap_dir / f"tmp_{new_id()}.db"
        con = sqlite3.connect(tmp)
        taken: set[str] = set()
        report = {"ok": True, "tables": [], "invalid_rows": 0}
        try:
            sheets = _xlsx_sheets(name, data) if Path(name).suffix.lower() == ".xlsx" else _csv_sheets(name, data)
            for base, rows in sheets:
                if len(taken) >= MAX_TABLES:
                    raise DatasetError("VALIDATION_ERROR", f"{name}: at most {MAX_TABLES} sheets per file")
                label = name if base == Path(name).stem else f"{name} / {base[len(Path(name).stem) + 1:]}"
                if not rows or not rows[0]:
                    raise DatasetError("VALIDATION_ERROR", f"{label}: header row required")
                if len(rows) - 1 > MAX_ROWS:
                    raise DatasetError("PAYLOAD_TOO_LARGE", f"{label}: more than {MAX_ROWS:,} rows", 413)
                header = [h.strip() for h in rows[0]]
                if any(not h for h in header):
                    raise DatasetError("VALIDATION_ERROR", f"{label}: empty column header")
                if len({h.lower() for h in header}) != len(header):
                    raise DatasetError("VALIDATION_ERROR", f"{label}: duplicate column headers")
                body, invalid = [], 0
                for r in rows[1:]:
                    if not r:
                        continue
                    if len(r) != len(header):
                        invalid += 1
                        continue
                    body.append(r)
                types = [_infer([r[i] for r in body]) for i in range(len(header))]
                t = _table_name(base, taken)
                taken.add(t)
                cols = ", ".join(f"{_qi(h)} {ty}" for h, ty in zip(header, types))
                con.execute(f"CREATE TABLE {_qi(t)} ({cols})")

                def conv(v: str, ty: str):
                    if v == "":
                        return None
                    return int(v) if ty == "INTEGER" else float(v) if ty == "REAL" else v

                con.executemany(f'INSERT INTO {_qi(t)} VALUES ({",".join("?" * len(header))})', [[conv(v, ty) for v, ty in zip(r, types)] for r in body])
                report["tables"].append({"file": label, "table": t, "rows": len(body), "invalid_rows": invalid, "columns": dict(zip(header, types))})
                report["invalid_rows"] += invalid
            con.commit()
        except Exception:
            con.close()
            tmp.unlink(missing_ok=True)
            raise
        con.close()
        return tmp, report
