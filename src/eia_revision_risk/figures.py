from __future__ import annotations

from pathlib import Path
from typing import Mapping, Sequence


def _save(fig, path_without_suffix: Path) -> list[Path]:
    path_without_suffix.parent.mkdir(parents=True, exist_ok=True)
    outputs = []
    for suffix, kwargs in ((".pdf", {}), (".png", {"dpi": 300})):
        path = path_without_suffix.with_suffix(suffix)
        fig.savefig(path, bbox_inches="tight", **kwargs)
        outputs.append(path)
    return outputs


def anchor_mean_abs_chart(anchor_rows: Sequence[Mapping[str, str]], output_base: Path) -> list[Path]:
    """Chart only the verified crude anchor statistics from the Paper 1 manuscript."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    selected = [row for row in anchor_rows if row["sample"] == "basis-consistent"]
    label_map = {"weekly_to_psm": "Weekly to PSM", "psm_to_final": "PSM to final", "weekly_to_final": "Weekly to final"}
    labels = [label_map.get(row["leg"], row["leg"].replace("_", " ")) for row in selected]
    values = [float(row["mean_abs_mb"]) for row in selected]
    fig, ax = plt.subplots(figsize=(7.2, 4.2))
    ax.bar(labels, values, color="steelblue")
    ax.set_ylabel("Mean absolute revision (million barrels)")
    ax.set_title("Verified crude-oil anchor: basis-consistent mean absolute revision")
    ax.grid(axis="y", alpha=0.3)
    for index, value in enumerate(values):
        ax.text(index, value, f"{value:.3f}", ha="center", va="bottom")
    outputs = _save(fig, output_base)
    plt.close(fig)
    return outputs


def revision_time_series(records: Sequence[Mapping[str, object]], output_base: Path) -> list[Path]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(8, 4.5))
    series = sorted({(str(row["series_id"]), str(row["geography"]), str(row["leg"])) for row in records})
    for series_id, geography, leg in series:
        subset = sorted(
            [row for row in records if row["series_id"] == series_id and row["geography"] == geography and row["leg"] == leg],
            key=lambda row: str(row["data_month"]),
        )
        ax.plot([row["data_month"] for row in subset], [row["revision"] for row in subset], label=f"{series_id} {geography} {leg}", linewidth=0.9)
    ax.axhline(0, color="black", linewidth=0.8)
    ax.set_xlabel("Data month")
    ax.set_ylabel("Revision (later minus early)")
    ax.tick_params(axis="x", rotation=45)
    ax.grid(alpha=0.3)
    if len(series) <= 12:
        ax.legend(fontsize=7)
    outputs = _save(fig, output_base)
    plt.close(fig)
    return outputs


def seasonality_chart(seasonality_rows: Sequence[Mapping[str, object]], output_base: Path) -> list[Path]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if any(row.get("sample_basis") == "basis_consistent" for row in seasonality_rows):
        seasonality_rows = [row for row in seasonality_rows if row.get("sample_basis") == "basis_consistent"]
    fig, ax = plt.subplots(figsize=(8, 4.5))
    series = sorted({(str(row["series_id"]), str(row["geography"]), str(row["leg"])) for row in seasonality_rows})
    for series_id, geography, leg in series:
        subset = sorted(
            [row for row in seasonality_rows if row["series_id"] == series_id and row["geography"] == geography and row["leg"] == leg],
            key=lambda row: int(row["calendar_month"]),
        )
        ax.plot([row["calendar_month"] for row in subset], [row["mape_early_vs_later_pct"] for row in subset], marker="o", label=f"{series_id} {geography} {leg}")
    ax.set_xticks(range(1, 13))
    ax.set_xlabel("Calendar month")
    ax.set_ylabel("Mean absolute percent error")
    ax.grid(alpha=0.3)
    if len(series) <= 12:
        ax.legend(fontsize=7)
    outputs = _save(fig, output_base)
    plt.close(fig)
    return outputs
