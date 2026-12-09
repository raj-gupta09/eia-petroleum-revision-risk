#!/usr/bin/env python3
from pathlib import Path
import json
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from eia_revision_risk.signal_reliability import run
if __name__ == "__main__":
    project = Path(__file__).resolve().parents[1]
    print(json.dumps(run(project), indent=2, default=str))
