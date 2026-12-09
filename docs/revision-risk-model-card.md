# Revision-risk model card

## Purpose

Predict signed percent revision, absolute percent revision, heavy-revision probability, corrected first estimate, and an 80 percent interval at the weekly first release for EIA petroleum stock series.

## Data and evaluation

- Primary test years: 2018-2023, expanding-window walk-forward by year.
- Predictions per leg: 1,953 basis-consistent series-months.
- Heavy thresholds frozen from labels available before 2018: 4.17 percent weekly to PSM and 4.68 percent weekly to final.
- Annual refit uses only labels available before January 1 of the test year.
- Lagged revision features use only labels published by the weekly release date.
- Basis-contaminated crude and propane/propylene segments are excluded from primary training and test samples.

## Model

Ridge regression for signed percent revision, ridge regression on log absolute percent revision, and logistic regression for heavy revision. Penalties are selected from a small grid using the three preceding walk-forward years. Features are product, geography, calendar month, first-release level and recent first-print changes, volatility, alignment fallback, known disruption state, and published lagged revision history.

## Primary results

- Weekly to PSM: signed MAE 3.003 percentage points, corrected MAPE 2.981 percent, AUC 0.780, Brier 0.156, 80 percent interval coverage 79.8 percent.
- Weekly to final: signed MAE 3.205 percentage points, corrected MAPE 3.180 percent, AUC 0.782, Brier 0.146, 80 percent interval coverage 80.0 percent.
- The model beats all listed baselines on signed percentage MAE and corrected MAPE, but not every pooled million-barrel metric.
- Brier improvement over series-median historical rates is small and bootstrap intervals include zero.

## Appropriate use

Use the score to rank first prints by revision risk, widen uncertainty bands, and flag build or draw signals that deserve caution. Recompute the score for each new release. Do not treat average historical product-geography scores as fixed labels.

## Limitations

Annual refitting is conservative. Final labels arrive with a long PSA lag. Propane/propylene basis changes limit the weekly-leg sample. Regional series are correlated within months. The model predicts revision risk, not future petroleum prices or physical balances beyond the later statistical release.
