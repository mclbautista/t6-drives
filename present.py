"""How the pages show dates, ages, custody status and Project names, in one place.

Every template uses these through Jinja filters, so a date, an age or a status reads the same on every
page. A value that is missing or cannot be read is shown as a dash. The plain words themselves (what a
system term is called to a person) stay in glossary.py.
"""

import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

MISSING = "—"
WITHOUT_LABEL = "Drive without a label"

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


def drive_label(label: Any, article: str = "") -> str:
    """A Drive's label, or one fixed wording when it has none; `article` ("a" or "A") puts it in a sentence."""
    if isinstance(label, str) and label.strip():
        return label
    return f"{article} {WITHOUT_LABEL}" if article else WITHOUT_LABEL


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


# The Drive page: the "now" strip and the merged history.

CUSTODY_TONES = {"received": "ok", "returned": "ok", "released": "warn", "retired": "muted"}
CUSTODY_WORDS = {
    "received": "Received",
    "returned": "Received back",
    "released": "Released",
    "retired": "Retired",
}


def days_since(value: Any, now: datetime | None = None) -> str | None:
    """`30 days`, `1 day` or `today`; None when the value is no date or lies in the future."""
    parsed = _parse(value)
    if parsed is None:
        return None
    current = now or datetime.now(UTC)
    days = (current.date() - parsed[0].date()).days
    if days < 0:
        return None
    return "today" if days == 0 else f"{days} day" + ("" if days == 1 else "s")


def since_text(value: Any, now: datetime | None = None) -> str:
    """`1 Nov 2026 · 30 days`; a dash when the date is unknown."""
    age = days_since(value, now)
    if age is None:
        return human_date(value)
    return f"{human_date(value)} · {age}"


def _shown(ref: Mapping[str, Any] | None, display: Any) -> str | None:
    """A Project as text, or None when the movement or use names none."""
    if ref is None or (ref["page_id"] is None and ref["text"] is None):
        return None
    return str(display(ref))


def history_entries(
    events: list[Mapping[str, Any]], assignments: list[Mapping[str, Any]], display: Any
) -> list[dict[str, Any]]:
    """Custody movements and Project use starts and ends as one list, newest first, undated last.

    Entries with the same date keep the later record first. IDs and the unknown-value placeholders of the
    raw record are left out; an unknown date shows as a dash.
    """
    entries: list[dict[str, Any]] = []
    for event in events:
        kind = str(event["kind"])
        title = CUSTODY_WORDS.get(kind, kind.capitalize())
        party = event.get("party")
        party_name = party["ref"]["text"] if party and party["ref"]["text"] else None
        if party_name:
            title += f" to {party_name}" if kind == "released" else f" from {party_name}"
        details = [_shown(event.get("project"), display), event.get("reason")]
        entries.append(
            {
                "date": event["on"] if _parse(event["on"]) else None,
                "tone": CUSTODY_TONES.get(kind, "neutral"),
                "title": title,
                "detail": " · ".join(str(d) for d in details if d),
                "shipment_id": event.get("shipment_id"),
            }
        )
    for use in assignments:
        project = _shown(use["project"], display)
        what = " · ".join(
            part
            for part in (
                project,
                f"as {use['role']}" if use.get("role") else None,
                use.get("label"),
                use.get("remarks"),
            )
            if part
        )
        for key, title in (("start", "Project use started"), ("end", "Project use ended")):
            if key == "end" and use.get("end") is None:
                continue
            entries.append(
                {
                    "date": use.get(key) if _parse(use.get(key)) else None,
                    "tone": "neutral",
                    "title": title,
                    "detail": what,
                    "shipment_id": None,
                }
            )
    newest_first = list(reversed(entries))
    dated = sorted((e for e in newest_first if e["date"]), key=lambda e: e["date"], reverse=True)
    undated = [e for e in newest_first if not e["date"]]
    shown = dated + undated
    for entry in shown:
        entry["when"] = human_date(entry["date"]) if entry["date"] else MISSING
        entry["full_when"] = full_date(entry["date"]) if entry["date"] else ""
    return shown


def now_strip(
    drive: Mapping[str, Any],
    events: list[Mapping[str, Any]],
    assignments: list[Mapping[str, Any]],
    display: Any,
    now: datetime | None = None,
) -> list[tuple[str, str]]:
    """The (label, value) pairs of the strip under the Drive title; a missing value is a dash."""
    status = str(drive["status"])
    holder = drive.get("holder")
    if status == "in custody":
        where = ("At", str(drive["place"]) if drive.get("place") else MISSING)
    elif status == "released":
        where = ("With", str(holder) if holder else MISSING)
    else:
        where = ("At", MISSING)
    last = events[-1] if events else None
    since = since_text(last["on"], now) if last and last["on"] else MISSING
    open_uses = [
        _shown(a["project"], display) or "Unknown Project" for a in assignments if a["open"]
    ]
    return [
        where,
        ("Since", since),
        ("Project", ", ".join(open_uses) if open_uses else "No open Project use"),
        ("Place", str(drive["place"]) if drive.get("place") else MISSING),
    ]


def plain_project(name: str) -> str:
    """A Project name as people read it: an import's `Unresolved:` marker is not part of the name."""
    return re.sub(r"^\s*unresolved:\s*", "", name, flags=re.IGNORECASE)
