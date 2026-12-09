#!/usr/bin/env python3
"""Build basis-consistent product-by-geography MAPE heatmaps."""
import csv
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
rows = list(csv.DictReader((ROOT / "outputs/tables/expanded_product_padd_mape_matrix.csv").open()))
products = [
    ("Commercial crude oil stocks excluding SPR", "Crude"),
    ("Total motor gasoline stocks", "Gasoline"),
    ("Distillate fuel oil stocks", "Distillate"),
    ("Kerosene-type jet fuel stocks", "Jet fuel"),
    ("Propane/propylene stocks", "Propane/propylene"),
]
geographies = ["US", "PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5", "PADD 4+5"]
legs = [("weekly_to_psm", "Weekly to PSM"), ("weekly_to_final", "Weekly to final"),
        ("psm_to_final", "PSM to final")]
fig, axes = plt.subplots(1, 3, figsize=(13, 4.6), sharey=True)
for ax, (leg, title) in zip(axes, legs):
    matrix = np.full((len(products), len(geographies)), np.nan)
    for i, (product, _) in enumerate(products):
        row = next(r for r in rows if r["product"] == product and r["leg"] == leg
                   and r["sample_basis"] == "basis_consistent")
        for j, geo in enumerate(geographies):
            value = row[f"mape_{geo}"]
            if value:
                matrix[i, j] = float(value)
    image = ax.imshow(matrix, cmap="YlOrRd", vmin=0, vmax=7.5, aspect="auto")
    ax.set_title(title)
    ax.set_xticks(range(len(geographies)), geographies, rotation=35, ha="left", fontsize=8)
    for i in range(len(products)):
        for j in range(len(geographies)):
            if np.isfinite(matrix[i, j]):
                ax.text(j, i, f"{matrix[i, j]:.1f}", ha="center", va="center", fontsize=7)
axes[0].set_yticks(range(len(products)), [label for _, label in products], fontsize=9)
fig.colorbar(image, ax=axes, shrink=0.85, label="Mean absolute percent revision")
fig.tight_layout()
out = ROOT / "outputs/figures/product_padd_mape_heatmap.pdf"
fig.savefig(out)
fig.savefig(out.with_suffix(".png"), dpi=200)
print(out)
