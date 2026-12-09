"""PSA final stock extraction for the expanded EIA revision-risk build.

Final values come from Petroleum Supply Annual Volume 2, the final
monthly statistics volume: Table 13 for commercial crude ending stocks
and Table 34 for product stocks, one PDF per table per data year with
one monthly section per month (Table 34 repeats its title on continued
pages). The index "CSV" links resolve to self-extracting .exe archives;
they are never downloaded or executed. PDFs are converted to text with
``pdftotext -layout`` when available.

The defensible final sample ends Dec 2024. Jan-Apr 2025 final basis is
unresolved: no PSA annual volume covers those months, and the
foundation final crude file running to Apr 2025 has no documented
source basis in this project. End months after Dec 2024 are rejected
rather than silently filled from a current-vintage series.

One row is written per series and data month even when a table or
series is missing, with ``final_value`` blank and an explicit
extraction status. Propane/propylene row form is detected per month:
early volumes publish one combined row, later volumes publish Propane
and Propylene separately and the chain value is their sum. The
"Propane, Fractionated and Ready for Sale" subset row is never added.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable, Mapping
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from .io_utils import iter_months, parse_month, write_csv_rows
from .weekly_stocks import SERIES as WEEKLY_SERIES

ARCHIVE_BASE_URL = "https://www.eia.gov/petroleum/supply/annual/volume2/archive/"
TABLE_NUMBERS = (13, 34)
UNIT = "thousand barrels"
FIRST_DATA_MONTH = "2011-01"
LAST_DATA_MONTH = "2024-12"  # Jan-Apr 2025 final basis unresolved.
US_PADD_SUM_TOLERANCE = 2.0  # thousand barrels; published rounding only.
GEOGRAPHIES = ["PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5", "US"]

PSA_COLUMNS = [
    "series_id", "product", "geography", "data_month", "psa_volume_year",
    "unit", "final_value", "source_table", "source_url", "index_url",
    "archive_folder", "derivation", "basis_flag", "defect_flag",
    "validation_flag", "extraction_status",
]
VOLUME_COLUMNS = [
    "psa_volume_year", "first_data_month", "last_data_month", "index_url",
    "archive_folder", "volume_status", "detail",
]
LOG_COLUMNS = [
    "psa_volume_year", "data_month", "source_table", "status",
    "source_url", "index_url", "detail",
]


@dataclass(frozen=True)
class SeriesDefinition:
    series_id: str
    product: str
    geography: str
    source_table: int
    parser_key: str
    derivation: str


def _series() -> tuple[SeriesDefinition, ...]:
    """Reuse the weekly series ids/products/geographies for exact joins."""
    mapping = {
        "crude_commercial": (13, "commercial_crude_stocks", "Ending Stocks / Commercial"),
        "motor_gasoline": (
            34, "motor_gasoline",
            "Motor Gasoline Blending Components + Finished Motor Gasoline",
        ),
        "distillate": (34, "distillate", "Distillate Fuel Oil"),
        "jet_fuel": (34, "jet_fuel", "Kerosene-Type Jet Fuel"),
        "propane_propylene": (34, "propane_propylene", "detected per month"),
    }
    definitions: list[SeriesDefinition] = []
    for weekly in WEEKLY_SERIES:
        prefix = weekly.series_id.rsplit("_stocks_", 1)[0]
        table, parser_key, derivation = mapping[prefix]
        definitions.append(SeriesDefinition(
            series_id=weekly.series_id,
            product=weekly.product,
            geography=weekly.geography,
            source_table=table,
            parser_key=parser_key,
            derivation=derivation,
        ))
    return tuple(definitions)


SERIES = _series()


@dataclass(frozen=True)
class PsaVolume:
    volume_year: int
    months: tuple[str, ...]  # data months requested from this volume

    @property
    def index_url(self) -> str:
        return f"{ARCHIVE_BASE_URL}{self.volume_year}/psa_volume2_{self.volume_year}.php"

    @property
    def archive_folder(self) -> str:
        return str(self.volume_year)

    def as_row(self, status: str = "enumerated", detail: str = "") -> dict[str, object]:
        return {
            "psa_volume_year": self.volume_year,
            "first_data_month": self.months[0] if self.months else "",
            "last_data_month": self.months[-1] if self.months else "",
            "index_url": self.index_url,
            "archive_folder": self.archive_folder,
            "volume_status": status,
            "detail": detail,
        }


def enumerate_volumes(start_month: str = "2011-08",
                      end_month: str = LAST_DATA_MONTH) -> list[PsaVolume]:
    """Enumerate PSA Volume 2 annual volumes covering a data-month range."""
    if parse_month(start_month) is None or parse_month(end_month) is None:
        raise ValueError(f"Invalid month range: {start_month} to {end_month}")
    if start_month > end_month:
        raise ValueError(f"Start month {start_month} is after end month {end_month}")
    if start_month < FIRST_DATA_MONTH:
        raise ValueError(
            f"PSA extraction starts with the 2011 volume; start month "
            f"{start_month} is before {FIRST_DATA_MONTH}."
        )
    if end_month > LAST_DATA_MONTH:
        raise ValueError(
            f"Final basis after {LAST_DATA_MONTH} is unresolved: no PSA "
            f"annual volume covers Jan-Apr 2025 and no final-equivalent "
            f"basis is documented. End month {end_month} is rejected; "
            f"treat any 2025 extension as a separate sensitivity."
        )
    by_year: dict[int, list[str]] = {}
    for month in iter_months(start_month, end_month):
        by_year.setdefault(int(month[:4]), []).append(month)
    return [PsaVolume(year, tuple(months)) for year, months in sorted(by_year.items())]


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)


_TABLE_HREF = re.compile(
    r"(?:^|/)(?P<folder>pdf|csv)/table(?P<table>13|34)\.(?P<ext>pdf|csv|exe)(?:[?#].*)?$",
    re.IGNORECASE,
)


def resolve_table_links(html: str, index_url: str) -> dict[int, dict[str, str]]:
    """Resolve Table 13/34 links from a volume index page.

    Returns ``{table: {"pdf": url, "csv": url, "exe": url}}`` with only
    the kinds actually linked. The index labels the .exe links "CSV";
    they are classified by extension so they can be refused explicitly.
    """
    parser = _LinkParser()
    parser.feed(html)
    resolved: dict[int, dict[str, str]] = {}
    for href in parser.links:
        match = _TABLE_HREF.search(urlparse(href).path)
        if not match:
            continue
        table = int(match.group("table"))
        kind = match.group("ext").lower()
        resolved.setdefault(table, {}).setdefault(kind, urljoin(index_url, href))
    return resolved


_MONTH_NAMES = {
    "January": 1, "February": 2, "March": 3, "April": 4, "May": 5,
    "June": 6, "July": 7, "August": 8, "September": 9, "October": 10,
    "November": 11, "December": 12,
}
_TITLE = re.compile(
    r"Table\s+(?P<table>13|34)\.\s+.*,\s+(?P<month>" + "|".join(_MONTH_NAMES) +
    r")\s+(?P<year>\d{4})\b"
)
_VALUE_TOKEN = re.compile(r"^-?\d{1,3}(?:,\d{3})*$|^-?\d+$")
_MISSING_TOKENS = {"-", "--", "–", "––", "—", "W", "NA", "N/A"}


def _split_month_sections(text: str, table: int) -> dict[str, list[str]]:
    """Split PDF text into per-month line lists by repeated table title.

    Table 34 repeats its title on continued pages, so sections for the
    same month are concatenated in page order.
    """
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        match = _TITLE.search(line)
        if match and int(match.group("table")) == table:
            current = f"{match.group('year')}-{_MONTH_NAMES[match.group('month')]:02d}"
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    return sections


def _row_values(lines: list[str], label: str, *,
                after_heading: str | None = None) -> list[float | None] | None:
    """First ``label .... values`` row in a month section.

    Labels may carry a footnote digit (``Distillate Fuel Oil2``).
    Values are the first six value/missing tokens after the dotted
    leader; a wrapped row continues onto the next line. Returns None
    when the label is absent, else a six-element list with None for
    published missing markers.
    """
    pattern = re.compile(
        r"^\s*" + re.escape(label) + r"\d?\s*(?:\.\s*){3,}(?P<rest>.*)$"
    )
    seen_heading = after_heading is None
    for index, line in enumerate(lines):
        if not seen_heading:
            if line.strip().rstrip(".").strip() == after_heading:
                seen_heading = True
            continue
        match = pattern.match(line)
        if not match:
            continue
        tokens = match.group("rest").split()
        values: list[float | None] = []
        cursor = index
        while len(values) < 6:
            for token in tokens:
                if len(values) >= 6:
                    break
                cleaned = token.strip()
                if _VALUE_TOKEN.match(cleaned):
                    values.append(float(cleaned.replace(",", "")))
                elif cleaned in _MISSING_TOKENS:
                    values.append(None)
                elif values:
                    # Trailing daily-average dashes or next-row text.
                    break
            if len(values) >= 6:
                break
            cursor += 1
            if cursor >= len(lines):
                break
            continuation = lines[cursor]
            if re.search(r"(?:\.\s*){3,}", continuation):
                break  # next labelled row; this row is short
            tokens = continuation.split()
            if not tokens:
                break
        return (values + [None] * 6)[:6]
    return None


def _geography_values(values: list[float | None] | None) -> dict[str, float]:
    if values is None:
        return {}
    return {geo: value for geo, value in zip(GEOGRAPHIES, values) if value is not None}


def _sum_components(first: dict[str, float],
                    second: dict[str, float]) -> dict[str, float]:
    return {geo: first[geo] + second[geo] for geo in GEOGRAPHIES
            if geo in first and geo in second}


def parse_psa_table13_text(text: str) -> dict[str, dict[str, dict[str, float]]]:
    """Commercial crude ending stocks by month and geography.

    The Commercial row is read only inside the Ending Stocks section;
    Commercial also appears under Imports and Stock Change. In the
    2011-2014 volumes Commercial includes the Lease sub-row, so Lease is
    subtracted by geography to put final crude on the ex-lease basis
    used from the 2015 volume onward and in the foundation file.
    """
    result: dict[str, dict[str, dict[str, float]]] = {}
    for month, lines in _split_month_sections(text, 13).items():
        commercial = _geography_values(
            _row_values(lines, "Commercial", after_heading="Ending Stocks")
        )
        lease = _geography_values(
            _row_values(lines, "Lease", after_heading="Ending Stocks")
        )
        if lease:
            commercial = {
                geo: value - lease[geo]
                for geo, value in commercial.items() if geo in lease
            }
        result[month] = {"commercial_crude_stocks": commercial}
    return result


_TABLE34_LABELS = {
    "Motor Gasoline Blending Components": "blending_components",
    "Finished Motor Gasoline": "finished_motor_gasoline",
    "Distillate Fuel Oil": "distillate",
    "Kerosene-Type Jet Fuel": "jet_fuel",
    "Propane/Propylene": "propane_propylene_combined",
    "Propane": "propane",
    "Propylene": "propylene",
}


def propane_row_form(lines: list[str]) -> str:
    """Detect the propane/propylene row form in one Table 34 month.

    Exact label matching keeps the fractionated-and-ready-for-sale
    subset row out of the sum.
    """
    combined = _row_values(lines, "Propane/Propylene") is not None
    separate = (
        _row_values(lines, "Propane") is not None
        and _row_values(lines, "Propylene") is not None
    )
    if combined and separate:
        return "ambiguous_both_forms"
    if combined:
        return "combined_row"
    if separate:
        return "propane_plus_propylene"
    return "missing"


def parse_psa_table34_text(
    text: str,
) -> dict[str, tuple[dict[str, dict[str, float]], str]]:
    """Product stocks by month: (parser-key values, propane row form)."""
    result: dict[str, tuple[dict[str, dict[str, float]], str]] = {}
    for month, lines in _split_month_sections(text, 34).items():
        found = {
            key: _geography_values(_row_values(lines, label))
            for label, key in _TABLE34_LABELS.items()
        }
        parsed: dict[str, dict[str, float]] = {}
        if found["distillate"]:
            parsed["distillate"] = found["distillate"]
        if found["jet_fuel"]:
            parsed["jet_fuel"] = found["jet_fuel"]
        if found["blending_components"] and found["finished_motor_gasoline"]:
            parsed["motor_gasoline"] = _sum_components(
                found["blending_components"], found["finished_motor_gasoline"]
            )
        form = propane_row_form(lines)
        if form == "combined_row" and found["propane_propylene_combined"]:
            parsed["propane_propylene"] = found["propane_propylene_combined"]
        elif form == "propane_plus_propylene":
            parsed["propane_propylene"] = _sum_components(
                found["propane"], found["propylene"]
            )
        result[month] = (parsed, form)
    return result


def _basis_flags(definition: SeriesDefinition, data_month: str) -> tuple[str, ...]:
    flags: list[str] = []
    if definition.series_id.startswith("crude_commercial_"):
        # After subtracting the Lease sub-row in 2011-2014 volumes,
        # PSA final crude excludes lease stocks throughout. Weekly and
        # PSM first prints included them before the 2016 change.
        if data_month <= "2014-12":
            flags.append("psa_commercial_minus_lease_subrow_ex_lease_basis")
        if data_month < "2016-10":
            flags.append("final_excludes_lease_stocks_weekly_psm_include_pre_oct_2016")
    if definition.series_id.startswith("propane_propylene_"):
        if data_month < "2020-01":
            flags.append("terminal_propylene_included_pre_jan_2020")
        elif data_month == "2020-01":
            flags.append("coverage_break_terminal_propylene_removed_psm")
        if data_month == "2022-01":
            flags.append("coverage_break_hgl_end_user_storage_added")
        if data_month >= "2022-01":
            flags.append("hgl_end_user_storage_included_from_jan_2022")
    return tuple(flags)


def _derivation(definition: SeriesDefinition, propane_form: str,
                data_month: str = "") -> str:
    if definition.parser_key == "commercial_crude_stocks" and data_month <= "2014-12":
        return "Ending Stocks / Commercial minus Lease sub-row"
    if definition.parser_key != "propane_propylene":
        return definition.derivation
    if propane_form == "combined_row":
        return "Propane/Propylene combined row"
    if propane_form == "propane_plus_propylene":
        return "Propane + Propylene (refinery only)"
    return "propane/propylene row form not resolved"


def _value_for(definition: SeriesDefinition,
               parsed: Mapping[str, Mapping[str, float]]) -> float | None:
    values = parsed.get(definition.parser_key, {})
    if definition.geography == "PADD 4+5":
        padd4 = values.get("PADD 4")
        padd5 = values.get("PADD 5")
        if padd4 is None or padd5 is None:
            return None
        return padd4 + padd5
    return values.get(definition.geography)


def _validation_flags(rows: list[dict[str, object]]) -> None:
    """Flag US totals that do not match the sum of PADDs within rounding."""
    by_month_product: dict[tuple[str, str], dict[str, float]] = {}
    for row in rows:
        if row["final_value"] == "":
            continue
        prefix = str(row["series_id"]).rsplit("_stocks_", 1)[0]
        key = (str(row["data_month"]), prefix)
        by_month_product.setdefault(key, {})[str(row["geography"])] = float(row["final_value"])  # type: ignore[arg-type]
    mismatched: set[tuple[str, str]] = set()
    for (month, prefix), values in by_month_product.items():
        geographies = (
            ["PADD 1", "PADD 2", "PADD 3", "PADD 4+5"]
            if prefix == "propane_propylene"
            else ["PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5"]
        )
        if "US" in values and all(geo in values for geo in geographies):
            if abs(values["US"] - sum(values[geo] for geo in geographies)) > US_PADD_SUM_TOLERANCE:
                mismatched.add((month, prefix))
    for row in rows:
        prefix = str(row["series_id"]).rsplit("_stocks_", 1)[0]
        if (str(row["data_month"]), prefix) in mismatched:
            row["validation_flag"] = "us_padd_sum_mismatch"
            row["defect_flag"] = ";".join(
                flag for flag in (str(row["defect_flag"]), "us_padd_sum_mismatch") if flag
            )


def _log(volume: PsaVolume, table: int, status: str, source_url: str,
         detail: str, data_month: str = "") -> dict[str, object]:
    return {
        "psa_volume_year": volume.volume_year,
        "data_month": data_month,
        "source_table": table,
        "status": status,
        "source_url": source_url,
        "index_url": volume.index_url,
        "detail": detail,
    }


def extract_volume(
    volume: PsaVolume,
    table_texts: Mapping[int, str],
    table_urls: Mapping[int, str],
    table_statuses: Mapping[int, str] | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Extract one PSA volume; always emits 29 rows per requested month."""
    table_statuses = table_statuses or {}
    parsed13 = parse_psa_table13_text(table_texts[13]) if 13 in table_texts else {}
    parsed34 = parse_psa_table34_text(table_texts[34]) if 34 in table_texts else {}
    logs: list[dict[str, object]] = []

    for table in TABLE_NUMBERS:
        if table not in table_texts:
            status = table_statuses.get(table, "missing_table_pdf")
            logs.append(_log(volume, table, status, table_urls.get(table, ""),
                             "Table PDF text was not supplied or could not be extracted."))

    rows: list[dict[str, object]] = []
    for month in volume.months:
        month34, propane_form = parsed34.get(month, ({}, "missing"))
        parsed_by_table = {
            13: parsed13.get(month, {}),
            34: month34,
        }
        for definition in SERIES:
            table = definition.source_table
            value = None
            if table in table_texts:
                value = _value_for(definition, parsed_by_table.get(table, {}))
            if value is None:
                if table not in table_texts:
                    status = table_statuses.get(table, "missing_table_pdf")
                elif month not in (parsed13 if table == 13 else parsed34):
                    status = "missing_month_section"
                elif definition.parser_key == "propane_propylene" and propane_form not in {
                    "combined_row", "propane_plus_propylene"
                }:
                    status = f"propane_row_form_{propane_form}"
                else:
                    status = "missing_series"
            else:
                status = "final"
            rows.append({
                "series_id": definition.series_id,
                "product": definition.product,
                "geography": definition.geography,
                "data_month": month,
                "psa_volume_year": volume.volume_year,
                "unit": UNIT,
                "final_value": value if value is not None else "",
                "source_table": table,
                "source_url": table_urls.get(table, ""),
                "index_url": volume.index_url,
                "archive_folder": volume.archive_folder,
                "derivation": _derivation(definition, propane_form, month),
                "basis_flag": ";".join(_basis_flags(definition, month)),
                "defect_flag": "",
                "validation_flag": "",
                "extraction_status": status,
            })

    _validation_flags(rows)
    for table in TABLE_NUMBERS:
        if table not in table_texts:
            continue
        table_rows = [row for row in rows if row["source_table"] == table]
        emitted = sum(1 for row in table_rows if row["final_value"] != "")
        missing_months = sorted({
            str(row["data_month"]) for row in table_rows
            if row["extraction_status"] == "missing_month_section"
        })
        status = "ok" if emitted == len(table_rows) else "partial_missing_series"
        detail = f"Emitted {emitted} of {len(table_rows)} series-month rows."
        if table == 34:
            forms = _counts(
                parsed34.get(month, ({}, "missing"))[1] for month in volume.months
            )
            detail += f" Propane/propylene row forms by month: {forms}."
        if missing_months:
            detail += " Missing month sections: " + ",".join(missing_months)
        warnings = sorted({
            f"{row['data_month']}:{row['series_id']}" for row in table_rows
            if row["validation_flag"]
        })
        if warnings:
            detail += " US/PADD sum mismatch: " + ",".join(warnings)
        logs.append(_log(volume, table, status, table_urls.get(table, ""), detail))
    logs.sort(key=lambda row: int(row["source_table"]))  # type: ignore[arg-type]
    return rows, logs


def extract_volumes(
    volume_inputs: Iterable[tuple[PsaVolume, Mapping[int, str], Mapping[int, str],
                                   Mapping[int, str]]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Extract many volumes and reject duplicate series/data-month rows."""
    rows: list[dict[str, object]] = []
    logs: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for volume, table_texts, table_urls, table_statuses in volume_inputs:
        volume_rows, volume_logs = extract_volume(
            volume, table_texts, table_urls, table_statuses
        )
        logs.extend(volume_logs)
        for row in volume_rows:
            key = (str(row["series_id"]), str(row["data_month"]))
            if key in seen:
                logs.append(_log(
                    volume, int(row["source_table"]), "duplicate_series_month_skipped",  # type: ignore[arg-type]
                    str(row["source_url"]),
                    f"Duplicate final row skipped for {key[0]} month {key[1]}.",
                    data_month=key[1],
                ))
                continue
            seen.add(key)
            rows.append(row)
    rows.sort(key=lambda row: (str(row["data_month"]), str(row["series_id"])))
    return rows, logs


def pdftotext_extract(payload: bytes) -> str:
    """Convert PDF bytes to layout text with poppler's pdftotext."""
    if not payload.startswith(b"%PDF"):
        raise ValueError("Payload is not a PDF (missing %PDF header).")
    executable = shutil.which("pdftotext")
    if executable is None:
        raise RuntimeError(
            "pdftotext (poppler) not found on PATH; install poppler or "
            "supply cached PDF text through a custom extractor."
        )
    completed = subprocess.run(
        [executable, "-layout", "-", "-"],
        input=payload, capture_output=True, timeout=120, check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"pdftotext failed with exit {completed.returncode}: "
            + completed.stderr.decode("utf-8", errors="replace")[:300]
        )
    return completed.stdout.decode("utf-8", errors="replace")


class CachedFetcher:
    """Small resumable cache for public EIA PSA Volume 2 pages and PDFs.

    Only https://www.eia.gov/petroleum/supply/annual/volume2/archive/
    URLs are accepted, and .exe links are refused outright: the index
    "CSV" links are self-extracting archives and are never downloaded
    or executed.
    """

    def __init__(
        self,
        cache_dir: Path,
        *,
        execute_network: bool = False,
        delay_seconds: float = 0.25,
        timeout_seconds: float = 60.0,
        opener: Callable[..., object] = urlopen,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cache_dir = cache_dir
        self.execute_network = execute_network
        self.delay_seconds = delay_seconds
        self.timeout_seconds = timeout_seconds
        self.opener = opener
        self.sleep = sleep
        self.network_fetches = 0
        self.cache_hits = 0

    def cache_path(self, url: str) -> Path:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "www.eia.gov":
            raise ValueError(f"Refusing non-EIA URL: {url}")
        if not parsed.path.startswith("/petroleum/supply/annual/volume2/archive/"):
            raise ValueError(f"Refusing URL outside PSA Volume 2 archive: {url}")
        if parsed.path.lower().endswith(".exe"):
            raise ValueError(f"Refusing .exe archive link: {url}")
        relative = parsed.path.lstrip("/")
        if relative.endswith("/"):
            # Directory URLs (e.g. the archive index) must not cache as a
            # file named like the directory, or every child path fails
            # with NotADirectoryError when its parent is created.
            relative += "index.html"
        if parsed.query:
            digest = hashlib.sha256(parsed.query.encode("utf-8")).hexdigest()[:12]
            relative = f"{relative}__{digest}"
        return self.cache_dir / relative

    def fetch_bytes(self, url: str, *, refresh: bool = False) -> bytes:
        path = self.cache_path(url)
        if path.exists() and not refresh:
            self.cache_hits += 1
            return path.read_bytes()
        if not self.execute_network:
            raise FileNotFoundError(
                f"Not in cache and network execution is disabled: {url} (expected {path})"
            )
        request = Request(url, headers={"User-Agent": "EIARevisionRisk/1.0 public EIA archive research"})
        with self.opener(request, timeout=self.timeout_seconds) as response:  # type: ignore[operator]
            payload = response.read()  # type: ignore[union-attr]
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(payload)
        temporary.replace(path)
        self.network_fetches += 1
        if self.delay_seconds:
            self.sleep(self.delay_seconds)
        return payload

    def fetch_text(self, url: str, *, refresh: bool = False) -> str:
        return _decode(self.fetch_bytes(url, refresh=refresh))


def _decode(payload: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", errors="replace")


def _final_crude_comparison(project_root: Path,
                            rows: list[dict[str, object]]) -> dict[str, object]:
    """Compare extracted US commercial crude with the foundation file.

    Validation only: final_crude_stocks.csv is never a source for the
    extracted values, and its Jan-Apr 2025 rows stay outside the PSA
    sample.
    """
    path = project_root / "data" / "input" / "final_crude_stocks.csv"
    if not path.exists():
        return {"status": "foundation_file_not_found"}
    foundation: dict[str, float] = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            month = str(row.get("data_month", ""))[:7]
            try:
                foundation[month] = float(row["final_commercial_kb"])
            except (KeyError, TypeError, ValueError):
                continue
    compared = 0
    mismatched: list[str] = []
    max_abs_diff = 0.0
    for row in rows:
        if row["series_id"] != "crude_commercial_stocks_us" or row["final_value"] == "":
            continue
        month = str(row["data_month"])
        if month not in foundation:
            continue
        compared += 1
        diff = abs(float(row["final_value"]) - foundation[month])  # type: ignore[arg-type]
        max_abs_diff = max(max_abs_diff, diff)
        if diff > US_PADD_SUM_TOLERANCE:
            mismatched.append(month)
    return {
        "status": "compared" if compared else "no_overlapping_extracted_values",
        "months_compared": compared,
        "mismatched_months": mismatched,
        "max_abs_diff_thousand_barrels": max_abs_diff,
    }


def run_extraction(
    *,
    project_root: Path,
    start_month: str = "2011-08",
    end_month: str = LAST_DATA_MONTH,
    cache_dir: Path | None = None,
    execute_network: bool = False,
    refresh: bool = False,
    delay_seconds: float = 0.25,
    limit: int | None = None,
    fetcher: CachedFetcher | None = None,
    pdf_text_extractor: Callable[[bytes], str] = pdftotext_extract,
) -> dict[str, object]:
    """Run the PSA final extraction stage and write its outputs."""
    cache_dir = cache_dir or project_root / "data" / "raw" / "psa"
    fetcher = fetcher or CachedFetcher(
        cache_dir, execute_network=execute_network, delay_seconds=delay_seconds
    )
    volumes = enumerate_volumes(start_month, end_month)
    if limit is not None:
        volumes = volumes[:limit]

    volume_inputs: list[tuple[PsaVolume, dict[int, str], dict[int, str], dict[int, str]]] = []
    inventory_rows: list[dict[str, object]] = []
    fetch_logs: list[dict[str, object]] = []
    for volume in volumes:
        try:
            index_html = fetcher.fetch_text(volume.index_url, refresh=refresh)
        except Exception as exc:
            detail = str(exc)
            inventory_rows.append(volume.as_row(status="volume_index_fetch_failed",
                                                detail=detail))
            fetch_logs.append(_log(volume, 0, "volume_index_fetch_failed",
                                   volume.index_url, detail))
            volume_inputs.append((volume, {}, {}, {}))
            continue
        inventory_rows.append(volume.as_row(status="index_resolved"))
        links = resolve_table_links(index_html, volume.index_url)
        table_texts: dict[int, str] = {}
        table_urls: dict[int, str] = {}
        table_statuses: dict[int, str] = {}
        for table in TABLE_NUMBERS:
            kinds = links.get(table, {})
            if "exe" in kinds:
                fetch_logs.append(_log(
                    volume, table, "csv_exe_link_refused", kinds["exe"],
                    "Index CSV link is a self-extracting .exe archive; "
                    "not downloaded or executed. PDF route used.",
                ))
            if "pdf" not in kinds:
                if "csv" in kinds:
                    table_statuses[table] = "unsupported_csv_layout"
                    fetch_logs.append(_log(
                        volume, table, "unsupported_csv_layout", kinds["csv"],
                        "Plain CSV link found but its layout is unverified; "
                        "no values emitted until it is checked.",
                    ))
                else:
                    table_statuses[table] = "table_link_not_found"
                    fetch_logs.append(_log(volume, table, "table_link_not_found", "",
                                           "No Table PDF link resolved from volume index."))
                continue
            table_urls[table] = kinds["pdf"]
            try:
                payload = fetcher.fetch_bytes(kinds["pdf"], refresh=refresh)
                table_texts[table] = pdf_text_extractor(payload)
            except Exception as exc:
                table_statuses[table] = "pdf_text_extraction_failed"
                fetch_logs.append(_log(volume, table, "pdf_text_extraction_failed",
                                       kinds["pdf"], str(exc)))
        volume_inputs.append((volume, table_texts, table_urls, table_statuses))

    rows, extraction_logs = extract_volumes(volume_inputs)
    logs = fetch_logs + extraction_logs

    intermediate = project_root / "data" / "intermediate"
    tables = project_root / "outputs" / "tables"
    write_csv_rows(intermediate / "psa_final_stocks_long.csv", rows, PSA_COLUMNS)
    write_csv_rows(tables / "psa_volume_inventory.csv", inventory_rows, VOLUME_COLUMNS)
    write_csv_rows(tables / "psa_extraction_log.csv", logs, LOG_COLUMNS)

    propane_forms = _counts(
        str(row["derivation"]) for row in rows
        if str(row["series_id"]).startswith("propane_propylene_")
        and row["geography"] == "US"
    )
    summary: dict[str, object] = {
        "start_month": start_month,
        "end_month": end_month,
        "volumes_enumerated": len(volumes),
        "months": sum(len(volume.months) for volume in volumes),
        "series": len(SERIES),
        "rows": len(rows),
        "rows_with_values": sum(1 for row in rows if row["final_value"] != ""),
        "rows_missing_values": sum(1 for row in rows if row["final_value"] == ""),
        "extraction_status_counts": _counts(str(row["extraction_status"]) for row in rows),
        "propane_derivation_counts_by_month": propane_forms,
        "validation_warning_rows": sum(1 for row in rows if row["validation_flag"]),
        "final_crude_foundation_comparison": _final_crude_comparison(project_root, rows),
        "unresolved_final_months": "2025-01 to 2025-04 (no PSA volume; basis undocumented)",
        "log_rows": len(logs),
        "log_status_counts": _counts(str(row["status"]) for row in logs),
        "network_fetches": fetcher.network_fetches,
        "cache_hits": fetcher.cache_hits,
        "outputs": [
            "data/intermediate/psa_final_stocks_long.csv",
            "outputs/tables/psa_volume_inventory.csv",
            "outputs/tables/psa_extraction_log.csv",
            "outputs/psa_extraction_summary.json",
        ],
    }
    summary_path = project_root / "outputs" / "psa_extraction_summary.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def _counts(values: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))
