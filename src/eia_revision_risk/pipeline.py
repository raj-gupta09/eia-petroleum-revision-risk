from __future__ import annotations

import json
from pathlib import Path

from .analysis import all_revision_records, disruption_table, headline_table, seasonality_table, sensitivity_table
from .config import load_disruption_windows, load_series_scope
from .figures import anchor_mean_abs_chart, revision_time_series, seasonality_chart
from .inventory import inventory_inputs
from .io_utils import read_csv_rows, write_csv_rows
from .vintage import normalize_existing_vintage_join, normalize_expanded_rows, validate_standard_rows


def feasibility_rows(scope_rows, inventory_rows):
    present = {row["filename"]: row["present_in_workspace"] for row in inventory_rows}
    output = []
    for row in scope_rows:
        is_crude_us = row["series_id"] == "crude_commercial_stocks_us"
        if is_crude_us and present.get("vintage_join.csv"):
            status = "row_level_input_present"
            blocker = ""
            next_step = "Use validated crude results as the anchor while building expanded product and PADD extracts."
        elif is_crude_us:
            status = "verified_anchor_only"
            blocker = "Six Paper 1 CSVs are not in this workspace; manuscript summary statistics are available."
            next_step = "Copy vintage_join.csv from the Mac repo into data/input for row-level crude analysis."
        elif present.get("expanded_vintage_join.csv"):
            status = "input_present_needs_validation"
            blocker = ""
            next_step = "Validate complete-chain coverage against the 120-month freeze rule."
        else:
            status = "blocked_missing_source_extract"
            blocker = "No standardized weekly/PSM/final extract for this series is in the workspace."
            next_step = "Build the extract from public EIA WPSR, PSM, and PSA/final archives, then add it to expanded_vintage_join.csv."
        output.append({**row, "build_status": status, "blocker": blocker, "next_step": next_step})
    return output


def run_build(project_root: Path) -> dict[str, object]:
    input_dir = project_root / "data" / "input"
    tables_dir = project_root / "outputs" / "tables"
    figures_dir = project_root / "outputs" / "figures"
    tables_dir.mkdir(parents=True, exist_ok=True)
    figures_dir.mkdir(parents=True, exist_ok=True)

    inventory = inventory_inputs(input_dir)
    write_csv_rows(tables_dir / "input_inventory.csv", inventory)

    scope = load_series_scope(project_root / "config" / "series_scope.csv")
    feasibility = feasibility_rows(scope, inventory)
    write_csv_rows(tables_dir / "feasibility_matrix.csv", feasibility)

    anchor = read_csv_rows(project_root / "data" / "verified_anchor" / "verified_crude_anchor_stats.csv")
    write_csv_rows(tables_dir / "verified_crude_anchor_stats.csv", anchor)
    defects = read_csv_rows(project_root / "data" / "verified_anchor" / "verified_defect_catalogue_condensed.csv")
    write_csv_rows(tables_dir / "verified_defect_catalogue_condensed.csv", defects)
    figure_outputs = anchor_mean_abs_chart(anchor, figures_dir / "verified_crude_anchor_mean_abs_revision")

    standardized_rows = []
    source_used = ""
    expanded_path = input_dir / "expanded_vintage_join.csv"
    vintage_path = input_dir / "vintage_join.csv"
    if expanded_path.exists():
        standardized_rows = normalize_expanded_rows(read_csv_rows(expanded_path))
        source_used = "data/input/expanded_vintage_join.csv"
    elif vintage_path.exists():
        standardized_rows = normalize_existing_vintage_join(read_csv_rows(vintage_path))
        source_used = "data/input/vintage_join.csv"

    validation_issues = validate_standard_rows(standardized_rows) if standardized_rows else []
    if standardized_rows:
        write_csv_rows(tables_dir / "standardized_vintage_join.csv", standardized_rows)
        analysis_rows = standardized_rows
        if source_used.endswith("expanded_vintage_join.csv"):
            # Expanded headline analysis uses only freeze-retained series
            # in the common final sample.  Jan-Apr 2025 weekly/PSM-only
            # rows stay in the joined file and expanded sensitivity
            # extension, not in common-sample tables.
            analysis_rows = [
                row for row in standardized_rows
                if row.get("freeze_retained") is True
                and row.get("common_final_sample") is True
            ]
        records = all_revision_records(analysis_rows)
        headline = headline_table(records)
        seasonality = seasonality_table(records)
        disruptions = disruption_table(records, load_disruption_windows(project_root / "config" / "disruption_windows.csv"))
        sensitivity = sensitivity_table(records)
        write_csv_rows(tables_dir / "headline_revision_metrics.csv", headline)
        write_csv_rows(tables_dir / "seasonality_metrics.csv", seasonality)
        write_csv_rows(tables_dir / "disruption_metrics.csv", disruptions)
        write_csv_rows(tables_dir / "sensitivity_metrics.csv", sensitivity)
        figure_outputs.extend(revision_time_series(records, figures_dir / "revision_time_series"))
        figure_outputs.extend(seasonality_chart(seasonality, figures_dir / "seasonality_mape"))
        analysis_status = "row_level_analysis_completed"
    else:
        records = []
        headline = []
        analysis_status = "blocked_no_row_level_vintage_input_in_workspace"

    write_csv_rows(tables_dir / "validation_issues.csv", validation_issues,
                   fieldnames=["severity", "row", "issue", "key"])
    status_rows = [{
        "analysis_status": analysis_status,
        "source_used": source_used,
        "standardized_rows": len(standardized_rows),
        "revision_records": len(records),
        "headline_metric_rows": len(headline),
        "validation_issue_rows": len(validation_issues),
        "verified_anchor_rows": len(anchor),
        "verified_defect_rows_condensed": len(defects),
        "scope_series_geographies": len(scope),
    }]
    write_csv_rows(tables_dir / "analysis_status.csv", status_rows)

    report = {
        "analysis_status": analysis_status,
        "source_used": source_used,
        "input_inventory": inventory,
        "scope_series_geographies": len(scope),
        "verified_anchor_rows": len(anchor),
        "verified_defect_rows_condensed": len(defects),
        "standardized_rows": len(standardized_rows),
        "revision_records": len(records),
        "validation_issues": validation_issues,
        "figures": [str(path.relative_to(project_root)) for path in figure_outputs],
    }
    (project_root / "outputs" / "validation_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    missing = [row["filename"] for row in inventory if not row["present_in_workspace"]]
    markdown = [
        "# Validation report",
        "",
        f"- Analysis status: `{analysis_status}`",
        f"- Row-level source used: `{source_used or 'none'}`",
        f"- Scope rows: {len(scope)} series-geographies",
        f"- Verified crude anchor rows: {len(anchor)}",
        f"- Condensed verified defect rows: {len(defects)}",
        f"- Standardized vintage rows: {len(standardized_rows)}",
        f"- Revision records: {len(records)}",
        f"- Validation issues: {len(validation_issues)}",
        f"- Missing expected inputs: {', '.join(missing) if missing else 'none'}",
        "",
        "No expanded product or PADD result is reported unless a row-level standardized input is present and validated.",
    ]
    (project_root / "outputs" / "validation_report.md").write_text("\n".join(markdown) + "\n", encoding="utf-8")
    return report
