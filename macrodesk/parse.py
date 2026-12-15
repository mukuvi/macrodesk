"""Parsing helpers: calendar figures, times and display formatting."""

from __future__ import annotations

import re
from datetime import datetime, timezone

_NUMBER = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*([KkMmBbTt])?$")
_ANY_NUMBER = re.compile(r"([+-]?\d+(?:\.\d+)?)")

_SUFFIX_UNIT = {"k": "K", "m": "M", "b": "B", "t": "T"}

_EMPTY = {"", "-", "—", "n/a", "N/A", "N/D", "nd", "NA"}


def parse_number(raw: object) -> tuple[float | None, str]:
    """Turn '0.2%', '-1.6%', '220B', '51.7' into (value, unit).

    The unit is one of '%', 'K', 'M', 'B', 'T' or '' for a plain number.
    """
    if raw is None:
        return None, ""
    text = str(raw).strip().replace(",", "").replace("\u00a0", " ")
    if text in _EMPTY:
        return None, ""

    unit = ""
    if text.endswith("%"):
        unit = "%"
        text = text[:-1].strip()

    match = _NUMBER.match(text)
    if match:
        value = float(match.group(1))
        suffix = match.group(2)
        if suffix:
            unit = _SUFFIX_UNIT.get(suffix.lower(), "")
        return value, unit

    # Fall back to the first number in the string ("about 1.2%").
    loose = _ANY_NUMBER.search(text)
    if loose:
        return float(loose.group(1)), unit
    return None, ""


def parse_ff_time(date_raw: str, time_raw: str) -> datetime | None:
    """Parse ForexFactory's date and time into an aware UTC datetime.

    The weekly XML serves *UTC* clock times (the 08:30 ET PPI print appears as
    "1:30pm"), which is why no timezone shift is applied here.
    """
    date_text = (date_raw or "").strip()
    time_text = (time_raw or "").strip().lower()
    if not date_text:
        return None

    day: datetime | None = None
    for fmt in ("%m-%d-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            day = datetime.strptime(date_text, fmt)
            break
        except ValueError:
            continue
    if day is None:
        return None
    if not time_text:
        return day.replace(tzinfo=timezone.utc)

    clock: datetime | None = None
    for fmt in ("%I:%M%p", "%I:%M %p", "%H:%M"):
        try:
            clock = datetime.strptime(time_text, fmt)
            break
        except ValueError:
            continue
    if clock is None:
        return day.replace(tzinfo=timezone.utc)
    return day.replace(hour=clock.hour, minute=clock.minute, tzinfo=timezone.utc)


def round_for_unit(value: float, unit: str) -> float:
    """Round a figure the way the calendar reports it."""
    if unit == "%":
        return round(value, 1)
    if unit == "K":
        return float(round(value))
    return round(value, 1)


def format_value(value: float | None, unit: str = "", signed: bool = False) -> str:
    if value is None:
        return "-"
    if abs(value) < 0.05 and unit == "%":
        value = 0.0
    sign = "+" if signed and value > 0 else ""
    if unit == "K":
        return f"{sign}{value:,.0f}K"
    if unit in ("M", "B", "T"):
        return f"{sign}{value:,.1f}{unit}"
    if unit == "%":
        return f"{sign}{value:.1f}%"
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{sign}{text or '0'}"
