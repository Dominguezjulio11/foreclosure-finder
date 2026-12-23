"""Small, forgiving converters. Missing or odd input becomes None or ""."""
from __future__ import annotations

import re
from datetime import date, datetime, timezone

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_NUMBER = re.compile(r"-?(?:\d+\.?\d*|\.\d+)")


def number(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().lstrip("$").replace(",", "")
        if _NUMBER.fullmatch(text):
            return float(text)
    return None


def positive(value) -> float | None:
    """A number above zero; sites use 0 for "unknown"."""
    n = number(value)
    return n if n is not None and n > 0 else None


def whole(value) -> int | None:
    n = positive(value)
    return int(n) if n is not None else None


def text(value) -> str:
    return " ".join(_CONTROL.sub(" ", str(value if value is not None else "")).split())


def record(value) -> dict:
    return value if isinstance(value, dict) else {}


def records(value) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def web_url(value) -> str:
    url = text(value)
    return url if url.lower().startswith(("https://", "http://")) else ""


def day(value) -> date | None:
    """A calendar date from an ISO string, a date, or an epoch in s or ms.
    Timestamps are read in UTC so the day never depends on this computer."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value:
        try:
            seconds = value / 1000 if abs(value) > 1e11 else value
            return datetime.fromtimestamp(seconds, tz=timezone.utc).date()
        except (ValueError, OSError, OverflowError):
            return None
    try:
        return date.fromisoformat(text(value)[:10])
    except ValueError:
        return None


def money(value) -> str:
    return "no value" if value is None else f"${value:,.0f}"
