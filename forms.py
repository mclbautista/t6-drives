"""What every form screen shares: the idempotency key a form carries, and how a write's outcome is answered."""

import hashlib
import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from flask import abort, redirect, render_template
from t6.verbs import Done, Outcome, Refused

from gateway import Queued, describe


def new_key() -> str:
    """Made when a form is rendered: submitting that form twice is the same write."""
    return secrets.token_hex(16)


def posted_key(form: Mapping[str, str]) -> str:
    key = form.get("key", "")
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        abort(400)
    return key


def finish(
    outcome: Outcome | Queued,
    location: Callable[[Done], str],
    again: Callable[[str], str],
    *,
    missing_is_404: bool = True,
):
    """Done goes on to `location`; anything else is shown on the form again, with its reason.

    A step the Drive's state does not allow (`custody`, `drive_changed`) answers 409, any other refusal 400.
    """
    if isinstance(outcome, Done):
        return redirect(location(outcome), code=303)
    if isinstance(outcome, Queued):
        return render_template("queued.html"), 202
    if missing_is_404 and isinstance(outcome, Refused) and outcome.rule == "drive":
        abort(404)
    refused_by_state = isinstance(outcome, Refused) and outcome.rule in ("custody", "drive_changed")
    return again(describe(outcome)), 409 if refused_by_state else 400


def notice(error: str, back: str, label: str = "Drive details") -> str:
    """A refusal for a form that has no page of its own to come back to."""
    return render_template("notice.html", error=error, back=back, label=label)


# --- Scan-to-add: the Drives a form is about to act on, added by typing, scanning or pasting codes ---


def split_codes(text: str) -> list[str]:
    """One code per line (a paste), or several separated by commas, semicolons or tabs."""
    return [code.strip() for code in re.split(r"[\r\n,;\t]+", text) if code.strip()]


def bare_code(code: str) -> str:
    """A scanned QR label holds a link ending in /qr/<code>; the code is what matters."""
    return code.rsplit("/qr/", 1)[1].strip("/") if "/qr/" in code else code


def match_drive(drives: Sequence[Mapping[str, Any]], code: str) -> Mapping[str, Any] | None:
    """The Drive a serial, label, QR code or ID names, ignoring case; the serial wins over a label."""
    needle = bare_code(code).casefold()
    for field in ("serial", "qr_code", "id", "label"):
        for drive in drives:
            if (drive.get(field) or "").casefold() == needle:
                return drive
    return None


def scan_state(
    form: Any, drives: Sequence[Mapping[str, Any]], listed: Sequence[str] = ()
) -> tuple[list[str], list[str]]:
    """The Drive IDs a scan-to-add form holds after this post, and the codes that matched no Drive.

    The ones already added stay (minus one removed with its chip button), and every code in the scan box is added.
    """
    removed = form.get("remove", "")
    chosen = [d for d in dict.fromkeys([*listed, *form.getlist("drive_id")]) if d != removed]
    unknown: list[str] = []
    for code in split_codes(form.get("scan", "")):
        found = match_drive(drives, code)
        if found is None:
            unknown.append(code)
        elif found["id"] not in chosen:
            chosen.append(found["id"])
    return chosen, unknown


def sub_key(key: str, name: str) -> str:
    """A distinct, repeatable idempotency key for each write made from one form: the same form is the same writes."""
    return hashlib.sha256(f"{key}:{name}".encode()).hexdigest()[:32]
