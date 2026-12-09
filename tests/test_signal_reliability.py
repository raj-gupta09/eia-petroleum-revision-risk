from pathlib import Path
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from eia_revision_risk.signal_reliability import (
    reliability_table,
    revision_rows,
    signal_rows,
)


def joined_row(month, weekly, psm, final, product="Distillate fuel oil stocks"):
    return {
        "series_id": "distillate_stocks_us",
        "product": product,
        "geography": "US",
        "data_month": month,
        "weekly_first": str(weekly),
        "psm_first": str(psm),
        "final_value": str(final),
        "weekly_alignment_status": "last_week_ending_inside_month",
    }


class SignalReliabilityTest(unittest.TestCase):
    def setUp(self):
        self.thresholds = {"weekly_to_psm": 5.0, "weekly_to_final": 5.0}
        self.joined = [
            joined_row("2020-01", 100, 100, 100),
            # Weekly says build (+10), later says draw (-5): a flip, heavy.
            joined_row("2020-02", 110, 95, 95),
            # Weekly says build (+10), later says build (+15): no flip.
            joined_row("2020-03", 120, 110, 110),
            # Zero weekly change: counted, excluded from flip denominator.
            joined_row("2020-04", 120, 115, 115),
        ]

    def test_flip_definition_and_zero_handling(self):
        rows = signal_rows(self.joined, self.thresholds, {"2020-02"})
        psm = [r for r in rows if r["leg"] == "weekly_to_psm"]
        self.assertEqual([r["flip"] for r in psm], [1.0, 0.0, 0.0])
        self.assertEqual([r["both_nonzero"] for r in psm], [1.0, 1.0, 0.0])
        self.assertEqual(psm[0]["heavy"], 1.0)
        self.assertEqual(psm[0]["in_disruption_window"], 1.0)

    def test_basis_break_removes_break_and_following_change(self):
        crude = [
            joined_row("2016-08", 100, 100, 100,
                       "Commercial crude oil stocks excluding SPR"),
            joined_row("2016-09", 100, 100, 100,
                       "Commercial crude oil stocks excluding SPR"),
            joined_row("2016-10", 90, 90, 90,
                       "Commercial crude oil stocks excluding SPR"),
            joined_row("2016-11", 95, 95, 95,
                       "Commercial crude oil stocks excluding SPR"),
        ]
        for row in crude:
            row["series_id"] = "crude_commercial_stocks_us"
        rows = signal_rows(crude, self.thresholds, set())
        psm_months = [r["data_month"] for r in rows if r["leg"] == "weekly_to_psm"]
        # Sep 2016 is basis-contaminated, so Sep and Oct changes are out.
        self.assertEqual(psm_months, ["2016-11"])

    def test_reliability_ranking_orders_by_mean_abs_pct(self):
        revisions = revision_rows(self.joined, self.thresholds)
        signals = signal_rows(self.joined, self.thresholds, set())
        table = reliability_table(revisions, signals)
        full = [r for r in table if r["window"] == "full_basis_consistent"]
        self.assertTrue(full)
        for row in full:
            self.assertEqual(row["reliability_rank_by_mean_abs_pct"], 1)
            self.assertLessEqual(row["mean_abs_pct_ci_lower_95"],
                                 row["mean_abs_pct_ci_upper_95"])


if __name__ == "__main__":
    unittest.main()
