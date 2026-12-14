"""Human approval gate: server-side HMAC token, optimistic checks, crash-safe write reconciliation (FR-G05/G06)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..observability.events import EventStore
from ..persistence.db import Database, dumps, utcnow
from ..tools.writer import WriteError, make_token, token_hash, verify_token, write_report


class ApprovalError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


# Keep dashboard counts, list badges and approval pagination on the same rule.
LATEST_DRAFT = """
LEFT JOIN drafts dr ON dr.run_id=r.run_id AND dr.draft_version=(
    SELECT MAX(draft_version) FROM drafts WHERE run_id=r.run_id)
"""
REVIEWABLE = """
dr.draft_version IS NOT NULL
AND (r.status='Awaiting approval' OR
    (r.status='Stopped' AND dr.partial=1 AND COALESCE(r.stop_reason,'')!='rejected'))
AND NOT EXISTS (SELECT 1 FROM approvals a
                WHERE a.run_id=r.run_id AND a.draft_version=dr.draft_version)
"""


class ApprovalService:
    def __init__(self, db: Database, events: EventStore, reports_dir: Path, hmac_key: bytes) -> None:
        self.db, self.events, self.reports_dir, self.key = db, events, reports_dir, hmac_key
        self.worker = None  # set by context (to resume graph)

    def latest_draft(self, run_id: str) -> dict | None:
        return self.db.one("SELECT * FROM drafts WHERE run_id=? ORDER BY draft_version DESC LIMIT 1", (run_id,))

    def review_available(self, run: dict) -> bool:
        d = self.latest_draft(run["run_id"])
        if not d:
            return False
        if self.db.one("SELECT 1 FROM approvals WHERE run_id=? AND draft_version=?", (run["run_id"], d["draft_version"])):
            return False
        return run["status"] == "Awaiting approval" or (run["status"] == "Stopped" and bool(d["partial"]) and run["stop_reason"] != "rejected")

    def pending_count(self) -> int:
        return self.db.scalar(f"SELECT COUNT(*) FROM runs r {LATEST_DRAFT} WHERE {REVIEWABLE}")

    def list_pending(self, offset: int = 0, limit: int = 20) -> dict:
        items = self.db.all(f"""
            SELECT r.run_id, r.objective, r.status, r.stop_reason, dr.draft_version,
                   dr.sha256, dr.size_bytes, dr.partial, dr.created_at,
                   json_array_length(dr.warnings_json) AS warning_count
            FROM runs r {LATEST_DRAFT}
            WHERE {REVIEWABLE}
            ORDER BY r.updated_at DESC, r.run_id DESC LIMIT ? OFFSET ?
        """, (limit, offset))
        for item in items:
            item["display_id"] = "r_" + item["run_id"].replace("-", "")[:8]
            item["partial"] = bool(item["partial"])
        return {"items": items, "total": self.pending_count(), "offset": offset, "limit": limit}

    def review_payload(self, run_id: str) -> dict:
        run = self.db.one("SELECT * FROM runs WHERE run_id=?", (run_id,))
        if not run:
            raise ApprovalError("NOT_FOUND", "run not found", 404)
        d = self.latest_draft(run_id)
        if not d:
            raise ApprovalError("NOT_FOUND", "no draft for this run", 404)
        appr = self.db.one("SELECT * FROM approvals WHERE run_id=? AND draft_version=?", (run_id, d["draft_version"]))
        v = json.loads(d["verified_json"])
        return {"run_id": run_id, "status": run["status"], "stop_reason": run["stop_reason"], "draft_version": d["draft_version"], "sha256": d["sha256"],
                "size_bytes": d["size_bytes"], "markdown": bytes(d["markdown"]).decode("utf-8"), "partial": bool(d["partial"]),
                "path": f"reports/{run_id}.md", "verified": v, "warnings": json.loads(d["warnings_json"]), "review_available": self.review_available(run),
                "decision": None if not appr else {k: appr[k] for k in ("decision", "approver", "decided_at", "write_status", "report_relpath", "error")}}

    def decide(self, run_id: str, draft_version: int, sha256: str, approver: str, decision: str) -> dict:
        approver = (approver or "").strip()
        if not 1 <= len(approver) <= 80:
            raise ApprovalError("VALIDATION_ERROR", "approver must be 1-80 characters", 422)
        if decision not in ("approve", "reject"):
            raise ApprovalError("VALIDATION_ERROR", "decision must be approve or reject", 422)
        with self.db.tx() as t:
            run = t.one("SELECT * FROM runs WHERE run_id=?", (run_id,))
            if not run:
                raise ApprovalError("NOT_FOUND", "run not found", 404)
            d = t.one("SELECT * FROM drafts WHERE run_id=? ORDER BY draft_version DESC LIMIT 1", (run_id,))
            if not d or d["draft_version"] != draft_version:
                raise ApprovalError("STALE_DRAFT", "draft version is stale; reload the review")
            if d["sha256"] != sha256 or hashlib.sha256(bytes(d["markdown"])).hexdigest() != sha256:
                raise ApprovalError("DIGEST_MISMATCH", "draft digest does not match the reviewed bytes; reload the review")
            if t.one("SELECT 1 FROM approvals WHERE run_id=? AND draft_version=?", (run_id, draft_version)):
                raise ApprovalError("ALREADY_DECIDED", "a decision was already recorded for this draft")
            partial = bool(d["partial"])
            if not (run["status"] == "Awaiting approval" or (run["status"] == "Stopped" and partial and run["stop_reason"] != "rejected")):
                raise ApprovalError("NOT_REVIEWABLE", f"run is {run['status']}; no review pending")
            now = utcnow()
            token = nonce = None
            if decision == "approve":
                token, nonce = make_token(self.key, run_id, draft_version, sha256, "approve")
                t.execute("INSERT INTO approvals(run_id,draft_version,decision,approver,sha256,token_hash,nonce,decided_at,write_status) VALUES (?,?,?,?,?,?,?,?,?)",
                          (run_id, draft_version, "approve", approver, sha256, token_hash(token), nonce, now, "pending"))
            else:
                t.execute("INSERT INTO approvals(run_id,draft_version,decision,approver,sha256,decided_at,write_status) VALUES (?,?,?,?,?,?,?)",
                          (run_id, draft_version, "reject", approver, sha256, now, "not_applicable"))
                if partial:
                    t.execute("UPDATE runs SET updated_at=?, version=version+1 WHERE run_id=?", (now, run_id))
                else:
                    t.execute("UPDATE runs SET status='Stopped', stop_reason='rejected', updated_at=?, version=version+1 WHERE run_id=?", (now, run_id))
        self.events.emit(run_id, "review", "approval_decision", f"{decision} by {approver}", {"decision": decision, "approver": approver,
                                                                                             "draft_version": draft_version, "sha256": sha256})
        result = None
        if self.worker is not None:
            try:
                result = self.worker.resume_review(run_id, decision, token)
            except Exception as e:  # noqa: BLE001
                self.events.emit(run_id, "review", "error", f"graph resume failed: {e.__class__.__name__}", {})
                result = None
        if decision == "approve":
            row = self.db.one("SELECT * FROM approvals WHERE run_id=? AND draft_version=?", (run_id, draft_version))
            if row and row["write_status"] == "pending" and token:
                self.perform_write(run_id, draft_version, token)  # graph not resumable -> same gate, direct
        row = self.db.one("SELECT * FROM approvals WHERE run_id=? AND draft_version=?", (run_id, draft_version))
        run = self.db.one("SELECT status, stop_reason FROM runs WHERE run_id=?", (run_id,))
        _ = result
        return {"decision": decision, "write_status": row["write_status"], "report_relpath": row["report_relpath"], "sha256": sha256,
                "run_status": run["status"], "stop_reason": run["stop_reason"], "error": row["error"]}

    def perform_write(self, run_id: str, draft_version: int, token: str) -> dict:
        row = self.db.one("SELECT * FROM approvals WHERE run_id=? AND draft_version=?", (run_id, draft_version))
        if not row or row["decision"] != "approve":
            raise ApprovalError("NOT_APPROVED", "no approval recorded")
        if row["write_status"] == "written":
            run = self.db.one("SELECT status FROM runs WHERE run_id=?", (run_id,))
            return {"write_status": "written", "report_relpath": row["report_relpath"], "run_status": run["status"]}
        if row["write_status"] not in ("pending", "failed"):
            raise ApprovalError("WRITE_BLOCKED", f"write status {row['write_status']}; manual recovery required")
        if token_hash(token) != row["token_hash"] or not verify_token(self.key, token, run_id, draft_version, row["sha256"], row["nonce"]):
            self.events.emit(run_id, "approved_write", "guard_block", "invalid approval token", {})
            raise ApprovalError("INVALID_TOKEN", "approval token invalid")
        d = self.db.one("SELECT * FROM drafts WHERE run_id=? AND draft_version=?", (run_id, draft_version))
        self.db.execute("UPDATE approvals SET write_status='writing' WHERE run_id=? AND draft_version=?", (run_id, draft_version))  # durable intent
        try:
            out = write_report(self.reports_dir, run_id, bytes(d["markdown"]), row["sha256"])
        except WriteError as e:
            st = "blocked" if e.code in ("conflict", "digest_mismatch") else "failed"
            self.db.execute("UPDATE approvals SET write_status=?, error=? WHERE run_id=? AND draft_version=?", (st, e.message, run_id, draft_version))
            self.events.emit(run_id, "approved_write", "error", f"write {st}: {e.code}", {"code": e.code})
            return {"write_status": st, "error": e.message, "run_status": self.db.scalar("SELECT status FROM runs WHERE run_id=?", (run_id,))}
        except OSError as e:
            self.db.execute("UPDATE approvals SET write_status='failed', error=? WHERE run_id=? AND draft_version=?", (str(e)[:200], run_id, draft_version))
            self.events.emit(run_id, "approved_write", "error", "write failed (filesystem)", {"error": e.__class__.__name__})
            return {"write_status": "failed", "error": str(e), "run_status": self.db.scalar("SELECT status FROM runs WHERE run_id=?", (run_id,))}
        with self.db.tx() as t:
            t.execute("UPDATE approvals SET write_status='written', report_relpath=?, error=NULL, nonce=NULL WHERE run_id=? AND draft_version=?",
                      (out["relpath"], run_id, draft_version))
            if not d["partial"]:
                t.execute("UPDATE runs SET status='Completed', stop_reason=NULL, updated_at=?, version=version+1 WHERE run_id=?", (utcnow(), run_id))
        self.events.emit(run_id, "approved_write", "write", f"report written {out['relpath']}", {"bytes": out["bytes"], "sha256": out["sha256"]})
        return {"write_status": "written", "report_relpath": out["relpath"], "run_status": self.db.scalar("SELECT status FROM runs WHERE run_id=?", (run_id,))}

    def retry_write(self, run_id: str, draft_version: int) -> dict:
        row = self.db.one("SELECT * FROM approvals WHERE run_id=? AND draft_version=?", (run_id, draft_version))
        if not row or row["decision"] != "approve":
            raise ApprovalError("NOT_APPROVED", "no approval for this draft", 404)
        if row["write_status"] == "written":
            return {"write_status": "written", "report_relpath": row["report_relpath"]}
        if row["write_status"] != "failed":
            raise ApprovalError("WRITE_BLOCKED", f"retry not allowed in status {row['write_status']}")
        d = self.db.one("SELECT sha256 FROM drafts WHERE run_id=? AND draft_version=?", (run_id, draft_version))
        if d["sha256"] != row["sha256"]:
            raise ApprovalError("DIGEST_MISMATCH", "draft bytes changed; approval invalid")
        tok, nonce = make_token(self.key, run_id, draft_version, row["sha256"], "approve")
        self.db.execute("UPDATE approvals SET token_hash=?, nonce=? WHERE run_id=? AND draft_version=?", (token_hash(tok), nonce, run_id, draft_version))
        return self.perform_write(run_id, draft_version, tok)

    def reconcile_startup(self) -> list[dict]:
        out = []
        for row in self.db.all("SELECT * FROM approvals WHERE decision='approve' AND write_status IN ('pending','writing')"):
            target = self.reports_dir / f"{row['run_id']}.md"
            if target.exists():
                if hashlib.sha256(target.read_bytes()).hexdigest() == row["sha256"]:
                    d = self.db.one("SELECT partial FROM drafts WHERE run_id=? AND draft_version=?", (row["run_id"], row["draft_version"]))
                    with self.db.tx() as t:
                        t.execute("UPDATE approvals SET write_status='written', report_relpath=?, nonce=NULL WHERE run_id=? AND draft_version=?",
                                  (f"reports/{row['run_id']}.md", row["run_id"], row["draft_version"]))
                        if d and not d["partial"]:
                            t.execute("UPDATE runs SET status='Completed', stop_reason=NULL WHERE run_id=?", (row["run_id"],))
                    out.append({"run_id": row["run_id"], "result": "completed"})
                else:
                    self.db.execute("UPDATE approvals SET write_status='blocked', error='existing file digest mismatch; manual recovery' WHERE run_id=? AND draft_version=?",
                                    (row["run_id"], row["draft_version"]))
                    out.append({"run_id": row["run_id"], "result": "blocked"})
            else:
                self.db.execute("UPDATE approvals SET write_status='failed', error='interrupted before write; retry allowed' WHERE run_id=? AND draft_version=?",
                                (row["run_id"], row["draft_version"]))
                out.append({"run_id": row["run_id"], "result": "failed"})
        return out

    def report_bytes(self, run_id: str) -> bytes | None:
        row = self.db.one("SELECT * FROM approvals WHERE run_id=? AND decision='approve' AND write_status='written'", (run_id,))
        if not row:
            return None
        p = self.reports_dir / f"{run_id}.md"
        return p.read_bytes() if p.exists() else None

    def dumps(self, o) -> str:  # pragma: no cover
        return dumps(o)
