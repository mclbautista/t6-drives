"""What every form screen shares: the idempotency key a form carries, and how a write's outcome is answered."""

import hashlib
import re
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from flask import abort, current_app, redirect, render_template, request, session
from itsdangerous import BadSignature, URLSafeSerializer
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


def match_drives(drives: Sequence[Mapping[str, Any]], code: str) -> list[Mapping[str, Any]]:
    """The Drives a serial, QR code, ID or label names, ignoring case; the first kind of match that finds any wins.

    A serial, QR code or ID names one Drive. A label can be shared, which is why this is a list.
    """
    needle = bare_code(code).casefold()
    for field in ("serial", "qr_code", "id", "label"):
        found = [d for d in drives if (d.get(field) or "").casefold() == needle]
        if found:
            return found[:1] if field != "label" else found
    return []


def scan_state(
    form: Any, drives: Sequence[Mapping[str, Any]], listed: Sequence[str] = ()
) -> tuple[list[str], list[str]]:
    """The Drive IDs a scan-to-add form holds after this post, and a message for each code that matched no Drive or more than one.

    The ones already added stay (minus one removed with its chip button), and every code in the scan box is added.
    """
    removed = form.get("remove", "")
    chosen = [d for d in dict.fromkeys([*listed, *form.getlist("drive_id")]) if d != removed]
    unknown: list[str] = []
    for code in split_codes(form.get("scan", "")):
        found = match_drives(drives, code)
        if not found:
            unknown.append(f"{code}: no drive with this serial")
        elif len(found) > 1:  # adding one of them would be a guess
            unknown.append(f"{code}: more than one drive has this label; scan the serial")
        elif found[0]["id"] not in chosen:
            chosen.append(found[0]["id"])
    return chosen, unknown


def sub_key(key: str, name: str) -> str:
    """A distinct, repeatable idempotency key for each write made from one form: the same form is the same writes."""
    return hashlib.sha256(f"{key}:{name}".encode()).hexdigest()[:32]


# --- The status line: what just changed, in plain words, and a single-use Undo where a correcting verb exists ---

UNDO_SECONDS = 600  # an Undo works for ten minutes
UNDO_LIVE = 8  # tokens kept per session: the cookie stays small


def clock() -> float:
    return time.time()


def _signer() -> URLSafeSerializer:
    return URLSafeSerializer(current_app.secret_key or b"", salt="drives-undo")


def set_status(
    text: str,
    undo: Sequence[tuple[str, str | None]] = (),
    approval: tuple[str, int] | None = None,
) -> None:
    """Remember what just changed, to say once on the next page.

    `undo` lists (movement, Project it had before) to put back; `approval` names the (capture, item) whose Inbox choice
    to take back. With either, the Undo button posts a signed token that works once, within ten minutes, from this
    session only. With neither, the change has no Undo.
    """
    status: dict[str, Any] = {"text": text}
    if undo or approval:
        nonce = secrets.token_hex(8)
        status["token"] = _signer().dumps(
            {"n": nonce, "t": clock(), "u": [list(pair) for pair in undo], "a": approval}
        )
        session["undo_live"] = [*session.get("undo_live", []), nonce][-UNDO_LIVE:]
    session["status"] = status


def take_status() -> dict[str, Any] | None:
    """The status to show now; it is shown once."""
    found = session.pop("status", None)
    return found if isinstance(found, dict) else None


def redeem_undo(
    token: str,
) -> tuple[str, list[tuple[str, str | None]], tuple[str, int] | None] | str:
    """What a good token names, which can then never be used again; or why not.

    That is its nonce, the (movement, Project to put back) pairs, and the (capture, item) of an Inbox choice.
    """
    try:
        payload = _signer().loads(token)
        nonce, issued, pairs = payload["n"], float(payload["t"]), payload["u"]
        undo = [
            (str(movement), None if before is None else str(before)) for movement, before in pairs
        ]
        approval = None if payload["a"] is None else (str(payload["a"][0]), int(payload["a"][1]))
    except (BadSignature, KeyError, TypeError, ValueError):
        return "This Undo is not valid. Nothing was changed."
    if clock() - issued > UNDO_SECONDS:
        return "This Undo has expired: it works for ten minutes. Nothing was changed."
    live = session.get("undo_live", [])
    if nonce not in live:
        return "This Undo was already used, or is not for this browser. Nothing was changed."
    session["undo_live"] = [n for n in live if n != nonce]
    return nonce, undo, approval


PLACES = ("TABLE", "CABINET", "SHELF", "BOX")
KEEP = "keep"  # a select choice that sends nothing for that fact
ID = re.compile(
    r"[A-Za-z0-9_-]{1,80}"
)  # what an ID in a path may look like; the API judges the rest
COMMAND_BAR_LIMIT = 8


def wants_json() -> bool:
    """True only when the caller asks for JSON ahead of HTML; a browser page load never does."""
    return request.accept_mimetypes.best_match(["text/html", "application/json"]) == (
        "application/json"
    )
