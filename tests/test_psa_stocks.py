from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from eia_revision_risk.psa_stocks import (  # noqa: E402
    PSA_COLUMNS,
    SERIES,
    VOLUME_COLUMNS,
    CachedFetcher,
    PsaVolume,
    enumerate_volumes,
    extract_volume,
    extract_volumes,
    parse_psa_table13_text,
    parse_psa_table34_text,
    propane_row_form,
    resolve_table_links,
    run_extraction,
)


TABLE13 = """Table 13. Crude Oil Supply, Disposition, and Ending Stocks by PAD District, August 2011
1. TABLE13.PDF (Thousand Barrels, Except Where Noted)
Process                      1       2       3       4       5     Total   Daily Average
Supply
Field Production ............ 1       2       3       4       5        15             1
Imports (PAD District of Entry) 10  20      30       5      15        80             3
Commercial .................. 10      20      30       5      15        80             3
Disposition
Stock Change ................ -1      -2      -3      -4      -5       -15            -1
Commercial .................. -1      -2      -3      -4      -5       -15            -1
Ending Stocks
Total ....................... 10     100     900      30      60     1,100            -- --
Commercial .................. 10     100     200      30      60       400            -- --
Lease .......................  1       2       3       4       5        15            -- --
Refinery ....................  4      40      80      10      20       154            -- --
SPR ......................... --      --     700      --      --       700            -- --
Table 13. Crude Oil Supply, Disposition, and Ending Stocks by PAD District, September 2011
Ending Stocks
Total ....................... 11     101     901      31      61     1,105            -- --
Commercial .................. 11     101     201      31      61       405            -- --
"""

TABLE34_EARLY = """Table 34. Stocks of Crude Oil and Petroleum Products by PAD District, August 2011
1. TABLE34.PDF (Thousand Barrels)
Commodity                    1       2       3       4       5  U.S. Total
Crude Oil ................... 10     100     900      30      60     1,100
Propane/Propylene ...........  5      30      50       2       3        90
Refinery ....................  1       2       3       0       0         6
Table 34. Stocks of Crude Oil and Petroleum Products by PAD District, August 2011
(Thousand Barrels) - Continued
Motor Gasoline Blending Components .... 40 50      70       8      25       193
Finished Motor Gasoline ..... 10      10      10       2       5        37
Kerosene-Type Jet Fuel ......  8       9      15
                               2       6        40
Distillate Fuel Oil2 ........ 30      35      40       5      10       120
"""

TABLE34_LATE = """Table 34. Stocks of Crude Oil and Petroleum Products by PAD District, January 2022
1. TABLE34.PDF (Thousand Barrels)
Propane .....................  4      28      48       2       3        85
Propane, Fractionated and Ready for Sale .. 3 20 30 1 2 56
Refinery Olefins ............  1       2       2       0       0         5
Propylene ...................  1       2       2       0       0         5
Motor Gasoline Blending Components2 .... 40 50 70 8 25 193
Finished Motor Gasoline ..... 10      10      10       2       5        37
Kerosene-Type Jet Fuel ......  8       9      15       2       6        40
Distillate Fuel Oil2 ........ 30      35      40       5      10       120
"""


def volume(year: int = 2011, months: tuple[str, ...] = ("2011-08",)) -> PsaVolume:
    return PsaVolume(year, months)


def urls(year: int = 2011) -> dict[int, str]:
    return {
        table: f"https://www.eia.gov/petroleum/supply/annual/volume2/archive/{year}/pdf/table{table}.pdf"
        for table in (13, 34)
    }


class PsaStocksTests(unittest.TestCase):
    def test_enumerate_volumes_and_reject_2025(self) -> None:
        volumes = enumerate_volumes()
        self.assertEqual(len(volumes), 14)
        self.assertEqual(volumes[0].volume_year, 2011)
        self.assertEqual(volumes[0].months[0], "2011-08")
        self.assertEqual(len(volumes[0].months), 5)
        self.assertEqual(volumes[-1].volume_year, 2024)
        self.assertEqual(volumes[-1].months[-1], "2024-12")
        self.assertEqual(sum(len(v.months) for v in volumes), 161)
        with self.assertRaises(ValueError):
            enumerate_volumes("2024-12", "2025-01")
        with self.assertRaises(ValueError):
            enumerate_volumes("2010-12", "2011-08")

    def test_resolve_table_links_classifies_exe(self) -> None:
        index_url = ("https://www.eia.gov/petroleum/supply/annual/volume2/"
                     "archive/2022/psa_volume2_2022.php")
        html = """
        <a href="pdf/table13.pdf">PDF</a><a href="csv/table13.exe">CSV</a>
        <a href="pdf/table34.pdf">PDF</a><a href="csv/table34.exe">CSV</a>
        <a href="pdf/table35.pdf">PDF</a>
        """
        links = resolve_table_links(html, index_url)
        self.assertEqual(links[13]["pdf"], index_url.replace(
            "psa_volume2_2022.php", "pdf/table13.pdf"))
        self.assertTrue(links[13]["exe"].endswith("csv/table13.exe"))
        self.assertTrue(links[34]["exe"].endswith("csv/table34.exe"))
        self.assertNotIn(35, links)

    def test_parse_table13_ending_stocks_commercial_only(self) -> None:
        parsed = parse_psa_table13_text(TABLE13)
        self.assertEqual(sorted(parsed), ["2011-08", "2011-09"])
        august = parsed["2011-08"]["commercial_crude_stocks"]
        self.assertEqual(august["US"], 385.0)  # Commercial 400 minus Lease 15
        self.assertEqual(august["PADD 3"], 197.0)
        self.assertEqual(parsed["2011-09"]["commercial_crude_stocks"]["US"], 405.0)

    def test_extract_volume_early_combined_propane_29_series(self) -> None:
        rows, logs = extract_volume(volume(), {13: TABLE13, 34: TABLE34_EARLY}, urls())
        self.assertEqual(len(SERIES), 29)
        self.assertEqual(len(rows), 29)
        self.assertTrue(all(list(row.keys()) == PSA_COLUMNS for row in rows))
        self.assertEqual([log["status"] for log in logs], ["ok", "ok"])
        by_id = {row["series_id"]: row for row in rows}
        self.assertEqual(by_id["crude_commercial_stocks_us"]["final_value"], 385.0)
        self.assertEqual(by_id["crude_commercial_stocks_us"]["source_table"], 13)
        self.assertIn("psa_commercial_minus_lease_subrow_ex_lease_basis",
                      str(by_id["crude_commercial_stocks_us"]["basis_flag"]))
        self.assertEqual(by_id["crude_commercial_stocks_us"]["derivation"],
                         "Ending Stocks / Commercial minus Lease sub-row")
        self.assertEqual(by_id["motor_gasoline_stocks_us"]["final_value"], 230.0)
        self.assertEqual(by_id["jet_fuel_stocks_us"]["final_value"], 40.0)
        self.assertEqual(by_id["distillate_stocks_us"]["final_value"], 120.0)
        self.assertEqual(by_id["propane_propylene_stocks_padd45"]["final_value"], 5.0)
        self.assertEqual(by_id["propane_propylene_stocks_us"]["derivation"],
                         "Propane/Propylene combined row")
        self.assertTrue(all(row["extraction_status"] == "final" for row in rows))
        self.assertTrue(all(row["validation_flag"] == "" for row in rows))

    def test_extract_volume_late_separate_propane_plus_propylene(self) -> None:
        parsed = parse_psa_table34_text(TABLE34_LATE)
        self.assertEqual(parsed["2022-01"][1], "propane_plus_propylene")
        rows, _logs = extract_volume(
            volume(2022, ("2022-01",)), {13: TABLE13, 34: TABLE34_LATE}, urls(2022)
        )
        by_id = {row["series_id"]: row for row in rows}
        # Propane 85 + Propylene 5; fractionated subset 56 never added.
        self.assertEqual(by_id["propane_propylene_stocks_us"]["final_value"], 90.0)
        self.assertEqual(by_id["propane_propylene_stocks_padd45"]["final_value"], 5.0)
        self.assertIn("coverage_break_hgl_end_user_storage_added",
                      str(by_id["propane_propylene_stocks_us"]["basis_flag"]))

    def test_missing_table_and_month_placeholders(self) -> None:
        rows, logs = extract_volume(volume(), {13: TABLE13}, urls())
        self.assertEqual(len(rows), 29)
        missing = [row for row in rows if row["source_table"] == 34]
        self.assertEqual(len(missing), 23)
        self.assertTrue(all(row["final_value"] == "" for row in missing))
        self.assertTrue(all(row["extraction_status"] == "missing_table_pdf"
                            for row in missing))
        self.assertIn("missing_table_pdf", [log["status"] for log in logs])

        rows, _logs = extract_volume(
            volume(2011, ("2011-10",)), {13: TABLE13, 34: TABLE34_EARLY}, urls()
        )
        self.assertTrue(all(row["extraction_status"] == "missing_month_section"
                            for row in rows))

    def test_us_padd_sum_mismatch_flagged_not_altered(self) -> None:
        bad = TABLE34_EARLY.replace(
            "Distillate Fuel Oil2 ........ 30      35      40       5      10       120",
            "Distillate Fuel Oil2 ........ 30      35      40       5      10       999",
        )
        rows, logs = extract_volume(volume(), {13: TABLE13, 34: bad}, urls())
        distillate = [row for row in rows
                      if str(row["series_id"]).startswith("distillate_")]
        self.assertTrue(all(row["validation_flag"] == "us_padd_sum_mismatch"
                            for row in distillate))
        self.assertEqual(
            next(r for r in distillate if r["geography"] == "US")["final_value"], 999.0
        )
        self.assertTrue(any("US/PADD sum mismatch" in str(log["detail"])
                            for log in logs))

    def test_duplicate_series_month_skipped(self) -> None:
        one = volume()
        rows, logs = extract_volumes([
            (one, {13: TABLE13, 34: TABLE34_EARLY}, urls(), {}),
            (one, {13: TABLE13, 34: TABLE34_EARLY}, urls(), {}),
        ])
        self.assertEqual(len(rows), 29)
        self.assertEqual(
            sum(1 for log in logs if log["status"] == "duplicate_series_month_skipped"), 29
        )

    def test_propane_row_form_missing_and_ambiguous(self) -> None:
        self.assertEqual(propane_row_form(["Propane ......... 1 2 3 4 5 15"]), "missing")
        both = [
            "Propane/Propylene .... 1 2 3 4 5 15",
            "Propane ............ 1 2 3 4 5 15",
            "Propylene .......... 0 0 0 0 0 0",
        ]
        self.assertEqual(propane_row_form(both), "ambiguous_both_forms")

    def test_cached_fetcher_opt_in_and_refuses_exe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            url = urls()[34]
            offline = CachedFetcher(cache_dir, execute_network=False)
            with self.assertRaises(FileNotFoundError):
                offline.fetch_bytes(url)

            class Response:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return b"%PDF cached"

            online = CachedFetcher(
                cache_dir, execute_network=True, delay_seconds=0,
                opener=lambda request, timeout: Response(),
            )
            self.assertEqual(online.fetch_bytes(url), b"%PDF cached")
            self.assertEqual(online.fetch_bytes(url), b"%PDF cached")
            self.assertEqual(online.network_fetches, 1)
            self.assertEqual(online.cache_hits, 1)
            with self.assertRaises(ValueError):
                online.fetch_bytes(url.replace("pdf/table34.pdf", "csv/table34.exe"))
            with self.assertRaises(ValueError):
                online.fetch_bytes("https://example.com/petroleum/supply/annual/volume2/archive/x.pdf")
            with self.assertRaises(ValueError):
                online.fetch_bytes("https://www.eia.gov/petroleum/supply/monthly/archive/x.pdf")

    def test_run_extraction_writes_documented_outputs_from_local_fixtures(self) -> None:
        one = volume()
        table_urls = urls()
        index_html = "".join(
            f'<a href="pdf/table{table}.pdf">PDF</a>'
            f'<a href="csv/table{table}.exe">CSV</a>'
            for table in (13, 34)
        )
        payloads = {
            one.index_url: index_html.encode(),
            table_urls[13]: b"%PDF table13",
            table_urls[34]: b"%PDF table34",
        }

        class FakeFetcher(CachedFetcher):
            def fetch_bytes(self, url: str, *, refresh: bool = False) -> bytes:
                return payloads[url]

        def fake_pdf_text(payload: bytes) -> str:
            return TABLE13 if payload.endswith(b"table13") else TABLE34_EARLY

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = run_extraction(
                project_root=root,
                start_month="2011-08",
                end_month="2011-08",
                fetcher=FakeFetcher(root / "cache"),
                pdf_text_extractor=fake_pdf_text,
            )
            self.assertEqual(summary["volumes_enumerated"], 1)
            self.assertEqual(summary["months"], 1)
            self.assertEqual(summary["rows"], 29)
            self.assertEqual(summary["rows_with_values"], 29)
            self.assertEqual(summary["log_status_counts"]["csv_exe_link_refused"], 2)
            for relative in summary["outputs"]:
                self.assertTrue((root / relative).exists(), relative)
            with (root / "data/intermediate/psa_final_stocks_long.csv").open(
                newline="", encoding="utf-8"
            ) as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(reader.fieldnames, PSA_COLUMNS)
                self.assertEqual(len(list(reader)), 29)
            with (root / "outputs/tables/psa_volume_inventory.csv").open(
                newline="", encoding="utf-8"
            ) as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(reader.fieldnames, VOLUME_COLUMNS)
                inventory = list(reader)
                self.assertEqual(inventory[0]["psa_volume_year"], "2011")
                self.assertEqual(inventory[0]["volume_status"], "index_resolved")


if __name__ == "__main__":
    unittest.main()
