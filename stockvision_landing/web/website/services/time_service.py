"""UTC persistence and daylight-saving-aware Israel-time presentation."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo


ISRAEL_TIMEZONE_NAME = "Asia/Jerusalem"
ISRAEL_TIMEZONE = ZoneInfo(ISRAEL_TIMEZONE_NAME)
DEFAULT_DISPLAY_FORMAT = "%d/%m/%Y %H:%M"


def as_israel_datetime(value: datetime) -> datetime:
    """Convert one stored timestamp to an aware Israel-local timestamp.

    Database timestamps are intentionally stored as naive UTC for compatibility
    with the existing SQLite and PostgreSQL schemas. A timezone-aware input is
    first normalized through UTC; a naive input is interpreted as stored UTC.

    :param value: Naive UTC or timezone-aware timestamp to present to a user.
    :return: A timezone-aware timestamp in ``Asia/Jerusalem``.
    :raises TypeError: If ``value`` is not a ``datetime`` instance.
    """
    if not isinstance(value, datetime):
        raise TypeError("The timestamp must be a datetime.")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.astimezone(ISRAEL_TIMEZONE)


def format_israel_datetime(
    value: datetime | None,
    format_string: str = DEFAULT_DISPLAY_FORMAT,
) -> str:
    """Format one optional timestamp in daylight-saving-aware Israel time.

    :param value: Naive UTC, aware timestamp, or ``None`` for an empty value.
    :param format_string: ``datetime.strftime`` format used after conversion.
    :return: Israel-local formatted text, or an empty string for ``None``.
    :raises TypeError: If the timestamp or format has an invalid type.
    """
    if value is None:
        return ""
    if not isinstance(format_string, str):
        raise TypeError("The timestamp format must be text.")
    return as_israel_datetime(value).strftime(format_string)


def israel_datetime_iso(value: datetime | None) -> str:
    """Return one optional timestamp as an Israel-local ISO 8601 value.

    :param value: Naive UTC, aware timestamp, or ``None`` for an empty value.
    :return: ISO 8601 text with the correct Israel UTC offset, or empty text.
    :raises TypeError: If ``value`` is neither ``None`` nor a ``datetime``.
    """
    if value is None:
        return ""
    return as_israel_datetime(value).isoformat()
