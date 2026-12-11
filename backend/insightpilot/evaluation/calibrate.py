"""Abstention-threshold calibration (SRS §5.3): `python -m insightpilot.evaluation.calibrate`.

Uses the separate calibration set (eval/calibration.jsonl, never the golden set). For thresholds 0.20..0.85 in 0.05
steps it predicts "answer" when the top retrieval score >= threshold, and picks the highest F1 among thresholds where
every negative (out-of-corpus) item abstains; ties go to the higher threshold. The result is stored in app.db meta
`calibration` (shown on the System page) and written to evaluations/calibration_<timestamp>.json. MIN_SCORE itself
is never edited automatically: set it in .env and restart, then freeze it before running the golden evaluation.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from decimal import Decimal

from ..persistence.db import utcnow


def thresholds() -> list[float]:
    out, t = [], Decimal("0.20")
    while t <= Decimal("0.85"):
        out.append(float(t))
        t += Decimal("0.05")
    return out


def score_items(ctx, items: list[dict]) -> list[dict]:
    rows = []
    for it in items:
        hits, info = ctx.search.search(it["question"], {}, ctx.settings.TOP_K)
        top = hits[0] if hits else None
        prefix = it.get("expected_doc_prefix")
        rows.append({"id": it["id"], "positive": bool(it["positive"]), "top_score": round(top.score, 4) if top else 0.0,
                     "top_doc": top.doc_id if top else None,
                     "doc_ok": (prefix is None or (top is not None and top.doc_id.startswith(prefix)))})
    return rows


def evaluate(rows: list[dict]) -> dict:
    table = []
    for t in thresholds():
        tp = sum(1 for r in rows if r["positive"] and r["top_score"] >= t and r["doc_ok"])
        fn = sum(1 for r in rows if r["positive"] and not (r["top_score"] >= t and r["doc_ok"]))
        fp = sum(1 for r in rows if not r["positive"] and r["top_score"] >= t)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        table.append({"threshold": round(t, 2), "tp": tp, "fp": fp, "fn": fn, "precision": round(prec, 3), "recall": round(rec, 3),
                      "f1": round(f1, 3), "all_negatives_abstain": fp == 0})
    ok = [r for r in table if r["all_negatives_abstain"] and r["tp"] > 0]
    best = max(ok, key=lambda r: (r["f1"], r["threshold"])) if ok else None
    return {"table": table, "chosen": best}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Calibrate the abstention threshold on eval/calibration.jsonl")
    ap.add_argument("--no-save", action="store_true", help="print only; do not store the result")
    args = ap.parse_args(argv)
    from ..services import build_context, startup

    ctx = build_context()
    startup(ctx)
    if ctx.search.active_generation() is None:
        print("No active index. Start the app and press Re-index changes first.")
        return 2
    items = [json.loads(line) for line in (ctx.settings.root / "eval" / "calibration.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = score_items(ctx, items)
    res = evaluate(rows)
    res.update(items=rows, date=utcnow(), embedding_fingerprint=ctx.embeddings.fingerprint(), offline=ctx.settings.offline,
               current_min_score=ctx.settings.MIN_SCORE)
    print(f"{'thr':>5} {'tp':>3} {'fp':>3} {'fn':>3} {'f1':>6}  negatives abstain")
    for r in res["table"]:
        print(f"{r['threshold']:>5.2f} {r['tp']:>3} {r['fp']:>3} {r['fn']:>3} {r['f1']:>6.3f}  {'yes' if r['all_negatives_abstain'] else 'no'}")
    if res["chosen"] is None:
        print("\nCALIBRATION FAILED: no threshold keeps every out-of-corpus item abstaining. Improve retrieval; do not edit golden labels.")
    else:
        print(f"\nRecommended MIN_SCORE={res['chosen']['threshold']:.2f} (F1 {res['chosen']['f1']:.3f}). "
              f"Set it in .env, restart the API, and freeze it before the golden evaluation.")
    if not args.no_save:
        ctx.db.set_meta("calibration", json.dumps({"threshold": res["chosen"]["threshold"] if res["chosen"] else None,
                                                   "f1": res["chosen"]["f1"] if res["chosen"] else None, "date": res["date"],
                                                   "embedding_fingerprint": res["embedding_fingerprint"], "offline": res["offline"]}))
        out = ctx.settings.evaluations_dir / f"calibration_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(res, indent=2), encoding="utf-8")
        print(f"Saved {out}")
    return 0 if res["chosen"] else 1


if __name__ == "__main__":
    sys.exit(main())
