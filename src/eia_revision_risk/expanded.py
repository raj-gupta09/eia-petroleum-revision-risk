"""Expanded stock vintage join, coverage freeze, and analysis pipeline.

Inputs are the three intermediate files produced by the weekly, PSM, and
PSA extraction stages.  This module never downloads data and never fills
missing stage values.  It joins by ``series_id`` and ``data_month``,
converts stock values to million barrels, preserves stage source and
flag fields, restricts the common final sample to Dec 2024, and retains
Jan-Apr 2025 weekly/PSM-only rows with an explicit unresolved-final flag.

Coverage and the freeze decision use complete weekly/PSM/final chains in
the common final sample only.  A series is retained for expanded
headline analysis only when its longest continuous complete-chain run is
at least 120 months.  Break months remain in the joined data and in
all-month samples; basis-consistent samples are defined explicitly by
product group and revision leg in :mod:`eia_revision_risk.analysis`.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Mapping, Sequence

from .analysis import (
    basis_consistent_records,
    disruption_table,
    headline_table,
    is_basis_consistent,
    seasonality_table,
    sensitivity_table,
)
from .config import DisruptionWindow, load_disruption_windows, load_series_scope
from .io_utils import iter_months, month_key, parse_float, parse_month, read_csv_rows, write_csv_rows
from .metrics import LEGS, grouped_summaries, revision_records
from .vintage import STANDARD_COLUMNS

COMMON_FINAL_END = "2024-12"
EXTENSION_START = "2025-01"
EXTENSION_END = "2025-04"
FREEZE_MIN_CONTINUOUS_MONTHS = 120
OUTPUT_UNIT = "million barrels"

# Standard columns first, then audit columns.  The audit columns are part
# of the expanded join because defect/status information must not be lost
# when the three stage files are combined.
EXPANDED_COLUMNS = STANDARD_COLUMNS + [
    "defect_flag",
    "validation_flag",
    "weekly_week_ending",
    "weekly_alignment_status",
    "weekly_extraction_status",
    "psm_extraction_status",
    "psa_volume_year",
    "psa_extraction_status",
    "monthly_from_weekly_status",
    "chain_status",
    "common_final_sample",
    "freeze_retained",
]

COVERAGE_COLUMNS = [
    "series_id", "product", "geography", "candidate_source",
    "common_sample_start", "common_sample_end", "common_sample_months",
    "weekly_values", "psm_values", "final_values", "complete_chain_months",
    "complete_chain_share", "longest_continuous_complete_months",
    "longest_run_start", "longest_run_end", "first_complete_month",
    "last_complete_month", "missing_weekly_months", "missing_psm_months",
    "missing_final_months", "freeze_threshold_months", "freeze_status",
    "exclusion_reason",
]

EXCLUDED_COLUMNS = [
    "series_id", "product", "geography", "candidate_source",
    "longest_continuous_complete_months", "complete_chain_months",
    "freeze_threshold_months", "exclusion_reason",
]

BASIS_RULE_COLUMNS = [
    "product_group", "leg", "basis_consistent_sample", "excluded_or_separate_sample",
    "reason",
]

GEOGRAPHY_ORDER = ["US", "PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5", "PADD 4+5"]
PRODUCT_ORDER = [
    "Commercial crude oil stocks excluding SPR",
    "Total motor gasoline stocks",
    "Distillate fuel oil stocks",
    "Kerosene-type jet fuel stocks",
    "Propane/propylene stocks",
]

_UNIT_FACTORS_TO_MILLION_BARRELS = {
    "million barrels": 1.0,
    "million barrel": 1.0,
    "mb": 1.0,
    "thousand barrels": 0.001,
    "thousand barrel": 0.001,
    "kb": 0.001,
    "barrels": 0.000001,
    "barrel": 0.000001,
}


def convert_to_million_barrels(value: object, unit: object) -> float | None:
    """Convert a stock value to million barrels; reject unknown units."""
    parsed = parse_float(value)
    if parsed is None:
        return None
    normalized_unit = " ".join(str(unit or "").strip().lower().split())
    try:
        factor = _UNIT_FACTORS_TO_MILLION_BARRELS[normalized_unit]
    except KeyError as exc:
        raise ValueError(f"Unsupported stock unit for expanded join: {unit!r}") from exc
    return parsed * factor


def _month(value: object) -> str:
    parsed = parse_month(value)
    if parsed is None:
        raise ValueError(f"Invalid data_month in expanded stage input: {value!r}")
    return month_key(parsed)


def _stage_index(
    rows: Sequence[Mapping[str, str]],
    stage: str,
) -> dict[tuple[str, str], Mapping[str, str]]:
    indexed: dict[tuple[str, str], Mapping[str, str]] = {}
    for row in rows:
        series_id = str(row.get("series_id", "")).strip()
        if not series_id:
            raise ValueError(f"{stage} stage row is missing series_id: {dict(row)!r}")
        key = (series_id, _month(row.get("data_month")))
        if key in indexed:
            raise ValueError(f"Duplicate {stage} stage row for series/month {key}")
        indexed[key] = row
    return indexed


def _split_flags(value: object) -> list[str]:
    return [flag.strip() for flag in str(value or "").split(";") if flag.strip()]


def _stage_flags(stage: str, row: Mapping[str, str] | None, field: str) -> list[str]:
    if row is None:
        return []
    return [f"{stage}:{flag}" for flag in _split_flags(row.get(field, ""))]


def _join_flags(*flag_groups: Sequence[str]) -> str:
    seen: dict[str, None] = {}
    for group in flag_groups:
        for flag in group:
            if flag:
                seen.setdefault(flag, None)
    return ";".join(seen)


def _source_ref(stage: str, row: Mapping[str, str] | None, label: str) -> str:
    if row is None:
        return f"{stage}:missing_stage_row"
    table = str(row.get("source_table", "")).strip()
    url = str(row.get("source_url", "")).strip()
    derivation = str(row.get("derivation", "")).strip()
    parts = [label]
    if table:
        parts.append(f"Table {table}")
    if derivation:
        parts.append(derivation)
    if url:
        parts.append(url)
    return f"{stage}:" + " ".join(parts)


def _identity(
    key: tuple[str, str],
    weekly: Mapping[str, str] | None,
    psm: Mapping[str, str] | None,
    psa: Mapping[str, str] | None,
) -> tuple[str, str]:
    identities = {
        (str(row.get("product", "")).strip(), str(row.get("geography", "")).strip())
        for row in (weekly, psm, psa)
        if row is not None
    }
    identities.discard(("", ""))
    if len(identities) != 1:
        raise ValueError(
            f"Product/geography mismatch or missing identity for {key}: {sorted(identities)!r}"
        )
    return next(iter(identities))


def build_expanded_join(
    weekly_rows: Sequence[Mapping[str, str]],
    psm_rows: Sequence[Mapping[str, str]],
    psa_rows: Sequence[Mapping[str, str]],
    *,
    common_final_end: str = COMMON_FINAL_END,
) -> list[dict[str, object]]:
    """Join weekly-aligned, PSM, and PSA stage rows.

    Values are converted to million barrels.  Final values after
    ``common_final_end`` are not admitted to the common sample: the row
    is retained, ``final_value`` is blank, and the chain/basis flags say
    why.  Missing stage rows and blank stage values remain explicit.
    """
    weekly = _stage_index(weekly_rows, "weekly")
    psm = _stage_index(psm_rows, "psm")
    psa = _stage_index(psa_rows, "psa")
    keys = sorted(set(weekly) | set(psm) | set(psa), key=lambda item: (item[0], item[1]))

    joined: list[dict[str, object]] = []
    for series_id, data_month in keys:
        weekly_row = weekly.get((series_id, data_month))
        psm_row = psm.get((series_id, data_month))
        psa_row = psa.get((series_id, data_month))
        product, geography = _identity((series_id, data_month), weekly_row, psm_row, psa_row)

        weekly_first = (
            convert_to_million_barrels(weekly_row.get("weekly_first"), weekly_row.get("unit"))
            if weekly_row is not None else None
        )
        psm_first = (
            convert_to_million_barrels(psm_row.get("psm_first"), psm_row.get("unit"))
            if psm_row is not None else None
        )
        final_value = (
            convert_to_million_barrels(psa_row.get("final_value"), psa_row.get("unit"))
            if psa_row is not None else None
        )

        common_final_sample = data_month <= common_final_end
        final_excluded = False
        if not common_final_sample and final_value is not None:
            # PSA extraction rejects these months.  If another final file
            # is supplied, do not let an undocumented 2025 basis enter
            # the common sample silently.
            final_value = None
            final_excluded = True

        missing = []
        if weekly_first is None:
            missing.append("weekly")
        if psm_first is None:
            missing.append("psm")
        if final_value is None:
            missing.append("final")
        if not missing:
            chain_status = "complete_chain"
        elif not common_final_sample and weekly_first is not None and psm_first is not None:
            chain_status = "weekly_psm_only_final_basis_unresolved"
        else:
            chain_status = "incomplete_missing_" + "_".join(missing)

        basis_flags = _join_flags(
            _stage_flags("weekly", weekly_row, "basis_flag"),
            _stage_flags("psm", psm_row, "basis_flag"),
            _stage_flags("psa", psa_row, "basis_flag"),
            ["final_basis_unresolved_after_2024_12"] if not common_final_sample else [],
            ["final_value_excluded_after_common_sample"] if final_excluded else [],
        )
        defect_flags = _join_flags(
            _stage_flags("weekly", weekly_row, "defect_flag"),
            _stage_flags("psm", psm_row, "defect_flag"),
            _stage_flags("psa", psa_row, "defect_flag"),
        )
        validation_flags = _join_flags(
            _stage_flags("psm", psm_row, "validation_flag"),
            _stage_flags("psa", psa_row, "validation_flag"),
        )

        psa_status = (
            str(psa_row.get("extraction_status", "")).strip()
            if psa_row is not None else "missing_stage_row"
        )
        if not common_final_sample:
            psa_status = (
                "final_basis_unresolved_after_2024_12"
                if psa_row is None
                else f"{psa_status};excluded_after_common_final_sample"
            )

        joined.append({
            "series_id": series_id,
            "product": product,
            "geography": geography,
            "data_month": data_month,
            "unit": OUTPUT_UNIT,
            "weekly_first": weekly_first,
            "monthly_from_weekly": None,
            "psm_first": psm_first,
            "final_value": final_value,
            "weekly_release_date": (
                str(weekly_row.get("release_date", "")).strip() if weekly_row else ""
            ),
            "psm_issue_month": (
                str(psm_row.get("psm_issue_month", "")).strip() if psm_row else ""
            ),
            "basis_flag": basis_flags,
            "source_ref": "; ".join([
                _source_ref("weekly", weekly_row, "WPSR"),
                _source_ref("psm", psm_row, "PSM"),
                _source_ref("psa", psa_row, "PSA Volume 2"),
            ]),
            "defect_flag": defect_flags,
            "validation_flag": validation_flags,
            "weekly_week_ending": (
                str(weekly_row.get("week_ending", "")).strip() if weekly_row else ""
            ),
            "weekly_alignment_status": (
                str(weekly_row.get("alignment_status", "")).strip()
                if weekly_row else "missing_stage_row"
            ),
            "weekly_extraction_status": (
                "aligned" if weekly_row is not None and weekly_first is not None
                else str(weekly_row.get("alignment_status", "")).strip()
                if weekly_row else "missing_stage_row"
            ),
            "psm_extraction_status": (
                str(psm_row.get("extraction_status", "")).strip()
                if psm_row else "missing_stage_row"
            ),
            "psa_volume_year": (
                str(psa_row.get("psa_volume_year", "")).strip() if psa_row else ""
            ),
            "psa_extraction_status": psa_status,
            "monthly_from_weekly_status": "not_built_for_stock_expansion",
            "chain_status": chain_status,
            "common_final_sample": common_final_sample,
            # Filled by apply_freeze_decisions after coverage is computed.
            "freeze_retained": False,
        })

    joined.sort(key=lambda row: (str(row["series_id"]), str(row["data_month"])))
    return joined


def _longest_run(months: Sequence[str]) -> tuple[int, str, str]:
    if not months:
        return 0, "", ""
    ordered = sorted(set(months))
    best_start = best_end = ordered[0]
    best_length = 1
    current_start = ordered[0]
    current_length = 1
    previous = ordered[0]
    for month in ordered[1:]:
        expected = list(iter_months(previous, month))
        if len(expected) == 2:  # adjacent calendar months
            current_length += 1
        else:
            current_start = month
            current_length = 1
        if current_length > best_length:
            best_length = current_length
            best_start = current_start
            best_end = month
        previous = month
    return best_length, best_start, best_end


def _candidate_rows(
    joined_rows: Sequence[Mapping[str, object]],
    scope_rows: Sequence[Mapping[str, str]],
) -> list[dict[str, str]]:
    candidates: dict[str, dict[str, str]] = {}
    for row in scope_rows:
        series_id = str(row.get("series_id", "")).strip()
        if series_id:
            candidates[series_id] = {
                "series_id": series_id,
                "product": str(row.get("product", "")).strip(),
                "geography": str(row.get("geography", "")).strip(),
                "candidate_source": "config/series_scope.csv",
                "tier": str(row.get("tier", "")).strip(),
            }
    for row in joined_rows:
        series_id = str(row["series_id"])
        if series_id not in candidates:
            candidates[series_id] = {
                "series_id": series_id,
                "product": str(row["product"]),
                "geography": str(row["geography"]),
                "candidate_source": "expanded_stock_extractors_replacement_series",
                "tier": "core_stock",
            }
    return [candidates[key] for key in sorted(candidates)]


def _absent_candidate_reason(candidate: Mapping[str, str]) -> str:
    series_id = candidate["series_id"]
    if series_id in {
        "propane_propylene_stocks_padd4",
        "propane_propylene_stocks_padd5",
    }:
        return (
            "Not separately published in weekly WPSR; replaced by "
            "propane_propylene_stocks_padd45."
        )
    if series_id.startswith("refinery_utilization_"):
        return (
            "Blocked for headline scope: no verified first-release PSM "
            "archive table or PSA Volume 2 final table."
        )
    if series_id.startswith("crude_production_") or series_id.startswith(
        "refinery_crude_inputs_"
    ):
        return (
            "Not in expanded stock extraction; flow averaging and basis "
            "alignment remain a separate feasibility stage."
        )
    return "No expanded weekly/PSM/PSA stage rows were supplied for this candidate."


def coverage_and_freeze(
    joined_rows: Sequence[Mapping[str, object]],
    scope_rows: Sequence[Mapping[str, str]] = (),
    *,
    common_sample_start: str = "2011-08",
    common_final_end: str = COMMON_FINAL_END,
    freeze_threshold: int = FREEZE_MIN_CONTINUOUS_MONTHS,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Compute complete-chain coverage and apply the 120-month freeze rule."""
    common_months = list(iter_months(common_sample_start, common_final_end))
    common_month_set = set(common_months)
    by_series: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for row in joined_rows:
        if str(row["data_month"]) in common_month_set:
            by_series[str(row["series_id"])].append(row)

    coverage: list[dict[str, object]] = []
    excluded: list[dict[str, object]] = []
    for candidate in _candidate_rows(joined_rows, scope_rows):
        series_id = candidate["series_id"]
        rows = by_series.get(series_id, [])
        rows_by_month = {str(row["data_month"]): row for row in rows}
        weekly_months = [
            month for month in common_months
            if rows_by_month.get(month, {}).get("weekly_first") is not None
        ]
        psm_months = [
            month for month in common_months
            if rows_by_month.get(month, {}).get("psm_first") is not None
        ]
        final_months = [
            month for month in common_months
            if rows_by_month.get(month, {}).get("final_value") is not None
        ]
        complete_months = sorted(set(weekly_months) & set(psm_months) & set(final_months))
        longest, run_start, run_end = _longest_run(complete_months)
        retained = longest >= freeze_threshold

        if retained:
            reason = ""
        elif not rows:
            reason = _absent_candidate_reason(candidate)
        else:
            reason = (
                f"Longest continuous complete chain is {longest} months, "
                f"below the {freeze_threshold}-month freeze rule; "
                f"missing weekly={len(common_months) - len(weekly_months)}, "
                f"PSM={len(common_months) - len(psm_months)}, "
                f"final={len(common_months) - len(final_months)} common-sample months."
            )

        coverage_row: dict[str, object] = {
            "series_id": series_id,
            "product": candidate["product"],
            "geography": candidate["geography"],
            "candidate_source": candidate["candidate_source"],
            "common_sample_start": common_sample_start,
            "common_sample_end": common_final_end,
            "common_sample_months": len(common_months),
            "weekly_values": len(weekly_months),
            "psm_values": len(psm_months),
            "final_values": len(final_months),
            "complete_chain_months": len(complete_months),
            "complete_chain_share": (
                len(complete_months) / len(common_months) if common_months else None
            ),
            "longest_continuous_complete_months": longest,
            "longest_run_start": run_start,
            "longest_run_end": run_end,
            "first_complete_month": complete_months[0] if complete_months else "",
            "last_complete_month": complete_months[-1] if complete_months else "",
            "missing_weekly_months": len(common_months) - len(weekly_months),
            "missing_psm_months": len(common_months) - len(psm_months),
            "missing_final_months": len(common_months) - len(final_months),
            "freeze_threshold_months": freeze_threshold,
            "freeze_status": "retained" if retained else "excluded",
            "exclusion_reason": reason,
        }
        coverage.append(coverage_row)
        if not retained:
            excluded.append({
                "series_id": series_id,
                "product": candidate["product"],
                "geography": candidate["geography"],
                "candidate_source": candidate["candidate_source"],
                "longest_continuous_complete_months": longest,
                "complete_chain_months": len(complete_months),
                "freeze_threshold_months": freeze_threshold,
                "exclusion_reason": reason,
            })

    coverage.sort(key=lambda row: str(row["series_id"]))
    excluded.sort(key=lambda row: str(row["series_id"]))
    return coverage, excluded


def apply_freeze_decisions(
    joined_rows: Sequence[Mapping[str, object]],
    coverage_rows: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    retained = {
        str(row["series_id"])
        for row in coverage_rows
        if row.get("freeze_status") == "retained"
    }
    output = []
    for row in joined_rows:
        copied = dict(row)
        copied["freeze_retained"] = str(row["series_id"]) in retained
        output.append(copied)
    return output


def basis_rule_rows() -> list[dict[str, object]]:
    """Explicit basis-consistent sample definitions by product group/leg."""
    return [
        {
            "product_group": "commercial crude, all geographies",
            "leg": "weekly_to_psm",
            "basis_consistent_sample": "all common months except 2016-07 to 2016-09",
            "excluded_or_separate_sample": "2016-07 to 2016-09",
            "reason": "Weekly first prints included lease stocks while PSM values excluded them.",
        },
        {
            "product_group": "commercial crude, all geographies",
            "leg": "psm_to_final",
            "basis_consistent_sample": "2016-07 onward",
            "excluded_or_separate_sample": "before 2016-07",
            "reason": "Early PSM included lease stocks; PSA final excludes them throughout.",
        },
        {
            "product_group": "commercial crude, all geographies",
            "leg": "weekly_to_final; monthly_from_weekly_to_final",
            "basis_consistent_sample": "2016-10 onward",
            "excluded_or_separate_sample": "before 2016-10",
            "reason": "Weekly values included lease stocks until Oct 2016; final excludes them.",
        },
        {
            "product_group": "propane/propylene, all geographies",
            "leg": "weekly_to_psm; weekly_to_final; monthly_from_weekly_to_final",
            "basis_consistent_sample": "through 2019-12 and 2020-04 to 2021-12",
            "excluded_or_separate_sample": "2020-01 to 2020-03 and 2022-01 onward",
            "reason": (
                "Monthly terminal-propylene removal preceded weekly removal; "
                "monthly HGL end-user storage was added Jan 2022 without a "
                "matching weekly basis."
            ),
        },
        {
            "product_group": "propane/propylene, all geographies",
            "leg": "psm_to_final",
            "basis_consistent_sample": "all common months",
            "excluded_or_separate_sample": "none",
            "reason": "PSM and PSA use the same terminal-propylene and HGL timing by data month.",
        },
        {
            "product_group": "motor gasoline, distillate, jet fuel",
            "leg": "all legs",
            "basis_consistent_sample": "all common months",
            "excluded_or_separate_sample": "none documented",
            "reason": "No product-specific basis break is documented in the extraction plan.",
        },
    ]


def _retained_common_records(
    joined_rows: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    rows = [
        row for row in joined_rows
        if row.get("freeze_retained") and row.get("common_final_sample")
    ]
    records: list[dict[str, object]] = []
    for leg in LEGS:
        records.extend(revision_records(rows, leg))
    return records


def mape_matrix_rows(headline_rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Product-by-geography MAPE matrix, one row per product/leg/sample."""
    by_key: dict[tuple[str, str, str], dict[str, Mapping[str, object]]] = defaultdict(dict)
    for row in headline_rows:
        key = (str(row["product"]), str(row["leg"]), str(row["sample_basis"]))
        by_key[key][str(row["geography"])] = row

    def product_sort(product: str) -> tuple[int, str]:
        return (
            PRODUCT_ORDER.index(product) if product in PRODUCT_ORDER else len(PRODUCT_ORDER),
            product,
        )

    output: list[dict[str, object]] = []
    for product, leg, sample_basis in sorted(
        by_key, key=lambda item: (product_sort(item[0]), item[1], item[2])
    ):
        geographies = by_key[(product, leg, sample_basis)]
        row: dict[str, object] = {
            "product": product,
            "leg": leg,
            "sample_basis": sample_basis,
            "unit": OUTPUT_UNIT,
        }
        for geography in GEOGRAPHY_ORDER:
            source = geographies.get(geography, {})
            row[f"mape_{geography}"] = source.get("mape_early_vs_later_pct", "")
            row[f"n_{geography}"] = source.get("n", "")
        output.append(row)
    return output


def expanded_analysis_tables(
    joined_rows: Sequence[Mapping[str, object]],
    windows: Sequence[DisruptionWindow],
) -> dict[str, list[dict[str, object]]]:
    """Generate expanded tables from retained series in the common sample.

    Jan-Apr 2025 rows are used only in the explicitly named weekly-to-PSM
    extension sensitivity sample.  They never enter headline,
    seasonality, disruption, or common-sample sensitivity tables.
    """
    records = _retained_common_records(joined_rows)
    headline = headline_table(records)
    sensitivity = sensitivity_table(records)

    extension_rows = [
        row for row in joined_rows
        if row.get("freeze_retained")
        and EXTENSION_START <= str(row["data_month"]) <= EXTENSION_END
    ]
    extension_records = revision_records(extension_rows, "weekly_to_psm")
    if extension_records:
        for row in grouped_summaries(
            extension_records, ("series_id", "product", "geography", "unit", "leg")
        ):
            sensitivity.append({
                "sample": "weekly_psm_2025_extension_final_unresolved",
                **row,
            })

    return {
        "headline": headline,
        "mape_matrix": mape_matrix_rows(headline),
        "seasonality": seasonality_table(records),
        "disruption": disruption_table(records, windows),
        "sensitivity": sensitivity,
    }


def _fieldnames(rows: Sequence[Mapping[str, object]], preferred: Sequence[str]) -> list[str]:
    fields = list(preferred)
    for row in rows:
        for field in row:
            if field not in fields:
                fields.append(field)
    return fields


def _require_inputs(paths: Mapping[str, Path]) -> None:
    missing = [f"{stage}: {path}" for stage, path in paths.items() if not path.exists()]
    if missing:
        raise FileNotFoundError(
            "Expanded join cannot run because intermediate stage file(s) are missing:\n"
            + "\n".join(missing)
            + "\nRun the weekly, PSM, and PSA extraction stages first; "
            "no partial expanded join was written."
        )


def run_expanded_pipeline(
    *,
    project_root: Path,
    weekly_path: Path | None = None,
    psm_path: Path | None = None,
    psa_path: Path | None = None,
    joined_output_path: Path | None = None,
    tables_dir: Path | None = None,
    summary_path: Path | None = None,
    scope_path: Path | None = None,
    disruption_path: Path | None = None,
    common_sample_start: str = "2011-08",
    common_final_end: str = COMMON_FINAL_END,
    freeze_threshold: int = FREEZE_MIN_CONTINUOUS_MONTHS,
) -> dict[str, object]:
    """Build the expanded join and analysis tables from stage intermediates."""
    intermediate = project_root / "data" / "intermediate"
    weekly_path = weekly_path or intermediate / "wpsr_weekly_stocks_monthly_aligned.csv"
    psm_path = psm_path or intermediate / "psm_stocks_long.csv"
    psa_path = psa_path or intermediate / "psa_final_stocks_long.csv"
    _require_inputs({"weekly": weekly_path, "psm": psm_path, "psa": psa_path})

    joined = build_expanded_join(
        read_csv_rows(weekly_path),
        read_csv_rows(psm_path),
        read_csv_rows(psa_path),
        common_final_end=common_final_end,
    )
    scope_rows = load_series_scope(scope_path or project_root / "config" / "series_scope.csv")
    coverage, excluded = coverage_and_freeze(
        joined,
        scope_rows,
        common_sample_start=common_sample_start,
        common_final_end=common_final_end,
        freeze_threshold=freeze_threshold,
    )
    joined = apply_freeze_decisions(joined, coverage)
    windows = load_disruption_windows(
        disruption_path or project_root / "config" / "disruption_windows.csv"
    )
    tables = expanded_analysis_tables(joined, windows)

    joined_output_path = joined_output_path or (
        project_root / "data" / "input" / "expanded_vintage_join.csv"
    )
    tables_dir = tables_dir or project_root / "outputs" / "tables"
    summary_path = summary_path or project_root / "outputs" / "expanded_analysis_summary.json"

    write_csv_rows(joined_output_path, joined, EXPANDED_COLUMNS)
    write_csv_rows(
        tables_dir / "expanded_coverage_freeze.csv", coverage, COVERAGE_COLUMNS
    )
    write_csv_rows(
        tables_dir / "expanded_excluded_series.csv", excluded, EXCLUDED_COLUMNS
    )
    write_csv_rows(
        tables_dir / "expanded_basis_consistent_rules.csv",
        basis_rule_rows(),
        BASIS_RULE_COLUMNS,
    )
    write_csv_rows(
        tables_dir / "expanded_headline_revision_metrics.csv",
        tables["headline"],
        _fieldnames(
            tables["headline"],
            ["sample_basis", "series_id", "product", "geography", "unit", "leg", "n"],
        ),
    )
    mape_fields = ["product", "leg", "sample_basis", "unit"]
    for geography in GEOGRAPHY_ORDER:
        mape_fields.extend([f"mape_{geography}", f"n_{geography}"])
    write_csv_rows(
        tables_dir / "expanded_product_padd_mape_matrix.csv",
        tables["mape_matrix"],
        mape_fields,
    )
    write_csv_rows(
        tables_dir / "expanded_seasonality_metrics.csv",
        tables["seasonality"],
        _fieldnames(
            tables["seasonality"],
            ["sample_basis", "series_id", "product", "geography", "unit", "leg",
             "calendar_month", "n"],
        ),
    )
    write_csv_rows(
        tables_dir / "expanded_disruption_metrics.csv",
        tables["disruption"],
        _fieldnames(
            tables["disruption"],
            ["sample_basis", "series_id", "product", "geography", "unit", "leg",
             "event_id", "event_name", "sample", "n"],
        ),
    )
    write_csv_rows(
        tables_dir / "expanded_sensitivity_metrics.csv",
        tables["sensitivity"],
        _fieldnames(
            tables["sensitivity"],
            ["sample", "series_id", "product", "geography", "unit", "leg", "n"],
        ),
    )

    retained = [row for row in coverage if row["freeze_status"] == "retained"]
    summary: dict[str, object] = {
        "common_sample_start": common_sample_start,
        "common_final_end": common_final_end,
        "extension_months_retained_weekly_psm_only": f"{EXTENSION_START} to {EXTENSION_END}",
        "freeze_threshold_continuous_months": freeze_threshold,
        "joined_rows": len(joined),
        "common_final_sample_rows": sum(
            1 for row in joined if row["common_final_sample"]
        ),
        "extension_rows": sum(
            1 for row in joined if not row["common_final_sample"]
        ),
        "chain_status_counts": dict(sorted(Counter(
            str(row["chain_status"]) for row in joined
        ).items())),
        "candidate_series": len(coverage),
        "retained_series": len(retained),
        "excluded_series": len(excluded),
        "retained_series_ids": [str(row["series_id"]) for row in retained],
        "headline_rows": len(tables["headline"]),
        "mape_matrix_rows": len(tables["mape_matrix"]),
        "seasonality_rows": len(tables["seasonality"]),
        "disruption_rows": len(tables["disruption"]),
        "sensitivity_rows": len(tables["sensitivity"]),
        "outputs": [
            str(joined_output_path.relative_to(project_root))
            if joined_output_path.is_relative_to(project_root) else str(joined_output_path),
            "outputs/tables/expanded_coverage_freeze.csv",
            "outputs/tables/expanded_excluded_series.csv",
            "outputs/tables/expanded_basis_consistent_rules.csv",
            "outputs/tables/expanded_headline_revision_metrics.csv",
            "outputs/tables/expanded_product_padd_mape_matrix.csv",
            "outputs/tables/expanded_seasonality_metrics.csv",
            "outputs/tables/expanded_disruption_metrics.csv",
            "outputs/tables/expanded_sensitivity_metrics.csv",
            "outputs/expanded_analysis_summary.json",
        ],
    }
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return summary
