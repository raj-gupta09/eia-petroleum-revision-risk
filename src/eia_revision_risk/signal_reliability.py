"""Build/draw signal flips and series reliability ranking.

Definitions (predeclared in docs/enhancement-signal-reliability-2026-12-08.md):

- First-release implied monthly change = weekly_first(t) - weekly_first(t-1),
  using the weekly value aligned to each data month. Both inputs are first
  prints, so the signal is knowable at the weekly release for month t.
- Later implied monthly change = later(t) - later(t-1), where later is the
  PSM first print (weekly_to_psm leg) or PSA final value (weekly_to_final
  leg). Consistent-vintage pairs are used on both sides; vintages are never
  mixed inside one change.
- A flip requires both changes to be nonzero with opposite signs. Zero
  changes are counted separately and excluded from the flip-rate denominator.
- Only consecutive calendar months that are basis-consistent in both months
  enter. Basis breaks therefore remove the break month and the following
  month's change, rather than being silently cleaned.
- Heavy revision uses the same frozen pre-2018 thresholds as the
  revision-risk model (75th percentile of basis-consistent absolute percent
  revision among labels available before 2018-01-01, by leg).
- Reliability ranking primary metric is mean absolute percent revision
  (percent of the weekly first print), ranked ascending within leg. The
  primary ranking uses the common basis-consistent window Jan 2017-Dec 2019,
  the longest window in which every retained series is basis-consistent on
  both legs; full basis-consistent-period statistics are reported alongside
  with their differing periods explicit.
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from eia_revision_risk.revision_risk import basis_consistent, label_available_date

LEGS = (("weekly_to_psm", "psm_first"), ("weekly_to_final", "final_value"))
COMMON_WINDOW = ("2017-01", "2019-12")
HEADLINE_END = "2023-12"  # complete-chain sample; 2024-2025 PSM extension excluded here
BANDS = ((0.0, 0.5), (0.5, 1.0), (1.0, 2.0), (2.0, 5.0), (5.0, float("inf")))
BOOTSTRAP_ITERATIONS = 2000
BOOTSTRAP_SEED = 20261208


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        raise ValueError(f"no rows for {path}")
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _prev_month(month: str) -> str:
    year, mon = map(int, month.split("-"))
    mon -= 1
    if mon == 0:
        year, mon = year - 1, 12
    return f"{year:04d}-{mon:02d}"


def _sign(value: float) -> int:
    return (value > 0) - (value < 0)


def disruption_months(project: Path) -> set[str]:
    months: set[str] = set()
    for row in _read_csv(project / "config/disruption_windows.csv"):
        start, end = row["start_month"][:7], row["end_month"][:7]
        year, mon = map(int, start.split("-"))
        end_year, end_mon = map(int, end.split("-"))
        while (year, mon) <= (end_year, end_mon):
            months.add(f"{year:04d}-{mon:02d}")
            mon += 1
            if mon == 13:
                year, mon = year + 1, 1
    return months


def heavy_thresholds(joined: list[dict[str, str]]) -> dict[str, float]:
    """Same frozen thresholds as revision_risk.heavy_thresholds."""
    thresholds: dict[str, float] = {}
    for leg, later_col in LEGS:
        values = []
        for row in joined:
            if not row["weekly_first"] or not row[later_col]:
                continue
            if not basis_consistent(row["product"], leg, row["data_month"]):
                continue
            if label_available_date(leg, row["data_month"]).isoformat() >= "2018-01-01":
                continue
            weekly = float(row["weekly_first"])
            if weekly:
                values.append(abs(100.0 * (float(row[later_col]) - weekly) / weekly))
        thresholds[leg] = float(np.quantile(values, 0.75))
    return thresholds


def revision_rows(joined: list[dict[str, str]],
                  thresholds: dict[str, float]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for leg, later_col in LEGS:
        for row in joined:
            if row["data_month"] > HEADLINE_END:
                continue
            if not row["weekly_first"] or not row[later_col]:
                continue
            weekly, later = float(row["weekly_first"]), float(row[later_col])
            if not weekly:
                continue
            signed_pct = 100.0 * (later - weekly) / weekly
            rows.append({
                "leg": leg,
                "series_id": row["series_id"],
                "product": row["product"],
                "geography": row["geography"],
                "data_month": row["data_month"],
                "basis_consistent": basis_consistent(
                    row["product"], leg, row["data_month"]),
                "weekly_first_mb": weekly,
                "later_mb": later,
                "signed_revision_mb": later - weekly,
                "signed_revision_pct_of_weekly": signed_pct,
                "abs_revision_pct_of_weekly": abs(signed_pct),
                "heavy": float(abs(signed_pct) >= thresholds[leg]),
            })
    return rows


def signal_rows(joined: list[dict[str, str]], thresholds: dict[str, float],
                disruptions: set[str]) -> list[dict[str, object]]:
    by_series: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
    for row in joined:
        by_series[row["series_id"]][row["data_month"]] = row
    rows: list[dict[str, object]] = []
    for leg, later_col in LEGS:
        for series_id, months in sorted(by_series.items()):
            for month in sorted(m for m in months if m <= HEADLINE_END):
                prev = _prev_month(month)
                if prev not in months:
                    continue
                cur, old = months[month], months[prev]
                if not all(cur[c] and old[c] for c in ("weekly_first", later_col)):
                    continue
                if not (basis_consistent(cur["product"], leg, month)
                        and basis_consistent(old["product"], leg, prev)):
                    continue
                weekly_change = float(cur["weekly_first"]) - float(old["weekly_first"])
                later_change = float(cur[later_col]) - float(old[later_col])
                weekly = float(cur["weekly_first"])
                abs_pct = abs(100.0 * (float(cur[later_col]) - weekly) / weekly)
                change_pct = (100.0 * weekly_change / float(old["weekly_first"])
                              if float(old["weekly_first"]) else 0.0)
                rows.append({
                    "leg": leg,
                    "series_id": series_id,
                    "product": cur["product"],
                    "geography": cur["geography"],
                    "data_month": month,
                    "weekly_change_mb": weekly_change,
                    "later_change_mb": later_change,
                    "weekly_change_pct_of_prev_level": change_pct,
                    "abs_weekly_change_pct": abs(change_pct),
                    "flip": float(_sign(weekly_change) * _sign(later_change) < 0),
                    "both_nonzero": float(weekly_change != 0 and later_change != 0),
                    "heavy": float(abs_pct >= thresholds[leg]),
                    "abs_revision_pct_of_weekly": abs_pct,
                    "signed_revision_pct_of_weekly":
                        100.0 * (float(cur[later_col]) - weekly) / weekly,
                    "in_disruption_window": float(month in disruptions),
                    "alignment_fallback": float(
                        cur["weekly_alignment_status"]
                        != "last_week_ending_inside_month"
                        or old["weekly_alignment_status"]
                        != "last_week_ending_inside_month"),
                })
    return rows


def _flip_stats(rows: list[dict[str, object]]) -> dict[str, object]:
    nonzero = [r for r in rows if r["both_nonzero"]]
    flips = sum(float(r["flip"]) for r in rows)
    return {
        "n": len(rows),
        "n_both_nonzero": len(nonzero),
        "flips": int(flips),
        "flip_rate_nonzero": flips / len(nonzero) if nonzero else float("nan"),
        "mean_abs_revision_pct": float(np.mean(
            [float(r["abs_revision_pct_of_weekly"]) for r in rows])) if rows else float("nan"),
        "mean_signed_revision_pct": float(np.mean(
            [float(r["signed_revision_pct_of_weekly"]) for r in rows])) if rows else float("nan"),
        "heavy_rate": float(np.mean([float(r["heavy"]) for r in rows])) if rows else float("nan"),
    }


def signal_summaries(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []

    def add(level: str, leg: str, group: str, part: list[dict[str, object]]) -> None:
        if part:
            out.append({"level": level, "leg": leg, "group": group,
                        **_flip_stats(part)})

    for leg, _ in LEGS:
        leg_rows = [r for r in rows if r["leg"] == leg]
        add("overall", leg, "all", leg_rows)
        add("overall_no_alignment_fallback", leg, "all",
            [r for r in leg_rows if not r["alignment_fallback"]])
        for heavy, label in ((1.0, "heavy_revision"), (0.0, "not_heavy")):
            add("heavy", leg, label, [r for r in leg_rows if r["heavy"] == heavy])
        for low, high in BANDS:
            label = f"{low:g}-{high:g}%" if high != float("inf") else f">={low:g}%"
            add("first_release_change_band", leg, label,
                [r for r in leg_rows if low <= float(r["abs_weekly_change_pct"]) < high])
        for key, level in (("product", "product"), ("geography", "geography")):
            for value in sorted({str(r[key]) for r in leg_rows}):
                add(level, leg, value, [r for r in leg_rows if r[key] == value])
        for value in sorted({(str(r["product"]), str(r["geography"]))
                             for r in leg_rows}):
            add("product_geography", leg, " | ".join(value),
                [r for r in leg_rows
                 if (r["product"], r["geography"]) == value])
        for flag, label in ((1.0, "inside_disruption"), (0.0, "outside_disruption")):
            add("disruption", leg, label,
                [r for r in leg_rows if r["in_disruption_window"] == flag])
    return out


def _bootstrap_mean_ci(values: np.ndarray, rng: np.random.Generator) -> tuple[float, float]:
    if len(values) < 2:
        return float("nan"), float("nan")
    draws = rng.choice(values, size=(BOOTSTRAP_ITERATIONS, len(values)),
                       replace=True).mean(axis=1)
    return float(np.quantile(draws, 0.025)), float(np.quantile(draws, 0.975))


def reliability_table(revisions: list[dict[str, object]],
                      signals: list[dict[str, object]]) -> list[dict[str, object]]:
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    out: list[dict[str, object]] = []
    for leg, _ in LEGS:
        leg_rows = [r for r in revisions
                    if r["leg"] == leg and r["basis_consistent"]]
        series_ids = sorted({str(r["series_id"]) for r in leg_rows})
        for window_label, window in (
                ("common_2017_2019", COMMON_WINDOW), ("full_basis_consistent", None)):
            window_rows: list[dict[str, object]] = []
            for series_id in series_ids:
                part = [r for r in leg_rows if r["series_id"] == series_id]
                if window:
                    part = [r for r in part
                            if window[0] <= str(r["data_month"]) <= window[1]]
                if not part:
                    continue
                abs_pct = np.array([float(r["abs_revision_pct_of_weekly"])
                                    for r in part])
                signed_pct = np.array([float(r["signed_revision_pct_of_weekly"])
                                       for r in part])
                sig = [r for r in signals if r["leg"] == leg
                       and r["series_id"] == series_id
                       and (not window or window[0] <= str(r["data_month"]) <= window[1])]
                nonzero = [r for r in sig if r["both_nonzero"]]
                flip_values = np.array([float(r["flip"]) for r in nonzero])
                mean_ci = _bootstrap_mean_ci(abs_pct, rng)
                flip_ci = _bootstrap_mean_ci(flip_values, rng)
                window_rows.append({
                    "leg": leg,
                    "window": window_label,
                    "series_id": series_id,
                    "product": part[0]["product"],
                    "geography": part[0]["geography"],
                    "n": len(part),
                    "first_month": min(str(r["data_month"]) for r in part),
                    "last_month": max(str(r["data_month"]) for r in part),
                    "mean_signed_pct_bias": float(signed_pct.mean()),
                    "mean_abs_pct_revision": float(abs_pct.mean()),
                    "mean_abs_pct_ci_lower_95": mean_ci[0],
                    "mean_abs_pct_ci_upper_95": mean_ci[1],
                    "median_abs_pct_revision": float(np.median(abs_pct)),
                    "mean_abs_revision_mb": float(np.mean(
                        [abs(float(r["signed_revision_mb"])) for r in part])),
                    "heavy_rate": float(np.mean([float(r["heavy"]) for r in part])),
                    "signal_n_nonzero": len(nonzero),
                    "signal_flip_rate": float(flip_values.mean()) if len(flip_values) else float("nan"),
                    "signal_flip_ci_lower_95": flip_ci[0],
                    "signal_flip_ci_upper_95": flip_ci[1],
                })
            window_rows.sort(key=lambda r: float(r["mean_abs_pct_revision"]))
            for rank, row in enumerate(window_rows, start=1):
                row["reliability_rank_by_mean_abs_pct"] = rank
            out.extend(window_rows)
    return out


def corrected_direction(project: Path) -> list[dict[str, object]]:
    """Out-of-sample direction accuracy from revision-risk predictions."""
    path = project / "outputs/tables/revision_risk_predictions_oos.csv"
    if not path.exists():
        return []
    predictions = _read_csv(path)
    out: list[dict[str, object]] = []
    for leg, _ in LEGS:
        for method in ("zero", "series_median", "ridge_logistic"):
            part = [r for r in predictions
                    if r["leg"] == leg and r["method"] == method]
            by_series: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
            for row in part:
                by_series[row["series_id"]][row["data_month"]] = row
            records = []
            for months in by_series.values():
                for month, cur in months.items():
                    prev = _prev_month(month)
                    if prev not in months:
                        continue
                    old = months[prev]
                    actual = float(cur["later_mb"]) - float(old["later_mb"])
                    consistent = (float(cur["corrected_estimate_mb"])
                                  - float(old["corrected_estimate_mb"]))
                    realtime = (float(cur["corrected_estimate_mb"])
                                - float(old["weekly_first_mb"]))
                    records.append((actual, consistent, realtime))
            for definition, index in (("consistent_vintage_pair", 1),
                                      ("corrected_vs_prev_weekly_first", 2)):
                scored = [r for r in records if r[0] != 0 and r[index] != 0]
                correct = sum(_sign(r[0]) == _sign(r[index]) for r in scored)
                out.append({
                    "leg": leg,
                    "method": method,
                    "definition": definition,
                    "n_scored": len(scored),
                    "direction_accuracy": correct / len(scored) if scored else float("nan"),
                    "flip_rate_vs_later": 1 - correct / len(scored) if scored else float("nan"),
                })
    return out


def run(project: Path) -> dict[str, object]:
    joined = _read_csv(project / "data/input/expanded_vintage_join.csv")
    thresholds = heavy_thresholds(joined)
    revisions = revision_rows(joined, thresholds)
    signals = signal_rows(joined, thresholds, disruption_months(project))
    summaries = signal_summaries(signals)
    reliability = reliability_table(revisions, signals)
    corrected = corrected_direction(project)
    tables = project / "outputs/tables"
    _write_csv(tables / "signal_flip_summary.csv", summaries)
    _write_csv(tables / "reliability_ranking.csv", reliability)
    if corrected:
        _write_csv(tables / "corrected_signal_direction_oos.csv", corrected)
    overall = {str(r["leg"]): r for r in summaries if r["level"] == "overall"}
    heavy = {(str(r["leg"]), str(r["group"])): r for r in summaries
             if r["level"] == "heavy"}
    summary: dict[str, object] = {
        "heavy_threshold_pct_of_weekly": thresholds,
        "common_window": list(COMMON_WINDOW),
        "signal_rows": len(signals),
        "overall": overall,
        "heavy_conditional": {f"{k[0]}:{k[1]}": v for k, v in heavy.items()},
        "corrected_direction_oos": corrected,
        "bootstrap_iterations": BOOTSTRAP_ITERATIONS,
        "bootstrap_seed": BOOTSTRAP_SEED,
        "definitions": [
            "first-release change uses consecutive weekly first prints",
            "later change uses consecutive PSM first prints or PSA final values",
            "flip requires both changes nonzero with opposite signs",
            "consecutive months must both be basis-consistent",
            "reliability rank 1 is lowest mean absolute percent revision",
        ],
    }
    (project / "outputs/signal_reliability_summary.json").write_text(
        json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
    return summary
