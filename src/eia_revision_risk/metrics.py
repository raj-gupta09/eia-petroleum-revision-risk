from __future__ import annotations

import math
import statistics
from collections import defaultdict
from typing import Mapping, Sequence

LEGS = {
    "weekly_to_psm": ("weekly_first", "psm_first"),
    "monthly_from_weekly_to_final": ("monthly_from_weekly", "final_value"),
    "psm_to_final": ("psm_first", "final_value"),
    "weekly_to_final": ("weekly_first", "final_value"),
}

BASIS_BREAK_MONTHS = {"2016-07", "2016-08", "2016-09"}


def quantile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[int(position)]
    return ordered[lower] * (upper - position) + ordered[upper] * (position - lower)


def normal_approx_two_sided_p(t_stat: float | None) -> float | None:
    if t_stat is None or not math.isfinite(t_stat):
        return None
    return math.erfc(abs(t_stat) / math.sqrt(2))


def summarize_revisions(records: Sequence[Mapping[str, object]]) -> dict[str, object]:
    revisions = [float(row["revision"]) for row in records]
    revision_pcts = [float(row["revision_pct_of_later"]) for row in records if row.get("revision_pct_of_later") is not None]
    if not revisions:
        return {"n": 0}
    mean_pct = statistics.fmean(revision_pcts) if revision_pcts else None
    sd_pct = statistics.stdev(revision_pcts) if len(revision_pcts) > 1 else None
    t_stat = mean_pct / (sd_pct / math.sqrt(len(revision_pcts))) if mean_pct is not None and sd_pct else None
    return {
        "n": len(revisions),
        "mean_revision": statistics.fmean(revisions),
        "mean_abs_revision": statistics.fmean(abs(value) for value in revisions),
        "median_revision": statistics.median(revisions),
        "median_abs_revision": statistics.median(abs(value) for value in revisions),
        "p90_abs_revision": quantile([abs(value) for value in revisions], 0.90),
        "min_revision": min(revisions),
        "max_revision": max(revisions),
        "mean_revision_pct_of_later": mean_pct,
        "mape_early_vs_later_pct": statistics.fmean(abs(value) for value in revision_pcts) if revision_pcts else None,
        "median_abs_pct": statistics.median(abs(value) for value in revision_pcts) if revision_pcts else None,
        "share_revised_up": sum(value > 0 for value in revisions) / len(revisions),
        "share_revised_down": sum(value < 0 for value in revisions) / len(revisions),
        "share_unchanged": sum(value == 0 for value in revisions) / len(revisions),
        "bias_t_stat_pct": t_stat,
        "bias_p_normal_approx": normal_approx_two_sided_p(t_stat),
    }


def revision_records(rows: Sequence[Mapping[str, object]], leg: str) -> list[dict[str, object]]:
    early_column, later_column = LEGS[leg]
    records = []
    for row in rows:
        early = row.get(early_column)
        later = row.get(later_column)
        if early is None or later is None:
            continue
        early_value = float(early)
        later_value = float(later)
        revision = later_value - early_value
        records.append({
            "series_id": row.get("series_id", ""),
            "product": row.get("product", ""),
            "geography": row.get("geography", ""),
            "data_month": row.get("data_month", ""),
            "calendar_month": int(str(row.get("data_month", "0000-00"))[5:7]),
            "unit": row.get("unit", ""),
            "leg": leg,
            "early_value": early_value,
            "later_value": later_value,
            "revision": revision,
            "revision_pct_of_later": 100 * revision / abs(later_value) if later_value else None,
            "basis_flag": row.get("basis_flag", ""),
            "defect_flag": row.get("defect_flag", ""),
            "validation_flag": row.get("validation_flag", ""),
            "chain_status": row.get("chain_status", ""),
            "common_final_sample": row.get("common_final_sample", ""),
            "freeze_retained": row.get("freeze_retained", ""),
        })
    return records


def grouped_summaries(records: Sequence[Mapping[str, object]], group_columns: Sequence[str]) -> list[dict[str, object]]:
    groups: dict[tuple[object, ...], list[Mapping[str, object]]] = defaultdict(list)
    for record in records:
        groups[tuple(record.get(column, "") for column in group_columns)].append(record)
    output = []
    for key in sorted(groups, key=lambda item: tuple(map(str, item))):
        row = {column: value for column, value in zip(group_columns, key)}
        row.update(summarize_revisions(groups[key]))
        output.append(row)
    return output
