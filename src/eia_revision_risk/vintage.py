from __future__ import annotations

from collections import defaultdict
from typing import Mapping, Sequence

from .io_utils import month_key, parse_float, parse_month

STANDARD_COLUMNS = [
    "series_id", "product", "geography", "data_month", "unit",
    "weekly_first", "monthly_from_weekly", "psm_first", "final_value",
    "weekly_release_date", "psm_issue_month", "basis_flag", "source_ref",
]

KEY_COLUMNS = ("series_id", "product", "geography", "data_month", "unit")


def normalize_existing_vintage_join(rows: Sequence[Mapping[str, str]]) -> list[dict[str, object]]:
    """Map the verified crude vintage_join schema known from Paper 1 code.

    Only columns documented in Paper1_Figures_Script.py are assumed:
    data_month, weekly_commercial_mb, psm_commercial_mb,
    final_commercial_mb, and revision_commercial_mb.
    """
    normalized = []
    for row in rows:
        month = parse_month(row.get("data_month"))
        if month is None:
            continue
        normalized.append({
            "series_id": "crude_commercial_stocks_us",
            "product": "Commercial crude oil stocks excluding SPR",
            "geography": "US",
            "data_month": month_key(month),
            "unit": "million barrels",
            "weekly_first": parse_float(row.get("weekly_commercial_mb")),
            "monthly_from_weekly": None,
            "psm_first": parse_float(row.get("psm_commercial_mb")),
            "final_value": parse_float(row.get("final_commercial_mb")),
            "weekly_release_date": row.get("weekly_release_date", ""),
            "psm_issue_month": row.get("psm_issue_month") or row.get("psm_issue", ""),
            "basis_flag": (
                "basis_break_2016" if month_key(month) in {"2016-07", "2016-08", "2016-09"}
                else "pre_2016_07_psm_basis" if month_key(month) < "2016-07"
                else ""
            ),
            "source_ref": "Existing Paper 1 vintage_join.csv",
        })
    return normalized


EXPANDED_AUDIT_COLUMNS = [
    "defect_flag", "validation_flag", "weekly_week_ending",
    "weekly_alignment_status", "weekly_extraction_status",
    "psm_extraction_status", "psa_volume_year", "psa_extraction_status",
    "monthly_from_weekly_status", "chain_status", "common_final_sample",
    "freeze_retained",
]


def _parse_bool(value: object) -> bool | str:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    return ""


def normalize_expanded_rows(rows: Sequence[Mapping[str, str]]) -> list[dict[str, object]]:
    normalized = []
    for row in rows:
        month = parse_month(row.get("data_month"))
        if month is None:
            continue
        item: dict[str, object] = {column: row.get(column, "") for column in STANDARD_COLUMNS}
        item["data_month"] = month_key(month)
        for column in ("weekly_first", "monthly_from_weekly", "psm_first", "final_value"):
            item[column] = parse_float(row.get(column))
        for column in EXPANDED_AUDIT_COLUMNS:
            if column in row:
                item[column] = (
                    _parse_bool(row.get(column))
                    if column in {"common_final_sample", "freeze_retained"}
                    else row.get(column, "")
                )
        normalized.append(item)
    return normalized


def build_vintage_join(
    weekly_rows: Sequence[Mapping[str, str]],
    psm_rows: Sequence[Mapping[str, str]],
    final_rows: Sequence[Mapping[str, str]],
    monthly_from_weekly_rows: Sequence[Mapping[str, str]] = (),
) -> list[dict[str, object]]:
    """Join standardized long-format source extracts.

    Each source row must contain series_id, product, geography, data_month,
    unit, value, and optionally release_date and source_ref.
    """
    sources = {
        "weekly_first": weekly_rows,
        "monthly_from_weekly": monthly_from_weekly_rows,
        "psm_first": psm_rows,
        "final_value": final_rows,
    }
    joined: dict[tuple[str, ...], dict[str, object]] = {}
    for value_column, rows in sources.items():
        for row in rows:
            month = parse_month(row.get("data_month"))
            if month is None:
                continue
            key = (
                row.get("series_id", ""), row.get("product", ""), row.get("geography", ""),
                month_key(month), row.get("unit", ""),
            )
            record = joined.setdefault(key, {
                "series_id": key[0], "product": key[1], "geography": key[2],
                "data_month": key[3], "unit": key[4],
                "weekly_first": None, "monthly_from_weekly": None,
                "psm_first": None, "final_value": None,
                "weekly_release_date": "", "psm_issue_month": "",
                "basis_flag": "", "source_ref": "",
            })
            if record[value_column] is not None:
                raise ValueError(f"Duplicate {value_column} value for key {key}")
            record[value_column] = parse_float(row.get("value"))
            if value_column == "weekly_first":
                record["weekly_release_date"] = row.get("release_date", "")
            if value_column == "psm_first":
                record["psm_issue_month"] = row.get("release_date", "")
            source_ref = row.get("source_ref", "")
            if source_ref and source_ref not in str(record["source_ref"]):
                record["source_ref"] = "; ".join(filter(None, [str(record["source_ref"]), source_ref]))
    return [joined[key] for key in sorted(joined)]


def validate_standard_rows(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    issues: list[dict[str, object]] = []
    seen: set[tuple[object, ...]] = set()
    coverage: dict[tuple[object, ...], list[str]] = defaultdict(list)
    for index, row in enumerate(rows, start=2):
        key = tuple(row.get(column, "") for column in KEY_COLUMNS)
        if key in seen:
            issues.append({"severity": "error", "row": index, "issue": "duplicate series/geography/month/unit key", "key": "|".join(map(str, key))})
        seen.add(key)
        if parse_month(row.get("data_month")) is None:
            issues.append({"severity": "error", "row": index, "issue": "invalid data_month", "key": "|".join(map(str, key))})
        complete = all(row.get(column) is not None for column in ("weekly_first", "psm_first", "final_value"))
        if complete:
            coverage[key[:3] + key[4:]].append(str(row["data_month"]))
        else:
            issues.append({"severity": "warning", "row": index, "issue": "incomplete weekly/PSM/final chain", "key": "|".join(map(str, key))})
    for series_key, months in coverage.items():
        if len(months) < 120:
            issues.append({
                "severity": "warning", "row": "", "issue": f"complete chain has {len(months)} months, below 120-month freeze rule",
                "key": "|".join(map(str, series_key)),
            })
    return issues
