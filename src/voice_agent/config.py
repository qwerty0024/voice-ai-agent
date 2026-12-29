"""Central configuration and scheduling slot constants."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

SlotCode = Literal["SLOT_1", "SLOT_2", "SLOT_3", "SLOT_4"]

# Scheduling assumption: every technician has exactly 4 fixed daily slots.
SLOTS_PER_TECHNICIAN: int = 4

DAILY_SLOT_WINDOWS: dict[SlotCode, tuple[str, str]] = {
    "SLOT_1": ("09:00", "11:00"),
    "SLOT_2": ("11:30", "13:30"),
    "SLOT_3": ("14:30", "16:30"),
    "SLOT_4": ("17:00", "19:00"),
}

ALL_SLOT_CODES: tuple[SlotCode, ...] = tuple(DAILY_SLOT_WINDOWS.keys())


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables / `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    target_service_date: date = date(2026, 12, 30)
    slots_per_technician: int = SLOTS_PER_TECHNICIAN

    # PostgreSQL (source of truth for bookings)
    postgres_dsn: str = "postgresql://postgres:change_me@localhost:5432/voice_agent_scheduler"

    # MongoDB (transcripts, extracted details, decision logs, human handoffs)
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_db: str = "voice_agent_voice_logs"


def get_settings() -> Settings:
    """Return a validated Settings instance."""
    return Settings()
