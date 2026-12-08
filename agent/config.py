"""Central configuration: file paths and the business "as-of" date.

Everything can be overridden with environment variables (see .env.example).
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _path(env_name: str, default: Path) -> Path:
    value = os.environ.get(env_name)
    if not value:
        return default
    p = Path(value)
    return p if p.is_absolute() else ROOT / p


WORKBOOK_PATH = _path("MARICO_WORKBOOK", ROOT / "Marico_Synthetic_Data.xlsx")
DB_PATH = _path("MARICO_DB_PATH", ROOT / "data" / "marico.db")
OUTPUT_DIR = _path("MARICO_OUTPUT_DIR", ROOT / "data" / "outputs")


def as_of_date_override() -> date | None:
    """Business date the data is evaluated at.

    The workbook is a snapshot: Order_Date + Days_Since_Last_Order = 2026-11-20 for
    every purchase row, and the inventory snapshot is also dated 2026-11-20. The loader
    derives this date from the data; this override exists only for experiments.
    """
    value = os.environ.get("MARICO_AS_OF_DATE")
    return date.fromisoformat(value) if value else None
