# Data dictionary

## Expanded vintage join

File: `data/input/expanded_vintage_join.csv`

One row per retained series and data month. Values are million barrels unless stated otherwise.

| Field | Definition |
|---|---|
| series_id | Stable product-geography identifier |
| product | Petroleum stock product |
| geography | US, PADD 1-5, or propane/propylene PADD 4+5 |
| data_month | Reference month, YYYY-MM |
| unit | Unit for weekly_first, psm_first, and final_value |
| weekly_first | Month-aligned WPSR first-print stock level |
| monthly_from_weekly | Not built for expanded stocks; blank |
| psm_first | First PSM value for the data month |
| final_value | PSA Volume 2 final value; blank after Dec 2023 |
| weekly_release_date | WPSR release date for weekly_first |
| psm_issue_month | PSM issue month reporting data_month |
| basis_flag | Stage-specific definition and coverage flags |
| source_ref | Public EIA source table and URL by stage |
| defect_flag | Archive or alignment defect flags |
| validation_flag | Validation warnings; values are not altered |
| weekly_week_ending | Week ending date aligned to data_month |
| weekly_alignment_status | Alignment rule or fallback used |
| weekly_extraction_status | Weekly extraction status |
| psm_extraction_status | PSM extraction status |
| psa_volume_year | PSA volume year |
| psa_extraction_status | PSA extraction status |
| monthly_from_weekly_status | Monthly-from-weekly build status |
| chain_status | Complete chain or reason final value is unavailable |
| common_final_sample | Included in Aug 2011-Dec 2024 common frame |
| freeze_retained | Passed 120-continuous-month complete-chain rule |

## Revision-risk predictions

File: `outputs/tables/revision_risk_predictions_oos.csv`

One row per leg, method, series, and out-of-sample data month from 2018-2023. Key fields are predicted_signed_pct, predicted_abs_pct, predicted_heavy_probability, corrected_estimate_mb, interval_lower_pct, interval_upper_pct, heavy_threshold_pct, train_n, train_label_cutoff, alpha, abs_alpha, and logistic_l2. Percent revisions in model outputs are relative to the weekly first print.

## Practitioner risk table

File: `outputs/tables/revision_risk_practitioner_table.csv`

Revision-risk score equals 100 times mean out-of-sample predicted heavy-revision probability for the product-geography or product-geography-season cell. It is a historical average score, not a fixed label for a future release.

## Signal flips

File: `outputs/tables/revision_signal_flips.csv`

A signal flip is a sign change between the first-release month-to-month stock change and the later PSM or final month-to-month change, using consecutive basis-consistent months and nonzero changes.
