"""Weekly WPSR stock extraction for the expanded EIA revision-risk build.

The archive index is the enumeration source. Each issue index is then
read to resolve its Table 4/5/6 CSV links, so the extractor does not
assume whether an issue uses a ``csv/`` or ``download/`` folder.

Only first-print values are emitted. A table whose header week differs
from the archive-index expected week is logged and skipped rather than
being relabelled; this is how the duplicate 3 Jul 2019 stock tables are
handled. Monthly alignment chooses the latest available first-print
week ending inside the data month and flags any fallback from the last
Friday of that month.
"""
from __future__ import annotations

import calendar
import csv
import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from .io_utils import write_csv_rows
from .source_tables import (
    parse_wpsr_table4_crude,
    parse_wpsr_table5_motor_gasoline,
    parse_wpsr_table6,
)

ARCHIVE_INDEX_URL = "https://www.eia.gov/petroleum/supply/weekly/archive/"
TABLE_NUMBERS = (4, 5, 6)
UNIT = "thousand barrels"

WEEKLY_COLUMNS = [
    "series_id", "product", "geography", "unit", "week_ending",
    "release_date", "source_table", "source_url", "index_url",
    "archive_folder", "value_thousand_barrels", "basis_flag",
    "defect_flag", "extraction_status",
]
ALIGNED_COLUMNS = [
    "series_id", "product", "geography", "data_month", "unit",
    "weekly_first", "week_ending", "release_date", "source_table",
    "source_url", "basis_flag", "defect_flag", "alignment_status",
]
ISSUE_COLUMNS = [
    "release_date", "expected_week_ending", "index_url",
    "archive_folder", "issue_flags",
]
LOG_COLUMNS = [
    "release_date", "expected_week_ending", "actual_week_ending",
    "source_table", "status", "source_url", "index_url", "detail",
]


@dataclass(frozen=True)
class SeriesDefinition:
    series_id: str
    product: str
    geography: str
    source_table: int
    parser_key: str


def _series() -> tuple[SeriesDefinition, ...]:
    definitions: list[SeriesDefinition] = []
    groups = [
        ("crude_commercial", "Commercial crude oil stocks excluding SPR", 4, "crude",
         ["US", "PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5"]),
        ("motor_gasoline", "Total motor gasoline stocks", 5, "motor_gasoline",
         ["US", "PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5"]),
        ("distillate", "Distillate fuel oil stocks", 6, "Distillate Fuel Oil",
         ["US", "PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5"]),
        ("jet_fuel", "Kerosene-type jet fuel stocks", 6, "Kerosene-Type Jet Fuel",
         ["US", "PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5"]),
        ("propane_propylene", "Propane/propylene stocks", 6, "Propane/Propylene",
         ["US", "PADD 1", "PADD 2", "PADD 3", "PADD 4+5"]),
    ]
    suffix = {
        "US": "us", "PADD 1": "padd1", "PADD 2": "padd2",
        "PADD 3": "padd3", "PADD 4": "padd4", "PADD 5": "padd5",
        "PADD 4+5": "padd45",
    }
    for prefix, product, table, parser_key, geographies in groups:
        for geography in geographies:
            definitions.append(SeriesDefinition(
                series_id=f"{prefix}_stocks_{suffix[geography]}",
                product=product,
                geography=geography,
                source_table=table,
                parser_key=parser_key,
            ))
    return tuple(definitions)


SERIES = _series()


@dataclass(frozen=True)
class WpsrIssue:
    release_date: date
    expected_week_ending: date | None
    index_url: str
    archive_folder: str
    issue_flags: tuple[str, ...] = ()

    def as_row(self) -> dict[str, object]:
        return {
            "release_date": self.release_date.isoformat(),
            "expected_week_ending": self.expected_week_ending.isoformat() if self.expected_week_ending else "",
            "index_url": self.index_url,
            "archive_folder": self.archive_folder,
            "issue_flags": ";".join(self.issue_flags),
        }


KNOWN_ISSUE_FLAGS: dict[str, tuple[str, ...]] = {
    "2013_10_21": ("oct_2013_shutdown_makeup_release",),
    "2019_07_03": ("duplicate_stock_tables_missing_2019_06_28_first_print",),
    "2022_06_17_data": ("delayed_release_nonstandard_folder",),
    "2023_11_03_data": ("delayed_release_nonstandard_folder",),
}
KNOWN_RELEASE_DATES = {
    "2022_06_17_data": date(2022, 6, 29),
    "2023_11_03_data": date(2023, 11, 15),
}
KNOWN_EXPECTED_WEEKS = {
    "2013_10_21": date(2013, 10, 11),
    "2019_07_03": date(2019, 6, 28),
    "2022_06_17_data": date(2022, 6, 17),
    "2023_11_03_data": date(2023, 11, 3),
}

_MONTHS = {name: index for index, name in enumerate(calendar.month_name) if name}
_ISSUE_HREF = re.compile(
    r"/archive/(?P<year>\d{4})/(?P<folder>(?P<folder_date>\d{4}_\d{2}_\d{2})(?P<data_suffix>_data)?)"
    r"/wpsr_(?P=folder)\.(?:php|html)(?:[?#].*)?$",
    re.IGNORECASE,
)
_TABLE_HREF = re.compile(r"(?:^|/)table(?P<table>[456])\.csv(?:[?#].*)?$", re.IGNORECASE)


class _TableAndLinkParser(HTMLParser):
    """Collect table rows/cells and every anchor with its row context."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[dict[str, object]]] = []
        self.links: list[tuple[str, str]] = []
        self._row: list[dict[str, object]] | None = None
        self._cell: dict[str, object] | None = None
        self._link_href: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = {"text_parts": [], "links": []}
        elif tag == "a" and attr.get("href"):
            self._link_href = attr["href"]
            self._link_text = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell["text_parts"].append(data)  # type: ignore[union-attr]
        if self._link_href is not None:
            self._link_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._link_href is not None:
            link = (self._link_href, " ".join("".join(self._link_text).split()))
            self.links.append(link)
            if self._cell is not None:
                self._cell["links"].append(link)  # type: ignore[union-attr]
            self._link_href = None
            self._link_text = []
        elif tag in {"td", "th"} and self._row is not None and self._cell is not None:
            self._cell["text"] = " ".join("".join(self._cell.pop("text_parts")).split())  # type: ignore[arg-type]
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def _parse_archive_data_ending(text: str, release_date: date, row_month: int | None) -> date | None:
    text = text.strip()
    match = re.fullmatch(r"(?:(\d{1,2})/)?(\d{1,2})", text)
    if not match:
        return None
    month = int(match.group(1)) if match.group(1) else (row_month or release_date.month)
    day = int(match.group(2))
    year = release_date.year
    if month == 12 and release_date.month == 1:
        year -= 1
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_archive_index(html: str, base_url: str = ARCHIVE_INDEX_URL) -> list[WpsrIssue]:
    """Enumerate WPSR issues from the EIA archive index HTML.

    Release and expected week-ending dates come from the archive table
    cells. Folder dates and the documented defect registry are used as
    cross-checks/fallbacks, especially for delayed ``_data`` folders.
    """
    parser = _TableAndLinkParser()
    parser.feed(html)
    issues: dict[str, WpsrIssue] = {}
    current_month: int | None = None

    for row in parser.rows:
        if row and str(row[0].get("text", "")) in _MONTHS:
            current_month = _MONTHS[str(row[0]["text"])]
        for cell_index, cell in enumerate(row):
            for href, link_text in cell.get("links", []):  # type: ignore[union-attr]
                absolute = urljoin(base_url, href)
                match = _ISSUE_HREF.search(urlparse(absolute).path)
                if not match:
                    continue
                folder = match.group("folder")
                folder_date = date.fromisoformat(match.group("folder_date").replace("_", "-"))
                is_data_folder = bool(match.group("data_suffix"))

                if folder in KNOWN_RELEASE_DATES:
                    release_date = KNOWN_RELEASE_DATES[folder]
                elif is_data_folder:
                    # The archive row month and link day carry the release
                    # date for a delayed data folder.
                    try:
                        release_date = date(folder_date.year, current_month or folder_date.month, int(link_text))
                    except (TypeError, ValueError):
                        release_date = folder_date
                else:
                    release_date = folder_date

                expected = KNOWN_EXPECTED_WEEKS.get(folder)
                if expected is None and is_data_folder:
                    expected = folder_date
                if expected is None and cell_index + 1 < len(row):
                    expected = _parse_archive_data_ending(
                        str(row[cell_index + 1].get("text", "")), release_date, current_month
                    )
                issues[absolute] = WpsrIssue(
                    release_date=release_date,
                    expected_week_ending=expected,
                    index_url=absolute,
                    archive_folder=folder,
                    issue_flags=KNOWN_ISSUE_FLAGS.get(folder, ()),
                )

    # Fallback for index markup that does not expose issue links in table
    # cells. Expected weeks then come from table headers during extraction.
    if not issues:
        for href, _text in parser.links:
            absolute = urljoin(base_url, href)
            match = _ISSUE_HREF.search(urlparse(absolute).path)
            if not match:
                continue
            folder = match.group("folder")
            folder_date = date.fromisoformat(match.group("folder_date").replace("_", "-"))
            is_data_folder = bool(match.group("data_suffix"))
            issues[absolute] = WpsrIssue(
                release_date=KNOWN_RELEASE_DATES.get(folder, folder_date),
                expected_week_ending=KNOWN_EXPECTED_WEEKS.get(folder, folder_date if is_data_folder else None),
                index_url=absolute,
                archive_folder=folder,
                issue_flags=KNOWN_ISSUE_FLAGS.get(folder, ()),
            )

    return sorted(
        issues.values(),
        key=lambda issue: (issue.expected_week_ending or issue.release_date, issue.release_date, issue.index_url),
    )


def filter_issues(issues: Sequence[WpsrIssue], start_month: str, end_month: str) -> list[WpsrIssue]:
    """Keep issues whose expected week ending falls in the month range."""
    start = _month_start(start_month)
    end = _month_end(end_month)
    return [
        issue for issue in issues
        if start <= (issue.expected_week_ending or issue.release_date) <= end
    ]


def resolve_table_links(html: str, index_url: str) -> dict[int, str]:
    """Resolve Table 4/5/6 CSV URLs from an issue index page.

    The folder is read from each href (for example ``csv/`` in early and
    many later issues, ``download/`` in the verified late-2026 issue).
    Table 5A is deliberately excluded.
    """
    parser = _TableAndLinkParser()
    parser.feed(html)
    resolved: dict[int, str] = {}
    for href, _text in parser.links:
        match = _TABLE_HREF.search(urlparse(href).path)
        if not match:
            continue
        table = int(match.group("table"))
        resolved.setdefault(table, urljoin(index_url, href))
    return resolved


def parse_table_week_ending(csv_text: str, table: int) -> date | None:
    """Read the current-week date from a WPSR stock-table CSV header."""
    rows = [row for row in csv.reader(csv_text.splitlines()) if row]
    if not rows:
        return None
    value_col = 2 if table == 5 else 1
    if len(rows[0]) <= value_col:
        return None
    text = rows[0][value_col].strip()
    for fmt in ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            from datetime import datetime
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _basis_flags(definition: SeriesDefinition, week_ending: date) -> tuple[str, ...]:
    flags: list[str] = []
    if definition.series_id.startswith("crude_commercial_"):
        if week_ending < date(2016, 10, 7):
            flags.append("lease_stocks_included_pre_oct_2016")
        if date(2016, 7, 1) <= week_ending <= date(2016, 9, 30):
            flags.append("lease_stock_basis_mismatch_2016q3")
    if definition.series_id.startswith("propane_propylene_"):
        if week_ending < date(2020, 4, 10):
            flags.append("terminal_propylene_included_pre_apr_2020")
        elif week_ending == date(2020, 4, 10):
            flags.append("coverage_break_terminal_propylene_removed")
        if definition.geography in {"US", "PADD 2"} and date(2023, 11, 10) <= week_ending <= date(2023, 12, 15):
            flags.append("propane_padd2_overstatement_2023_11_12")
    return tuple(flags)


def _parse_table_values(table: int, csv_text: str) -> dict[str, dict[str, float]]:
    if table == 4:
        return {"crude": parse_wpsr_table4_crude(csv_text)}
    if table == 5:
        return {"motor_gasoline": parse_wpsr_table5_motor_gasoline(csv_text)}
    if table == 6:
        return {
            product: parse_wpsr_table6(csv_text, product)
            for product in ("Distillate Fuel Oil", "Kerosene-Type Jet Fuel", "Propane/Propylene")
        }
    raise ValueError(f"Unsupported WPSR stock table: {table}")


def extract_issue(
    issue: WpsrIssue,
    table_texts: Mapping[int, str],
    table_urls: Mapping[int, str],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Extract one issue, skipping header-mismatched duplicate tables."""
    rows: list[dict[str, object]] = []
    logs: list[dict[str, object]] = []
    for table in TABLE_NUMBERS:
        source_url = table_urls.get(table, "")
        if table not in table_texts:
            logs.append(_log(issue, table, None, "missing_table_csv", source_url,
                             "Table CSV was not supplied or could not be fetched."))
            continue
        actual_week = parse_table_week_ending(table_texts[table], table)
        if actual_week is None:
            logs.append(_log(issue, table, None, "unparseable_week_header", source_url,
                             "Current-week header date could not be parsed; no values emitted."))
            continue
        if issue.expected_week_ending is not None and actual_week != issue.expected_week_ending:
            logs.append(_log(
                issue, table, actual_week, "header_mismatch_skipped", source_url,
                "Table header week differs from archive-index expected week; "
                "treated as duplicate/missing first print and no values emitted.",
            ))
            continue

        parsed = _parse_table_values(table, table_texts[table])
        emitted = 0
        missing: list[str] = []
        for definition in SERIES:
            if definition.source_table != table:
                continue
            value = parsed.get(definition.parser_key, {}).get(definition.geography)
            if value is None:
                missing.append(definition.series_id)
                continue
            rows.append({
                "series_id": definition.series_id,
                "product": definition.product,
                "geography": definition.geography,
                "unit": UNIT,
                "week_ending": actual_week.isoformat(),
                "release_date": issue.release_date.isoformat(),
                "source_table": table,
                "source_url": source_url,
                "index_url": issue.index_url,
                "archive_folder": issue.archive_folder,
                "value_thousand_barrels": value,
                "basis_flag": ";".join(_basis_flags(definition, actual_week)),
                "defect_flag": ";".join(issue.issue_flags),
                "extraction_status": "first_print",
            })
            emitted += 1
        status = "ok" if not missing else "partial_missing_series"
        detail = f"Emitted {emitted} series rows."
        if missing:
            detail += " Missing: " + ",".join(missing)
        logs.append(_log(issue, table, actual_week, status, source_url, detail))
    return rows, logs


def _log(
    issue: WpsrIssue,
    table: int,
    actual_week: date | None,
    status: str,
    source_url: str,
    detail: str,
) -> dict[str, object]:
    return {
        "release_date": issue.release_date.isoformat(),
        "expected_week_ending": issue.expected_week_ending.isoformat() if issue.expected_week_ending else "",
        "actual_week_ending": actual_week.isoformat() if actual_week else "",
        "source_table": table,
        "status": status,
        "source_url": source_url,
        "index_url": issue.index_url,
        "detail": detail,
    }


def extract_issues(
    issue_inputs: Iterable[tuple[WpsrIssue, Mapping[int, str], Mapping[int, str]]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Extract many issues and reject duplicate series/week first prints."""
    rows: list[dict[str, object]] = []
    logs: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for issue, table_texts, table_urls in issue_inputs:
        issue_rows, issue_logs = extract_issue(issue, table_texts, table_urls)
        logs.extend(issue_logs)
        for row in issue_rows:
            key = (str(row["series_id"]), str(row["week_ending"]))
            if key in seen:
                logs.append(_log(
                    issue, int(row["source_table"]), date.fromisoformat(str(row["week_ending"])),
                    "duplicate_series_week_skipped", str(row["source_url"]),
                    f"Duplicate first-print row skipped for {key[0]} week {key[1]}.",
                ))
                continue
            seen.add(key)
            rows.append(row)
    rows.sort(key=lambda row: (str(row["week_ending"]), str(row["series_id"])))
    return rows, logs


def _month_start(month: str) -> date:
    year, month_number = (int(part) for part in month.split("-"))
    return date(year, month_number, 1)


def _month_end(month: str) -> date:
    start = _month_start(month)
    return date(start.year, start.month, calendar.monthrange(start.year, start.month)[1])


def _iter_months(start_month: str, end_month: str) -> Iterable[str]:
    current = _month_start(start_month)
    last = _month_start(end_month)
    while current <= last:
        yield current.strftime("%Y-%m")
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)


def _last_friday(month: str) -> date:
    day = _month_end(month)
    while day.weekday() != 4:
        day -= timedelta(days=1)
    return day


def align_monthly(
    weekly_rows: Sequence[Mapping[str, object]],
    start_month: str = "2011-08",
    end_month: str = "2025-04",
) -> list[dict[str, object]]:
    """Align weekly stocks to data months.

    The aligned value is the latest available first-print week ending
    inside the month. If that is earlier than the month's last Friday,
    the row is explicitly marked as an alignment fallback. This keeps
    Jun 2019 on the Jun 21 first print, matching the foundation crude
    vintage join, while flagging the missing Jun 28 first print.
    """
    by_series_month: dict[tuple[str, str], list[Mapping[str, object]]] = {}
    for row in weekly_rows:
        week = date.fromisoformat(str(row["week_ending"]))
        by_series_month.setdefault((str(row["series_id"]), week.strftime("%Y-%m")), []).append(row)

    aligned: list[dict[str, object]] = []
    for definition in SERIES:
        for month in _iter_months(start_month, end_month):
            candidates = sorted(
                by_series_month.get((definition.series_id, month), []),
                key=lambda row: str(row["week_ending"]),
            )
            expected = _last_friday(month)
            if not candidates:
                aligned.append({
                    "series_id": definition.series_id,
                    "product": definition.product,
                    "geography": definition.geography,
                    "data_month": month,
                    "unit": UNIT,
                    "weekly_first": "",
                    "week_ending": "",
                    "release_date": "",
                    "source_table": definition.source_table,
                    "source_url": "",
                    "basis_flag": "",
                    "defect_flag": "missing_weekly_first_print" if month == "2019-06" else "",
                    "alignment_status": "missing_no_week_ending_inside_month",
                })
                continue
            chosen = candidates[-1]
            chosen_week = date.fromisoformat(str(chosen["week_ending"]))
            defect_flags = [flag for flag in str(chosen.get("defect_flag", "")).split(";") if flag]
            if chosen_week < expected:
                status = "fallback_latest_available_week_inside_month"
                if month == "2019-06":
                    defect_flags.append("missing_2019_06_28_first_print")
                else:
                    defect_flags.append(f"missing_last_friday_{expected.isoformat()}_first_print")
            else:
                status = "last_week_ending_inside_month"
            aligned.append({
                "series_id": definition.series_id,
                "product": definition.product,
                "geography": definition.geography,
                "data_month": month,
                "unit": UNIT,
                "weekly_first": chosen["value_thousand_barrels"],
                "week_ending": chosen["week_ending"],
                "release_date": chosen["release_date"],
                "source_table": chosen["source_table"],
                "source_url": chosen["source_url"],
                "basis_flag": chosen.get("basis_flag", ""),
                "defect_flag": ";".join(dict.fromkeys(defect_flags)),
                "alignment_status": status,
            })
    aligned.sort(key=lambda row: (str(row["data_month"]), str(row["series_id"])))
    return aligned


class CachedFetcher:
    """Small resumable cache for public EIA archive pages and CSVs."""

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
        if not parsed.path.startswith("/petroleum/supply/weekly/archive/"):
            raise ValueError(f"Refusing URL outside WPSR archive: {url}")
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
    end_month: str = "2025-04",
    cache_dir: Path | None = None,
    execute_network: bool = False,
    refresh: bool = False,
    delay_seconds: float = 0.25,
    limit: int | None = None,
    archive_index_file: Path | None = None,
    fetcher: CachedFetcher | None = None,
) -> dict[str, object]:
    """Run the weekly-stock extraction stage and write its outputs."""
    cache_dir = cache_dir or project_root / "data" / "raw" / "wpsr"
    fetcher = fetcher or CachedFetcher(
        cache_dir, execute_network=execute_network, delay_seconds=delay_seconds
    )
    if archive_index_file is not None:
        archive_html = _decode(archive_index_file.read_bytes())
    else:
        archive_html = fetcher.fetch_text(ARCHIVE_INDEX_URL, refresh=refresh)

    issues = filter_issues(parse_archive_index(archive_html), start_month, end_month)
    if limit is not None:
        issues = issues[:limit]

    issue_inputs: list[tuple[WpsrIssue, dict[int, str], dict[int, str]]] = []
    fetch_logs: list[dict[str, object]] = []
    for issue in issues:
        try:
            issue_html = fetcher.fetch_text(issue.index_url, refresh=refresh)
        except Exception as exc:  # logged per issue; other issues continue
            fetch_logs.append(_log(issue, 0, None, "issue_index_fetch_failed", issue.index_url, str(exc)))
            continue
        table_urls = resolve_table_links(issue_html, issue.index_url)
        table_texts: dict[int, str] = {}
        for table in TABLE_NUMBERS:
            if table not in table_urls:
                fetch_logs.append(_log(issue, table, None, "table_link_not_found", "",
                                       "No Table CSV link resolved from issue index."))
                continue
            try:
                table_texts[table] = fetcher.fetch_text(table_urls[table], refresh=refresh)
            except Exception as exc:
                fetch_logs.append(_log(issue, table, None, "table_fetch_failed", table_urls[table], str(exc)))
        issue_inputs.append((issue, table_texts, table_urls))

    weekly_rows, extraction_logs = extract_issues(issue_inputs)
    logs = fetch_logs + extraction_logs
    aligned_rows = align_monthly(weekly_rows, start_month, end_month)

    intermediate = project_root / "data" / "intermediate"
    tables = project_root / "outputs" / "tables"
    write_csv_rows(intermediate / "wpsr_weekly_stocks_long.csv", weekly_rows, WEEKLY_COLUMNS)
    write_csv_rows(intermediate / "wpsr_weekly_stocks_monthly_aligned.csv", aligned_rows, ALIGNED_COLUMNS)
    write_csv_rows(tables / "wpsr_weekly_issue_inventory.csv", [issue.as_row() for issue in issues], ISSUE_COLUMNS)
    write_csv_rows(tables / "wpsr_weekly_extraction_log.csv", logs, LOG_COLUMNS)

    summary: dict[str, object] = {
        "start_month": start_month,
        "end_month": end_month,
        "issues_enumerated": len(issues),
        "series": len(SERIES),
        "weekly_rows": len(weekly_rows),
        "aligned_rows": len(aligned_rows),
        "aligned_missing_rows": sum(1 for row in aligned_rows if row["weekly_first"] == ""),
        "aligned_fallback_rows": sum(
            1 for row in aligned_rows
            if row["alignment_status"] == "fallback_latest_available_week_inside_month"
        ),
        "log_rows": len(logs),
        "log_status_counts": _counts(str(row["status"]) for row in logs),
        "network_fetches": fetcher.network_fetches,
        "cache_hits": fetcher.cache_hits,
        "outputs": [
            "data/intermediate/wpsr_weekly_stocks_long.csv",
            "data/intermediate/wpsr_weekly_stocks_monthly_aligned.csv",
            "outputs/tables/wpsr_weekly_issue_inventory.csv",
            "outputs/tables/wpsr_weekly_extraction_log.csv",
            "outputs/wpsr_weekly_extraction_summary.json",
        ],
    }
    summary_path = project_root / "outputs" / "wpsr_weekly_extraction_summary.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def _counts(values: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))
