from pathlib import Path
import csv
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from eia_revision_risk.analysis import is_basis_consistent
from eia_revision_risk.config import DisruptionWindow
from eia_revision_risk.expanded import (
    apply_freeze_decisions,
    build_expanded_join,
    convert_to_million_barrels,
    coverage_and_freeze,
    expanded_analysis_tables,
    run_expanded_pipeline,
)
from eia_revision_risk.io_utils import iter_months, write_csv_rows


SERIES = [
    (
        "crude_commercial_stocks_us",
        "Commercial crude oil stocks excluding SPR",
        "US",
        100_000,
    ),
    (
        "crude_commercial_stocks_padd1",
        "Commercial crude oil stocks excluding SPR",
        "PADD 1",
        40_000,
    ),
    (
        "propane_propylene_stocks_padd45",
        "Propane/propylene stocks",
        "PADD 4+5",
        50_000,
    ),
]
MONTHS = list(iter_months("2011-08", "2025-04"))


def stage_rows():
    weekly = []
    psm = []
    psa = []
    for series_id, product, geography, base in SERIES:
        for month in MONTHS:
            weekly.append({
                "series_id": series_id,
                "product": product,
                "geography": geography,
                "data_month": month,
                "unit": "thousand barrels",
                "weekly_first": str(base),
                "week_ending": f"{month}-28",
                "release_date": f"{month}-29",
                "source_table": "4" if series_id.startswith("crude") else "6",
                "source_url": f"https://example.test/weekly/{series_id}/{month}",
                "basis_flag": "weekly_basis_fixture" if month == "2016-08" else "",
                "defect_flag": (
                    "missing_2019_06_28_first_print" if month == "2019-06" else ""
                ),
                "alignment_status": (
                    "fallback_latest_available_week_inside_month"
                    if month == "2019-06" else "last_week_ending_inside_month"
                ),
            })
            psm.append({
                "series_id": series_id,
                "product": product,
                "geography": geography,
                "data_month": month,
                "psm_issue_month": month,
                "unit": "thousand barrels",
                "psm_first": str(base + 1_000),
                "source_table": "25" if series_id.startswith("crude") else "55",
                "source_url": f"https://example.test/psm/{series_id}/{month}",
                "index_url": "https://example.test/psm/index",
                "archive_folder": month.replace("-", "_"),
                "derivation": "fixture derivation",
                "basis_flag": "psm_basis_fixture" if month == "2016-08" else "",
                "defect_flag": "",
                "validation_flag": (
                    "us_padd_sum_mismatch"
                    if series_id.endswith("_us") and month == "2020-01" else ""
                ),
                "extraction_status": "first_print",
            })
            if month <= "2024-12":
                missing_final = (
                    series_id == "crude_commercial_stocks_padd1"
                    and month == "2018-01"
                )
                psa.append({
                    "series_id": series_id,
                    "product": product,
                    "geography": geography,
                    "data_month": month,
                    "psa_volume_year": month[:4],
                    "unit": "thousand barrels",
                    "final_value": "" if missing_final else str(base + 2_000),
                    "source_table": "13" if series_id.startswith("crude") else "34",
                    "source_url": f"https://example.test/psa/{series_id}/{month}",
                    "index_url": "https://example.test/psa/index",
                    "archive_folder": month[:4],
                    "derivation": "fixture derivation",
                    "basis_flag": "psa_basis_fixture" if month == "2016-08" else "",
                    "defect_flag": "",
                    "validation_flag": "",
                    "extraction_status": "missing_series" if missing_final else "final",
                })
    return weekly, psm, psa


def scope_rows():
    rows = [
        {
            "series_id": series_id,
            "product": product,
            "geography": geography,
            "tier": "core_stock",
        }
        for series_id, product, geography, _ in SERIES
        if not series_id.endswith("padd45")
    ]
    rows.extend([
        {
            "series_id": "propane_propylene_stocks_padd4",
            "product": "Propane/propylene stocks",
            "geography": "PADD 4",
            "tier": "core_stock",
        },
        {
            "series_id": "refinery_utilization_us",
            "product": "Refinery utilization",
            "geography": "US",
            "tier": "selected_flow_after_feasibility",
        },
        {
            "series_id": "crude_production_us",
            "product": "Crude oil production",
            "geography": "US",
            "tier": "selected_flow_after_feasibility",
        },
    ])
    return rows


class ExpandedJoinTests(unittest.TestCase):
    def test_join_converts_units_preserves_flags_and_retains_2025(self):
        weekly, psm, psa = stage_rows()
        joined = build_expanded_join(weekly, psm, psa)
        self.assertEqual(len(joined), 3 * 165)

        august_2016 = next(
            row for row in joined
            if row["series_id"] == "crude_commercial_stocks_us"
            and row["data_month"] == "2016-08"
        )
        self.assertEqual(august_2016["unit"], "million barrels")
        self.assertEqual(august_2016["weekly_first"], 100.0)
        self.assertEqual(august_2016["psm_first"], 101.0)
        self.assertEqual(august_2016["final_value"], 102.0)
        self.assertIn("weekly:weekly_basis_fixture", august_2016["basis_flag"])
        self.assertIn("psm:psm_basis_fixture", august_2016["basis_flag"])
        self.assertIn("psa:psa_basis_fixture", august_2016["basis_flag"])
        self.assertIn("weekly:WPSR Table 4", august_2016["source_ref"])
        self.assertIn("psm:PSM Table 25", august_2016["source_ref"])
        self.assertIn("psa:PSA Volume 2 Table 13", august_2016["source_ref"])

        june_2019 = next(
            row for row in joined
            if row["series_id"] == "crude_commercial_stocks_us"
            and row["data_month"] == "2019-06"
        )
        self.assertIn("weekly:missing_2019_06_28_first_print", june_2019["defect_flag"])
        self.assertEqual(
            june_2019["weekly_alignment_status"],
            "fallback_latest_available_week_inside_month",
        )

        january_2025 = next(
            row for row in joined
            if row["series_id"] == "crude_commercial_stocks_us"
            and row["data_month"] == "2025-01"
        )
        self.assertEqual(january_2025["weekly_first"], 100.0)
        self.assertEqual(january_2025["psm_first"], 101.0)
        self.assertIsNone(january_2025["final_value"])
        self.assertFalse(january_2025["common_final_sample"])
        self.assertEqual(
            january_2025["chain_status"],
            "weekly_psm_only_final_basis_unresolved",
        )
        self.assertIn("final_basis_unresolved_after_2024_12", january_2025["basis_flag"])

    def test_missing_stage_duplicate_mismatch_and_unknown_unit(self):
        weekly, psm, psa = stage_rows()
        psm_missing = [
            row for row in psm
            if not (
                row["series_id"] == "crude_commercial_stocks_us"
                and row["data_month"] == "2020-02"
            )
        ]
        joined = build_expanded_join(weekly, psm_missing, psa)
        missing = next(
            row for row in joined
            if row["series_id"] == "crude_commercial_stocks_us"
            and row["data_month"] == "2020-02"
        )
        self.assertIsNone(missing["psm_first"])
        self.assertEqual(missing["psm_extraction_status"], "missing_stage_row")
        self.assertEqual(missing["chain_status"], "incomplete_missing_psm")
        self.assertIn("psm:missing_stage_row", missing["source_ref"])

        with self.assertRaisesRegex(ValueError, "Duplicate weekly"):
            build_expanded_join(weekly + [weekly[0]], psm, psa)

        mismatched = [dict(row) for row in psm]
        mismatched[0]["geography"] = "PADD 5"
        with self.assertRaisesRegex(ValueError, "Product/geography mismatch"):
            build_expanded_join(weekly, mismatched, psa)

        self.assertEqual(convert_to_million_barrels("2500", "thousand barrels"), 2.5)
        self.assertEqual(convert_to_million_barrels("2.5", "million barrels"), 2.5)
        with self.assertRaisesRegex(ValueError, "Unsupported stock unit"):
            convert_to_million_barrels("1", "percent")


class CoverageAndBasisTests(unittest.TestCase):
    def test_coverage_longest_run_freeze_and_excluded_reasons(self):
        weekly, psm, psa = stage_rows()
        joined = build_expanded_join(weekly, psm, psa)
        coverage, excluded = coverage_and_freeze(joined, scope_rows())
        by_id = {row["series_id"]: row for row in coverage}

        self.assertEqual(by_id["crude_commercial_stocks_us"]["complete_chain_months"], 161)
        self.assertEqual(
            by_id["crude_commercial_stocks_us"]["longest_continuous_complete_months"],
            161,
        )
        self.assertEqual(by_id["crude_commercial_stocks_us"]["freeze_status"], "retained")
        self.assertEqual(
            by_id["propane_propylene_stocks_padd45"]["candidate_source"],
            "expanded_stock_extractors_replacement_series",
        )
        self.assertEqual(by_id["propane_propylene_stocks_padd45"]["freeze_status"], "retained")

        padd1 = by_id["crude_commercial_stocks_padd1"]
        self.assertEqual(padd1["complete_chain_months"], 160)
        self.assertEqual(padd1["longest_continuous_complete_months"], 83)
        self.assertEqual(padd1["freeze_status"], "excluded")
        self.assertIn("below the 120-month freeze rule", padd1["exclusion_reason"])

        excluded_by_id = {row["series_id"]: row for row in excluded}
        self.assertIn(
            "replaced by propane_propylene_stocks_padd45",
            excluded_by_id["propane_propylene_stocks_padd4"]["exclusion_reason"],
        )
        self.assertIn(
            "no verified first-release PSM",
            excluded_by_id["refinery_utilization_us"]["exclusion_reason"],
        )
        self.assertIn(
            "separate feasibility stage",
            excluded_by_id["crude_production_us"]["exclusion_reason"],
        )

    def test_basis_consistent_rules_crude_padd_and_propane(self):
        def record(series_id, leg, month):
            return {"series_id": series_id, "leg": leg, "data_month": month}

        crude = "crude_commercial_stocks_padd3"
        self.assertFalse(is_basis_consistent(record(crude, "weekly_to_psm", "2016-08")))
        self.assertTrue(is_basis_consistent(record(crude, "weekly_to_psm", "2016-06")))
        self.assertFalse(is_basis_consistent(record(crude, "psm_to_final", "2016-06")))
        self.assertTrue(is_basis_consistent(record(crude, "psm_to_final", "2016-07")))
        self.assertFalse(is_basis_consistent(record(crude, "weekly_to_final", "2016-09")))
        self.assertTrue(is_basis_consistent(record(crude, "weekly_to_final", "2016-10")))

        propane = "propane_propylene_stocks_padd45"
        self.assertTrue(is_basis_consistent(record(propane, "weekly_to_psm", "2019-12")))
        self.assertFalse(is_basis_consistent(record(propane, "weekly_to_psm", "2020-02")))
        self.assertTrue(is_basis_consistent(record(propane, "weekly_to_psm", "2021-12")))
        self.assertFalse(is_basis_consistent(record(propane, "weekly_to_psm", "2022-01")))
        self.assertTrue(is_basis_consistent(record(propane, "psm_to_final", "2020-02")))
        self.assertTrue(is_basis_consistent(record(propane, "psm_to_final", "2022-01")))


class ExpandedAnalysisTests(unittest.TestCase):
    def test_tables_use_retained_common_sample_and_2025_extension_only_in_sensitivity(self):
        weekly, psm, psa = stage_rows()
        joined = build_expanded_join(weekly, psm, psa)
        coverage, _ = coverage_and_freeze(joined, scope_rows())
        joined = apply_freeze_decisions(joined, coverage)
        windows = [
            DisruptionWindow(
                "harvey_2017", "Hurricane Harvey", "2017-08", "2017-09",
                "fixture", "fixture",
            )
        ]
        tables = expanded_analysis_tables(joined, windows)

        self.assertEqual(len(tables["headline"]), 2 * 3 * 2)
        self.assertEqual(
            {row["series_id"] for row in tables["headline"]},
            {"crude_commercial_stocks_us", "propane_propylene_stocks_padd45"},
        )
        self.assertEqual(
            {row["sample_basis"] for row in tables["headline"]},
            {"all_months", "basis_consistent"},
        )
        crude_weekly_psm = next(
            row for row in tables["headline"]
            if row["series_id"] == "crude_commercial_stocks_us"
            and row["leg"] == "weekly_to_psm"
            and row["sample_basis"] == "basis_consistent"
        )
        self.assertEqual(crude_weekly_psm["n"], 158)
        self.assertAlmostEqual(crude_weekly_psm["mean_revision"], 1.0)

        self.assertEqual(len(tables["mape_matrix"]), 2 * 3 * 2)
        propane_matrix = next(
            row for row in tables["mape_matrix"]
            if row["product"] == "Propane/propylene stocks"
            and row["leg"] == "weekly_to_psm"
            and row["sample_basis"] == "basis_consistent"
        )
        self.assertEqual(propane_matrix["n_PADD 4+5"], 122)
        self.assertAlmostEqual(propane_matrix["mape_PADD 4+5"], 100 / 51)

        self.assertEqual(len(tables["seasonality"]), 2 * 3 * 12 * 2)
        self.assertEqual(len(tables["disruption"]), 48)
        sensitivity_samples = {row["sample"] for row in tables["sensitivity"]}
        self.assertIn("basis_consistent", sensitivity_samples)
        self.assertIn("basis_mismatch_only", sensitivity_samples)
        self.assertIn("exclude_defect_flagged", sensitivity_samples)
        extension = [
            row for row in tables["sensitivity"]
            if row["sample"] == "weekly_psm_2025_extension_final_unresolved"
        ]
        self.assertEqual(len(extension), 2)
        self.assertTrue(all(row["n"] == 4 for row in extension))
        self.assertTrue(all(row["leg"] == "weekly_to_psm" for row in extension))


class ExpandedPipelineTests(unittest.TestCase):
    def _write_project(self, root: Path, *, include_psa: bool = True):
        weekly, psm, psa = stage_rows()
        intermediate = root / "data" / "intermediate"
        write_csv_rows(intermediate / "wpsr_weekly_stocks_monthly_aligned.csv", weekly)
        write_csv_rows(intermediate / "psm_stocks_long.csv", psm)
        if include_psa:
            write_csv_rows(intermediate / "psa_final_stocks_long.csv", psa)
        write_csv_rows(root / "config" / "series_scope.csv", scope_rows())
        write_csv_rows(root / "config" / "disruption_windows.csv", [{
            "event_id": "harvey_2017",
            "event_name": "Hurricane Harvey",
            "start_month": "2017-08",
            "end_month": "2017-09",
            "rationale": "fixture",
            "source_to_verify": "fixture",
        }])

    def test_run_pipeline_writes_fixture_outputs_only_to_temp_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write_project(root)
            summary = run_expanded_pipeline(project_root=root)

            self.assertEqual(summary["joined_rows"], 495)
            self.assertEqual(summary["common_final_sample_rows"], 483)
            self.assertEqual(summary["extension_rows"], 12)
            self.assertEqual(summary["retained_series"], 2)
            self.assertEqual(summary["headline_rows"], 12)
            self.assertEqual(summary["mape_matrix_rows"], 12)

            joined_path = root / "data" / "input" / "expanded_vintage_join.csv"
            with joined_path.open(newline="", encoding="utf-8") as handle:
                joined = list(csv.DictReader(handle))
            self.assertEqual(len(joined), 495)
            self.assertIn("defect_flag", joined[0])
            self.assertIn("freeze_retained", joined[0])
            for filename in (
                "expanded_coverage_freeze.csv",
                "expanded_excluded_series.csv",
                "expanded_basis_consistent_rules.csv",
                "expanded_headline_revision_metrics.csv",
                "expanded_product_padd_mape_matrix.csv",
                "expanded_seasonality_metrics.csv",
                "expanded_disruption_metrics.csv",
                "expanded_sensitivity_metrics.csv",
            ):
                self.assertTrue((root / "outputs" / "tables" / filename).exists(), filename)
            self.assertTrue((root / "outputs" / "expanded_analysis_summary.json").exists())

    def test_missing_stage_stops_without_partial_join(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write_project(root, include_psa=False)
            with self.assertRaisesRegex(FileNotFoundError, "psa:.*psa_final_stocks_long"):
                run_expanded_pipeline(project_root=root)
            self.assertFalse(
                (root / "data" / "input" / "expanded_vintage_join.csv").exists()
            )


if __name__ == "__main__":
    unittest.main()
