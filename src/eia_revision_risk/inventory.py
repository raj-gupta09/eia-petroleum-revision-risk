from __future__ import annotations

from pathlib import Path

from .io_utils import parse_month, read_csv_rows

EXPECTED_INPUTS = {
    "weekly_crude_stocks.csv": {"expected_rows": 793, "source_location": "Mac repo data/processed", "purpose": "Weekly first-release crude stocks"},
    "monthly_crude_stocks.csv": {"expected_rows": 165, "source_location": "Mac repo data/processed", "purpose": "PSM first-release crude stocks"},
    "final_crude_stocks.csv": {"expected_rows": 165, "source_location": "Mac repo data/processed", "purpose": "Final crude stocks"},
    "vintage_join.csv": {"expected_rows": 165, "source_location": "Mac repo data/processed", "purpose": "Crude vintage join and revision columns"},
    "defect_catalogue.csv": {"expected_rows": 12, "source_location": "Mac repo outputs", "purpose": "Full defect catalogue"},
    "block5_stats.csv": {"expected_rows": 9, "source_location": "Mac repo outputs", "purpose": "Crude revision summary statistics"},
    "expanded_vintage_join.csv": {"expected_rows": "", "source_location": "To be built from public EIA archives", "purpose": "Standardized product/PADD vintage join"},
}


def inventory_inputs(input_dir: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for filename, meta in EXPECTED_INPUTS.items():
        path = input_dir / filename
        record: dict[str, object] = {
            "filename": filename,
            "present_in_workspace": path.exists(),
            "expected_rows": meta["expected_rows"],
            "actual_rows": "",
            "columns": "",
            "first_data_month": "",
            "last_data_month": "",
            "source_location": meta["source_location"],
            "purpose": meta["purpose"],
            "status": "missing" if not path.exists() else "present",
        }
        if path.exists():
            data = read_csv_rows(path)
            record["actual_rows"] = len(data)
            record["columns"] = ";".join(data[0].keys()) if data else ""
            months = []
            for row in data:
                for key in ("data_month", "month", "week_ending", "date"):
                    parsed = parse_month(row.get(key))
                    if parsed:
                        months.append(parsed)
                        break
            if months:
                record["first_data_month"] = min(months).strftime("%Y-%m")
                record["last_data_month"] = max(months).strftime("%Y-%m")
            if meta["expected_rows"] != "" and len(data) != meta["expected_rows"]:
                record["status"] = "present_row_count_mismatch"
        rows.append(record)
    return rows
