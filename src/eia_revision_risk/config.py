from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .io_utils import iter_months, read_csv_rows


@dataclass(frozen=True)
class DisruptionWindow:
    event_id: str
    event_name: str
    start_month: str
    end_month: str
    rationale: str
    source_to_verify: str

    @property
    def months(self) -> set[str]:
        return set(iter_months(self.start_month, self.end_month))


def load_series_scope(path: Path) -> list[dict[str, str]]:
    return read_csv_rows(path)


def load_disruption_windows(path: Path) -> list[DisruptionWindow]:
    return [
        DisruptionWindow(
            event_id=row["event_id"],
            event_name=row["event_name"],
            start_month=row["start_month"],
            end_month=row["end_month"],
            rationale=row["rationale"],
            source_to_verify=row["source_to_verify"],
        )
        for row in read_csv_rows(path)
    ]
