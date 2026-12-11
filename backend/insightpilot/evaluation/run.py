"""Command-line evaluation: `python -m insightpilot.evaluation.run --suite full --mode live`.

Runs the same EvalRunner the UI uses (isolated temporary data root; the operator's index and reports are untouched)
and writes evaluations/<id>/results.json and report.md. Offline mode is integration evidence only.
"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the InsightPilot golden evaluation")
    ap.add_argument("--suite", choices=["smoke", "full"], default="smoke")
    ap.add_argument("--mode", choices=["live", "offline"], default=None, help="default: offline if LLM_BACKEND=fake, else live")
    args = ap.parse_args(argv)
    from ..services import build_context, startup
    from .runner import EvalRunner

    ctx = build_context()
    startup(ctx)
    mode = args.mode or ("offline" if ctx.settings.offline else "live")
    res = EvalRunner(ctx).run(args.suite, mode)
    print(json.dumps(res["summary"], indent=2))
    print(f"\nWrote {ctx.settings.evaluations_dir / res['eval_id']}/results.json and report.md")
    fails = [f"{g}.{k}" for g in ("knowledge", "agent") for k, v in res["summary"].get(g, {}).items() if v.get("status") == "Fail"]
    fails += [f"guards.{k}" for k, v in res["summary"].get("guards", {}).items() if v.get("status") == "Fail"]
    print("FAILED: " + ", ".join(fails) if fails else "All targets passed.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
