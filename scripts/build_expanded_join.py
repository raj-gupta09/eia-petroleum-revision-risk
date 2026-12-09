#!/usr/bin/env python3
"""Build the expanded vintage join and analysis tables.

Run only after the three extraction stages have produced and validated:

- data/intermediate/wpsr_weekly_stocks_monthly_aligned.csv
- data/intermediate/psm_stocks_long.csv
- data/intermediate/psa_final_stocks_long.csv

Exact run order from the project root:

    python3 scripts/extract_wpsr_weekly_stocks.py --execute-network --delay-seconds 0.25
    python3 scripts/extract_psm_stocks.py --execute-network --delay-seconds 0.25
    python3 scripts/extract_psa_stocks.py --execute-network --delay-seconds 0.25
    python3 scripts/build_expanded_join.py

The common final sample ends Dec 2024.  Jan-Apr 2025 weekly/PSM rows
are retained in the joined file with final values blank and an explicit
unresolved-final flag.  Missing intermediate files stop the run before
any partial expanded join is written.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from eia_revision_risk.expanded import (  # noqa: E402
    COMMON_FINAL_END,
    FREEZE_MIN_CONTINUOUS_MONTHS,
    run_expanded_pipeline,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--weekly-path", type=Path,
        default=PROJECT_ROOT / "data" / "intermediate" / "wpsr_weekly_stocks_monthly_aligned.csv",
        help="Weekly monthly-aligned intermediate CSV.",
    )
    parser.add_argument(
        "--psm-path", type=Path,
        default=PROJECT_ROOT / "data" / "intermediate" / "psm_stocks_long.csv",
        help="PSM first-release intermediate CSV.",
    )
    parser.add_argument(
        "--psa-path", type=Path,
        default=PROJECT_ROOT / "data" / "intermediate" / "psa_final_stocks_long.csv",
        help="PSA final intermediate CSV.",
    )
    parser.add_argument(
        "--joined-output-path", type=Path,
        default=PROJECT_ROOT / "data" / "input" / "expanded_vintage_join.csv",
        help="Expanded joined CSV output path.",
    )
    parser.add_argument(
        "--tables-dir", type=Path,
        default=PROJECT_ROOT / "outputs" / "tables",
        help="Directory for expanded coverage and analysis tables.",
    )
    parser.add_argument(
        "--summary-path", type=Path,
        default=PROJECT_ROOT / "outputs" / "expanded_analysis_summary.json",
        help="Expanded pipeline summary JSON path.",
    )
    parser.add_argument("--common-sample-start", default="2011-08")
    parser.add_argument("--common-final-end", default=COMMON_FINAL_END)
    parser.add_argument(
        "--freeze-threshold", type=int, default=FREEZE_MIN_CONTINUOUS_MONTHS,
        help="Minimum longest continuous complete-chain months to retain a series.",
    )
    args = parser.parse_args()

    try:
        summary = run_expanded_pipeline(
            project_root=PROJECT_ROOT,
            weekly_path=args.weekly_path,
            psm_path=args.psm_path,
            psa_path=args.psa_path,
            joined_output_path=args.joined_output_path,
            tables_dir=args.tables_dir,
            summary_path=args.summary_path,
            common_sample_start=args.common_sample_start,
            common_final_end=args.common_final_end,
            freeze_threshold=args.freeze_threshold,
        )
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
