from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from eia_revision_risk.analysis import disruption_table, seasonality_table, sensitivity_table
from eia_revision_risk.config import DisruptionWindow, load_disruption_windows, load_series_scope
from eia_revision_risk.inventory import inventory_inputs
from eia_revision_risk.metrics import revision_records, summarize_revisions
from eia_revision_risk.vintage import build_vintage_join, normalize_existing_vintage_join, validate_standard_rows


def sample_rows():
    return [
        {"series_id": "x_us", "product": "X", "geography": "US", "data_month": "2016-07", "unit": "mb",
         "weekly_first": 100.0, "monthly_from_weekly": 99.0, "psm_first": 90.0, "final_value": 91.0},
        {"series_id": "x_us", "product": "X", "geography": "US", "data_month": "2017-08", "unit": "mb",
         "weekly_first": 100.0, "monthly_from_weekly": 101.0, "psm_first": 102.0, "final_value": 103.0},
        {"series_id": "x_us", "product": "X", "geography": "US", "data_month": "2018-08", "unit": "mb",
         "weekly_first": 100.0, "monthly_from_weekly": 98.0, "psm_first": 98.0, "final_value": 97.0},
    ]


class MetricsTests(unittest.TestCase):
    def test_revision_summary(self):
        records = revision_records(sample_rows(), "weekly_to_psm")
        summary = summarize_revisions(records)
        self.assertEqual(summary["n"], 3)
        self.assertAlmostEqual(summary["mean_revision"], -10 / 3)
        self.assertAlmostEqual(summary["mean_abs_revision"], 14 / 3)
        self.assertAlmostEqual(summary["share_revised_up"], 1 / 3)

    def test_seasonality_disruption_and_sensitivity(self):
        records = revision_records(sample_rows(), "weekly_to_final")
        seasonality = seasonality_table(records)
        self.assertEqual({row["calendar_month"] for row in seasonality}, {7, 8})
        self.assertEqual({row["sample_basis"] for row in seasonality}, {"all_months", "basis_consistent"})
        windows = [DisruptionWindow("harvey", "Harvey", "2017-08", "2017-09", "test", "test")]
        disruption = disruption_table(records, windows)
        inside = [row for row in disruption if row["event_id"] == "harvey" and row["sample"] == "inside" and row["sample_basis"] == "all_months"]
        self.assertEqual(inside[0]["n"], 1)
        sensitivity = sensitivity_table(records)
        excluded = [row for row in sensitivity if row["sample"] == "exclude_2016_basis_break"]
        self.assertEqual(excluded[0]["n"], 2)


class VintageTests(unittest.TestCase):
    def test_existing_vintage_adapter_flags_basis_break(self):
        rows = normalize_existing_vintage_join([{
            "data_month": "2016-08-01", "weekly_commercial_mb": "500",
            "psm_commercial_mb": "460", "final_commercial_mb": "461",
            "revision_commercial_mb": "-40",
        }])
        self.assertEqual(rows[0]["basis_flag"], "basis_break_2016")
        self.assertEqual(rows[0]["weekly_first"], 500.0)

    def test_build_join_and_validation(self):
        base = {"series_id": "x_us", "product": "X", "geography": "US", "data_month": "2020-01", "unit": "mb"}
        joined = build_vintage_join(
            [{**base, "value": "10", "release_date": "2020-02-01"}],
            [{**base, "value": "11", "release_date": "2020-03"}],
            [{**base, "value": "12"}],
        )
        self.assertEqual(len(joined), 1)
        self.assertEqual(joined[0]["final_value"], 12.0)
        issues = validate_standard_rows(joined)
        self.assertTrue(any("below 120-month" in issue["issue"] for issue in issues))

    def test_duplicate_source_value_rejected(self):
        base = {"series_id": "x_us", "product": "X", "geography": "US", "data_month": "2020-01", "unit": "mb", "value": "10"}
        with self.assertRaises(ValueError):
            build_vintage_join([base, base], [], [])


class ConfigAndInventoryTests(unittest.TestCase):
    def test_scope_and_windows_load(self):
        scope = load_series_scope(PROJECT_ROOT / "config" / "series_scope.csv")
        windows = load_disruption_windows(PROJECT_ROOT / "config" / "disruption_windows.csv")
        self.assertEqual(len(scope), 43)
        self.assertEqual(len(windows), 6)
        self.assertIn("2020-06", windows[2].months)

    def test_inventory_reports_missing_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            inventory = inventory_inputs(Path(directory))
        self.assertTrue(all(not row["present_in_workspace"] for row in inventory))
        self.assertEqual(len(inventory), 7)


if __name__ == "__main__":
    unittest.main()
