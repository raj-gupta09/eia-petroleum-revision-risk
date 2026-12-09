#!/usr/bin/env python3
"""Extract first-release PSM stock tables for Aug 2011-Apr 2025 data.

Issues are enumerated deterministically (issue month = data month + 2,
so Oct 2011 through Jun 2025). Network retrieval is opt-in. Without
--execute-network the command only uses files already in the local
cache, which makes accidental bulk retrieval impossible.

Full run:
    python3 scripts/extract_psm_stocks.py --execute-network --delay-seconds 0.25
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from eia_revision_risk.psm_stocks import LAST_DATA_MONTH, run_extraction  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-month", default="2011-08",
                        help="First data month, YYYY-MM.")
    parser.add_argument("--end-month", default=LAST_DATA_MONTH,
                        help="Last data month, YYYY-MM (PSM archive ends Apr 2025).")
    parser.add_argument("--cache-dir", type=Path, default=PROJECT_ROOT / "data" / "raw" / "psm")
    parser.add_argument("--execute-network", action="store_true",
                        help="Fetch missing public EIA archive pages/CSVs and cache them.")
    parser.add_argument("--refresh", action="store_true",
                        help="Refetch cached EIA archive pages/CSVs.")
    parser.add_argument("--delay-seconds", type=float, default=0.25,
                        help="Delay after each network fetch.")
    parser.add_argument("--limit", type=int, default=None,
                        help="Only process the first N enumerated issues (smoke tests).")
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
