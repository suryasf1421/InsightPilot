"""Deterministic Markdown report renderer + numeric claim verification (FR-A05, §8.2)."""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

NUM_RE = re.compile(r"(?<![\w.])(?:[-+−]\$?|\$[-+−]?)?\d[\d,]*(?:\.\d+)?\s?[MK%]?(?![\w])")
SKIP_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{4}-Q\d\b|\bQ\d\b|\b\d{4}-\d{2}\b|\bv\d+(\.\d+)?\b|\bP\d\b|\b[SCD]\d+\b")


def md_escape_cell(v) -> str:
    from ..observability.redaction import detect_injection

    s = "—" if v is None else str(v)
    if isinstance(v, str) and detect_injection(v):
        s = "[withheld: instruction-like text flagged]"
    return s.replace("|", "\\|").replace("\n", " ").replace("<", "&lt;").replace(">", "&gt;")


def md_text(s: str) -> str:
    return str(s).replace("<", "&lt;").replace(">", "&gt;")


def parse_number(tok: str) -> Decimal | None:
    t = tok.strip().replace("−", "-").replace("$", "").replace(",", "").replace(" ", "")
    mult = Decimal(1)
    if t.endswith("M"):
        mult, t = Decimal(1_000_000), t[:-1]
    elif t.endswith("K"):
        mult, t = Decimal(1000), t[:-1]
    t = t.rstrip("%")
    try:
        return Decimal(t) * mult
    except InvalidOperation:
        return None


def evidence_numbers(ev: dict) -> list[Decimal]:
    out: list[Decimal] = []
    p = ev.get("payload") or {}
    if ev["tool"] == "calculate":
        for x in [p.get("value"), *p.get("operands", [])]:
            if x is not None:
                out.append(Decimal(str(x)))
    for row in p.get("rows", []) or []:
        for v in row:
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append(Decimal(str(v)))
            elif isinstance(v, str):
                try:
                    out.append(Decimal(v))
                except InvalidOperation:
                    pass
    for ch in p.get("chunks", []) or []:
        for tok in NUM_RE.findall(SKIP_RE.sub(" ", ch.get("text", ""))):
            n = parse_number(tok)
            if n is not None:
                out.append(n)
    return out


def operand_in_evidence(op: Decimal, pool: list[Decimal]) -> bool:
    """True if `op` equals some evidence value rounded to op's own precision (e.g. 12.3 matches 12.345678, 4120000 does not
    match 4123456.78). Used to stop calculate() from "verifying" numbers that never came from observed data."""
    exp = op.as_tuple().exponent
    if not isinstance(exp, int):
        return False
    q = Decimal(1).scaleb(exp)
    with localcontext() as ctx:
        ctx.prec = 60
        for v in pool:
            try:
                if v.quantize(q, rounding=ROUND_HALF_UP) == op:
                    return True
            except InvalidOperation:
                continue
    return False


def render_cell(ref: str, row: int, column: str, evidence: dict) -> str | None:
    """Resolve a model-selected cell. The model never supplies the displayed label or value."""
    ev = evidence.get(ref)
    if not ev or ev["tool"] not in ("run_sql_readonly", "pandas_query"):
        return None
    payload = ev["payload"]
    columns, rows = payload["columns"], payload["rows"]
    if not 0 <= row < min(len(rows), 30) or columns.count(column) != 1:
        return None
    values = rows[row]
    if len(values) != len(columns):
        return None
    value = values[columns.index(column)]
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not Decimal(str(value)).is_finite():
        return None
    # Include row identity even for tables with numeric-only keys.
    keys = [f"{md_escape_cell(k)} = {md_escape_cell(v)}" for k, v in zip(columns, values) if isinstance(v, str)]
    label = ", ".join([f"row {row + 1}", *keys])
    return f"{md_escape_cell(column)} = {value} ({label})."


def _scoped_numbers(text: str, ev: dict) -> list[Decimal]:
    """Restrict legacy prose to dimensions explicitly named in the sentence."""
    p = ev["payload"]
    rows = p.get("rows", [])
    if not rows:
        return evidence_numbers(ev)
    for i in range(len(p.get("columns", []))):
        labels = {row[i] for row in rows if isinstance(row[i], str) and row[i].strip() and not row[i].isnumeric()}
        mentioned = {v for v in labels if re.search(r"(?<!\w)" + re.escape(v) + r"(?!\w)", text, re.I)}
        if mentioned:
            rows = [r for r in rows if r[i] in mentioned]
    return evidence_numbers({**ev, "payload": {**p, "rows": rows}})


def verify_sentence(text: str, refs: list[str], evidence_by_ref: dict[str, dict]) -> tuple[bool, str]:
    """Match signed values, allowing only explicit display rounding."""
    if not refs or any(r not in evidence_by_ref for r in refs):
        return False, "unknown evidence ref"
    pool = [v for r in refs for v in _scoped_numbers(text, evidence_by_ref[r]) if v.is_finite()]
    for tok in NUM_RE.findall(SKIP_RE.sub(" ", text)):
        n = parse_number(tok)
        if n is None:
            return False, "invalid number"
        unit = tok.strip()[-1]
        scale = {"M": 1000000, "K": 1000}.get(unit, 1)
        digits = len(tok.split(".")[1].rstrip(" MK%")) if "." in tok else 0
        tolerance = Decimal(scale).scaleb(-digits) / 2 if scale > 1 or digits or unit == "%" else Decimal(0)
        if not any(v == n or (v * n > 0 and abs(n - v) <= tolerance) for v in pool):
            return False, f"number {tok.strip()} not found in evidence {refs}"
    return True, ""


def fmt_ms(ms: int | None) -> str:
    return "—" if ms is None else f"{ms / 1000:.1f} s"


def render_report(*, run: dict, title: str, answer_sentences: list[dict], evidence: list[dict], assumptions: list[str], timeline: list[dict],
                  usage: dict, partial: bool, stop_reason: str | None, incomplete: list[str], warnings: list[str], model: str, dataset_name: str,
                  generated_at: str, period: str) -> bytes:
    L: list[str] = []
    L.append(f"# {md_text(title)}")
    L.append("")
    L.append(f"- **Run:** `{run['run_id']}`")
    L.append(f"- **Objective:** {md_text(run['objective'])}")
    L.append(f"- **Dataset:** {md_text(dataset_name)} (sha256 `{run['dataset_hash']}`)")
    L.append(f"- **Period:** {md_text(period)}")
    L.append(f"- **Model:** {md_text(model)}")
    L.append(f"- **Report type:** {'partial' if partial else 'final'}")
    L.append(f"- **Stop reason:** {stop_reason or '—'}")
    L.append(f"- **Date:** {generated_at}")
    L.append("")
    if partial:
        L.append(f"> **PARTIAL REPORT — incomplete.** Original stop reason: `{stop_reason}`. Only verified evidence collected before the stop is included.")
        L.append("")
        L.append("**Incomplete work:**")
        L.append("")
        for i in incomplete or ["Remaining planned steps were not executed."]:
            L.append(f"- {md_text(i)}")
        L.append("")
    sql_ev = [e for e in evidence if e["tool"] in ("run_sql_readonly", "pandas_query")]
    calc_ev = [e for e in evidence if e["tool"] == "calculate"]
    doc_ev = [e for e in evidence if e["tool"] == "retrieve_docs"]
    L.append("## Answer")
    L.append("")
    if answer_sentences:
        for s in answer_sentences:
            L.append(f"{md_text(s['text'])} " + " ".join(f"[{r}]" for r in s["refs"]))
            L.append("")
    else:
        L.append("No verified answer could be produced from the evidence collected." if partial else "See supporting numbers below.")
        L.append("")
    L.append("## Supporting numbers")
    L.append("")
    if not sql_ev and not calc_ev:
        L.append("No numeric evidence.")
        L.append("")
    for e in sql_ev:
        p = e["payload"]
        L.append(f"**[{e['ref']}]** {md_text(e.get('goal', ''))} — {p.get('returned_count', len(p.get('rows', [])))} rows"
                 + (" (truncated)" if p.get("truncated") else "") + f", evidence `{e['evidence_id']}`")
        L.append("")
        cols = p.get("columns", [])
        rows = p.get("rows", [])[:50]
        if cols:
            L.append("| " + " | ".join(md_escape_cell(c) for c in cols) + " |")
            L.append("|" + "|".join("---" for _ in cols) + "|")
            for r in rows:
                L.append("| " + " | ".join(md_escape_cell(v) for v in r) + " |")
            if len(p.get("rows", [])) > 50:
                L.append(f"| … {len(p['rows']) - 50} more rows in evidence `{e['evidence_id']}` |" + " |" * (len(cols) - 1))
        L.append("")
    if calc_ev:
        L.append("| Ref | Calculation | Operands | Result | Unit |")
        L.append("|---|---|---|---|---|")
        for e in calc_ev:
            p = e["payload"]
            val = "undefined (" + (p.get("reason") or "") + ")" if p.get("value") is None else f"{Decimal(p['value']):.4f}"
            L.append(f"| [{e['ref']}] | {md_escape_cell(p.get('label') or p['op'])}: {md_escape_cell(p['formula'])} | {md_escape_cell(', '.join(p['operands']))} | {val} | {p['unit']} |")
        L.append("")
    L.append("## Exact queries")
    L.append("")
    if not sql_ev:
        L.append("No queries executed.")
        L.append("")
    for e in sql_ev:
        p = e["payload"]
        L.append(f"**[{e['ref']}]** query ID `{e['call_id']}` · {p.get('returned_count', 0)} rows · truncated: {'yes' if p.get('truncated') else 'no'}")
        L.append("")
        L.append("```sql")
        L.append(p.get("exact_sql", "").replace("```", "` ` `"))
        L.append("```")
        L.append("")
        L.append(f"Bound parameters: `{p.get('params', [])}`")
        if e["tool"] == "pandas_query":
            L.append("")
            L.append("Pandas operations: " + "; ".join(md_text(x) for x in p.get("operation_log", [])))
        L.append("")
    for e in calc_ev:
        p = e["payload"]
        L.append(f"**[{e['ref']}]** calculate `{p['op']}` — formula `{p['formula']}`, operands {p['operands']}, query ID `{e['call_id']}`")
        L.append("")
    L.append("## Assumptions")
    L.append("")
    for i, a in enumerate(assumptions, 1):
        L.append(f"{i}. {md_text(a)}")
    L.append("")
    L.append("## Sources")
    L.append("")
    if not doc_ev:
        L.append("No knowledge-base sources were retrieved.")
    n = 0
    seen = set()
    for e in doc_ev:
        for ch in e["payload"].get("chunks", [])[:3]:
            if ch["chunk_id"] in seen:
                continue
            seen.add(ch["chunk_id"])
            n += 1
            page = f" p.{ch['page']}" if ch.get("page") else ""
            L.append(f"- **[{e['ref']}.{n}]** `{ch['doc_id']}` — {md_text(ch['filename'])} §{md_text(ch['section'])}{page}, version {md_text(ch['version'])}, "
                     f"score {ch['score']:.2f}, chunk `{ch['chunk_id']}` (generation {ch['generation']}), sha256 `{(ch.get('source_hash') or '')[:16]}`")
    L.append("")
    L.append("## Trace")
    L.append("")
    L.append("| # | Node | Tool | Call ID | Outcome | Duration |")
    L.append("|---|---|---|---|---|---|")
    for i, t in enumerate(timeline, 1):
        L.append(f"| {i} | {md_escape_cell(t.get('node'))} | {md_escape_cell(t.get('tool_label'))} | {md_escape_cell(t.get('call_id') or '—')} | "
                 f"{md_escape_cell(t.get('status'))}: {md_escape_cell(t.get('summary'))} | {fmt_ms(t.get('duration_ms'))} |")
    L.append("")
    if warnings:
        L.append("Warnings and guard events:")
        L.append("")
        for w in warnings:
            L.append(f"- {md_text(w)}")
        L.append("")
    L.append(f"Full redacted trace: `/api/runs/{run['run_id']}/trace?format=jsonl`")
    L.append("")
    L.append("## Token usage")
    L.append("")
    L.append("| Metric | Tokens |")
    L.append("|---|---:|")
    for k, label in (("prompt_tokens", "Prompt (actual)"), ("completion_tokens", "Completion (actual)"), ("thinking_tokens", "Thinking (actual)"),
                     ("embedding_input_tokens", "Embedding input"), ("estimated_tokens", "Estimated / reserved-charged"),
                     ("total_accounted", "Total accounted"), ("budget", "Budget")):
        L.append(f"| {label} | {int(usage.get(k) or 0):,} |")
    L.append(f"| Generation attempts | {usage.get('model_calls', 0)} |")
    L.append("")
    text = "\n".join(L).rstrip() + "\n"
    return text.encode("utf-8")
