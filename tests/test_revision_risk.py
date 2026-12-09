import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from eia_revision_risk.revision_risk import (
    basis_consistent, label_available_date, signal_flip_rows,
)


class RevisionRiskTests(unittest.TestCase):
    def test_label_availability_is_conservative(self):
        self.assertEqual(label_available_date("weekly_to_psm", "2020-01").isoformat(),
                         "2020-03-31")
        self.assertEqual(label_available_date("weekly_to_final", "2020-12").isoformat(),
                         "2021-08-31")

    def test_basis_segments_are_excluded(self):
        crude = "Commercial crude oil stocks excluding SPR"
        propane = "Propane/propylene stocks"
        self.assertFalse(basis_consistent(crude, "weekly_to_psm", "2016-08"))
        self.assertFalse(basis_consistent(crude, "weekly_to_final", "2016-09"))
        self.assertTrue(basis_consistent(crude, "weekly_to_final", "2016-10"))
        self.assertFalse(basis_consistent(propane, "weekly_to_psm", "2020-02"))
        self.assertFalse(basis_consistent(propane, "weekly_to_final", "2022-01"))

    def test_signal_flip_requires_consecutive_basis_consistent_months(self):
        base = {
            "leg": "weekly_to_psm", "series_id": "x", "product": "P",
            "geography": "US", "basis_consistent": True,
            "abs_revision_pct_of_weekly": 1.0,
        }
        dataset = [
            {**base, "data_month": "2020-01", "year": 2020,
             "weekly_first_mb": 100.0, "later_mb": 100.0},
            {**base, "data_month": "2020-02", "year": 2020,
             "weekly_first_mb": 101.0, "later_mb": 99.0,
             "abs_revision_pct_of_weekly": 5.0},
            {**base, "data_month": "2020-04", "year": 2020,
             "weekly_first_mb": 90.0, "later_mb": 110.0},
        ]
        rows = signal_flip_rows(dataset, {"weekly_to_psm": 4.0,
                                          "weekly_to_final": 4.0})
        headline = next(r for r in rows if r["sample"] == "all_basis_consistent"
                        and r["group_level"] == "leg")
        self.assertEqual(headline["n_month_pairs"], 1)
        self.assertEqual(headline["n_signal_flips"], 1)
        self.assertEqual(headline["heavy_signal_flip_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()
