#!/usr/bin/env python3
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from eia_revision_risk.pipeline import run_build

if __name__ == "__main__":
    report = run_build(PROJECT_ROOT)
    print(report["analysis_status"])
    print(f"standardized_rows={report['standardized_rows']}")
    print(f"revision_records={report['revision_records']}")
