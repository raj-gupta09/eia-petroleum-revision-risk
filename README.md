# Revision risk in first-release petroleum statistics

[![DOI](https://zenodo.org/badge/github/1489244041.svg)](https://doi.org/10.5281/zenodo.25030769)

Code, derived data, and browser application for Rajkumar Gupta's study of EIA petroleum stock revisions by product and PADD.

Archived release v1.0.0 DOI: https://doi.org/10.5281/zenodo.25030770

## Contents
- `src/eia_revision_risk/` analysis and extraction code
- `scripts/` reproducible pipeline entry points
- `tests/` unit tests
- `config/` series scope, source mapping, disruption windows
- `data/expanded_vintage_join.csv` derived vintage dataset
- `outputs/` generated tables, figures, and model summaries
- `site/` static browser revision-risk explorer
- `docs/` data dictionary, model card

## Run tests
```bash
python3 -m pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```

## Browser explorer
The `site/` folder is static HTML, JavaScript, and JSON. It can be hosted free with GitHub Pages using `.github/workflows/pages.yml`, or with Cloudflare Pages by selecting `site` as the output directory.

## Data note
Source data are public EIA publications. No employer data, confidential information, or API keys are included.

## License
Code is licensed under the MIT License. The derived dataset and generated data tables are licensed under CC BY 4.0. See `LICENSE` and `DATA_LICENSE.md`.
