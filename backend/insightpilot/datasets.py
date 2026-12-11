"""Dataset registry + immutable snapshots for bundled SQLite, uploaded CSV(s) and uploaded SQLite (SRS §4.2)."""
from __future__ import annotations

import csv
import hashlib
import io
import re
import shutil
import sqlite3
from pathlib import Path

from .persistence.db import Database, dumps, new_id, utcnow
from .tools.sql import list_tables, open_readonly

MAX_UPLOAD = 50 * 1024 * 1024
MAX_TOTAL = 100 * 1024 * 1024
SQLITE_HEADER = b"SQLite format 3\x00"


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
    base = re.sub(r"[^a-z0-9_]", "_", Path(fname).stem.lower()).strip("_") or "table"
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
                cols = con.execute(f'PRAGMA table_info("{t}")').fetchall()
                schema[t] = [{"name": c[1], "type": c[2]} for c in cols]
                counts[t] = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            return schema, counts
        finally:
            con.close()

    def _register(self, display: str, kind: str, snap: Path, source_hashes: dict, validation: dict) -> dict:
        sha = sha256_file(snap)
        existing = self.db.one("SELECT * FROM datasets WHERE sha256=? AND kind=?", (sha, kind))
        if existing:
            snap.unlink(missing_ok=True)  # same content already registered; never leave the temp copy behind
            return self.get(existing["dataset_id"])
        schema, counts = self.describe(snap)
        did = new_id()
        final = self.snap_dir / f"{sha}.db"
        if not final.exists():
            snap.replace(final)
        else:
            snap.unlink(missing_ok=True)
        final.chmod(0o444)
        self.db.execute("INSERT INTO datasets(dataset_id,display_name,kind,relpath,sha256,created_at,schema_json,row_counts,source_hashes,validation_json) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (did, display, kind, f"state/snapshots/{final.name}", sha, utcnow(), dumps(schema), dumps(counts), dumps(source_hashes), dumps(validation)))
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
        import json

        r["schema"] = json.loads(r.pop("schema_json"))
        r["row_counts"] = json.loads(r["row_counts"])
        r["source_hashes"] = json.loads(r["source_hashes"])
        r["validation"] = json.loads(r.pop("validation_json"))
        r["tables"] = sorted(r["schema"])
        return r

    def list(self, offset: int = 0, limit: int = 20) -> dict:
        total = self.db.scalar("SELECT COUNT(*) FROM datasets")
        ids = [r["dataset_id"] for r in self.db.all("SELECT dataset_id FROM datasets ORDER BY kind='bundled' DESC, created_at DESC, dataset_id DESC LIMIT ? OFFSET ?", (limit, offset))]
        return {"items": [self.get(i) for i in ids], "total": total, "offset": offset, "limit": limit}

    def verify_hash(self, ds: dict) -> bool:
        p = self.path_for(ds)
        return p.exists() and sha256_file(p) == ds["sha256"]

    # ---------------- uploads
    def upload(self, files: list[tuple[str, bytes]]) -> dict:
        if not files:
            raise DatasetError("VALIDATION_ERROR", "no files")
        total = sum(len(b) for _, b in files)
        if total > MAX_TOTAL:
            raise DatasetError("PAYLOAD_TOO_LARGE", "upload exceeds 100 MB total", 413)
        exts = {Path(n).suffix.lower() for n, _ in files}
        if exts <= {".db", ".sqlite", ".sqlite3"}:
            if len(files) != 1:
                raise DatasetError("VALIDATION_ERROR", "upload exactly one SQLite file")
            return self._upload_sqlite(*files[0])
        if exts == {".csv"}:
            return self._upload_csv(files)
        raise DatasetError("UNSUPPORTED_FORMAT", "upload one SQLite file or 1-10 CSV files", 415)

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

    def _upload_csv(self, files: list[tuple[str, bytes]]) -> dict:
        if not 1 <= len(files) <= 10:
            raise DatasetError("VALIDATION_ERROR", "upload 1-10 CSV files")
        if sum(len(b) for _, b in files) > MAX_UPLOAD:
            raise DatasetError("PAYLOAD_TOO_LARGE", "CSV upload exceeds 50 MB combined", 413)
        tmp = self.snap_dir / f"tmp_{new_id()}.db"
        con = sqlite3.connect(tmp)
        taken: set[str] = set()
        report = {"ok": True, "tables": [], "invalid_rows": 0}
        try:
            for name, data in files:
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
                if not rows or not rows[0]:
                    raise DatasetError("VALIDATION_ERROR", f"{name}: header row required")
                header = [h.strip() for h in rows[0]]
                if any(not h for h in header):
                    raise DatasetError("VALIDATION_ERROR", f"{name}: empty column header")
                if len({h.lower() for h in header}) != len(header):
                    raise DatasetError("VALIDATION_ERROR", f"{name}: duplicate column headers")
                body, invalid = [], 0
                for r in rows[1:]:
                    if not r:
                        continue
                    if len(r) != len(header):
                        invalid += 1
                        continue
                    body.append(r)
                types = [_infer([r[i] for r in body]) for i in range(len(header))]
                t = _table_name(name, taken)
                taken.add(t)
                cols = ", ".join(f"{_qi(h)} {ty}" for h, ty in zip(header, types))
                con.execute(f'CREATE TABLE "{t}" ({cols})')

                def conv(v: str, ty: str):
                    if v == "":
                        return None
                    return int(v) if ty == "INTEGER" else float(v) if ty == "REAL" else v

                con.executemany(f'INSERT INTO "{t}" VALUES ({",".join("?" * len(header))})', [[conv(v, ty) for v, ty in zip(r, types)] for r in body])
                report["tables"].append({"file": name, "table": t, "rows": len(body), "invalid_rows": invalid, "columns": dict(zip(header, types))})
                report["invalid_rows"] += invalid
            con.commit()
        except Exception:
            con.close()
            tmp.unlink(missing_ok=True)
            raise
        con.close()
        names = ", ".join(Path(n).name for n, _ in files)
        return self._register(f"CSV · {names[:60]}", "csv_upload", tmp, {Path(n).name: sha256_bytes(b) for n, b in files}, report)
