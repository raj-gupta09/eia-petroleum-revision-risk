from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from eia_revision_risk.weekly_stocks import (  # noqa: E402
    ALIGNED_COLUMNS,
    SERIES,
    WEEKLY_COLUMNS,
    CachedFetcher,
    WpsrIssue,
    align_monthly,
    extract_issue,
    extract_issues,
    filter_issues,
    parse_archive_index,
    resolve_table_links,
    run_extraction,
)


GEOGRAPHY_ROWS = [
    "East Coast (PADD 1)",
    "Midwest (PADD 2)",
    "Gulf Coast (PADD 3)",
    "Rocky Mountain (PADD 4)",
    "West Coast (PADD 5)",
]


def table4(week: str) -> str:
    return "\n".join([
        f"STUB_1,{week},prior",
        "Commercial (Excluding SPR),400.000,399.000",
        f"{GEOGRAPHY_ROWS[0]},10.000,9.000",
        f"{GEOGRAPHY_ROWS[1]},100.000,99.000",
        "Cushing,20.000,19.000",
        f"{GEOGRAPHY_ROWS[2]},200.000,199.000",
        f"{GEOGRAPHY_ROWS[3]},30.000,29.000",
        f"{GEOGRAPHY_ROWS[4]},60.000,59.000",
        "Alaska In-Transit,1.000,1.000",
    ])


def table5(week: str) -> str:
    lines = [
        f"STUB_1,STUB_2,{week},prior",
        ",Total Motor Gasoline,230.000,229.000",
    ]
    lines.extend(
        f",{label},{value},1.000"
        for label, value in zip(GEOGRAPHY_ROWS, ["50.000", "60.000", "80.000", "10.000", "30.000"])
    )
    lines.append("Finished Motor Gasoline,Total Motor Gasoline,1.000,1.000")
    return "\n".join(lines)


def table6(week: str) -> str:
    lines = [f"STUB_1,{week},prior"]
    blocks = [
        ("Distillate Fuel Oil", "120.000", ["30.000", "35.000", "40.000", "5.000", "10.000"]),
        ("Kerosene-Type Jet Fuel", "40.000", ["8.000", "9.000", "15.000", "2.000", "6.000"]),
        ("Propane/Propylene", "90.000", ["5.000", "30.000", "50.000"]),
    ]
    for product, total, padds in blocks:
        lines.append(f"{product},{total},1.000")
        for label, value in zip(GEOGRAPHY_ROWS, padds):
            lines.append(f"{label},{value},1.000")
        if product == "Propane/Propylene":
            lines.append("PADDs 4 and 5,5.000,1.000")
            lines.append('"Propane, fractionated and ready for sale",80.000,1.000')
    return "\n".join(lines)


def tables(week: str) -> dict[int, str]:
    return {4: table4(week), 5: table5(week), 6: table6(week)}


def urls(folder: str = "csv") -> dict[int, str]:
    return {
        table: f"https://www.eia.gov/petroleum/supply/weekly/archive/2011/2011_08_31/{folder}/table{table}.csv"
        for table in (4, 5, 6)
    }


ARCHIVE_HTML = """
<html><body><table>
<tr><td></td><td><b>2011</b></td><td></td></tr>
<tr><td>August</td>
<td><a href="/petroleum/supply/weekly/archive/2011/2011_08_31/wpsr_2011_08_31.html">31</a></td><td>26</td></tr>
</table><table>
<tr><td></td><td><b>2013</b></td><td></td><td><b>2019</b></td><td></td></tr>
<tr><td>October</td>
<td><a href="/petroleum/supply/weekly/archive/2013/2013_10_21/wpsr_2013_10_21.php">21</a></td><td>11</td>
<td></td><td></td></tr>
<tr><td>July</td><td></td><td></td>
<td><a href="/petroleum/supply/weekly/archive/2019/2019_07_03/wpsr_2019_07_03.php">3</a></td><td>6/28</td></tr>
</table><table>
<tr><td></td><td><b>2022</b></td><td></td><td><b>2023</b></td><td></td></tr>
<tr><td>June</td>
<td><a href="/petroleum/supply/weekly/archive/2022/2022_06_17_data/wpsr_2022_06_17_data.php">29</a></td><td>17</td>
<td></td><td></td></tr>
<tr><td>November</td><td></td><td></td>
<td><a href="/petroleum/supply/weekly/archive/2023/2023_11_03_data/wpsr_2023_11_03_data.php">15</a></td><td>3</td></tr>
</table></body></html>
"""


class WeeklyStocksTests(unittest.TestCase):
    def test_archive_index_enumerates_known_defect_issues(self) -> None:
        issues = parse_archive_index(ARCHIVE_HTML)
        by_folder = {issue.archive_folder: issue for issue in issues}
        self.assertEqual(by_folder["2011_08_31"].expected_week_ending, date(2011, 8, 26))
        self.assertEqual(by_folder["2013_10_21"].release_date, date(2013, 10, 21))
        self.assertEqual(by_folder["2013_10_21"].expected_week_ending, date(2013, 10, 11))
        self.assertIn("oct_2013_shutdown_makeup_release", by_folder["2013_10_21"].issue_flags)
        self.assertEqual(by_folder["2019_07_03"].expected_week_ending, date(2019, 6, 28))
        self.assertEqual(by_folder["2022_06_17_data"].release_date, date(2022, 6, 29))
        self.assertEqual(by_folder["2022_06_17_data"].expected_week_ending, date(2022, 6, 17))
        self.assertEqual(by_folder["2023_11_03_data"].release_date, date(2023, 11, 15))
        self.assertEqual(by_folder["2023_11_03_data"].expected_week_ending, date(2023, 11, 3))
        self.assertEqual(
            [issue.archive_folder for issue in filter_issues(issues, "2011-08", "2011-08")],
            ["2011_08_31"],
        )

    def test_resolve_table_links_csv_and_download_folders(self) -> None:
        index_url = "https://www.eia.gov/petroleum/supply/weekly/archive/2026/2026_11_25/wpsr_2026_11_25.php"
        html = """
        <a href="csv/table4.csv">CSV</a>
        <a href="download/table5.csv">CSV</a>
        <a href="download/table5a.csv">CSV</a>
        <a href="/petroleum/supply/weekly/archive/2026/2026_11_25/download/table6.csv">CSV</a>
        """
        self.assertEqual(resolve_table_links(html, index_url), {
            4: "https://www.eia.gov/petroleum/supply/weekly/archive/2026/2026_11_25/csv/table4.csv",
            5: "https://www.eia.gov/petroleum/supply/weekly/archive/2026/2026_11_25/download/table5.csv",
            6: "https://www.eia.gov/petroleum/supply/weekly/archive/2026/2026_11_25/download/table6.csv",
        })

    def test_extract_issue_emits_29_series_including_propane_padd45(self) -> None:
        issue = WpsrIssue(
            release_date=date(2011, 8, 31),
            expected_week_ending=date(2011, 8, 26),
            index_url="https://www.eia.gov/petroleum/supply/weekly/archive/2011/2011_08_31/wpsr_2011_08_31.html",
            archive_folder="2011_08_31",
        )
        rows, logs = extract_issue(issue, tables("8/26/11"), urls())
        self.assertEqual(len(SERIES), 29)
        self.assertEqual(len(rows), 29)
        self.assertEqual([log["status"] for log in logs], ["ok", "ok", "ok"])
        self.assertTrue(all(list(row.keys()) == WEEKLY_COLUMNS for row in rows))
        propane = next(row for row in rows if row["series_id"] == "propane_propylene_stocks_padd45")
        self.assertEqual(propane["geography"], "PADD 4+5")
        self.assertEqual(propane["value_thousand_barrels"], 5000.0)
        crude = next(row for row in rows if row["series_id"] == "crude_commercial_stocks_us")
        self.assertIn("lease_stocks_included_pre_oct_2016", str(crude["basis_flag"]))

    def test_duplicate_jun_2019_tables_are_skipped_and_alignment_falls_back(self) -> None:
        jun21 = WpsrIssue(date(2019, 6, 26), date(2019, 6, 21),
                          "https://www.eia.gov/petroleum/supply/weekly/archive/2019/2019_06_26/wpsr_2019_06_26.php",
                          "2019_06_26")
        jul3 = WpsrIssue(date(2019, 7, 3), date(2019, 6, 28),
                         "https://www.eia.gov/petroleum/supply/weekly/archive/2019/2019_07_03/wpsr_2019_07_03.php",
                         "2019_07_03",
                         ("duplicate_stock_tables_missing_2019_06_28_first_print",))
        rows, logs = extract_issues([
            (jun21, tables("6/21/19"), urls()),
            (jul3, tables("6/21/19"), urls()),
        ])
        self.assertEqual(len(rows), 29)
        self.assertEqual(
            [log["status"] for log in logs if log["release_date"] == "2019-07-03"],
            ["header_mismatch_skipped"] * 3,
        )
        aligned = align_monthly(rows, "2019-06", "2019-06")
        self.assertEqual(len(aligned), 29)
        self.assertTrue(all(list(row.keys()) == ALIGNED_COLUMNS for row in aligned))
        self.assertTrue(all(row["week_ending"] == "2019-06-21" for row in aligned))
        self.assertTrue(all(
            row["alignment_status"] == "fallback_latest_available_week_inside_month"
            for row in aligned
        ))
        self.assertTrue(all("missing_2019_06_28_first_print" in str(row["defect_flag"]) for row in aligned))

    def test_propane_coverage_and_overstatement_flags(self) -> None:
        cases = [
            (date(2020, 4, 8), date(2020, 4, 3), "4/3/20", "terminal_propylene_included_pre_apr_2020"),
            (date(2020, 4, 15), date(2020, 4, 10), "4/10/20", "coverage_break_terminal_propylene_removed"),
        ]
        for release, week, header, expected_flag in cases:
            issue = WpsrIssue(release, week, "https://www.eia.gov/petroleum/supply/weekly/archive/x.php", "x")
            rows, _logs = extract_issue(issue, tables(header), urls())
            propane = [row for row in rows if str(row["series_id"]).startswith("propane_propylene_")]
            self.assertTrue(all(expected_flag in str(row["basis_flag"]) for row in propane))

        issue = WpsrIssue(date(2023, 11, 15), date(2023, 11, 10),
                          "https://www.eia.gov/petroleum/supply/weekly/archive/2023/2023_11_15/wpsr_2023_11_15.php",
                          "2023_11_15")
        rows, _logs = extract_issue(issue, tables("11/10/23"), urls())
        flagged = {
            row["series_id"] for row in rows
            if "propane_padd2_overstatement_2023_11_12" in str(row["basis_flag"])
        }
        self.assertEqual(flagged, {
            "propane_propylene_stocks_us",
            "propane_propylene_stocks_padd2",
        })

    def test_cached_fetcher_requires_opt_in_and_caches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            url = "https://www.eia.gov/petroleum/supply/weekly/archive/2011/2011_08_31/csv/table4.csv"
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
                online.fetch_text("https://example.com/petroleum/supply/weekly/archive/x.csv")

    def test_archive_index_cache_path_does_not_block_issue_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fetcher = CachedFetcher(Path(tmp), execute_network=False)
            index_path = fetcher.cache_path(
                "https://www.eia.gov/petroleum/supply/weekly/archive/"
            )
            issue_path = fetcher.cache_path(
                "https://www.eia.gov/petroleum/supply/weekly/archive/"
                "2011/2011_08_10/wpsr_2011_08_10.html"
            )
            self.assertEqual(index_path.name, "index.html")
            self.assertIn(index_path.parent, issue_path.parents)

    def test_run_extraction_writes_documented_outputs_from_local_fixtures(self) -> None:
        issue_url = "https://www.eia.gov/petroleum/supply/weekly/archive/2011/2011_08_31/wpsr_2011_08_31.html"
        table_urls = urls()
        payloads = {
            issue_url: "".join(f'<a href="csv/table{table}.csv">CSV</a>' for table in (4, 5, 6)),
            **{table_urls[table]: text for table, text in tables("8/26/11").items()},
        }

        class FakeFetcher(CachedFetcher):
            def fetch_text(self, url: str, *, refresh: bool = False) -> str:
                return payloads[url]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive_file = root / "archive.html"
            archive_file.write_text(ARCHIVE_HTML, encoding="utf-8")
            summary = run_extraction(
                project_root=root,
                start_month="2011-08",
                end_month="2011-08",
                archive_index_file=archive_file,
                fetcher=FakeFetcher(root / "cache"),
            )
            self.assertEqual(summary["issues_enumerated"], 1)
            self.assertEqual(summary["weekly_rows"], 29)
            self.assertEqual(summary["aligned_rows"], 29)
            for relative in summary["outputs"]:
                self.assertTrue((root / relative).exists(), relative)
            with (root / "data/intermediate/wpsr_weekly_stocks_monthly_aligned.csv").open(
                newline="", encoding="utf-8"
            ) as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(reader.fieldnames, ALIGNED_COLUMNS)
                self.assertEqual(len(list(reader)), 29)


if __name__ == "__main__":
    unittest.main()
