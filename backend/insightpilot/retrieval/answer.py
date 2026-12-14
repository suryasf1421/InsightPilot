"""Grounded Ask service: rewrite -> retrieve -> threshold -> structured answer -> verify -> cite/abstain (FR-K05-K09)."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from ..llm import prompts
from ..llm.adapter import LLMError, LLMService
from ..observability.events import EventStore
from ..observability.redaction import detect_injection
from ..persistence.db import Database, dumps, new_id, utcnow
from .citations import chunk_meta, citation_dto, norm_ws
from .search import IndexUnavailable, SearchService

ABSTAIN_TEXT = "I don’t have that in the knowledge base."
NUM = re.compile(r"\d+(?:[.,]\d+)*%?")

# ---- fast path: conversational messages need neither the knowledge base nor the model
HELP_TEXT = ("I answer questions from the indexed knowledge base, with a citation for every claim. "
             "Try e.g. “How is net revenue defined?” or “What is the escalation deadline for a P1 incident?”.")
SMALLTALK: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(hi+|hello+|hey+|hiya|yo|howdy|greetings|good (morning|afternoon|evening|day))( there)?( insightpilot)?"),
     "Hello! " + HELP_TEXT),
    (re.compile(r"(thanks?|thank you|thx|ty|cheers|thanks a lot|thank you very much|much appreciated)( so much)?"),
     "You’re welcome. Ask another question whenever you like."),
    (re.compile(r"(bye|goodbye|see you|see ya|cya|good night)"), "Goodbye!"),
    (re.compile(r"(ok|okay|k|cool|great|nice|got it|alright|sure|perfect|awesome|fine|yes|no)"), "Okay. What would you like to know?"),
    (re.compile(r"(help|\?|what can you do|who are you|what are you|how does this work|how do i use this)"), HELP_TEXT),
    (re.compile(r"how are you( doing)?|how's it going|what's up|sup"), "All good, thanks. " + HELP_TEXT),
]
_PUNCT = re.compile(r"[\s!.,?;:…'’\"]+$|^[\s!.,;:…]+")


def smalltalk_reply(text: str) -> str | None:
    t = _PUNCT.sub("", text.strip().lower())
    t = re.sub(r"\s+", " ", t.replace("’", "'"))
    if not t and text.strip():
        t = "?"
    if len(t) > 40:
        return None
    for rx, reply in SMALLTALK:
        if rx.fullmatch(t):
            return reply
    return None


# ---- follow-up rewrite is one full model call; only pay for it when the question refers back to earlier turns
_REFERS_BACK = {"it", "its", "it's", "this", "that", "these", "those", "they", "them", "their", "theirs", "there", "he", "she", "his",
                "her", "him", "above", "previous", "earlier", "same", "also", "too", "else", "former", "latter", "one", "ones",
                "again", "more", "another", "other", "instead"}
_FOLLOW_START = ("and ", "or ", "but ", "so ", "then ", "what about", "how about", "and?", "why", "how come", "same ", "also ")


def needs_rewrite(question: str) -> bool:
    q = question.strip().lower()
    words = re.findall(r"[a-z0-9']+", q)
    if len(words) <= 4 or q.startswith(_FOLLOW_START):
        return True
    return any(w in _REFERS_BACK for w in words)


def _num(tok: str) -> Decimal | str:
    t = tok.rstrip("%").replace(",", "")
    try:
        return Decimal(t)
    except InvalidOperation:
        return t


def _norm_q(q: str) -> str:
    return re.sub(r"\s+", " ", q.strip().lower()).rstrip(" ?!.")


class AskError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, retryable: bool = False) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.retryable = code, message, status, retryable


def family(filename: str) -> str:
    stem = filename.rsplit(".", 1)[0]
    return re.sub(r"_v\d+(\.\d+)?$", "", stem)


@dataclass
class AskService:
    db: Database
    search: SearchService
    llm: LLMService
    events: EventStore
    min_score: float = 0.45
    swap_lock: object = None
    cache: object = None  # insightpilot.cache.Cache for repeated questions; None disables answer caching
    model_id: str = field(default="", repr=False)
    _tl: threading.local = field(default_factory=threading.local, repr=False, compare=False)

    def _answer_key(self, standalone: str, filters: dict | None, k: int, gen: int | None) -> str:
        raw = json.dumps({"q": _norm_q(standalone), "f": self.search.canonical_filters(filters), "k": k, "gen": gen, "hybrid": self.search.hybrid,
                          "model": self.model_id or getattr(getattr(self.llm, "provider", None), "model", ""),
                          "emb": self.search.embeddings.fingerprint(), "min": self.min_score}, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    # ---------------- sessions
    def create_session(self, title: str = "New session") -> dict:
        sid = new_id()
        now = utcnow()
        self.db.execute("INSERT INTO sessions(session_id,created_at,updated_at,title) VALUES (?,?,?,?)", (sid, now, now, title))
        return self.session_summary(sid)

    def session_summary(self, sid: str) -> dict:
        s = self.db.one("SELECT * FROM sessions WHERE session_id=?", (sid,))
        if not s:
            raise AskError("NOT_FOUND", "session not found", 404)
        s["turn_count"] = self.db.scalar("SELECT COUNT(*) FROM turns WHERE session_id=?", (sid,))
        return s

    def list_sessions(self, offset: int = 0, limit: int = 20) -> dict:
        total = self.db.scalar("SELECT COUNT(*) FROM sessions")
        rows = self.db.all("SELECT s.*, (SELECT COUNT(*) FROM turns t WHERE t.session_id=s.session_id) AS turn_count FROM sessions s "
                           "ORDER BY updated_at DESC, session_id DESC LIMIT ? OFFSET ?", (limit, offset))
        return {"items": rows, "total": total, "offset": offset, "limit": limit}

    def get_session(self, sid: str) -> dict:
        s = self.session_summary(sid)
        turns = self.db.all("SELECT * FROM turns WHERE session_id=? ORDER BY turn_no", (sid,))
        for t in turns:
            t["citations"] = json.loads(t.pop("citations_json"))
            t["stats"] = json.loads(t.pop("stats_json"))
        s["turns"] = turns
        return s

    # ---------------- ask
    def ask(self, question: str, session_id: str | None, filters: dict | None, k: int, request_id: str) -> dict:
        t0 = time.monotonic()
        question = (question or "").strip()
        if not 1 <= len(question) <= 2000:
            raise AskError("VALIDATION_ERROR", "question must be 1-2000 characters")
        if not 1 <= k <= 20:
            raise AskError("VALIDATION_ERROR", "k must be 1-20")
        if session_id is None:
            session_id = self.create_session(question[:60])["session_id"]
        else:
            self.session_summary(session_id)
        prior = self.db.one("SELECT * FROM turns WHERE session_id=? AND request_id=? AND role='assistant'", (session_id, request_id))
        if prior:
            return self._turn_response(session_id, prior)
        scope = request_id
        self.events.emit(scope, "ask", "ask", "question received", {"session_id": session_id, "filters": filters or {}, "k": k}, request_id=request_id)
        history = self.db.all("SELECT role, text FROM turns WHERE session_id=? AND COALESCE(json_extract(stats_json,'$.error'),'')='' "
                              "ORDER BY turn_no DESC LIMIT 6", (session_id,))[::-1]
        user_turn = self._persist_user_turn(session_id, question, request_id)
        timings: dict[str, int] = {}
        self._tl.ckey, self._tl.timings = None, timings
        reply = smalltalk_reply(question)
        if reply is not None:
            timings["total_ms"] = int((time.monotonic() - t0) * 1000)
            stats = {"retrieved_count": 0, "top_score": None, "elapsed_ms": timings["total_ms"], "usage": {}, "warnings": [], "abstained": False,
                     "reason": None, "standalone_query": question, "chunks": 0, "route": "smalltalk", "cache": "skip", "timings": timings}
            turn = self._persist_assistant(session_id, request_id, reply, [], stats)
            self.events.emit(scope, "answer", "ask", "small talk (no model, no retrieval)", {"route": "smalltalk"}, latency_ms=timings["total_ms"],
                             request_id=request_id)
            return self._turn_response(session_id, turn)
        warnings: list[str] = []
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "thinking_tokens": 0, "embedding_input_tokens": 0, "estimated": False}

        def add_usage(u: dict) -> None:
            for key in ("prompt_tokens", "completion_tokens", "thinking_tokens"):
                usage[key] += int(u.get(key) or 0)
            usage["estimated"] = usage["estimated"] or bool(u.get("estimated"))

        try:
            standalone = question
            history = [h for h in history if smalltalk_reply(h["text"]) is None and h["text"] not in (ABSTAIN_TEXT,)]
            if history and needs_rewrite(question):
                tr = time.monotonic()
                try:
                    r = self.llm.call("rewrite", prompts.REWRITE, prompts.data({"history": history, "follow_up": question}),
                                      context={"question": question, "history": history}, node="rewrite", scope_id=scope, correlation_id=request_id)
                    add_usage(r.usage)
                    standalone = r.parsed.query.strip() or question
                except LLMError as e:
                    if e.code in ("auth", "invalid_model", "quota"):
                        raise
                    warnings.append(f"Follow-up rewrite failed ({e.code}); used the original question.")
                timings["rewrite_ms"] = int((time.monotonic() - tr) * 1000)
            generation = self.search.active_generation()
            if generation is None:
                raise AskError("INDEX_EMPTY", "The knowledge base has no active index. Open Knowledge base and run Re-index changes.", 409)
            ckey = None
            if self.cache is not None:
                ckey = self._answer_key(standalone, filters, k, generation)
                tc = time.monotonic()
                cached = self.cache.get_json("answer", ckey)
                timings["cache_ms"] = int((time.monotonic() - tc) * 1000)
                if cached:
                    timings["total_ms"] = int((time.monotonic() - t0) * 1000)
                    stats = {**cached["stats"], "elapsed_ms": timings["total_ms"], "usage": usage, "warnings": warnings, "standalone_query": standalone,
                             "cache": "hit", "cache_backend": self.cache.backend, "route": "cache", "timings": timings}
                    turn = self._persist_assistant(session_id, request_id, cached["answer"], cached["citations"], stats)
                    self.events.emit(scope, "answer", "ask", f"answer cache hit ({self.cache.backend})", {"route": "cache"},
                                     latency_ms=timings["total_ms"], request_id=request_id)
                    return self._turn_response(session_id, turn)
            self._tl.ckey, self._tl.timings = ckey, timings
            emb_before = self.search.embeddings.stats.tokens + self.search.embeddings.stats.estimated_tokens
            te = time.monotonic()
            try:
                hits, info = self.search.search(standalone, filters, k, generation=generation)
            except IndexUnavailable as e:
                raise AskError("INDEX_MISSING", f"{e}. Open Knowledge base and run Re-index changes.", 409) from e
            emb_ms = int((time.monotonic() - te) * 1000)
            timings["retrieval_ms"] = emb_ms
            if getattr(self.search.embeddings, "last_query_cached", False):
                timings["embedding_cached"] = 1
            usage["embedding_input_tokens"] = self.search.embeddings.stats.tokens + self.search.embeddings.stats.estimated_tokens - emb_before
            self.events.emit(scope, "retrieve", "embedding_call", "RETRIEVAL_QUERY", {"model": self.search.embeddings.model}, latency_ms=emb_ms,
                             usage={"embedding_input_tokens": usage["embedding_input_tokens"]}, request_id=request_id)
            top = max((h.score for h in hits), default=None)
            self.events.emit(scope, "retrieve", "retrieval", f"{len(hits)} chunks, top {top}",
                             {"generation": info.get("generation"), "ids": [h.chunk_id for h in hits], "scores": [h.score for h in hits]}, request_id=request_id)
            if info.get("generation") is None:
                raise AskError("INDEX_EMPTY", "The knowledge base has no active index. Open Knowledge base and run Re-index changes.", 409)
            hits = self._prefer_versions(hits, filters or {}, standalone)
            qualified = [h for h in hits if h.score >= self.min_score]
            if not hits:
                return self._abstain(session_id, request_id, user_turn, "no_match", 0, top, t0, usage, warnings, standalone,
                                     "No document matched the question and filters." if info.get("filters") else "No document matched.")
            if not qualified:
                return self._abstain(session_id, request_id, user_turn, "low_score", len(hits), top, t0, usage, warnings, standalone,
                                     f"No document matched closely enough ({top:.2f} < {self.min_score:.2f}).")
            evidence = []
            rows = {}
            for h in qualified:
                row = chunk_meta(self.db, h.chunk_id, h.generation)
                if not row:
                    continue
                rows[h.chunk_id] = (row, h.score)
                flags = detect_injection(row["text"])
                if flags:
                    self.events.emit(scope, "answer", "injection_flag", f"chunk {h.chunk_id}", {"patterns": flags, "action": "treated as data"}, request_id=request_id)
                evidence.append({"chunk_id": h.chunk_id, "filename": row["meta"]["filename"], "section": row["section"], "page": row["page"] or None,
                                 "version": row["meta"]["version"], "effective_date": row["meta"].get("effective_date"), "score": h.score, "text": row["text"]})
            claims, reason = self._generate(question if not history else standalone, evidence, scope, request_id, add_usage, timings)
            if not claims:
                return self._abstain(session_id, request_id, user_turn, reason or "insufficient", len(hits), top, t0, usage, warnings, standalone,
                                     {"insufficient": "The indexed documents do not contain a supported answer.",
                                      "conflicting_evidence": "Sources conflict and the conflict could not be resolved."}.get(reason or "insufficient",
                                                                                                                               "No supported claims remained after verification."))
            markers: dict[str, int] = {}
            parts = []
            cites = []
            for c in claims:
                ms = []
                for cid in c["citations"]:
                    if cid not in markers:
                        markers[cid] = len(markers) + 1
                        q = next((q["exact_quote"] for q in c["quotes"] if q["chunk_id"] == cid), c["quotes"][0]["exact_quote"])
                        row, score = rows[cid]
                        cites.append(citation_dto(markers[cid], row, score, q))
                    ms.append(f"[{markers[cid]}]")
                parts.append(c["text"].rstrip() + " " + "".join(ms))
            answer = " ".join(parts)
            timings["total_ms"] = int((time.monotonic() - t0) * 1000)
            stats = {"retrieved_count": len(hits), "top_score": top, "elapsed_ms": timings["total_ms"], "usage": usage,
                     "warnings": warnings, "abstained": False, "reason": None, "standalone_query": standalone, "chunks": len(qualified),
                     "route": "rag", "cache": "miss" if ckey else "off", "timings": timings}
            self._store_answer(ckey, answer, cites, stats)
            turn = self._persist_assistant(session_id, request_id, answer, cites, stats)
            self.events.emit(scope, "answer", "ask", "answered", {"claims": len(claims), "citations": len(cites)}, request_id=request_id)
            return self._turn_response(session_id, turn)
        except LLMError as e:
            self._mark_error(user_turn, e.code)
            self.events.emit(scope, "ask", "error", f"provider error {e.code}", {"code": e.code}, request_id=request_id)
            raise
        except AskError:
            self._mark_error(user_turn, "index")
            raise

    def _store_answer(self, ckey: str | None, answer: str, cites: list, stats: dict) -> None:
        if not ckey or self.cache is None or stats.get("warnings"):
            return
        keep = {k: stats.get(k) for k in ("retrieved_count", "top_score", "abstained", "reason", "detail", "chunks")}
        self.cache.set_json("answer", ckey, {"answer": answer, "citations": cites, "stats": keep})

    def _generate(self, question: str, evidence: list[dict], scope: str, rid: str, add_usage,
                  timings: dict | None = None) -> tuple[list[dict], str | None]:
        timings = timings if timings is not None else {}
        tg = time.monotonic()
        by_id = {e["chunk_id"]: e for e in evidence}
        r = self.llm.call("answer", prompts.ANSWER, prompts.data({"question": question, "evidence": evidence}),
                          context={"question": question, "evidence": evidence}, node="answer", scope_id=scope, correlation_id=rid)
        add_usage(r.usage)
        out = r.parsed
        valid, invalid = self._check_claims([c.model_dump() for c in out.claims], by_id)
        if invalid and not valid:
            # one citation repair attempt
            try:
                r2 = self.llm.call("answer", prompts.ANSWER, prompts.data({"question": question, "evidence": evidence,
                                                                            "repair": "Previous claims had invalid citations or quotes not copied verbatim: "
                                                                            + "; ".join(i["why"] for i in invalid[:5])}),
                                   context={"question": question, "evidence": evidence}, node="answer_repair", scope_id=scope, correlation_id=rid,
                                   max_repairs=1)
                add_usage(r2.usage)
                valid, invalid = self._check_claims([c.model_dump() for c in r2.parsed.claims], by_id)
                out = r2.parsed
            except LLMError as e:
                if e.code in ("auth", "invalid_model", "quota"):
                    raise
        if invalid:
            self.events.emit(scope, "verify", "verification", f"{len(invalid)} claims discarded (citation/quote check)",
                             {"reasons": [i["why"] for i in invalid]}, request_id=rid)
        timings["generation_ms"] = int((time.monotonic() - tg) * 1000)
        tv = time.monotonic()
        if valid:
            payload = [{"index": i, "claim": c["text"], "quotes": [q["exact_quote"] for q in c["quotes"]],
                        "passages": [{"chunk_id": cid, "text": by_id[cid]["text"]} for cid in c["citations"]]} for i, c in enumerate(valid)]
            ctx = {"claims": [{"quotes": p["quotes"], "passages": p["passages"]} for p in payload]}
            v = self.llm.call("citation_check", prompts.CITATION_CHECK, prompts.data({"claims": payload}), context=ctx,
                              node="citation_check", scope_id=scope, correlation_id=rid)
            add_usage(v.usage)
            ok = {vd.index for vd in v.parsed.verdicts if vd.supported}
            dropped = [c for i, c in enumerate(valid) if i not in ok]
            valid = [c for i, c in enumerate(valid) if i in ok]
            self.events.emit(scope, "verify", "verification", f"{len(valid)} supported, {len(dropped)} unsupported", {"supported": len(valid)}, request_id=rid)
        timings["verify_ms"] = int((time.monotonic() - tv) * 1000)
        reason = None
        if not valid:
            ar = (out.abstain_reason or "").lower()
            reason = "conflicting_evidence" if "conflict" in ar else "insufficient"
        return valid, reason

    @staticmethod
    def _check_claims(claims: list[dict], by_id: dict) -> tuple[list[dict], list[dict]]:
        valid, invalid = [], []
        for c in claims:
            why = None
            if not c["citations"] or any(cid not in by_id for cid in c["citations"]):
                why = "citation id not in evidence"
            elif not c["quotes"]:
                why = "missing quote"
            else:
                for q in c["quotes"]:
                    if q["chunk_id"] not in by_id or q["chunk_id"] not in c["citations"]:
                        why = "quote chunk not cited"
                        break
                    if norm_ws(q["exact_quote"]).lower() not in norm_ws(by_id[q["chunk_id"]]["text"]).lower():
                        why = "quote not found verbatim"
                        break
            if not why:
                # whole-number match: "5" must not be accepted because a quote contains "15" or "2025"
                quoted = {_num(n) for q in c["quotes"] for n in NUM.findall(q["exact_quote"])}
                for n in NUM.findall(c["text"]):
                    if _num(n) not in quoted:
                        why = f"number {n} not supported by quote"
                        break
            (invalid if why else valid).append({**c, "why": why} if why else c)
        return valid, invalid

    def _prefer_versions(self, hits, filters: dict, question: str):
        if filters.get("version") or re.search(r"\bv\d|version\s*\d", question, re.I):
            return hits
        asof = re.search(r"\b(20\d\d-\d\d-\d\d)\b", question)
        out, fams = [], {}
        for h in hits:
            eff = h.meta.get("effective_date") or ""
            if asof and eff and eff > asof.group(1):
                continue
            f = family(h.meta["filename"])
            fams.setdefault(f, set()).add((eff, h.meta["version"]))
        for h in hits:
            eff = h.meta.get("effective_date") or ""
            if asof and eff and eff > asof.group(1):
                continue
            latest = max(fams[family(h.meta["filename"])])[0]
            if eff == latest:
                out.append(h)
        return out

    # ---------------- persistence helpers
    def _persist_user_turn(self, sid: str, text: str, rid: str) -> dict:
        with self.db.tx() as t:
            ex = t.one("SELECT * FROM turns WHERE session_id=? AND request_id=? AND role='user'", (sid, rid))
            if ex:
                return ex
            last = t.one("SELECT * FROM turns WHERE session_id=? ORDER BY turn_no DESC LIMIT 1", (sid,))
            if last and last["role"] == "user" and last["text"] == text and json.loads(last["stats_json"]).get("error"):
                t.execute("UPDATE turns SET request_id=?, stats_json='{}' WHERE session_id=? AND turn_no=?", (rid, sid, last["turn_no"]))
                return {**last, "request_id": rid}
            n = (last["turn_no"] if last else 0) + 1
            now = utcnow()
            t.execute("INSERT INTO turns(session_id,turn_no,role,text,created_at,request_id) VALUES (?,?,?,?,?,?)", (sid, n, "user", text, now, rid))
            t.execute("UPDATE sessions SET updated_at=?, title=CASE WHEN title='New session' THEN ? ELSE title END WHERE session_id=?", (now, text[:60], sid))
            return {"session_id": sid, "turn_no": n, "role": "user", "text": text, "created_at": now, "request_id": rid}

    def _mark_error(self, user_turn: dict, code: str) -> None:
        self.db.execute("UPDATE turns SET stats_json=? WHERE session_id=? AND turn_no=?", (dumps({"error": code}), user_turn["session_id"], user_turn["turn_no"]))

    def _persist_assistant(self, sid: str, rid: str, text: str, cites: list, stats: dict) -> dict:
        with self.db.tx() as t:
            n = (t.one("SELECT MAX(turn_no) AS n FROM turns WHERE session_id=?", (sid,))["n"] or 0) + 1
            now = utcnow()
            t.execute("INSERT INTO turns(session_id,turn_no,role,text,created_at,citations_json,stats_json,request_id) VALUES (?,?,?,?,?,?,?,?)",
                      (sid, n, "assistant", text, now, dumps(cites), dumps(stats), rid))
            t.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (now, sid))
        return self.db.one("SELECT * FROM turns WHERE session_id=? AND turn_no=?", (sid, n))  # type: ignore[return-value]

    def _abstain(self, sid, rid, user_turn, reason, retrieved, top, t0, usage, warnings, standalone, detail) -> dict:
        timings = getattr(self._tl, "timings", None) or {}
        timings["total_ms"] = int((time.monotonic() - t0) * 1000)
        ckey = getattr(self._tl, "ckey", None)
        stats = {"retrieved_count": retrieved, "top_score": top, "elapsed_ms": timings["total_ms"], "usage": usage,
                 "warnings": warnings, "abstained": True, "reason": reason, "detail": detail, "standalone_query": standalone, "chunks": 0,
                 "route": "rag", "cache": "miss" if ckey else "off", "timings": timings}
        self._store_answer(ckey, ABSTAIN_TEXT, [], stats)
        turn = self._persist_assistant(sid, rid, ABSTAIN_TEXT, [], stats)
        self.events.emit(rid, "answer", "ask", f"abstained: {reason}", {"reason": reason}, request_id=rid)
        return self._turn_response(sid, turn)

    @staticmethod
    def _turn_response(sid: str, turn: dict) -> dict:
        stats = json.loads(turn["stats_json"]) if isinstance(turn.get("stats_json"), str) else turn.get("stats", {})
        cites = json.loads(turn["citations_json"]) if isinstance(turn.get("citations_json"), str) else turn.get("citations", [])
        return {"session_id": sid, "turn_no": turn["turn_no"], "answer": turn["text"], "citations": cites,
                "abstained": stats.get("abstained", False), "reason": stats.get("reason"), "detail": stats.get("detail"),
                "retrieved_count": stats.get("retrieved_count", 0), "top_score": stats.get("top_score"), "elapsed_ms": stats.get("elapsed_ms"),
                "usage": stats.get("usage", {}), "warnings": stats.get("warnings", []), "created_at": turn["created_at"],
                "standalone_query": stats.get("standalone_query"), "route": stats.get("route"), "cache": stats.get("cache"),
                "timings": stats.get("timings", {})}
