"""Dependency-injected application context (settings, storage, model, embeddings, services)."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

from .agent.approvals import ApprovalService
from .agent.graph import build_graph
from .agent.nodes import Runtime
from .agent.worker import AgentWorker
from .config import Settings, get_settings
from .datasets import DatasetService
from .ingestion.indexer import Indexer
from .ingestion.registry import Registry
from .llm.adapter import LLMError, LLMService
from .observability.events import EventStore
from .observability.langsmith import LangSmithTracer
from .observability.redaction import register_secrets
from .persistence.db import Database
from .cache import Cache
from .retrieval.answer import AskService
from .retrieval.embed import EmbeddingService
from .retrieval.search import SearchService, VectorStore
from .tools.dispatch import EvidenceStore


class UnavailableProvider:
    """Placeholder when the Gemini key is missing: every call is a typed, non-retryable error."""

    name = "gemini"

    def __init__(self, model: str, err: LLMError) -> None:
        self.model, self.err = model, err

    def generate(self, *a, **k):
        raise self.err

    def count_tokens(self, *a, **k):
        return None


class UnavailableEmbedder:
    offline = False

    def __init__(self, model: str, dim: int, err: LLMError) -> None:
        self.model, self.dim, self.err = model, dim, err

    def embed(self, *a, **k):
        raise self.err


@dataclass
class AppContext:
    settings: Settings
    db: Database
    events: EventStore
    llm: LLMService
    embeddings: EmbeddingService
    store: VectorStore
    search: SearchService
    registry: Registry
    indexer: Indexer
    ask: AskService
    datasets: DatasetService
    approvals: ApprovalService
    worker: AgentWorker
    runtime: Runtime
    tracer: LangSmithTracer
    eval_lock: threading.Lock = field(default_factory=threading.Lock)
    started_at: float = 0.0


def build_providers(settings: Settings):
    if settings.LLM_BACKEND == "fake":
        from .llm.fake import FakeEmbedder, FakeProvider

        return FakeProvider(), FakeEmbedder(dim=settings.EMBEDDING_DIM)
    from .llm.gemini import GeminiEmbedder, GeminiProvider

    try:
        prov = GeminiProvider(settings.GEMINI_API_KEY, settings.GEMINI_MODEL, settings.GEMINI_TEMPERATURE, settings.GEMINI_TIMEOUT_SECONDS,
                              force_ipv4=settings.GEMINI_FORCE_IPV4)
    except LLMError as e:
        prov = UnavailableProvider(settings.GEMINI_MODEL, e)
    try:
        emb = GeminiEmbedder(settings.GEMINI_API_KEY, settings.EMBEDDING_MODEL, settings.EMBEDDING_DIM, settings.GEMINI_TIMEOUT_SECONDS,
                             force_ipv4=settings.GEMINI_FORCE_IPV4)
    except LLMError as e:
        emb = UnavailableEmbedder(settings.EMBEDDING_MODEL, settings.EMBEDDING_DIM, e)
    return prov, emb


def build_context(settings: Settings | None = None, providers=None) -> AppContext:
    import time

    s = settings or get_settings()
    hmac_key = s.hmac_key_bytes()  # fail closed
    register_secrets([s.GEMINI_API_KEY, s.LANGSMITH_API_KEY, s.APPROVAL_HMAC_KEY])
    s.state_dir.mkdir(parents=True, exist_ok=True)
    s.reports_dir.mkdir(parents=True, exist_ok=True)
    db = Database(s.state_dir / "app.db")
    tracer = LangSmithTracer(s)
    events = EventStore(db, s.traces_dir, secrets=[s.GEMINI_API_KEY, s.LANGSMITH_API_KEY, s.APPROVAL_HMAC_KEY], langsmith=tracer)
    sem = threading.BoundedSemaphore(s.GEMINI_MAX_CONCURRENCY)
    prov, emb = providers or build_providers(s)

    def on_llm_event(scope_id, node, etype, detail, payload, latency, usage, call_id):
        events.emit(scope_id, node, etype, detail, payload, latency_ms=latency, usage=usage, call_id=call_id)
        tracer.span(f"{node}:{payload.get('operation')}", "llm", {"operation": payload.get("operation"), "scope": scope_id},
                    {"usage": usage, "latency_ms": latency}, error=payload.get("error"), extra={"metadata": {"model": payload.get("model"), "local_scope": scope_id}})

    llm = LLMService(prov, sem, timeout=s.GEMINI_TIMEOUT_SECONDS, max_output_tokens=s.GEMINI_MAX_OUTPUT_TOKENS, on_event=on_llm_event)
    cache = Cache(s.REDIS_URL.strip(), prefix=f"insightpilot:{'offline' if s.offline else 'live'}", answer_ttl=s.ANSWER_CACHE_TTL_SECONDS)
    embeddings = EmbeddingService(emb, db, sem, batch_size=s.EMBEDDING_BATCH_SIZE, cache=cache)
    store = VectorStore(s.chroma_dir)
    search = SearchService(db, store, embeddings)
    registry = Registry(db, s.root)
    indexer = Indexer(db, s.root, store, embeddings, events)
    ask = AskService(db, search, llm, events, min_score=s.MIN_SCORE, swap_lock=indexer.swap_lock,
                     cache=cache if s.ANSWER_CACHE_TTL_SECONDS > 0 else None)
    datasets = DatasetService(db, s.root, s.state_dir, llm=llm, events=events)
    approvals = ApprovalService(db, events, s.reports_dir, hmac_key)
    rt = Runtime(settings=s, db=db, llm=llm, search=search, datasets=datasets, events=events, evidence=EvidenceStore(s.state_dir / "evidence"),
                 approvals=approvals)
    graph, _saver = build_graph(rt, s.state_dir / "checkpoints.db")
    worker = AgentWorker(db, rt, graph, s)
    approvals.worker = worker
    ctx = AppContext(settings=s, db=db, events=events, llm=llm, embeddings=embeddings, store=store, search=search, registry=registry, indexer=indexer,
                     ask=ask, datasets=datasets, approvals=approvals, worker=worker, runtime=rt, tracer=tracer, started_at=time.time())
    return ctx


def startup(ctx: AppContext) -> dict:
    """Migrate (done in Database), verify paths, register fixtures, recover interrupted runs, reconcile writes, verify index."""
    out: dict = {}
    if (ctx.settings.corpus_dir / "manifest.json").exists() and not ctx.db.scalar("SELECT COUNT(*) FROM documents"):
        out["corpus"] = ctx.registry.register_manifest()
    try:
        out["dataset"] = ctx.datasets.ensure_bundled()["dataset_id"]
    except Exception as e:  # noqa: BLE001
        out["dataset_error"] = str(e)
    out["interrupted_runs"] = ctx.worker.recover_startup()
    out["reconciled_writes"] = ctx.approvals.reconcile_startup()
    ctx.db.execute("UPDATE jobs SET status='failed', error='interrupted by restart' WHERE status IN ('queued','running')")
    out["index_status"] = ctx.indexer.verify_startup()
    return out


def source_tree_sha(root: Path | None = None) -> str:
    import hashlib

    from .config import PROJECT_ROOT

    root = PROJECT_ROOT

    h = hashlib.sha256()
    for p in sorted((root / "insightpilot").rglob("*.py")) + sorted((root / "ui").rglob("*.py")) + [root / "app.py"]:
        if p.exists() and "__pycache__" not in p.parts:
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()
