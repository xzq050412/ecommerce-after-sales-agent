"""Simulated clock.

All business rules and the seed data are evaluated against a *fixed* baseline time
so that evaluation is reproducible regardless of the real date.
Override with the SIM_NOW environment variable (ISO format).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta

DEFAULT_SIM_NOW = "2026-12-20T12:00:00"


def sim_now() -> datetime:
    return datetime.fromisoformat(os.environ.get("SIM_NOW", DEFAULT_SIM_NOW))


def day_start(dt: datetime) -> datetime:
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def next_day_start(dt: datetime) -> datetime:
    """00:00 of the day after `dt` — the unified start point for day-based windows."""
    return day_start(dt) + timedelta(days=1)
