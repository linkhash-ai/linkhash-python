"""Timestamps as every record writes them: RFC 3339, in UTC, with milliseconds and a "Z".

Reading is strict. A time must carry its offset, because a time without one would be read in the reading machine's
own time zone. A date alone and ISO 8601's other forms are refused too.
"""

import re
from datetime import UTC, datetime

__all__ = [
    "now_rfc3339",
    "parse_rfc3339",
    "rfc3339",
]

# RFC 3339 §5.6 date-time: full-date "T" full-time, with time-offset "Z" or ±hh:mm ("T" and "Z" may be lower case)
_RFC3339 = re.compile(r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})", re.ASCII)


def rfc3339(dt: datetime) -> str:
    """Format a datetime as RFC 3339 in UTC, with milliseconds and a "Z", for example "2026-12-01T10:00:00.000Z".

    Args:
        dt: An aware datetime, in any time zone.

    Returns:
        The timestamp text.

    Raises:
        ValueError: `dt` has no time zone, so the instant it means isn't known.
    """
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("an RFC 3339 time needs a time zone: give an aware datetime (datetime.now(UTC), say)")
    dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def now_rfc3339() -> str:
    """Return the current time, as `rfc3339()` writes it."""
    return rfc3339(datetime.now(UTC))


def parse_rfc3339(s: str) -> datetime:
    """Parse an RFC 3339 date-time, such as "2026-12-01T10:00:00Z" or "2026-12-01T11:00:00.5+01:00".

    Args:
        s: The timestamp text. It must include an offset ("Z" or +hh:mm / -hh:mm).

    Returns:
        An aware datetime in UTC.

    Raises:
        ValueError: `s` isn't a string, has no offset, is a date alone or another ISO 8601 form, or is out of range.
    """
    if not isinstance(s, str) or not _RFC3339.fullmatch(s):
        raise ValueError(f"not an RFC 3339 date-time with its offset (2026-12-01T10:00:00Z): {str(s)[:80]!r}")
    if s[-1] in "Zz":
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s.replace("t", "T")).astimezone(UTC)
    except OverflowError as e:  # 0001-01-01T00:00:00+01:00 is in year 0 in UTC
        raise ValueError(f"an RFC 3339 date-time outside the years 1 to 9999 in UTC: {s[:80]!r}") from e
