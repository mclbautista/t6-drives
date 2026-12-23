"""Today: what needs a person (approve, fix, overdue), and the actions taken from it."""

import base64
import binascii
import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

from flask import Flask, Response, abort, redirect, render_template, request
from t6.verbs import Done, DriveCaptureReadInput, DriveGetInput, DriveReloadReportInput

import present
from attention import attention, listed_before
from drives import DRIVE_FILTERS
from forms import ID, finish, new_key, notice, posted_key, set_status, sub_key
from gateway import ApiRefused, ApiUnavailable, Gateway, Queued, describe

PHOTO_TYPES = ("image/png", "image/jpeg", "image/webp")


def group_movements(movements: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Only movements that share the same non-empty sheet Project name are fixed together;
    the rest are listed one by one, with no batch."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for movement in movements:
        name = ((movement["project"] or {}).get("text") or "").strip()
        groups.setdefault(name, []).append(movement)
    return groups


def next_target(prefix: str, order: list[str], current: str, fallback: str) -> str:
    """Where to go after acting on `current`: the item after it, else the one before it, else the list itself.

    `order` is the items as the page lists them, read before the action, so the answer does not depend on
    whether the action settled the item. The fragment names an element (`prefix` and the ID) that takes focus.
    """
    if current not in order:
        return fallback
    place = order.index(current)
    around = [*order[place + 1 :], *reversed(order[:place])]
    return "/#" + prefix + around[0] if around else fallback


def project_before(movement: Mapping[str, Any]) -> str | None:
    """The Project a movement has now, as `movement correct` takes it back: an ID, or the text of a text-only one.

    None when it has none: putting that back clears the Project (the gateway sends the null the client drops).
    """
    project = movement["project"] or {}
    return project.get("page_id") or (project.get("text") or "").strip() or None


def register_today(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
    @app.get("/")
    def today():
        if any(request.args.get(name) is not None for name in DRIVE_FILTERS):
            return redirect("/drives?" + request.query_string.decode("latin-1"), code=302)
        need = attention(gateway)
        drives: dict[str, dict[str, Any]] = {}
        approvals = []
        for waiting in need["items"]:
            item = {**waiting, "guesses": [dict(guess) for guess in waiting["guesses"]]}
            chat = str(item["chat_id"])
            topic = f"{item['topic_id']}/" if item["topic_id"] is not None else ""
            item["post_url"] = (
                f"https://t.me/c/{chat[4:]}/{topic}{item['message_id']}"
                if chat.startswith("-100")
                else None
            )
            for guess in item["guesses"]:
                drive_id = guess["drive"]
                if drive_id not in drives:
                    drives[drive_id] = gateway.read("drive_get", DriveGetInput(drive=drive_id))[
                        "drive"
                    ]
                guess["label"] = present.drive_label(drives[drive_id]["label"])
                guess["serial"] = drives[drive_id]["serial"]
            approvals.append(item)
        groups = group_movements(need["movements"])
        report = gateway.read("drive_reload_report", DriveReloadReportInput())["report"]
        counts = need["counts"]
        return render_template(
            "today.html",
            **counts,
            all_clear=not any(counts.values()),
            approvals_list=approvals,
            movement_groups=[{"name": name, "movements": rows} for name, rows in groups.items()],
            rows=need["rows"],
            overdue_list=need["overdue"],
            threshold_days=need["threshold_days"],
            report=report,
            projects=gateway.projects(),
            csrf=csrf(),
            new_key=new_key,
        )

    @app.post("/movements/<movement_id>/project")
    def set_movement_project(movement_id):
        """The needs-a-Project list: the Project is a correction that changes nothing else."""
        if not ID.fullmatch(movement_id):
            abort(404)
        values = {"movement": movement_id, "project": request.form.get("project", "").strip()}
        before = listed_before(gateway)
        movements = before["movements"] if before else []
        order = [m["id"] for g in group_movements(movements).values() for m in g]
        had = {m["id"]: project_before(m) for m in movements}
        outcome = gateway.submit("movement_correct", values, posted_key(request.form))

        def done_at(done: Done) -> str:
            undo = [(done.result["movement"]["id"], had[movement_id])] if movement_id in had else []
            set_status("Project set on 1 movement.", undo)
            return next_target("item-fix-", order, movement_id, "/#fix")

        return finish(
            outcome,
            done_at,
            lambda error: notice(error, "/#fix", "Today"),
            missing_is_404=False,
        )

    @app.post("/movements/project")
    def set_movements_project():
        """One Project for several movements: one correction per movement, each with its own key."""
        movements = request.form.getlist("movement")
        if not movements or any(not ID.fullmatch(m) for m in movements):
            abort(404)
        key = posted_key(request.form)
        project = request.form.get("project", "").strip()
        before = listed_before(gateway)
        had = {m["id"]: project_before(m) for m in before["movements"]} if before else {}
        outcomes = [
            gateway.submit(
                "movement_correct",
                {"movement": movement, "project": project},
                hashlib.sha256(f"{key}:{movement}".encode()).hexdigest()[:32],
            )
            for movement in movements
        ]

        def label_of(movement: str) -> str:
            return f"Movement {movements.index(movement) + 1}"

        done = sum(isinstance(o, Done) for o in outcomes)
        queued = sum(isinstance(o, Queued) for o in outcomes)
        refused = [
            f"{label_of(m)}: {describe(o)}"
            for m, o in zip(movements, outcomes, strict=True)
            if not isinstance(o, (Done, Queued))
        ]
        if refused:
            summary = f"Project set on {done} of {len(movements)} movements."
            if queued:
                summary += f" {queued} waiting to send."
            return notice(summary + " Not done: " + " ".join(refused), "/#fix", "Today"), 400
        if queued:
            return render_template("queued.html"), 202
        undo = [
            (o.result["movement"]["id"], had[m])
            for m, o in zip(movements, outcomes, strict=True)
            if isinstance(o, Done) and m in had
        ]
        # A token holds every row, and the session cookie is small: a big batch gets no Undo.
        set_status(
            f"Project set on {done} movement{'' if done == 1 else 's'}.",
            undo if len(undo) == done and done <= 10 else (),
        )
        return redirect("/#fix", code=303)

    @app.get("/captures/<capture_id>/photo")
    def capture_photo(capture_id):
        """The photo of a capture, read from the API for this one request: never stored or logged here."""
        if not ID.fullmatch(capture_id):
            abort(404)
        try:
            read = gateway.read("drive_capture_photo", DriveCaptureReadInput(capture=capture_id))
            data = base64.b64decode(read["photo"], validate=True)
        except ApiRefused as error:
            if error.rule == "capture":
                abort(404)
            raise
        except (binascii.Error, KeyError, TypeError):
            raise ApiUnavailable from None
        if read.get("media_type") not in PHOTO_TYPES:
            raise ApiUnavailable
        return Response(
            data,
            mimetype=read["media_type"],
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    @app.get("/inbox")
    def inbox():
        return redirect("/#approve", code=302)

    @app.post("/inbox/<capture_id>/<int:item>/approve")
    def approve_item(capture_id, item):
        if not ID.fullmatch(capture_id):
            abort(404)
        values = {
            "capture": capture_id,
            "item": item,
            "choice": request.form.get("choice", ""),
            "drive": request.form.get("drive", "").strip() or None,
            "typed": request.form.get("typed", "").strip() or None,
        }
        before = listed_before(gateway)
        order = [f"{i['capture']}-{i['item']}" for i in before["items"]] if before else []
        # One form holds several choices, and the API takes a key for one request only: a key per choice.
        key = sub_key(
            posted_key(request.form),
            json.dumps([values["choice"], values["drive"], values["typed"]]),
        )
        outcome = gateway.submit("drive_approve", values, key)

        def done(result: Done) -> str:
            state = result.result["state"]
            set_status(
                {
                    "approved": "Approved. The item is no longer waiting.",
                    "not_a_drive": "Marked as not a drive.",
                    "open": "Left waiting. You can choose later.",
                    "closed": "This item is closed.",
                }[state],
                approval=(capture_id, item) if state in ("approved", "not_a_drive") else None,
            )
            return next_target("item-approve-", order, f"{capture_id}-{item}", "/#approve")

        return finish(
            outcome,
            done,
            lambda error: notice(error, "/#approve", "Today"),
            missing_is_404=False,
        )

    @app.get("/exceptions")
    def exceptions():
        return redirect("/#fix", code=302)
