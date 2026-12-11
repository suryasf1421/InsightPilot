"""`python -m insightpilot.seed --seed 42` generates fixtures; `--validate` checks them (SRS §15.2)."""
from __future__ import annotations

import argparse
import sys

from .config import PROJECT_ROOT


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate and validate InsightPilot fixtures")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--validate", action="store_true", help="validate existing fixtures only")
    ap.add_argument("--no-register", action="store_true", help="do not register docs/dataset in app.db")
    args = ap.parse_args(argv)
    # Generate into the configured data root (DATA_ROOT, else the project root) so
    # `seed` and the API always agree on where the corpus and sales.db live.
    try:
        from .config import get_settings

        root = get_settings().root
    except Exception:  # noqa: BLE001 - invalid .env must not block fixture generation
        root = PROJECT_ROOT
    from .fixtures.validate import data_card, validate_corpus, validate_sales

    if not args.validate:
        from .fixtures.generate import generate_all

        summary = generate_all(root, seed=args.seed)
        print(f"Generated: {summary}")
        (PROJECT_ROOT / "docs").mkdir(exist_ok=True)
        (PROJECT_ROOT / "docs" / "data_card.md").write_text(data_card(root), encoding="utf-8", newline="\n")
    errors = validate_corpus(root) + validate_sales(root)
    if errors:
        print("VALIDATION FAILED:")
        for e in errors:
            print(" -", e)
        return 1
    print("Validation passed: 60 documents (15 PDF/MD/HTML/TXT), anchors, hashes, sales counts and planted patterns.")
    if not args.validate and not args.no_register:
        try:
            from .services import build_context

            ctx = build_context()
            res = ctx.registry.register_manifest()
            ds = ctx.datasets.ensure_bundled()
            print(f"Registered corpus: {res}; bundled dataset {ds['dataset_id']}")
        except Exception as e:  # noqa: BLE001
            print(f"Registration skipped ({e}). Start the API; it registers the corpus and dataset on startup.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
