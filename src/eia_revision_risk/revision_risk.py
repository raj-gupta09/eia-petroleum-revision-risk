"""Leakage-safe revision-risk modelling for the EIA revision-risk study.

The prediction origin is the weekly first release aligned to a data month.
Features use only the first print, earlier first prints, calendar/product/
geography, events knowable at release, and revision labels whose monthly or
annual publication date had already passed.  Walk-forward models are refit
once per test year using labels available before 1 January of that year.
"""
from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable

import numpy as np

LEGS = ("weekly_to_psm", "weekly_to_final")
PRIMARY_YEARS = tuple(range(2018, 2024))
EXTENSION_YEARS = (2024, 2025)
PRODUCTS = [
    "Commercial crude oil stocks excluding SPR",
    "Total motor gasoline stocks",
    "Distillate fuel oil stocks",
    "Kerosene-type jet fuel stocks",
    "Propane/propylene stocks",
]
GEOGRAPHIES = ["US", "PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5", "PADD 4+5"]
NUMERIC_FEATURES = [
    "log_weekly_level", "weekly_change_1w_pct", "weekly_change_4w_pct",
    "weekly_change_13w_pct", "weekly_volatility_13w_pct",
    "basis_change_in_weekly_window", "known_disruption_active",
    "alignment_fallback", "lag_revision_count_log",
    "lag_last_signed_pct", "lag_last_abs_pct",
    "lag_mean_signed_pct_12", "lag_mean_abs_pct_12",
    "lag_expanding_mean_abs_pct", "lag_history_missing",
    "month_sin", "month_cos", "time_trend_years",
]


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def _month_end(year: int, month: int) -> date:
    if month == 12:
        return date(year, 12, 31)
    return date(year, month + 1, 1) - timedelta(days=1)


def label_available_date(leg: str, data_month: str) -> date:
    """Conservative publication date for a revision label.

    PSM for data month m is the m+2 issue; the end of that issue month is
    used.  PSA Volume 2 for data year y is treated as available on
    31 August y+1 (the 2023 volume was released 30 August 2024).
    """
    year, month = map(int, data_month.split("-"))
    if leg == "weekly_to_psm":
        month += 2
        year += (month - 1) // 12
        month = (month - 1) % 12 + 1
        return _month_end(year, month)
    if leg == "weekly_to_final":
        return date(year + 1, 8, 31)
    raise ValueError(leg)


def basis_consistent(product: str, leg: str, data_month: str) -> bool:
    if product.startswith("Commercial crude"):
        if leg == "weekly_to_psm":
            return not ("2016-07" <= data_month <= "2016-09")
        return data_month >= "2016-10"
    if product.startswith("Propane"):
        return data_month <= "2019-12" or "2020-04" <= data_month <= "2021-12"
    return True


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _weekly_features(project: Path) -> dict[tuple[str, str], dict[str, float]]:
    rows = _read_csv(project / "data/intermediate/wpsr_weekly_stocks_long.csv")
    by_series: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        if row["value_thousand_barrels"]:
            by_series[row["series_id"]].append(row)
    features: dict[tuple[str, str], dict[str, float]] = {}
    break_dates = {
        "crude_commercial": date(2016, 10, 7),
        "propane_propylene": date(2020, 4, 10),
    }
    for series_id, series_rows in by_series.items():
        series_rows.sort(key=lambda r: r["week_ending"])
        values = np.array([float(r["value_thousand_barrels"]) for r in series_rows])
        dates = [_parse_date(r["week_ending"]) for r in series_rows]
        prefix = series_id.rsplit("_stocks_", 1)[0]
        break_date = break_dates.get(prefix)
        for i, row in enumerate(series_rows):
            def change(offset: int) -> float:
                if i < offset or values[i - offset] == 0:
                    return 0.0
                return 100.0 * (values[i] / values[i - offset] - 1.0)
            crossed = bool(
                break_date and i >= 13 and dates[i - 13] < break_date <= dates[i]
            )
            changes = []
            for j in range(max(1, i - 12), i + 1):
                if values[j - 1]:
                    changes.append(100.0 * (values[j] / values[j - 1] - 1.0))
            volatility = float(np.std(changes)) if len(changes) >= 4 else 0.0
            if crossed:
                c1 = c4 = c13 = volatility = 0.0
            else:
                c1, c4, c13 = change(1), change(4), change(13)
            features[(series_id, row["week_ending"])] = {
                "weekly_change_1w_pct": float(np.clip(c1, -25, 25)),
                "weekly_change_4w_pct": float(np.clip(c4, -40, 40)),
                "weekly_change_13w_pct": float(np.clip(c13, -60, 60)),
                "weekly_volatility_13w_pct": float(np.clip(volatility, 0, 25)),
                "basis_change_in_weekly_window": float(crossed),
            }
    return features


def _disruption_months(project: Path) -> set[str]:
    months: set[str] = set()
    for row in _read_csv(project / "config/disruption_windows.csv"):
        start = row.get("start_month") or row.get("start") or ""
        end = row.get("end_month") or row.get("end") or ""
        # Config schemas have used dates or months; normalise both.
        start, end = start[:7], end[:7]
        if len(start) != 7 or len(end) != 7:
            continue
        year, month = map(int, start.split("-"))
        end_year, end_month = map(int, end.split("-"))
        while (year, month) <= (end_year, end_month):
            months.add(f"{year:04d}-{month:02d}")
            month += 1
            if month == 13:
                year, month = year + 1, 1
    return months


def build_dataset(project: Path) -> list[dict[str, object]]:
    joined = _read_csv(project / "data/input/expanded_vintage_join.csv")
    weekly_features = _weekly_features(project)
    disruptions = _disruption_months(project)
    observations: list[dict[str, object]] = []
    for leg, later_col in (("weekly_to_psm", "psm_first"),
                           ("weekly_to_final", "final_value")):
        leg_rows: list[dict[str, object]] = []
        for row in joined:
            if not row["weekly_first"] or not row[later_col]:
                continue
            weekly = float(row["weekly_first"])
            later = float(row[later_col])
            if weekly == 0:
                continue
            month = row["data_month"]
            calendar_month = int(month[5:7])
            obs: dict[str, object] = {
                "leg": leg,
                "series_id": row["series_id"],
                "product": row["product"],
                "geography": row["geography"],
                "data_month": month,
                "year": int(month[:4]),
                "calendar_month": calendar_month,
                "weekly_first_mb": weekly,
                "later_mb": later,
                "weekly_release_date": row["weekly_release_date"],
                "weekly_week_ending": row["weekly_week_ending"],
                "label_available_date": label_available_date(leg, month).isoformat(),
                "basis_consistent": basis_consistent(row["product"], leg, month),
                "signed_revision_mb": later - weekly,
                "signed_revision_pct_of_weekly": 100.0 * (later - weekly) / weekly,
                "abs_revision_mb": abs(later - weekly),
                "abs_revision_pct_of_weekly": abs(100.0 * (later - weekly) / weekly),
                "log_weekly_level": math.log(max(weekly, 0.001)),
                "known_disruption_active": float(month in disruptions),
                "alignment_fallback": float(
                    row["weekly_alignment_status"] != "last_week_ending_inside_month"
                ),
                "month_sin": math.sin(2 * math.pi * calendar_month / 12),
                "month_cos": math.cos(2 * math.pi * calendar_month / 12),
                "time_trend_years": int(month[:4]) + (calendar_month - 1) / 12 - 2011,
            }
            obs.update(weekly_features.get(
                (row["series_id"], row["weekly_week_ending"]),
                {name: 0.0 for name in NUMERIC_FEATURES[1:6]},
            ))
            leg_rows.append(obs)
        # Lagged labels: only labels published by the weekly release date.
        by_series: dict[str, list[dict[str, object]]] = defaultdict(list)
        for obs in leg_rows:
            if obs["basis_consistent"]:
                by_series[str(obs["series_id"])].append(obs)
        for obs in leg_rows:
            release = _parse_date(str(obs["weekly_release_date"]))
            history = [
                h for h in by_series[str(obs["series_id"])]
                if _parse_date(str(h["label_available_date"])) <= release
                and str(h["data_month"]) < str(obs["data_month"])
            ]
            signed = [float(h["signed_revision_pct_of_weekly"]) for h in history]
            absolute = [abs(x) for x in signed]
            obs.update({
                "lag_revision_count": len(history),
                "lag_revision_count_log": math.log1p(len(history)),
                "lag_last_signed_pct": signed[-1] if signed else 0.0,
                "lag_last_abs_pct": absolute[-1] if absolute else 0.0,
                "lag_mean_signed_pct_12": float(np.mean(signed[-12:])) if signed else 0.0,
                "lag_mean_abs_pct_12": float(np.mean(absolute[-12:])) if absolute else 0.0,
                "lag_expanding_mean_abs_pct": float(np.mean(absolute)) if absolute else 0.0,
                "lag_history_missing": float(not history),
            })
        observations.extend(leg_rows)
    return observations


def heavy_thresholds(dataset: list[dict[str, object]]) -> dict[str, float]:
    """Freeze heavy thresholds from labels available before 2018."""
    thresholds = {}
    for leg in LEGS:
        values = [
            float(r["abs_revision_pct_of_weekly"]) for r in dataset
            if r["leg"] == leg and r["basis_consistent"]
            and str(r["label_available_date"]) < "2018-01-01"
        ]
        thresholds[leg] = float(np.quantile(values, 0.75))
    return thresholds


def _design(rows: list[dict[str, object]], feature_set: str = "full",
            scaler: tuple[np.ndarray, np.ndarray] | None = None):
    numeric = list(NUMERIC_FEATURES)
    if feature_set == "no_lag_history":
        numeric = [x for x in numeric if not x.startswith("lag_")]
    elif feature_set == "no_disruption":
        numeric = [x for x in numeric if x != "known_disruption_active"]
    elif feature_set != "full":
        raise ValueError(feature_set)
    raw = np.array([[float(r[name]) for name in numeric] for r in rows], dtype=float)
    if scaler is None:
        mean = raw.mean(axis=0)
        scale = raw.std(axis=0)
        scale[scale == 0] = 1.0
        scaler = (mean, scale)
    mean, scale = scaler
    blocks = [np.ones((len(rows), 1)), (raw - mean) / scale]
    names = ["intercept"] + numeric
    for product in PRODUCTS[1:]:
        blocks.append(np.array([[float(r["product"] == product)] for r in rows]))
        names.append(f"product={product}")
    for geography in GEOGRAPHIES[1:]:
        blocks.append(np.array([[float(r["geography"] == geography)] for r in rows]))
        names.append(f"geography={geography}")
    for month in range(2, 13):
        blocks.append(np.array([[float(r["calendar_month"] == month)] for r in rows]))
        names.append(f"calendar_month={month}")
    return np.hstack(blocks), names, scaler


def _ridge_fit(x: np.ndarray, y: np.ndarray, alpha: float) -> np.ndarray:
    penalty = np.eye(x.shape[1]) * alpha
    penalty[0, 0] = 0.0
    return np.linalg.solve(x.T @ x + penalty, x.T @ y)


def _logistic_fit(x: np.ndarray, y: np.ndarray, l2: float = 1.0) -> np.ndarray:
    beta = np.zeros(x.shape[1])
    prevalence = np.clip(y.mean(), 0.01, 0.99)
    beta[0] = math.log(prevalence / (1 - prevalence))
    penalty = np.eye(x.shape[1]) * l2
    penalty[0, 0] = 0.0
    for _ in range(50):
        z = np.clip(x @ beta, -35, 35)
        p = 1 / (1 + np.exp(-z))
        gradient = x.T @ (p - y) + penalty @ beta
        weights = np.maximum(p * (1 - p), 1e-6)
        hessian = x.T @ (x * weights[:, None]) + penalty
        step = np.linalg.solve(hessian, gradient)
        beta -= step
        if np.max(np.abs(step)) < 1e-7:
            break
    return beta


def _group_stats(rows: list[dict[str, object]], key_fields: tuple[str, ...]):
    groups: dict[tuple, list[float]] = defaultdict(list)
    for row in rows:
        groups[tuple(row[k] for k in key_fields)].append(
            float(row["signed_revision_pct_of_weekly"]))
    return groups


def _baseline_predictions(train: list[dict[str, object]],
                          test: list[dict[str, object]],
                          threshold: float) -> dict[str, dict[str, list[float]]]:
    y = np.array([float(r["signed_revision_pct_of_weekly"]) for r in train])
    absolute = np.abs(y)
    heavy = (absolute >= threshold).astype(float)
    series = _group_stats(train, ("series_id",))
    series_month = _group_stats(train, ("series_id", "calendar_month"))
    result: dict[str, dict[str, list[float]]] = {}
    definitions = {
        "zero": (lambda r: 0.0, lambda r: float(np.median(absolute)),
                 lambda r: float(heavy.mean())),
        "global_mean": (lambda r: float(y.mean()), lambda r: float(absolute.mean()),
                        lambda r: float(heavy.mean())),
        "global_median": (lambda r: float(np.median(y)),
                          lambda r: float(np.median(absolute)),
                          lambda r: float(heavy.mean())),
        "series_mean": (
            lambda r: float(np.mean(series[(r["series_id"],)])),
            lambda r: float(np.mean(np.abs(series[(r["series_id"],)]))),
            lambda r: float(np.mean(np.abs(series[(r["series_id"],)]) >= threshold)),
        ),
        "series_median": (
            lambda r: float(np.median(series[(r["series_id"],)])),
            lambda r: float(np.median(np.abs(series[(r["series_id"],)]))),
            lambda r: float(np.mean(np.abs(series[(r["series_id"],)]) >= threshold)),
        ),
        "series_month_mean": (
            lambda r: float(np.mean(series_month.get(
                (r["series_id"], r["calendar_month"]),
                series[(r["series_id"],)]))),
            lambda r: float(np.mean(np.abs(series_month.get(
                (r["series_id"], r["calendar_month"]),
                series[(r["series_id"],)])))),
            lambda r: float(np.mean(np.abs(series_month.get(
                (r["series_id"], r["calendar_month"]),
                series[(r["series_id"],)])) >= threshold)),
        ),
    }
    for name, (signed_fn, abs_fn, heavy_fn) in definitions.items():
        result[name] = {
            "signed_pct": [signed_fn(r) for r in test],
            "abs_pct": [abs_fn(r) for r in test],
            "heavy_probability": [float(np.clip(heavy_fn(r), 0.001, 0.999)) for r in test],
        }
    return result


def _fit_predict(train, test, threshold, feature_set, alpha, abs_alpha, logistic_l2):
    x_train, names, scaler = _design(train, feature_set)
    x_test, _, _ = _design(test, feature_set, scaler)
    y = np.array([float(r["signed_revision_pct_of_weekly"]) for r in train])
    beta = _ridge_fit(x_train, y, alpha)
    signed = x_test @ beta
    residual = y - x_train @ beta
    abs_beta = _ridge_fit(x_train, np.log1p(np.abs(y)), abs_alpha)
    absolute = np.maximum(np.expm1(x_test @ abs_beta), 0.0)
    heavy_y = (np.abs(y) >= threshold).astype(float)
    logistic_beta = _logistic_fit(x_train, heavy_y, l2=logistic_l2)
    heavy = 1 / (1 + np.exp(-np.clip(x_test @ logistic_beta, -35, 35)))
    return {
        "signed": signed, "absolute": absolute, "heavy": heavy,
        "residual_quantiles": np.quantile(residual, [0.10, 0.90]),
        "names": names, "signed_beta": beta, "abs_beta": abs_beta,
        "logistic_beta": logistic_beta,
    }


def _select_hyperparameters(leg_rows, threshold, test_year, feature_set):
    """Select penalties on the three preceding walk-forward years only."""
    candidates = [1.0, 10.0, 100.0, 1000.0]
    scores = {c: [] for c in candidates}
    abs_scores = {c: [] for c in candidates}
    logistic_scores = {c: [] for c in candidates}
    for val_year in range(test_year - 3, test_year):
        cutoff = date(val_year, 1, 1)
        train = [r for r in leg_rows if _parse_date(str(r["label_available_date"])) < cutoff]
        val = [r for r in leg_rows if r["year"] == val_year]
        if not train or not val:
            continue
        y = np.array([float(r["signed_revision_pct_of_weekly"]) for r in val])
        heavy = (np.abs(y) >= threshold).astype(float)
        for candidate in candidates:
            fitted = _fit_predict(train, val, threshold, feature_set,
                                  candidate, candidate, candidate / 10)
            scores[candidate].append(np.mean(np.abs(y - fitted["signed"])))
            abs_scores[candidate].append(np.mean(np.abs(np.abs(y) - fitted["absolute"])))
            logistic_scores[candidate].append(np.mean((fitted["heavy"] - heavy) ** 2))
    def best(score_map):
        return min(candidates, key=lambda c: np.mean(score_map[c]) if score_map[c] else np.inf)
    return best(scores), best(abs_scores), best(logistic_scores) / 10


def walk_forward(dataset: list[dict[str, object]], thresholds: dict[str, float],
                 years: Iterable[int] = PRIMARY_YEARS,
                 feature_set: str = "full", alpha: float | None = None,
                 include_baselines: bool = True) -> list[dict[str, object]]:
    predictions: list[dict[str, object]] = []
    for leg in LEGS:
        leg_rows = [r for r in dataset if r["leg"] == leg and r["basis_consistent"]]
        for year in years:
            cutoff = date(year, 1, 1)
            train = [r for r in leg_rows
                     if _parse_date(str(r["label_available_date"])) < cutoff]
            test = [r for r in leg_rows if r["year"] == year]
            if not train or not test:
                continue
            if alpha is None:
                selected_alpha, selected_abs_alpha, selected_l2 = _select_hyperparameters(
                    leg_rows, thresholds[leg], year, feature_set)
            else:
                selected_alpha = selected_abs_alpha = alpha
                selected_l2 = 1.0
            fitted = _fit_predict(train, test, thresholds[leg], feature_set,
                                  selected_alpha, selected_abs_alpha, selected_l2)
            signed_pred = fitted["signed"]
            abs_pred = fitted["absolute"]
            heavy_pred = fitted["heavy"]
            lo_q, hi_q = fitted["residual_quantiles"]
            methods: dict[str, dict[str, list[float]]] = {
                "ridge_logistic": {
                    "signed_pct": signed_pred.tolist(),
                    "abs_pct": abs_pred.tolist(),
                    "heavy_probability": heavy_pred.tolist(),
                }
            }
            if include_baselines:
                methods.update(_baseline_predictions(train, test, thresholds[leg]))
            for method, values in methods.items():
                for i, row in enumerate(test):
                    pred_pct = float(values["signed_pct"][i])
                    corrected = float(row["weekly_first_mb"]) * (1 + pred_pct / 100)
                    predictions.append({
                        **{k: row[k] for k in (
                            "leg", "series_id", "product", "geography", "data_month",
                            "year", "calendar_month", "weekly_first_mb", "later_mb",
                            "signed_revision_mb", "signed_revision_pct_of_weekly",
                            "abs_revision_mb", "abs_revision_pct_of_weekly",
                            "known_disruption_active")},
                        "method": method,
                        "feature_set": feature_set,
                        "alpha": selected_alpha,
                        "abs_alpha": selected_abs_alpha,
                        "logistic_l2": selected_l2,
                        "train_n": len(train),
                        "train_label_cutoff": cutoff.isoformat(),
                        "heavy_threshold_pct": thresholds[leg],
                        "heavy_actual": float(
                            float(row["abs_revision_pct_of_weekly"]) >= thresholds[leg]),
                        "predicted_signed_pct": pred_pct,
                        "predicted_abs_pct": float(values["abs_pct"][i]),
                        "predicted_heavy_probability": float(
                            values["heavy_probability"][i]),
                        "corrected_estimate_mb": corrected,
                        "corrected_abs_error_mb": abs(float(row["later_mb"]) - corrected),
                        "uncorrected_abs_error_mb": float(row["abs_revision_mb"]),
                        "interval_lower_pct": pred_pct + float(lo_q) if method == "ridge_logistic" else "",
                        "interval_upper_pct": pred_pct + float(hi_q) if method == "ridge_logistic" else "",
                        "interval_covered": float(
                            pred_pct + lo_q <= float(row["signed_revision_pct_of_weekly"])
                            <= pred_pct + hi_q) if method == "ridge_logistic" else "",
                    })
    return predictions


def _auc(y: np.ndarray, score: np.ndarray) -> float:
    positives = y == 1
    negatives = ~positives
    if positives.sum() == 0 or negatives.sum() == 0:
        return float("nan")
    order = np.argsort(score)
    ranks = np.empty(len(score), dtype=float)
    ranks[order] = np.arange(1, len(score) + 1)
    # Average ranks for ties.
    sorted_score = score[order]
    i = 0
    while i < len(score):
        j = i
        while j + 1 < len(score) and sorted_score[j + 1] == sorted_score[i]:
            j += 1
        if j > i:
            ranks[order[i:j + 1]] = ranks[order[i:j + 1]].mean()
        i = j + 1
    return float((ranks[positives].sum() - positives.sum() * (positives.sum() + 1) / 2)
                 / (positives.sum() * negatives.sum()))


def metric_row(rows: list[dict[str, object]]) -> dict[str, float]:
    y = np.array([float(r["signed_revision_pct_of_weekly"]) for r in rows])
    pred = np.array([float(r["predicted_signed_pct"]) for r in rows])
    abs_y = np.abs(y)
    abs_pred = np.array([float(r["predicted_abs_pct"]) for r in rows])
    heavy = np.array([float(r["heavy_actual"]) for r in rows])
    prob = np.array([float(r["predicted_heavy_probability"]) for r in rows])
    corrected = np.array([float(r["corrected_abs_error_mb"]) for r in rows])
    uncorrected = np.array([float(r["uncorrected_abs_error_mb"]) for r in rows])
    later = np.array([float(r["later_mb"]) for r in rows])
    weekly = np.array([float(r["weekly_first_mb"]) for r in rows])
    coverage = [float(r["interval_covered"]) for r in rows if r["interval_covered"] != ""]
    return {
        "n": len(rows),
        "signed_mae_pct": float(np.mean(np.abs(y - pred))),
        "signed_rmse_pct": float(np.sqrt(np.mean((y - pred) ** 2))),
        "abs_revision_mae_pct": float(np.mean(np.abs(abs_y - abs_pred))),
        "abs_revision_rmse_pct": float(np.sqrt(np.mean((abs_y - abs_pred) ** 2))),
        "corrected_mae_mb": float(np.mean(corrected)),
        "uncorrected_mae_mb": float(np.mean(uncorrected)),
        "corrected_mape_pct": float(np.mean(corrected / np.abs(later)) * 100),
        "uncorrected_mape_pct": float(np.mean(uncorrected / np.abs(later)) * 100),
        "heavy_prevalence": float(np.mean(heavy)),
        "heavy_auc": _auc(heavy, prob),
        "heavy_brier": float(np.mean((prob - heavy) ** 2)),
        "mean_predicted_heavy_probability": float(np.mean(prob)),
        "interval_80_coverage": float(np.mean(coverage)) if coverage else float("nan"),
    }


def grouped_metrics(predictions: list[dict[str, object]],
                    group_fields: tuple[str, ...]) -> list[dict[str, object]]:
    groups: dict[tuple, list[dict[str, object]]] = defaultdict(list)
    for row in predictions:
        groups[tuple(row[field] for field in group_fields)].append(row)
    output = []
    for key, rows in sorted(groups.items(), key=lambda item: str(item[0])):
        output.append({**dict(zip(group_fields, key)), **metric_row(rows)})
    return output


def bootstrap_differences(predictions: list[dict[str, object]],
                          baselines: tuple[str, ...] = (
                              "zero", "series_median", "series_month_mean"),
                          iterations: int = 2000, seed: int = 20261208):
    """Month-cluster bootstrap for ridge minus baseline MAE/Brier."""
    rng = np.random.default_rng(seed)
    output = []
    for baseline in baselines:
        for leg in LEGS:
            model = [r for r in predictions if r["leg"] == leg and r["method"] == "ridge_logistic"]
            base = {(r["series_id"], r["data_month"]): r for r in predictions
                    if r["leg"] == leg and r["method"] == baseline}
            paired = [(r, base[(r["series_id"], r["data_month"])]) for r in model
                      if (r["series_id"], r["data_month"]) in base]
            months = sorted(set(str(r["data_month"]) for r, _ in paired))
            by_month = {m: [(r, b) for r, b in paired if r["data_month"] == m] for m in months}
            def differences(sample_months):
                pairs = [pair for m in sample_months for pair in by_month[m]]
                mae = np.mean([
                    abs(float(r["signed_revision_pct_of_weekly"]) - float(r["predicted_signed_pct"]))
                    - abs(float(b["signed_revision_pct_of_weekly"]) - float(b["predicted_signed_pct"]))
                    for r, b in pairs])
                brier = np.mean([
                    (float(r["predicted_heavy_probability"]) - float(r["heavy_actual"])) ** 2
                    - (float(b["predicted_heavy_probability"]) - float(b["heavy_actual"])) ** 2
                    for r, b in pairs])
                return float(mae), float(brier)
            point = differences(months)
            boot = np.array([differences(rng.choice(months, size=len(months), replace=True))
                             for _ in range(iterations)])
            for i, metric in enumerate(("signed_mae_pct", "heavy_brier")):
                output.append({
                    "leg": leg, "comparison": f"ridge_logistic_minus_{baseline}",
                    "metric": metric, "difference": point[i],
                    "ci_lower_95": float(np.quantile(boot[:, i], 0.025)),
                    "ci_upper_95": float(np.quantile(boot[:, i], 0.975)),
                    "bootstrap_iterations": iterations, "cluster": "data_month",
                    "n_months": len(months),
                })
    return output


def calibration_rows(predictions: list[dict[str, object]]) -> list[dict[str, object]]:
    output = []
    for leg in LEGS:
        rows = [r for r in predictions if r["leg"] == leg and r["method"] == "ridge_logistic"]
        rows.sort(key=lambda r: float(r["predicted_heavy_probability"]))
        for bin_index in range(5):
            part = rows[bin_index * len(rows) // 5:(bin_index + 1) * len(rows) // 5]
            if part:
                output.append({
                    "leg": leg, "calibration_quintile": bin_index + 1, "n": len(part),
                    "mean_predicted_probability": float(np.mean([
                        float(r["predicted_heavy_probability"]) for r in part])),
                    "observed_heavy_rate": float(np.mean([
                        float(r["heavy_actual"]) for r in part])),
                })
    return output


def practitioner_table(predictions: list[dict[str, object]]) -> list[dict[str, object]]:
    rows = [r for r in predictions if r["method"] == "ridge_logistic"]
    seasons = {12: "Dec-Feb", 1: "Dec-Feb", 2: "Dec-Feb",
               3: "Mar-May", 4: "Mar-May", 5: "Mar-May",
               6: "Jun-Aug", 7: "Jun-Aug", 8: "Jun-Aug",
               9: "Sep-Nov", 10: "Sep-Nov", 11: "Sep-Nov"}
    for row in rows:
        row["season"] = seasons[int(row["calendar_month"])]
    output = []
    for fields in (("leg", "product", "geography"),
                   ("leg", "product", "geography", "season")):
        groups: dict[tuple, list[dict[str, object]]] = defaultdict(list)
        for row in rows:
            groups[tuple(row[f] for f in fields)].append(row)
        for key, part in sorted(groups.items(), key=lambda item: str(item[0])):
            prob = float(np.mean([float(r["predicted_heavy_probability"]) for r in part]))
            expected_abs = float(np.mean([float(r["predicted_abs_pct"]) for r in part]))
            output.append({
                "table_level": "product_geography_season" if len(fields) == 4 else "product_geography",
                **dict(zip(fields, key)),
                "season": key[3] if len(fields) == 4 else "All year",
                "n_oos": len(part),
                "revision_risk_score_0_100": round(100 * prob, 1),
                "mean_predicted_heavy_probability": prob,
                "mean_expected_abs_revision_pct": expected_abs,
                "observed_heavy_rate": float(np.mean([float(r["heavy_actual"]) for r in part])),
                "observed_abs_revision_pct": float(np.mean([
                    float(r["abs_revision_pct_of_weekly"]) for r in part])),
                "observed_signed_mae_pct": metric_row(part)["signed_mae_pct"],
            })
    return output



def _previous_month(month: str) -> str:
    year, mon = map(int, month.split("-"))
    mon -= 1
    if mon == 0:
        year, mon = year - 1, 12
    return f"{year:04d}-{mon:02d}"


def signal_flip_rows(dataset: list[dict[str, object]],
                     thresholds: dict[str, float],
                     predictions: list[dict[str, object]] | None = None) -> list[dict[str, object]]:
    """Build/draw sign flips between first-release and later monthly changes.

    The first-release signal is the change in the month-aligned weekly first
    print from the prior month's aligned first print. The later signal is the
    corresponding PSM-first or PSA-final month-to-month change. Both months
    must be basis-consistent. Zero changes are retained in counts but cannot
    be classified as a build or draw, so flip rates use nonzero pairs.
    """
    risk = {}
    if predictions:
        risk = {(str(r["leg"]), str(r["series_id"]), str(r["data_month"])):
                float(r["predicted_heavy_probability"])
                for r in predictions if r["method"] == "ridge_logistic"}
    by_key = {(str(r["leg"]), str(r["series_id"]), str(r["data_month"])): r
              for r in dataset}
    events: list[dict[str, object]] = []
    for row in dataset:
        if not row["basis_consistent"]:
            continue
        prior = by_key.get((str(row["leg"]), str(row["series_id"]),
                            _previous_month(str(row["data_month"]))))
        if prior is None or not prior["basis_consistent"]:
            continue
        first_change = float(row["weekly_first_mb"]) - float(prior["weekly_first_mb"])
        later_change = float(row["later_mb"]) - float(prior["later_mb"])
        nonzero = first_change != 0 and later_change != 0
        events.append({
            "leg": row["leg"], "series_id": row["series_id"],
            "product": row["product"], "geography": row["geography"],
            "data_month": row["data_month"], "year": row["year"],
            "first_release_change_mb": first_change,
            "later_change_mb": later_change,
            "change_revision_mb": later_change - first_change,
            "nonzero_signal_pair": nonzero,
            "signal_flip": bool(nonzero and (first_change > 0) != (later_change > 0)),
            "heavy_revision": float(row["abs_revision_pct_of_weekly"]) >= thresholds[str(row["leg"])],
            "predicted_heavy_probability": risk.get(
                (str(row["leg"]), str(row["series_id"]), str(row["data_month"]))),
        })

    def summarise(part: list[dict[str, object]]) -> dict[str, object]:
        nonzero = [r for r in part if r["nonzero_signal_pair"]]
        heavy = [r for r in nonzero if r["heavy_revision"]]
        light = [r for r in nonzero if not r["heavy_revision"]]
        def rate(rows):
            return float(np.mean([bool(r["signal_flip"]) for r in rows])) if rows else float("nan")
        return {
            "n_month_pairs": len(part), "n_nonzero_signal_pairs": len(nonzero),
            "n_signal_flips": sum(bool(r["signal_flip"]) for r in nonzero),
            "signal_flip_rate": rate(nonzero),
            "n_heavy_nonzero": len(heavy), "heavy_signal_flip_rate": rate(heavy),
            "n_not_heavy_nonzero": len(light),
            "not_heavy_signal_flip_rate": rate(light),
            "mean_abs_first_release_change_mb": float(np.mean([
                abs(float(r["first_release_change_mb"])) for r in part])) if part else float("nan"),
            "mean_abs_later_change_mb": float(np.mean([
                abs(float(r["later_change_mb"])) for r in part])) if part else float("nan"),
            "mean_abs_change_revision_mb": float(np.mean([
                abs(float(r["change_revision_mb"])) for r in part])) if part else float("nan"),
        }

    output: list[dict[str, object]] = []
    samples = {
        "all_basis_consistent": events,
        "oos_2018_2023": [r for r in events if 2018 <= int(r["year"]) <= 2023],
    }
    for sample, sample_rows in samples.items():
        for fields in (("leg",), ("leg", "product"), ("leg", "geography"),
                       ("leg", "product", "geography")):
            groups: dict[tuple, list[dict[str, object]]] = defaultdict(list)
            for row in sample_rows:
                groups[tuple(row[f] for f in fields)].append(row)
            for key, part in sorted(groups.items(), key=lambda item: str(item[0])):
                output.append({
                    "sample": sample,
                    "group_level": "_".join(fields),
                    **dict(zip(fields, key)),
                    "product": key[fields.index("product")] if "product" in fields else "All products",
                    "geography": key[fields.index("geography")] if "geography" in fields else "All geographies",
                    **summarise(part),
                })
    # Out-of-sample flip rate by predicted-risk quintile, by leg.
    for leg in LEGS:
        part = [r for r in samples["oos_2018_2023"]
                if r["leg"] == leg and r["predicted_heavy_probability"] is not None]
        part.sort(key=lambda r: float(r["predicted_heavy_probability"]))
        for quintile in range(5):
            chunk = part[quintile * len(part) // 5:(quintile + 1) * len(part) // 5]
            if chunk:
                output.append({
                    "sample": "oos_2018_2023", "group_level": "leg_risk_quintile",
                    "leg": leg, "product": "All products",
                    "geography": "All geographies", "risk_quintile": quintile + 1,
                    "mean_predicted_heavy_probability": float(np.mean([
                        float(r["predicted_heavy_probability"]) for r in chunk])),
                    **summarise(chunk),
                })
    return output


def _json_clean(value):
    if isinstance(value, dict):
        return {k: _json_clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_clean(v) for v in value]
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return value


def _write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields: list[str] = []
    for row in rows:
        for field in row:
            if field not in fields:
                fields.append(field)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _figure(project: Path, predictions: list[dict[str, object]],
            calibration: list[dict[str, object]]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    metrics = grouped_metrics(predictions, ("leg", "method"))
    methods = ["zero", "series_month_mean", "ridge_logistic"]
    labels = {"zero": "Zero revision", "series_month_mean": "Series-month mean",
              "ridge_logistic": "Ridge/logistic"}
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.2))
    x = np.arange(len(LEGS))
    width = 0.24
    for i, method in enumerate(methods):
        values = [next(r["signed_mae_pct"] for r in metrics
                       if r["leg"] == leg and r["method"] == method) for leg in LEGS]
        axes[0].bar(x + (i - 1) * width, values, width=width, label=labels[method])
    axes[0].set_xticks(x, ["Weekly to PSM", "Weekly to final"])
    axes[0].set_ylabel("Out-of-sample MAE, percentage points")
    axes[0].set_title("Signed revision prediction")
    axes[0].legend(frameon=False, fontsize=8)
    for leg, marker in zip(LEGS, ("o", "s")):
        part = [r for r in calibration if r["leg"] == leg]
        axes[1].plot([r["mean_predicted_probability"] for r in part],
                     [r["observed_heavy_rate"] for r in part], marker=marker,
                     label="Weekly to PSM" if leg == "weekly_to_psm" else "Weekly to final")
    axes[1].plot([0, 1], [0, 1], color="grey", linewidth=1, linestyle="--")
    axes[1].set_xlabel("Mean predicted heavy-revision probability")
    axes[1].set_ylabel("Observed heavy-revision rate")
    axes[1].set_title("Heavy-revision calibration")
    axes[1].legend(frameon=False, fontsize=8)
    fig.tight_layout()
    out = project / "outputs/figures/revision_risk_model.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out)
    fig.savefig(out.with_suffix(".png"), dpi=200)
    plt.close(fig)


def run(project: Path) -> dict[str, object]:
    dataset = build_dataset(project)
    thresholds = heavy_thresholds(dataset)
    predictions = walk_forward(dataset, thresholds)
    extension = walk_forward(dataset, thresholds, years=EXTENSION_YEARS)
    # Extension is meaningful only for weekly-to-PSM; final labels do not exist.
    extension = [r for r in extension if r["leg"] == "weekly_to_psm"]
    ablations: list[dict[str, object]] = []
    for feature_set, alpha in (("no_lag_history", 10.0), ("no_disruption", 10.0),
                               ("full", 1.0), ("full", 100.0)):
        ablations.extend(walk_forward(
            dataset, thresholds, feature_set=feature_set, alpha=alpha,
            include_baselines=False))
    tables = project / "outputs/tables"
    _write_csv(tables / "revision_risk_predictions_oos.csv", predictions)
    _write_csv(tables / "revision_risk_metrics_by_leg_method.csv",
               grouped_metrics(predictions, ("leg", "method")))
    _write_csv(tables / "revision_risk_metrics_by_year.csv",
               grouped_metrics(predictions, ("leg", "method", "year")))
    _write_csv(tables / "revision_risk_metrics_by_product.csv",
               grouped_metrics(predictions, ("leg", "method", "product")))
    _write_csv(tables / "revision_risk_metrics_by_geography.csv",
               grouped_metrics(predictions, ("leg", "method", "geography")))
    _write_csv(tables / "revision_risk_metrics_by_product_geography.csv",
               grouped_metrics([r for r in predictions if r["method"] in
                                ("zero", "series_month_mean", "ridge_logistic")],
                               ("leg", "method", "product", "geography")))
    calibration = calibration_rows(predictions)
    _write_csv(tables / "revision_risk_calibration.csv", calibration)
    bootstrap = bootstrap_differences(predictions)
    _write_csv(tables / "revision_risk_bootstrap_differences.csv", bootstrap)
    _write_csv(tables / "revision_risk_practitioner_table.csv",
               practitioner_table(predictions))
    signal_flips = signal_flip_rows(dataset, thresholds, predictions)
    _write_csv(tables / "revision_signal_flips.csv", signal_flips)
    _write_csv(tables / "revision_risk_extension_2024_2025_metrics.csv",
               grouped_metrics(extension, ("leg", "method")))
    robustness: list[dict[str, object]] = []
    subsets = {
        "primary_2018_2023": predictions,
        "exclude_disruption_months": [r for r in predictions
                                      if not float(r["known_disruption_active"])],
        "padd_only_exclude_us": [r for r in predictions if r["geography"] != "US"],
        "us_only": [r for r in predictions if r["geography"] == "US"],
    }
    for name, rows in subsets.items():
        for row in grouped_metrics(rows, ("leg", "method")):
            robustness.append({"robustness_sample": name, **row})
    for row in grouped_metrics(ablations, ("leg", "method", "feature_set", "alpha")):
        robustness.append({"robustness_sample": "ablation_or_alpha", **row})
    _write_csv(tables / "revision_risk_robustness.csv", robustness)
    coefficient_rows = []
    for leg in LEGS:
        leg_rows = [r for r in dataset if r["leg"] == leg and r["basis_consistent"]]
        cutoff = date(2024, 1, 1)
        train = [r for r in leg_rows if _parse_date(str(r["label_available_date"])) < cutoff]
        alpha, abs_alpha, l2 = _select_hyperparameters(leg_rows, thresholds[leg], 2024, "full")
        fitted = _fit_predict(train, train[:1], thresholds[leg], "full", alpha, abs_alpha, l2)
        for name, signed_coef, abs_coef, logistic_coef in zip(
                fitted["names"], fitted["signed_beta"], fitted["abs_beta"], fitted["logistic_beta"]):
            coefficient_rows.append({
                "leg": leg, "training_label_cutoff": cutoff.isoformat(),
                "selected_alpha": alpha, "selected_abs_alpha": abs_alpha,
                "selected_logistic_l2": l2, "feature": name,
                "signed_ridge_coefficient": float(signed_coef),
                "log_abs_ridge_coefficient": float(abs_coef),
                "heavy_logistic_coefficient": float(logistic_coef),
            })
    _write_csv(tables / "revision_risk_coefficients_2024_refit.csv", coefficient_rows)
    _figure(project, predictions, calibration)
    summary = {
        "primary_test_years": list(PRIMARY_YEARS),
        "heavy_threshold_pct_of_weekly": thresholds,
        "heavy_threshold_definition": (
            "75th percentile of basis-consistent absolute percent revision "
            "among labels available before 2018-01-01, frozen by leg"),
        "prediction_rows": len(predictions),
        "metrics_by_leg_method": grouped_metrics(predictions, ("leg", "method")),
        "bootstrap_differences": bootstrap,
        "signal_flips_headline": [r for r in signal_flips
                                  if r["group_level"] in ("leg", "leg_risk_quintile")],
        "extension_2024_2025_weekly_to_psm": grouped_metrics(
            extension, ("leg", "method")),
        "leakage_controls": [
            "annual refit using labels available before 1 January of test year",
            "lagged revision history restricted to labels published by weekly release date",
            "features from first prints and calendar/product/geography only",
            "basis-contaminated observations excluded from primary training and test",
            "heavy thresholds frozen from pre-2018 available labels",
        ],
    }
    (project / "outputs/revision_risk_summary.json").write_text(
        json.dumps(_json_clean(summary), indent=2, allow_nan=False), encoding="utf-8")
    return _json_clean(summary)
