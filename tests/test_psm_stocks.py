from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from eia_revision_risk.psm_stocks import (  # noqa: E402
    ISSUE_COLUMNS,
    PSM_COLUMNS,
    SERIES,
    CachedFetcher,
    PsmIssue,
    enumerate_issues,
    extract_issue,
    extract_issues,
    propane_row_form,
    resolve_table_links,
    run_extraction,
)


TABLE25 = """STUB_1,STUB_2,1,2,3,4,5,Total,Daily Average
Supply,Field Production,1,2,3,4,5,15,1
Disposition,Refinery Inputs,10,20,30,5,15,80,3
Ending Stocks,Total,10,100,900,30,60,1100,--
Ending Stocks,Commercial,10,100,200,30,60,400,--
"""

TABLE55_EARLY = """STUB_1,1,2,3,4,5,U.S. Total
Crude Oil,10,100,900,30,60,1100
Propane/Propylene,5,30,50,2,3,90
Refinery,1,2,3,0,0,6
Motor Gasoline Blending Components,40,50,70,8,25,193
Finished Motor Gasoline,10,10,10,2,5,37
Kerosene-Type Jet Fuel,8,9,15,2,6,40
Distillate Fuel Oil,30,35,40,5,10,120
"""

TABLE55_LATE = """STUB_1,1,2,3,4,5,U.S. Total
Propane,4,28,48,2,3,85
"Propane, Fractionated and Ready for Sale",3,20,30,1,2,56
Propylene,1,2,2,0,0,5
Motor Gasoline Blending Components,40,50,70,8,25,193
Finished Motor Gasoline,10,10,10,2,5,37
Kerosene-Type Jet Fuel,8,9,15,2,6,40
Distillate Fuel Oil,30,35,40,5,10,120
"""


def issue(data_month: str = "2011-08", issue_month: str = "2011-10") -> PsmIssue:
    folder = issue_month.replace("-", "_")
    return PsmIssue(
        data_month=data_month,
        issue_month=issue_month,
        index_url=f"https://www.eia.gov/petroleum/supply/monthly/archive/{issue_month[:4]}/{folder}/psm_{folder}.html",
        archive_folder=folder,
    )


def urls(folder: str = "txt") -> dict[int, str]:
    return {
        table: f"https://www.eia.gov/petroleum/supply/monthly/archive/2011/2011_10/{folder}/table{table}.csv"
        for table in (25, 55)
    }


class PsmStocksTests(unittest.TestCase):
    def test_enumerate_issues_data_plus_two_months(self) -> None:
        issues = enumerate_issues()
        self.assertEqual(len(issues), 165)
        self.assertEqual((issues[0].data_month, issues[0].issue_month), ("2011-08", "2011-10"))
        self.assertEqual((issues[-1].data_month, issues[-1].issue_month), ("2025-04", "2025-06"))
        self.assertTrue(issues[0].candidate_index_urls[0].endswith("psm_2011_10.html"))
        self.assertTrue(issues[-1].candidate_index_urls[0].endswith("psm_2025_06.php"))
        with self.assertRaises(ValueError):
            enumerate_issues("2025-04", "2025-05")

    def test_resolve_table_links_txt_and_csv_folders(self) -> None:
        index_url = "https://www.eia.gov/petroleum/supply/monthly/archive/2023/2023_12/psm_2023_12.php"
        html = """
        <a href="txt/table25.csv">CSV</a>
        <a href="csv/table55.csv">CSV</a>
        <a href="csv/table56.csv">CSV</a>
        <a href="pdf/table55.pdf">PDF</a>
        """
        self.assertEqual(resolve_table_links(html, index_url), {
            25: "https://www.eia.gov/petroleum/supply/monthly/archive/2023/2023_12/txt/table25.csv",
            55: "https://www.eia.gov/petroleum/supply/monthly/archive/2023/2023_12/csv/table55.csv",
        })

    def test_extract_issue_early_combined_propane_29_series(self) -> None:
        rows, logs = extract_issue(issue(), {25: TABLE25, 55: TABLE55_EARLY}, urls())
        self.assertEqual(len(SERIES), 29)
        self.assertEqual(len(rows), 29)
        self.assertTrue(all(list(row.keys()) == PSM_COLUMNS for row in rows))
        self.assertEqual([log["status"] for log in logs], ["ok", "ok"])
        by_id = {row["series_id"]: row for row in rows}
        self.assertEqual(by_id["crude_commercial_stocks_us"]["psm_first"], 400.0)
        self.assertEqual(by_id["crude_commercial_stocks_us"]["source_table"], 25)
        self.assertIn("lease_stocks_included_pre_jul_2016",
                      str(by_id["crude_commercial_stocks_us"]["basis_flag"]))
        self.assertEqual(by_id["motor_gasoline_stocks_us"]["psm_first"], 230.0)
        self.assertEqual(by_id["propane_propylene_stocks_padd45"]["psm_first"], 5.0)
        self.assertEqual(by_id["propane_propylene_stocks_us"]["derivation"],
                         "Propane/Propylene combined row")
        self.assertIn("terminal_propylene_included_pre_jan_2020",
                      str(by_id["propane_propylene_stocks_us"]["basis_flag"]))
        self.assertTrue(all(row["extraction_status"] == "first_print" for row in rows))
        self.assertTrue(all(row["validation_flag"] == "" for row in rows))

    def test_extract_issue_late_separate_propane_plus_propylene(self) -> None:
        self.assertEqual(propane_row_form(TABLE55_EARLY), "combined_row")
        self.assertEqual(propane_row_form(TABLE55_LATE), "propane_plus_propylene")
        rows, _logs = extract_issue(
            issue("2023-10", "2023-12"), {25: TABLE25, 55: TABLE55_LATE}, urls("csv")
        )
        by_id = {row["series_id"]: row for row in rows}
        # Propane 85 + Propylene 5; fractionated subset 56 never added.
        self.assertEqual(by_id["propane_propylene_stocks_us"]["psm_first"], 90.0)
        self.assertEqual(by_id["propane_propylene_stocks_padd45"]["psm_first"], 5.0)
        self.assertEqual(by_id["propane_propylene_stocks_us"]["derivation"],
                         "Propane + Propylene (refinery only)")
        self.assertIn("hgl_end_user_storage_included_from_jan_2022",
                      str(by_id["propane_propylene_stocks_us"]["basis_flag"]))

    def test_basis_break_month_flags(self) -> None:
        cases = [
            ("2016-07", "2016-09", "crude_commercial_stocks_us",
             "lease_stock_basis_mismatch_2016q3"),
            ("2020-01", "2020-03", "propane_propylene_stocks_us",
             "coverage_break_terminal_propylene_removed_psm"),
            ("2022-01", "2022-03", "propane_propylene_stocks_us",
             "coverage_break_hgl_end_user_storage_added"),
        ]
        for data_month, issue_month, series_id, flag in cases:
            rows, _logs = extract_issue(
                issue(data_month, issue_month),
                {25: TABLE25, 55: TABLE55_LATE},
                urls("csv"),
            )
            row = next(r for r in rows if r["series_id"] == series_id)
            self.assertIn(flag, str(row["basis_flag"]), data_month)

    def test_missing_table_emits_blank_placeholder_rows(self) -> None:
        rows, logs = extract_issue(issue(), {25: TABLE25}, urls())
        self.assertEqual(len(rows), 29)
        missing = [row for row in rows if row["source_table"] == 55]
        self.assertEqual(len(missing), 23)
        self.assertTrue(all(row["psm_first"] == "" for row in missing))
        self.assertTrue(all(row["extraction_status"] == "missing_table_csv" for row in missing))
        self.assertIn("missing_table_csv", [log["status"] for log in logs])

    def test_us_padd_sum_mismatch_is_flagged_not_altered(self) -> None:
        bad = TABLE55_EARLY.replace(
            "Distillate Fuel Oil,30,35,40,5,10,120",
            "Distillate Fuel Oil,30,35,40,5,10,999",
        )
        rows, logs = extract_issue(issue(), {25: TABLE25, 55: bad}, urls())
        distillate = [row for row in rows if str(row["series_id"]).startswith("distillate_")]
        self.assertTrue(all(row["validation_flag"] == "us_padd_sum_mismatch" for row in distillate))
        self.assertEqual(
            next(r for r in distillate if r["geography"] == "US")["psm_first"], 999.0
        )
        self.assertTrue(any("US/PADD sum mismatch" in str(log["detail"]) for log in logs))

    def test_duplicate_series_month_skipped(self) -> None:
        one = issue()
        rows, logs = extract_issues([
            (one, {25: TABLE25, 55: TABLE55_EARLY}, urls(), one.index_url),
            (one, {25: TABLE25, 55: TABLE55_EARLY}, urls(), one.index_url),
        ])
        self.assertEqual(len(rows), 29)
        self.assertEqual(
            sum(1 for log in logs if log["status"] == "duplicate_series_month_skipped"), 29
        )

    def test_cached_fetcher_requires_opt_in_and_caches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            url = "https://www.eia.gov/petroleum/supply/monthly/archive/2011/2011_10/txt/table55.csv"
            offline = CachedFetcher(cache_dir, execute_network=False)
            with self.assertRaises(FileNotFoundError):
                offline.fetch_text(url)

            class Response:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return b"cached"

            online = CachedFetcher(
                cache_dir, execute_network=True, delay_seconds=0,
                opener=lambda request, timeout: Response(),
            )
            self.assertEqual(online.fetch_text(url), "cached")
            self.assertEqual(online.fetch_text(url), "cached")
            self.assertEqual(online.network_fetches, 1)
            self.assertEqual(online.cache_hits, 1)
            with self.assertRaises(ValueError):
                online.fetch_text("https://example.com/petroleum/supply/monthly/archive/x.csv")
            with self.assertRaises(ValueError):
                online.fetch_text("https://www.eia.gov/petroleum/supply/weekly/archive/x.csv")

    def test_run_extraction_writes_documented_outputs_from_local_fixtures(self) -> None:
        one = issue()
        table_urls = urls()
        payloads = {
            one.index_url: "".join(
                f'<a href="txt/table{table}.csv">CSV</a>' for table in (25, 55)
            ),
            table_urls[25]: TABLE25,
            table_urls[55]: TABLE55_EARLY,
        }

        class FakeFetcher(CachedFetcher):
            def fetch_text(self, url: str, *, refresh: bool = False) -> str:
                return payloads[url]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = run_extraction(
                project_root=root,
                start_month="2011-08",
                end_month="2011-08",
                fetcher=FakeFetcher(root / "cache"),
            )
            self.assertEqual(summary["issues_enumerated"], 1)
            self.assertEqual(summary["rows"], 29)
            self.assertEqual(summary["rows_with_values"], 29)
            for relative in summary["outputs"]:
                self.assertTrue((root / relative).exists(), relative)
            with (root / "data/intermediate/psm_stocks_long.csv").open(
                newline="", encoding="utf-8"
            ) as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(reader.fieldnames, PSM_COLUMNS)
                self.assertEqual(len(list(reader)), 29)
            with (root / "outputs/tables/psm_issue_inventory.csv").open(
                newline="", encoding="utf-8"
            ) as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(reader.fieldnames, ISSUE_COLUMNS)
                inventory = list(reader)
                self.assertEqual(inventory[0]["psm_issue_month"], "2011-10")
                self.assertEqual(inventory[0]["issue_status"], "index_resolved")


if __name__ == "__main__":
    unittest.main()
