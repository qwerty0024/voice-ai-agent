"""Loader utilities for Phase 1 mock JSON datasets."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent


def _load_json(filename: str) -> list[dict[str, Any]]:
    path = DATA_DIR / filename
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_technicians() -> list[dict[str, Any]]:
    """Return the 3 mock technician records."""
    return _load_json("technicians.json")


def load_appointments() -> list[dict[str, Any]]:
    """Return the 10 existing mock customer appointments."""
    return _load_json("appointments.json")


def load_waiting_list() -> list[dict[str, Any]]:
    """Return the 4 mock waiting-list customer records."""
    return _load_json("waiting_list.json")


def load_all_mock_data() -> dict[str, list[dict[str, Any]]]:
    """Return all Phase 1 mock datasets in one dictionary."""
    return {
        "technicians": load_technicians(),
        "appointments": load_appointments(),
        "waiting_list": load_waiting_list(),
    }
