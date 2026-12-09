#!/usr/bin/env python3
"""Extract PSA Volume 2 final stock tables for Aug 2011-Dec 2024 data.

Annual volumes 2011-2024, Table 13 (commercial crude) and Table 34
(product stocks) PDFs. Index CSV links are self-extracting .exe
archives and are never downloaded or executed. Jan-Apr 2025 final
basis is unresolved, so end months after Dec 2024 are rejected.
Network retrieval is opt-in; without --execute-network the command
only uses files already in the local cache. PDF text conversion needs
poppler's pdftotext on PATH.

Full run:
    python3 scripts/extract_psa_stocks.py --execute-network --delay-seconds 0.25
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from eia_revision_risk.psa_stocks import LAST_DATA_MONTH, run_extraction  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-month", default="2011-08",
                        help="First data month, YYYY-MM.")
    parser.add_argument("--end-month", default=LAST_DATA_MONTH,
                        help="Last data month, YYYY-MM (final basis after Dec 2024 unresolved).")
    parser.add_argument("--cache-dir", type=Path, default=PROJECT_ROOT / "data" / "raw" / "psa")
    parser.add_argument("--execute-network", action="store_true",
                        help="Fetch missing public EIA archive pages/PDFs and cache them.")
    parser.add_argument("--refresh", action="store_true",
                        help="Refetch cached EIA archive pages/PDFs.")
    parser.add_argument("--delay-seconds", type=float, default=0.25,
                        help="Delay after each network fetch.")
    parser.add_argument("--limit", type=int, default=None,
                        help="Only process the first N enumerated volumes (smoke tests).")
    args = parser.parse_args()

    if args.refresh and not args.execute_network:
        parser.error("--refresh requires --execute-network")

    summary = run_extraction(
        project_root=PROJECT_ROOT,
        start_month=args.start_month,
        end_month=args.end_month,
        cache_dir=args.cache_dir,
        execute_network=args.execute_network,
        refresh=args.refresh,
        delay_seconds=args.delay_seconds,
        limit=args.limit,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
