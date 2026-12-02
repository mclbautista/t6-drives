"""What needs a person: read once for Today, the Today badge and the overdue view."""

import re
from typing import Any

from flask import g
from t6.verbs import DriveExceptionsInput, DriveInboxInput, DriveOverdueInput, MovementListInput

import glossary
from gateway import ApiRefused, ApiUnavailable, Gateway

SHEET_ID = re.compile(r"[A-Za-z0-9_-]{20,}")


def sheet_url(workbook: str) -> str | None:
    """Where a Google Sheet opens, for a sheet problem; none for a workbook that is not a Google Sheet ID."""
    if SHEET_ID.fullmatch(workbook):
        return f"https://docs.google.com/spreadsheets/d/{workbook}/edit"
    return None


def read_attention(gateway: Gateway) -> dict[str, Any]:
    reads = gateway.read
    items = reads("drive_inbox", DriveInboxInput())["items"]
    movements = reads("movement_list", MovementListInput(needs_project=True))["movements"]
    rows = reads("drive_exceptions", DriveExceptionsInput())["exceptions"]
    late = reads("drive_overdue", DriveOverdueInput())
    movements = sorted(movements, key=lambda m: m["on"] or "", reverse=True)
    rows = [
        {**x, "reason": glossary.plain(x["reason"]), "url": sheet_url(x["workbook"])} for x in rows
    ]
    return {
        "items": items,
        "movements": movements,
        "rows": rows,
        "overdue": late["overdue"],
        "threshold_days": late["threshold_days"],
        "counts": {
            "approvals": len(items),
            "fixes": len(movements) + len(rows),
            "overdue": len(late["overdue"]),
        },
    }


def attention(gateway: Gateway) -> dict[str, Any]:
    """Everything that needs a person, shared by Today, the badge and the overdue view.

    The gateway keeps it for a few seconds and forgets it at every write. A failed read is
    remembered for the request, so an error page does not read again.
    """
    if "attention_error" in g:
        raise g.attention_error
    if "attention" not in g:
        try:
            g.attention = gateway.attention(lambda: read_attention(gateway))
        except (ApiUnavailable, ApiRefused) as error:
            g.attention_error = error
            raise
    return g.attention  # type: ignore[no-any-return]


def listed_before(gateway: Gateway) -> dict[str, Any] | None:
    """Today's lists as they were before an action; None when the API cannot say."""
    try:
        return attention(gateway)
    except (ApiUnavailable, ApiRefused):
        return None
