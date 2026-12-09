"""PSM first-release stock extraction for the expanded EIA revision-risk build.

Issues are enumerated deterministically from data months: the PSM issue
month is the data month plus two months (Aug 2011 data is in the Oct 2011
issue; Apr 2025 data is in the Jun 2025 issue, the last archived issue).
Each issue index is read to resolve its Table 25/55 CSV links, so the
extractor does not assume whether an issue uses a ``txt/`` or ``csv/``
folder.

Only first-release values are emitted. One row is written per series and
data month even when a table or series is missing, with ``psm_first``
blank and an explicit extraction status, so coverage can be audited
without silently dropping months. Propane/propylene row form is detected
per issue: early issues publish one combined row, later issues publish
Propane and Propylene separately and the chain value is their sum. The
"Propane, fractionated and ready for sale" subset row is never added.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import time
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from .io_utils import iter_months, parse_month, write_csv_rows
from .source_tables import parse_psm_table25, parse_psm_table55
from .weekly_stocks import SERIES as WEEKLY_SERIES

ARCHIVE_BASE_URL = "https://www.eia.gov/petroleum/supply/monthly/archive/"
TABLE_NUMBERS = (25, 55)
UNIT = "thousand barrels"
LAST_DATA_MONTH = "2025-04"  # Jun 2025 issue; PSM archive ends there.
US_PADD_SUM_TOLERANCE = 2.0  # thousand barrels; published rounding only.

PSM_COLUMNS = [
    "series_id", "product", "geography", "data_month", "psm_issue_month",
    "unit", "psm_first", "source_table", "source_url", "index_url",
    "archive_folder", "derivation", "basis_flag", "defect_flag",
    "validation_flag", "extraction_status",
]
ISSUE_COLUMNS = [
    "data_month", "psm_issue_month", "index_url", "archive_folder",
    "issue_status", "detail",
]
LOG_COLUMNS = [
    "data_month", "psm_issue_month", "source_table", "status",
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
        "crude_commercial": (25, "commercial_crude_stocks", "Ending Stocks / Commercial"),
        "motor_gasoline": (
            55, "motor_gasoline",
            "Motor Gasoline Blending Components + Finished Motor Gasoline",
        ),
        "distillate": (55, "distillate", "Distillate Fuel Oil"),
        "jet_fuel": (55, "jet_fuel", "Kerosene-Type Jet Fuel"),
        "propane_propylene": (55, "propane_propylene", "detected per issue"),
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


def add_months(month: str, count: int) -> str:
    start = parse_month(month)
    if start is None:
        raise ValueError(f"Invalid month: {month}")
    index = start.year * 12 + (start.month - 1) + count
    return date(index // 12, index % 12 + 1, 1).strftime("%Y-%m")


@dataclass(frozen=True)
class PsmIssue:
    data_month: str
    issue_month: str
    index_url: str  # primary candidate; see candidate_index_urls
    archive_folder: str

    @property
    def candidate_index_urls(self) -> tuple[str, ...]:
        """Issue index candidates: .php, with .html for earliest issues."""
        folder = self.archive_folder
        base = f"{ARCHIVE_BASE_URL}{self.issue_month[:4]}/{folder}/psm_{folder}"
        if self.issue_month <= "2011-12":
            return (f"{base}.html", f"{base}.php")
        return (f"{base}.php", f"{base}.html")

    def as_row(self, index_url: str = "", status: str = "enumerated",
               detail: str = "") -> dict[str, object]:
        return {
            "data_month": self.data_month,
            "psm_issue_month": self.issue_month,
            "index_url": index_url or self.index_url,
            "archive_folder": self.archive_folder,
            "issue_status": status,
            "detail": detail,
        }


def enumerate_issues(start_month: str = "2011-08",
                     end_month: str = LAST_DATA_MONTH) -> list[PsmIssue]:
    """Enumerate PSM issues for a data-month range (issue = data + 2)."""
    if parse_month(start_month) is None or parse_month(end_month) is None:
        raise ValueError(f"Invalid month range: {start_month} to {end_month}")
    if start_month > end_month:
        raise ValueError(f"Start month {start_month} is after end month {end_month}")
    if end_month > LAST_DATA_MONTH:
        raise ValueError(
            f"PSM archive ends with the Jun 2025 issue ({LAST_DATA_MONTH} data); "
            f"end month {end_month} has no first-release PSM source."
        )
    issues: list[PsmIssue] = []
    for data_month in iter_months(start_month, end_month):
        issue_month = add_months(data_month, 2)
        folder = issue_month.replace("-", "_")
        issue = PsmIssue(
            data_month=data_month,
            issue_month=issue_month,
            index_url="",
            archive_folder=folder,
        )
        issues.append(PsmIssue(
            data_month=data_month,
            issue_month=issue_month,
            index_url=issue.candidate_index_urls[0],
            archive_folder=folder,
        ))
    return issues


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)


_TABLE_HREF = re.compile(r"(?:^|/)table(?P<table>25|55)\.csv(?:[?#].*)?$", re.IGNORECASE)


def resolve_table_links(html: str, index_url: str) -> dict[int, str]:
    """Resolve Table 25/55 CSV URLs from an issue index page.

    The folder is read from each href (``txt/`` in the earliest verified
    issues, ``csv/`` later), never assumed from the issue date.
    """
    parser = _LinkParser()
    parser.feed(html)
    resolved: dict[int, str] = {}
    for href in parser.links:
        match = _TABLE_HREF.search(urlparse(href).path)
        if not match:
            continue
        resolved.setdefault(int(match.group("table")), urljoin(index_url, href))
    return resolved


def _csv_rows(csv_text: str) -> list[list[str]]:
    return [row for row in csv.reader(io.StringIO(csv_text))
            if row and any(cell.strip() for cell in row)]


def _header_ok(csv_text: str, table: int) -> bool:
    rows = _csv_rows(csv_text)
    if not rows:
        return False
    header = [cell.strip() for cell in rows[0]]
    if table == 25:
        return header[:8] == ["STUB_1", "STUB_2", "1", "2", "3", "4", "5", "Total"]
    if table == 55:
        return header[:7] == ["STUB_1", "1", "2", "3", "4", "5", "U.S. Total"]
    return False


def propane_row_form(csv_text: str) -> str:
    """Detect the propane/propylene row form in one Table 55 CSV.

    Returns ``combined_row``, ``propane_plus_propylene``,
    ``ambiguous_both_forms``, or ``missing``. Exact label matching keeps
    the fractionated-and-ready-for-sale subset row out of the sum.
    """
    labels = {row[0].strip() for row in _csv_rows(csv_text)[1:] if row}
    combined = "Propane/Propylene" in labels
    separate = "Propane" in labels and "Propylene" in labels
    if combined and separate:
        return "ambiguous_both_forms"
    if combined:
        return "combined_row"
    if separate:
        return "propane_plus_propylene"
    return "missing"


def _basis_flags(definition: SeriesDefinition, data_month: str) -> tuple[str, ...]:
    flags: list[str] = []
    if definition.series_id.startswith("crude_commercial_"):
        if data_month < "2016-07":
            flags.append("lease_stocks_included_pre_jul_2016")
        elif data_month <= "2016-09":
            flags.append("lease_stock_basis_mismatch_2016q3")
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


def _derivation(definition: SeriesDefinition, propane_form: str) -> str:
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
    by_product: dict[str, dict[str, float]] = {}
    for row in rows:
        if row["psm_first"] == "":
            continue
        prefix = str(row["series_id"]).rsplit("_stocks_", 1)[0]
        by_product.setdefault(prefix, {})[str(row["geography"])] = float(row["psm_first"])  # type: ignore[arg-type]
    mismatched: set[str] = set()
    for prefix, values in by_product.items():
        geographies = (
            ["PADD 1", "PADD 2", "PADD 3", "PADD 4+5"]
            if prefix == "propane_propylene"
            else ["PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5"]
        )
        if "US" in values and all(geo in values for geo in geographies):
            if abs(values["US"] - sum(values[geo] for geo in geographies)) > US_PADD_SUM_TOLERANCE:
                mismatched.add(prefix)
    for row in rows:
        prefix = str(row["series_id"]).rsplit("_stocks_", 1)[0]
        if prefix in mismatched:
            row["validation_flag"] = "us_padd_sum_mismatch"
            row["defect_flag"] = ";".join(
                flag for flag in (str(row["defect_flag"]), "us_padd_sum_mismatch") if flag
            )


def _log(issue: PsmIssue, table: int, status: str, source_url: str,
         index_url: str, detail: str) -> dict[str, object]:
    return {
        "data_month": issue.data_month,
        "psm_issue_month": issue.issue_month,
        "source_table": table,
        "status": status,
        "source_url": source_url,
        "index_url": index_url,
        "detail": detail,
    }


def extract_issue(
    issue: PsmIssue,
    table_texts: Mapping[int, str],
    table_urls: Mapping[int, str],
    index_url: str = "",
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Extract one PSM issue; always emits 29 rows, blanks when missing."""
    index_url = index_url or issue.index_url
    parsed_by_table: dict[int, dict[str, dict[str, float]]] = {}
    table_status: dict[int, str] = {}
    logs: list[dict[str, object]] = []
    propane_form = "missing"

    for table in TABLE_NUMBERS:
        source_url = table_urls.get(table, "")
        if table not in table_texts:
            table_status[table] = "missing_table_csv"
            logs.append(_log(issue, table, "missing_table_csv", source_url, index_url,
                             "Table CSV was not supplied or could not be fetched."))
            continue
        if not _header_ok(table_texts[table], table):
            table_status[table] = "unparseable_header"
            logs.append(_log(issue, table, "unparseable_header", source_url, index_url,
                             "Table header does not match the verified layout; no values emitted."))
            continue
        if table == 25:
            parsed_by_table[table] = {
                "commercial_crude_stocks":
                    parse_psm_table25(table_texts[table]).get("commercial_crude_stocks", {})
            }
        else:
            propane_form = propane_row_form(table_texts[table])
            parsed = parse_psm_table55(table_texts[table])
            if propane_form in {"ambiguous_both_forms", "missing"}:
                parsed.pop("propane_propylene", None)
            parsed_by_table[table] = parsed
        table_status[table] = "parsed"

    rows: list[dict[str, object]] = []
    emitted_by_table: dict[int, list[str]] = {table: [] for table in TABLE_NUMBERS}
    missing_by_table: dict[int, list[str]] = {table: [] for table in TABLE_NUMBERS}
    for definition in SERIES:
        table = definition.source_table
        value = None
        if table_status.get(table) == "parsed":
            value = _value_for(definition, parsed_by_table.get(table, {}))
        if value is None:
            missing_by_table[table].append(definition.series_id)
            if table_status.get(table) != "parsed":
                status = table_status.get(table, "missing_table_csv")
            elif definition.parser_key == "propane_propylene" and propane_form != "combined_row" \
                    and propane_form != "propane_plus_propylene":
                status = f"propane_row_form_{propane_form}"
            else:
                status = "missing_series"
        else:
            emitted_by_table[table].append(definition.series_id)
            status = "first_print"
        rows.append({
            "series_id": definition.series_id,
            "product": definition.product,
            "geography": definition.geography,
            "data_month": issue.data_month,
            "psm_issue_month": issue.issue_month,
            "unit": UNIT,
            "psm_first": value if value is not None else "",
            "source_table": table,
            "source_url": table_urls.get(table, ""),
            "index_url": index_url,
            "archive_folder": issue.archive_folder,
            "derivation": _derivation(definition, propane_form),
            "basis_flag": ";".join(_basis_flags(definition, issue.data_month)),
            "defect_flag": "",
            "validation_flag": "",
            "extraction_status": status,
        })

    _validation_flags(rows)
    for table in TABLE_NUMBERS:
        if table_status.get(table) != "parsed":
            continue
        missing = missing_by_table[table]
        status = "ok" if not missing else "partial_missing_series"
        detail = f"Emitted {len(emitted_by_table[table])} series rows."
        if table == 55:
            detail += f" Propane/propylene row form: {propane_form}."
        if missing:
            detail += " Missing: " + ",".join(missing)
        warnings = sorted({
            str(row["series_id"]) for row in rows
            if row["source_table"] == table and row["validation_flag"]
        })
        if warnings:
            detail += " US/PADD sum mismatch: " + ",".join(warnings)
        logs.append(_log(issue, table, status, table_urls.get(table, ""), index_url, detail))
    logs.sort(key=lambda row: int(row["source_table"]))  # type: ignore[arg-type]
    return rows, logs


def extract_issues(
    issue_inputs: Iterable[tuple[PsmIssue, Mapping[int, str], Mapping[int, str], str]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Extract many issues and reject duplicate series/data-month rows."""
    rows: list[dict[str, object]] = []
    logs: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for issue, table_texts, table_urls, index_url in issue_inputs:
        issue_rows, issue_logs = extract_issue(issue, table_texts, table_urls, index_url)
        logs.extend(issue_logs)
        for row in issue_rows:
            key = (str(row["series_id"]), str(row["data_month"]))
            if key in seen:
                logs.append(_log(
                    issue, int(row["source_table"]), "duplicate_series_month_skipped",  # type: ignore[arg-type]
                    str(row["source_url"]), index_url,
                    f"Duplicate first-release row skipped for {key[0]} month {key[1]}.",
                ))
                continue
            seen.add(key)
            rows.append(row)
    rows.sort(key=lambda row: (str(row["data_month"]), str(row["series_id"])))
    return rows, logs


class CachedFetcher:
    """Small resumable cache for public EIA PSM archive pages and CSVs."""

    def __init__(
        self,
        cache_dir: Path,
        *,
        execute_network: bool = False,
        delay_seconds: float = 0.25,
        timeout_seconds: float = 30.0,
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
        if not parsed.path.startswith("/petroleum/supply/monthly/archive/"):
            raise ValueError(f"Refusing URL outside PSM archive: {url}")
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

    def fetch_text(self, url: str, *, refresh: bool = False) -> str:
        path = self.cache_path(url)
        if path.exists() and not refresh:
            self.cache_hits += 1
            return _decode(path.read_bytes())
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
        return _decode(payload)


def _decode(payload: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", errors="replace")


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
) -> dict[str, object]:
    """Run the PSM first-release extraction stage and write its outputs."""
    cache_dir = cache_dir or project_root / "data" / "raw" / "psm"
    fetcher = fetcher or CachedFetcher(
        cache_dir, execute_network=execute_network, delay_seconds=delay_seconds
    )
    issues = enumerate_issues(start_month, end_month)
    if limit is not None:
        issues = issues[:limit]

    issue_inputs: list[tuple[PsmIssue, dict[int, str], dict[int, str], str]] = []
    inventory_rows: list[dict[str, object]] = []
    fetch_logs: list[dict[str, object]] = []
    for issue in issues:
        index_url = ""
        issue_html = ""
        errors: list[str] = []
        for candidate in issue.candidate_index_urls:
            try:
                issue_html = fetcher.fetch_text(candidate, refresh=refresh)
                index_url = candidate
                break
            except Exception as exc:  # try the other extension, then log
                errors.append(f"{candidate}: {exc}")
        if not index_url:
            detail = " | ".join(errors)
            inventory_rows.append(issue.as_row(status="issue_index_fetch_failed", detail=detail))
            fetch_logs.append(_log(issue, 0, "issue_index_fetch_failed",
                                   issue.index_url, issue.index_url, detail))
            issue_inputs.append((issue, {}, {}, issue.index_url))
            continue
        inventory_rows.append(issue.as_row(index_url=index_url, status="index_resolved"))
        table_urls = resolve_table_links(issue_html, index_url)
        table_texts: dict[int, str] = {}
        for table in TABLE_NUMBERS:
            if table not in table_urls:
                fetch_logs.append(_log(issue, table, "table_link_not_found", "", index_url,
                                       "No Table CSV link resolved from issue index."))
                continue
            try:
                table_texts[table] = fetcher.fetch_text(table_urls[table], refresh=refresh)
            except Exception as exc:
                fetch_logs.append(_log(issue, table, "table_fetch_failed",
                                       table_urls[table], index_url, str(exc)))
        issue_inputs.append((issue, table_texts, table_urls, index_url))

    rows, extraction_logs = extract_issues(issue_inputs)
    logs = fetch_logs + extraction_logs

    intermediate = project_root / "data" / "intermediate"
    tables = project_root / "outputs" / "tables"
    write_csv_rows(intermediate / "psm_stocks_long.csv", rows, PSM_COLUMNS)
    write_csv_rows(tables / "psm_issue_inventory.csv", inventory_rows, ISSUE_COLUMNS)
    write_csv_rows(tables / "psm_extraction_log.csv", logs, LOG_COLUMNS)

    propane_forms = _counts(
        str(row["derivation"]) for row in rows
        if str(row["series_id"]).startswith("propane_propylene_")
        and row["geography"] == "US"
    )
    summary: dict[str, object] = {
        "start_month": start_month,
        "end_month": end_month,
        "issues_enumerated": len(issues),
        "series": len(SERIES),
        "rows": len(rows),
        "rows_with_values": sum(1 for row in rows if row["psm_first"] != ""),
        "rows_missing_values": sum(1 for row in rows if row["psm_first"] == ""),
        "extraction_status_counts": _counts(str(row["extraction_status"]) for row in rows),
        "propane_derivation_counts_by_issue": propane_forms,
        "validation_warning_rows": sum(1 for row in rows if row["validation_flag"]),
        "log_rows": len(logs),
        "log_status_counts": _counts(str(row["status"]) for row in logs),
        "network_fetches": fetcher.network_fetches,
        "cache_hits": fetcher.cache_hits,
        "outputs": [
            "data/intermediate/psm_stocks_long.csv",
            "outputs/tables/psm_issue_inventory.csv",
            "outputs/tables/psm_extraction_log.csv",
            "outputs/psm_extraction_summary.json",
        ],
    }
    summary_path = project_root / "outputs" / "psm_extraction_summary.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def _counts(values: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))
