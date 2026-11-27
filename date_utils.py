"""Date-only values for readers and borrowing (China Standard Time)."""

import re
from datetime import date, datetime, timedelta, timezone


CHINA_TIME = timezone(timedelta(hours=8))


def today_iso() -> str:
    return datetime.now(CHINA_TIME).date().isoformat()


def validate_iso_date(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
        raise ValueError("Dates must use YYYY-MM-DD")
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("Invalid calendar date")
    return value


def timestamp_to_date(value, *, nullable=False):
    """Preserve valid dates; convert old Unix seconds to their UTC+8 date."""
    if value is None and nullable:
        return None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return validate_iso_date(value)
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("Expected a Unix timestamp or YYYY-MM-DD date")
    try:
        return datetime.fromtimestamp(value, CHINA_TIME).date().isoformat()
    except (ValueError, OverflowError, OSError):
        raise ValueError("Timestamp is outside the supported date range") from None


def due_after_year(borrow_date: str) -> str:
    borrowed = date.fromisoformat(validate_iso_date(borrow_date))
    try:
        return borrowed.replace(year=borrowed.year + 1).isoformat()
    except ValueError:
        if borrowed.month == 2 and borrowed.day == 29:
            return borrowed.replace(year=borrowed.year + 1, day=28).isoformat()
        raise
