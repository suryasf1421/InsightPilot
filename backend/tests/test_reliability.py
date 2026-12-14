"""Regression tests using isolated state and the offline provider only."""
import asyncio
import io
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from insightpilot.agent.report import render_cell, verify_sentence
from insightpilot.agent.worker import AgentWorker, RunError
from insightpilot.api import errors
from insightpilot.api.routes.analysis import router
from insightpilot.api.routes.ops import health
from insightpilot.config import Settings
from insightpilot.datasets import DatasetError, prepare_upload
from insightpilot.llm import prompts
from insightpilot.persistence.db import dumps, new_id, utcnow
from insightpilot.services import build_context


class Claims(unittest.TestCase):
    evidence = {"S1": {"tool": "run_sql_readonly", "payload": {
        "columns": ["region", "profit_usd"], "rows": [["North", -120], ["South", 50]]}}}

    def test_signed_values_and_group(self):
        for value, expected in [("-120", True), ("−120", True), ("$-120", True),
                                ("+120", False), ("50", False), ("700", False)]:
            with self.subTest(value=value):
                ok, _ = verify_sentence(f"North profit was {value} USD.", ["S1"], self.evidence)
                self.assertEqual(ok, expected)

    def test_result_cell(self):
        self.assertEqual(render_cell("S1", 0, "profit_usd", self.evidence), "profit_usd = -120 (row 1, region = North).")
        for ref, row, name in [("S1", -1, "profit_usd"), ("S1", 2, "profit_usd"), ("S1", 0, "missing"),
                               ("S2", 0, "profit_usd"), ("S1", 0, "region")]:
            self.assertIsNone(render_cell(ref, row, name, self.evidence))

    def test_profile_prompts(self):
        for prompt in (prompts.PLAN, prompts.ACTION, prompts.REPLAN):
            self.assertIn("fx_rates", prompts.for_dataset(prompt, "bundled"))
            for profile in ("csv_upload", "xlsx_upload", "sqlite_upload", "combined"):
                self.assertNotIn("fx_rates", prompts.for_dataset(prompt, profile))

    def test_upload_limit(self):
        with patch("insightpilot.datasets.MAX_UPLOAD", 8):
            with self.assertRaises(DatasetError) as exc:
                prepare_upload([("a.csv", io.BytesIO(b"1234")), ("b.csv", io.BytesIO(b"56789"))])
            self.assertEqual(exc.exception.status, 413)


class Workbench(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        (Path(tmp.name) / "corpus").mkdir()
        settings = Settings(_env_file=None, DATA_ROOT=tmp.name, APP_ENV="test", LLM_BACKEND="fake",
                            REDIS_URL="", LANGSMITH_TRACING=False, HYBRID_SEARCH=True,
                            APPROVAL_HMAC_KEY=secrets.token_hex(32))
        cls.ctx = build_context(settings)
        cls.addClassCleanup(cls.ctx.worker.pool.shutdown)
        cls.ds = cls.ctx.datasets.upload([("attendance.csv", b"name,attended\nAlex,10\nLee,12\n")])["items"][0]

    def test_api_multipart_and_run_replay(self):
        app = FastAPI()
        app.state.ctx = self.ctx
        errors.install(app)
        app.include_router(router, prefix="/api")
        with TestClient(app) as client:
            receipt = client.post("/api/datasets", files={"files": ("api.csv", b"score\n5\n8\n")},
                                  data={"request_id": new_id()})
            self.assertEqual(receipt.status_code, 201, receipt.text)
            dataset = receipt.json()["items"][0]
            payload = {"objective": "sum score", "dataset_ids": [dataset["dataset_id"]], "request_id": new_id()}
            first = client.post("/api/run", json=payload)
            self.assertEqual(first.status_code, 202, first.text)
            self.assertEqual(client.post("/api/run", json=payload).json(), first.json())
            conflict = client.post("/api/run", json={**payload, "objective": "average score"})
            self.assertEqual(conflict.status_code, 409)
            self.ctx.worker.pool.submit(lambda: None).result(timeout=20)
            run = client.get("/api/runs/" + first.json()["run_id"]).json()
            self.assertEqual(run["status"], "Awaiting approval")
            self.assertTrue(run["review_available"])

    def test_upload_analysis(self):
        c = self.ctx
        self.assertNotIn("Alex", self.ds["description"])
        r = c.worker.start("What is the total attendance?", self.ds["dataset_id"], 60000, 15, wait=True)
        self.assertEqual(r["status"], "Awaiting approval", r)
        md = c.approvals.review_payload(r["run_id"])["markdown"]
        self.assertIn("sum_attended = 22", md)
        for fixture in ("fx_rates", "2025-Q1", "order_id", "refunds"):
            self.assertNotIn(fixture, md)

    def test_tabular_types_and_batch_cleanup(self):
        service = self.ctx.datasets
        wb = Workbook()
        wb.active.append(["zip", "amount"])
        wb.active.append(["007", 10])
        wb.active.append(["008", 3.25])
        stream = io.BytesIO()
        wb.save(stream)
        for name, data in [("values.xlsx", stream.getvalue()), ("values.csv", b"zip,amount\n007,10\n008,3.25\n")]:
            ds = service.upload([(name, data)])["items"][0]
            self.assertEqual(ds["validation"]["tables"][0]["columns"], {"zip": "TEXT", "amount": "REAL"})
            self.assertEqual(ds["row_counts"], {"values": 2})
        total = service.list()["total"]
        with self.assertRaises(DatasetError):
            service.upload([("ok.csv", b"x\n1"), ("bad.csv", b"x,x\n2,3")])
        self.assertEqual(service.list()["total"], total)
        self.assertFalse(list(service.snap_dir.glob("tmp_*.db")))

    def test_queue_cancel_replay_and_restart(self):
        c = self.ctx
        worker = AgentWorker(c.db, c.runtime, c.worker.graph, c.settings)
        gate = threading.Event()
        worker.pool.submit(gate.wait, 10)
        args = ("total attendance", self.ds["dataset_id"], 60000, 15)
        try:
            request = new_id()
            first = worker.start(*args, request_id=request, request_hash="same")
            self.assertEqual(first["status"], "Queued")
            replay = worker.start(*args, request_id=request, request_hash="same")
            self.assertEqual(first["run_id"], replay["run_id"])
            with self.assertRaises(RunError):
                worker.start(*args, request_id=request, request_hash="other")
            other = worker.start(*args)
            self.assertEqual(worker.stop(other["run_id"])["stop_reason"], "stopped_by_user")
            worker.pool.shutdown(wait=False, cancel_futures=True)
        finally:
            gate.set()
            worker.pool.shutdown()
        self.assertEqual(c.worker.recover_queue(), 1)
        c.worker.pool.submit(lambda: None).result(timeout=20)
        self.assertEqual(c.worker.summary(first["run_id"])["status"], "Awaiting approval")
        self.assertEqual(c.worker.summary(other["run_id"])["status"], "Stopped")
        self.assertFalse(c.worker.busy)

    def test_index_noop_concurrent_remove_and_hybrid(self):
        c = self.ctx
        def build(mode):
            result = c.indexer.run_job(c.indexer.create_job(mode), mode)
            self.assertNotIn("error", result)
            self.assertFalse(result["errors"])
            return result

        rows = c.registry.upload([("first.txt", b"Blue cactus grows here."), ("second.txt", b"Green cactus grows there.")], {}, False)
        first, second = [r["doc_id"] for r in rows]
        self.assertTrue(first and second, rows)
        initial = build("full")
        repeated = build("incremental")
        self.assertTrue(repeated["skipped"])
        self.assertEqual(initial["generation"], repeated["generation"])
        self.assertEqual(c.db.scalar("SELECT COUNT(*) FROM chunks"), initial["chunks"])
        self.assertEqual(len(c.search._keywords("cactus", initial["generation"], {}, 5)), 2)
        original = c.embeddings.embed_documents
        def during_build(*args, **kwargs):
            if c.registry.get(first)["status"] == "indexed":
                c.registry.remove(first)
            return original(*args, **kwargs)
        c.registry.patch(second, {"product": "Plants"})
        with patch.object(c.embeddings, "embed_documents", during_build):
            changed = build("incremental")
        self.assertEqual(changed["removed"], 1)
        self.assertEqual(c.registry.get(first)["status"], "removed")
        hits, info = c.search.search("cactus", {"product": "Plants"})
        self.assertEqual([h.doc_id for h in hits], [second])
        self.assertEqual(info["generation"], changed["generation"])
        self.assertEqual(c.search._keywords("cactus", changed["generation"], {"product": "other"}, 5), [])

    def test_constant_query_counts(self):
        c, ds = self.ctx, self.ds
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(ctx=c)))
        def count(fn):
            calls = []
            c.db._conn().set_trace_callback(calls.append)
            try:
                result = fn()
            finally:
                c.db._conn().set_trace_callback(None)
            return result, len(calls)
        baseline = c.approvals.pending_count()
        for n in (20, 100):
            with c.db.tx() as tx:
                for _ in range(20 if n == 20 else 80):
                    rid, now = new_id(), utcnow()
                    tx.execute("INSERT INTO runs(run_id,objective,dataset_id,dataset_hash,status,limits_json,created_at,updated_at) "
                               "VALUES (?,?,?,?,?,?,?,?)", (rid, "bench", ds["dataset_id"], ds["sha256"], "Awaiting approval",
                                                            dumps({"token_budget": 100, "max_steps": 2}), now, now))
                    tx.execute("INSERT INTO drafts(run_id,draft_version,markdown,sha256,size_bytes,verified_json,warnings_json,created_at) "
                               "VALUES (?,?,?,?,?,?,?,?)", (rid, 1, b"abc", "abc", 3, "[]", "[]", now))
            runs, statements = count(lambda: c.worker.list("awaiting approval", "bench", 0, 100))
            self.assertEqual(len(runs["items"]), n)
            self.assertTrue(all(r["review_available"] for r in runs["items"]))
            self.assertEqual(statements, 3)
            pending, statements = count(lambda: c.approvals.list_pending(0, 20))
            self.assertEqual((pending["total"], len(pending["items"]), statements), (baseline + n, 20, 2))
            info, statements = count(lambda: asyncio.run(health(request)))
            self.assertEqual(info["pending_approvals"], baseline + n)
            self.assertLessEqual(statements, 6)
