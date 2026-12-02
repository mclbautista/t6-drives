"""How the pages show dates, ages, custody status and Project names, in one place.

Every template uses these through Jinja filters, so a date, an age or a status reads the same on every
page. A value that is missing or cannot be read is shown as a dash. The plain words themselves (what a
system term is called to a person) stay in glossary.py.
"""

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

MISSING = "—"

MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

# Custody status as the API names it, in sentence case, and the colour of its pill.
STATUS_WORDS = {
    "in custody": "In custody",
    "released": "Released",
    "retired": "Retired",
    "unknown": "Unknown",
}
STATUS_TONES = {
    "in custody": "green",
    "released": "amber",
    "retired": "grey",
    "unknown": "outline",
}


def _parse(value: Any) -> tuple[datetime, bool] | None:
    """The moment a value names, and whether it has a time of day; None when it names nothing."""
    if isinstance(value, datetime):
        return value, True
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day), False
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        day = date.fromisoformat(text)
    except ValueError:
        pass
    else:
        if len(text) == 10:
            return datetime(day.year, day.month, day.day), False
    try:
        return datetime.fromisoformat(text), True
    except ValueError:
        return None


def human_date(value: Any) -> str:
    """`2 Nov 2026`, in the date's own time zone; a dash when there is no readable date."""
    parsed = _parse(value)
    if parsed is None:
        return MISSING
    when = parsed[0]
    return f"{when.day} {MONTHS[when.month - 1][:3]} {when.year}"


def full_date(value: Any) -> str:
    """`Monday 2 November 2026`, with `, 14:30` when the value has a time; for tooltips and print."""
    parsed = _parse(value)
    if parsed is None:
        return MISSING
    when, timed = parsed
    text = f"{WEEKDAYS[when.weekday()]} {when.day} {MONTHS[when.month - 1]} {when.year}"
    return f"{text}, {when:%H:%M}" if timed else text


def relative_age(value: Any, now: datetime | None = None) -> str:
    """How long ago: `30 d`, `2 h ago`, `45 min ago`, `just now`, `today`; a dash for the future."""
    parsed = _parse(value)
    if parsed is None:
        return MISSING
    when, timed = parsed
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    if not timed:
        days = (current.date() - when.date()).days
        if days < 0:
            return MISSING
        return "today" if days == 0 else f"{days} d"
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    seconds = (current - when).total_seconds()
    if seconds < -60:
        return MISSING
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} d"


def _status_key(status: Any) -> str:
    key = str(status or "").strip().lower().replace("_", " ")
    return key if key in STATUS_WORDS else "unknown"


def status_label(status: Any) -> str:
    """A custody status in sentence case; anything missing or new is Unknown."""
    return STATUS_WORDS[_status_key(status)]


def status_tone(status: Any) -> str:
    """The pill colour of a custody status: green, amber, grey, or outline for unknown."""
    return STATUS_TONES[_status_key(status)]


def is_text_only(ref: Mapping[str, Any] | None) -> bool:
    """True for a Project that is only text from the sheet, not linked to a registered Project."""
    return ref is not None and ref["page_id"] is None and ref["text"] is not None
