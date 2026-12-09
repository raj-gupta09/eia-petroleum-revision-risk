from __future__ import annotations

from typing import Callable, Mapping, Sequence

from .config import DisruptionWindow
from .metrics import BASIS_BREAK_MONTHS, LEGS, grouped_summaries, revision_records, summarize_revisions

GROUP_COLUMNS = ("series_id", "product", "geography", "unit", "leg")


def all_revision_records(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for leg in LEGS:
        records.extend(revision_records(rows, leg))
    return records


def is_basis_consistent(record: Mapping[str, object]) -> bool:
    """Return whether one revision record compares like-with-like bases.

    Crude lease-stock rules apply to every crude geography, not only the
    US anchor.  Propane/propylene weekly values retained terminal
    propylene through Mar 2020 aligned months, while monthly/final
    values removed it from Jan 2020; monthly/final values then added
    HGL end-user storage from Jan 2022 without a matching weekly basis.
    PSM-to-final propane/propylene remains basis-consistent throughout
    because both monthly stages change in the same data month.

    Defects such as the Nov-Dec 2023 propane overstatement and the
    Jun 2019 missing weekly first print are not basis breaks.  They stay
    in basis-consistent samples and are isolated in sensitivity samples.
    """
    series_id = str(record.get("series_id", ""))
    month = str(record.get("data_month", ""))
    leg = str(record.get("leg", ""))

    if series_id.startswith("crude_commercial_"):
        if leg == "weekly_to_psm":
            return month not in BASIS_BREAK_MONTHS
        if leg == "psm_to_final":
            return month >= "2016-07"
        if leg in {"weekly_to_final", "monthly_from_weekly_to_final"}:
            return month >= "2016-10"
        return True

    if series_id.startswith("propane_propylene_"):
        if leg == "psm_to_final":
            return True
        if leg in {
            "weekly_to_psm",
            "weekly_to_final",
            "monthly_from_weekly_to_final",
        }:
            return month <= "2019-12" or "2020-04" <= month <= "2021-12"
        return True

    return True


def basis_consistent_records(
    records: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    """Select explicit basis-consistent records; break rows remain elsewhere."""
    return [record for record in records if is_basis_consistent(record)]


def headline_table(records: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Headline metrics for all months and the basis-consistent sample."""
    output: list[dict[str, object]] = []
    for sample_basis, selected in (
        ("all_months", records),
        ("basis_consistent", basis_consistent_records(records)),
    ):
        for row in grouped_summaries(selected, GROUP_COLUMNS):
            output.append({"sample_basis": sample_basis, **row})
    return output


def seasonality_table(records: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    output = []
    for sample_basis, selected in (
        ("all_months", records),
        ("basis_consistent", basis_consistent_records(records)),
    ):
        for row in grouped_summaries(selected, GROUP_COLUMNS + ("calendar_month",)):
            output.append({"sample_basis": sample_basis, **row})
    return output


def disruption_table(
    records: Sequence[Mapping[str, object]],
    windows: Sequence[DisruptionWindow],
) -> list[dict[str, object]]:
    output: list[dict[str, object]] = []
    all_disruption_months = set().union(*(window.months for window in windows)) if windows else set()
    comparisons = [(window.event_id, window.event_name, window.months) for window in windows]
    comparisons.append(("any_locked_disruption", "Any locked disruption window", all_disruption_months))
    for sample_basis, basis_records in (
        ("all_months", records),
        ("basis_consistent", basis_consistent_records(records)),
    ):
        series_keys = sorted({tuple(record[column] for column in GROUP_COLUMNS) for record in basis_records})
        for event_id, event_name, months in comparisons:
            for key in series_keys:
                subset = [record for record in basis_records if tuple(record[column] for column in GROUP_COLUMNS) == key]
                for sample, selected in (
                    ("inside", [record for record in subset if record["data_month"] in months]),
                    ("outside", [record for record in subset if record["data_month"] not in months]),
                ):
                    if not selected:
                        continue
                    row = {"sample_basis": sample_basis}
                    row.update({column: value for column, value in zip(GROUP_COLUMNS, key)})
                    row.update({"event_id": event_id, "event_name": event_name, "sample": sample})
                    row.update(summarize_revisions(selected))
                    output.append(row)
    return output


def sensitivity_table(records: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Sensitivity samples with break and defect months kept explicit.

    The original crude-date samples are retained for comparability.
    Expanded samples add the per-series/leg basis-consistent sample,
    its mismatch complement, defect-flag exclusion, and propane basis
    segments.  No sample deletes rows from the underlying joined data.
    """

    def month(record: Mapping[str, object]) -> str:
        return str(record["data_month"])

    def is_propane(record: Mapping[str, object]) -> bool:
        return str(record.get("series_id", "")).startswith("propane_propylene_")

    samples: dict[str, Callable[[Mapping[str, object]], bool]] = {
        "all_months": lambda record: True,
        "basis_consistent": is_basis_consistent,
        "basis_mismatch_only": lambda record: not is_basis_consistent(record),
        "exclude_defect_flagged": lambda record: not str(
            record.get("defect_flag", "")
        ).strip(),
        "exclude_2016_basis_break": lambda record: month(record) not in BASIS_BREAK_MONTHS,
        "basis_break_only_2016_07_to_09": lambda record: month(record) in BASIS_BREAK_MONTHS,
        "from_2016_07": lambda record: month(record) >= "2016-07",
        "from_2016_10": lambda record: month(record) >= "2016-10",
        "propane_through_2019_12": lambda record: (
            is_propane(record) and month(record) <= "2019-12"
        ),
        "propane_2020_01_to_2020_03_terminal_mismatch": lambda record: (
            is_propane(record) and "2020-01" <= month(record) <= "2020-03"
        ),
        "propane_2020_04_to_2021_12": lambda record: (
            is_propane(record) and "2020-04" <= month(record) <= "2021-12"
        ),
        "propane_from_2022_01_hgl_monthly_basis": lambda record: (
            is_propane(record) and month(record) >= "2022-01"
        ),
    }
    output: list[dict[str, object]] = []
    for sample_name, predicate in samples.items():
        selected = [record for record in records if predicate(record)]
        for row in grouped_summaries(selected, GROUP_COLUMNS):
            output.append({"sample": sample_name, **row})
    return output
