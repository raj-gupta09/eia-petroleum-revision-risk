"""Parsers for verified EIA archive table structures.

These parsers implement only the table layouts verified in
docs/expanded-extraction-plan.md and config/source_table_mapping.csv:
WPSR Tables 4, 5, 6 and PSM Tables 25 and 55.

They parse already-downloaded CSV text. They do not fetch anything.
Values are returned in thousand barrels (stocks) unless noted.
Geography labels repeat across blocks in WPSR tables, so parsing is
by block order, never by geography label alone.
"""
from __future__ import annotations

import csv
import io

GEOGRAPHY_LABELS = {
    "East Coast (PADD 1)": "PADD 1",
    "Midwest (PADD 2)": "PADD 2",
    "Gulf Coast (PADD 3)": "PADD 3",
    "Rocky Mountain (PADD 4)": "PADD 4",
    "West Coast (PADD 5)": "PADD 5",
    "PADDs 4 and 5": "PADD 4+5",
}
SUB_PADD_LABELS = {"New England (PADD 1A)", "Central Atlantic (PADD 1B)", "Lower Atlantic (PADD 1C)"}


def _rows(csv_text: str) -> list[list[str]]:
    return [row for row in csv.reader(io.StringIO(csv_text)) if row and any(cell.strip() for cell in row)]


def _num(cell: str) -> float | None:
    text = cell.strip().replace(",", "")
    if text in {"", "-", "--", "–", "– –", "W", "NA"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _block_geographies(rows: list[list[str]], start_label: str, value_col: int,
                       stub_col: int = 0, scale: float = 1000.0) -> dict[str, float]:
    """Read one product block: total row, then geography rows until next block.

    The total row label is start_label. Following rows whose label is a
    geography (or sub-PADD, skipped) belong to the block. The first
    non-geography label ends the block.
    """
    result: dict[str, float] = {}
    in_block = False
    for row in rows:
        if len(row) <= max(stub_col, value_col):
            continue
        label = row[stub_col].strip()
        if not in_block:
            if label == start_label:
                value = _num(row[value_col])
                if value is not None:
                    result["US"] = value * scale
                in_block = True
            continue
        if label in SUB_PADD_LABELS:
            continue
        if label in GEOGRAPHY_LABELS:
            value = _num(row[value_col])
            if value is not None:
                result[GEOGRAPHY_LABELS[label]] = value * scale
            continue
        break
    return result


def parse_wpsr_table4_crude(csv_text: str) -> dict[str, float]:
    """Commercial crude stocks by geography, thousand barrels.

    WPSR Table 4 CSV: STUB_1, then date columns. First date column is
    the current week. Million barrels with 3 decimals.
    """
    rows = _rows(csv_text)
    result = _block_geographies(rows, "Commercial (Excluding SPR)", value_col=1)
    # Cushing and Alaska In-Transit rows sit inside the block and are
    # not geographies; _block_geographies stops at Cushing, so PADD 3-5
    # need a second pass over the rows after it.
    if "PADD 5" not in result:
        seen_commercial = False
        for row in rows:
            label = row[0].strip()
            if label == "Commercial (Excluding SPR)":
                seen_commercial = True
                continue
            if not seen_commercial:
                continue
            if label in {"Cushing", "Alaska In-Transit"}:
                continue
            if label in GEOGRAPHY_LABELS:
                value = _num(row[1])
                if value is not None:
                    result.setdefault(GEOGRAPHY_LABELS[label], value * 1000.0)
                continue
            break
    return result


def parse_wpsr_table5_motor_gasoline(csv_text: str) -> dict[str, float]:
    """Total motor gasoline stocks by geography, thousand barrels.

    WPSR Table 5 CSV: STUB_1, STUB_2, then date columns. Only the
    first block (Total Motor Gasoline) is read.
    """
    rows = _rows(csv_text)
    return _block_geographies(rows, "Total Motor Gasoline", value_col=2, stub_col=1)


def parse_wpsr_table6(csv_text: str, product_row: str) -> dict[str, float]:
    """One Table 6 product block by geography, thousand barrels.

    product_row is one of Distillate Fuel Oil, Kerosene-Type Jet Fuel,
    Propane/Propylene. Propane/propylene returns PADD 4+5 combined;
    separate PADD 4 and PADD 5 are not published weekly.
    """
    rows = _rows(csv_text)
    return _block_geographies(rows, product_row, value_col=1)


PSM55_TOP_LEVEL = {
    "Crude Oil", "Propane/Propylene", "Propane", "Propylene",
    "Motor Gasoline Blending Components", "Finished Motor Gasoline",
    "Kerosene-Type Jet Fuel", "Distillate Fuel Oil",
}


def parse_psm_table55(csv_text: str) -> dict[str, dict[str, float]]:
    """PSM Table 55 stocks by product and geography, thousand barrels.

    Columns: STUB_1, 1, 2, 3, 4, 5, U.S. Total. Only the first
    occurrence of each top-level product row is read; sub-rows such as
    Refinery, Bulk Terminal, Pipeline repeat and are ignored.
    Motor gasoline total and propane/propylene combined are derived
    where the components are published separately.
    """
    rows = _rows(csv_text)
    geographies = ["PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5", "US"]
    found: dict[str, dict[str, float]] = {}
    for row in rows[1:]:
        label = row[0].strip()
        if label not in PSM55_TOP_LEVEL or label in found:
            continue
        values = {}
        for geo, cell in zip(geographies, row[1:7]):
            value = _num(cell)
            if value is not None:
                values[geo] = value
        found[label] = values
    result: dict[str, dict[str, float]] = {}
    if "Distillate Fuel Oil" in found:
        result["distillate"] = found["Distillate Fuel Oil"]
    if "Kerosene-Type Jet Fuel" in found:
        result["jet_fuel"] = found["Kerosene-Type Jet Fuel"]
    if "Motor Gasoline Blending Components" in found and "Finished Motor Gasoline" in found:
        result["motor_gasoline"] = {
            geo: found["Motor Gasoline Blending Components"][geo] + found["Finished Motor Gasoline"][geo]
            for geo in geographies
            if geo in found["Motor Gasoline Blending Components"] and geo in found["Finished Motor Gasoline"]
        }
    if "Propane/Propylene" in found:
        result["propane_propylene"] = found["Propane/Propylene"]
    elif "Propane" in found and "Propylene" in found:
        result["propane_propylene"] = {
            geo: found["Propane"][geo] + found["Propylene"][geo]
            for geo in geographies
            if geo in found["Propane"] and geo in found["Propylene"]
        }
    return result


def parse_psm_table25(csv_text: str) -> dict[str, dict[str, float]]:
    """PSM Table 25 crude rows, thousand barrels / thousand barrels per day.

    Columns: STUB_1, STUB_2, 1, 2, 3, 4, 5, Total, Daily Average.
    Returns commercial ending stocks by geography (thousand barrels),
    refinery inputs monthly totals by geography plus US daily average,
    and field production US daily average.
    """
    rows = _rows(csv_text)
    geographies = ["PADD 1", "PADD 2", "PADD 3", "PADD 4", "PADD 5", "US"]
    result: dict[str, dict[str, float]] = {}
    for row in rows[1:]:
        if len(row) < 9:
            continue
        stub1, stub2 = row[0].strip(), row[1].strip()
        values = {}
        for geo, cell in zip(geographies, row[2:8]):
            value = _num(cell)
            if value is not None:
                values[geo] = value
        daily = _num(row[8])
        if stub1 == "Ending Stocks" and stub2 == "Commercial":
            result["commercial_crude_stocks"] = values
        elif stub1 == "Disposition" and stub2 == "Refinery Inputs":
            if daily is not None:
                values["US_daily_average"] = daily
            result["refinery_inputs"] = values
        elif stub1 == "Supply" and stub2 == "Field Production":
            result["field_production"] = {"US_daily_average": daily} if daily is not None else {}
    return result
