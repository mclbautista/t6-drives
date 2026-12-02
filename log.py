"""The Log: movements and shipments, and correcting a movement (a new entry; the original stays)."""

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any
from urllib.parse import urlencode

from flask import Flask, abort, redirect, render_template, request
from t6.verbs import (
    Done,
    DriveListInput,
    DriveProjectsInput,
    DriveShipmentsInput,
    MovementListInput,
)

from forms import ID, KEEP, PLACES, finish, new_key, notice, posted_key, set_status
from gateway import ApiUnavailable, Gateway, Queued
from movement_photos import PhotoRefused, chosen_photo, register_photos, send_photo
from present import plain_project

LOG_TABS = {"movements": "Movements", "shipments": "Shipments"}
LOG_FILTERS = ("project", "drive", "person", "q", "start", "end")


def register_log(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
    @app.get("/movements")
    def movements_moved():
        return redirect("/log?" + urlencode({"tab": "movements", **request.args.to_dict()}))

    @app.get("/log")
    def log_page():
        tab = request.args.get("tab", "")
        tab = tab if tab in LOG_TABS else "movements"
        if tab == "shipments":
            shipments = gateway.read("drive_shipments", DriveShipmentsInput())["shipments"]
            return render_template(
                "log.html",
                tab=tab,
                tabs=LOG_TABS,
                shipments=shipments,
                display=gateway.project_display,
            )
        filters: dict[str, Any] = {
            name: request.args.get(name, "").strip() or None for name in LOG_FILTERS
        }
        typed = filters["drive"]
        if typed and not typed.startswith("t6d_"):
            # People type a label or serial, not a Drive ID: the movements of every Drive that
            # matches it, in one read.
            matches = gateway.read("drive_list", DriveListInput(q=typed, limit=25))["drives"]
            movements = (
                gateway.read(
                    "movement_list",
                    MovementListInput(
                        **{**filters, "drive": None}, drives=[m["id"] for m in matches]
                    ),
                )["movements"]
                if matches
                else []
            )
        else:
            movements = gateway.read("movement_list", MovementListInput(**filters))["movements"]
        options: list[tuple[str, str]] = []
        for item in gateway.read("drive_projects", DriveProjectsInput())["projects"]:
            ref = item["project"]
            options.append(
                (ref["page_id"] or ref["text"], plain_project(gateway.project_display(ref)))
            )
        options.sort(key=lambda option: option[1].casefold())
        chosen = filters["project"]
        extra = chosen if chosen and chosen not in dict(options) else None
        return render_template(
            "log.html",
            tab=tab,
            tabs=LOG_TABS,
            movements=sorted(movements, key=lambda m: m["on"] or "", reverse=True),
            display=gateway.project_display,
            project_options=options,
            extra_project=extra,
            filtered=any(value is not None for value in filters.values()),
            projects=gateway.projects(),
            places=PLACES,
            csrf=csrf(),
            new_key=new_key,
            today=date.today().isoformat(),
        )

    def movement_log() -> list[dict[str, Any]]:
        return list(gateway.read("movement_list", MovementListInput())["movements"])

    def correction_page(
        movement: Mapping[str, Any], values: Mapping[str, str], error: str | None = None
    ) -> str:
        return render_template(
            "correction.html",
            m=movement,
            values=values,
            error=error,
            projects=gateway.projects(),
            places=PLACES,
            keep=KEEP,
            display=gateway.project_display,
            csrf=csrf(),
            new_key=new_key,
        )

    def original_of(movement_id: str) -> dict[str, Any]:
        if not ID.fullmatch(movement_id):
            abort(404)
        found = next((m for m in movement_log() if m["id"] == movement_id), None)
        if found is None:
            abort(404)
        return found

    @app.route("/movements/<movement_id>/correct", methods=["GET", "POST"])
    def correct_movement(movement_id):
        """A correction is a new entry; the original stays. Only what differs from the original is sent."""
        original = original_of(movement_id)
        form = request.form
        if request.method == "GET":
            return correction_page(
                original,
                {
                    "drive": original["drive"] or "",
                    "on": original["on"] or "",
                    "direction": original["direction"],
                    "person": request.args.get("person", "").strip() or original["person"] or "",
                },
            )
        try:
            photo = chosen_photo(request.files)
        except PhotoRefused as refused:
            return correction_page(original, form, str(refused)), 400
        key = posted_key(form)
        values: dict[str, Any] = {"movement": movement_id}
        for name in ("drive", "on", "person"):
            typed = form.get(name, "").strip()
            if typed and typed != (original[name] or ""):
                values[name] = typed
        if form.get("direction") in ("IN", "OUT") and form["direction"] != original["direction"]:
            values["direction"] = form["direction"]
        place = form.get("place", KEEP)
        if place == "none" and original["place"] is not None:
            values["place"] = None
        elif place in PLACES and place != original["place"]:
            values["place"] = place
        project = form.get("project", KEEP).strip()
        if project not in ("", KEEP):
            values["project"] = project
        if photo is not None and len(values) == 1:
            # Only a photo: it goes on this entry, and nothing is corrected.
            sent = send_photo(gateway, movement_id, photo, key + "-photo")
            if isinstance(sent, str):
                return correction_page(original, form, sent), 400
            return redirect("/movements/" + movement_id, code=303)
        outcome = gateway.submit("movement_correct", values, key)
        if photo is not None and isinstance(outcome, Queued):
            return notice(
                "The correction waits to be sent, and the photo was not kept. "
                "Add the photo on the movement once the correction is in the log.",
                "/log?tab=movements",
                "Movement log",
            ), 202
        if photo is not None and isinstance(outcome, Done):
            corrected = str(outcome.result["movement"]["id"])
            try:
                sent = send_photo(gateway, corrected, photo, key + "-photo")
            except ApiUnavailable:
                sent = "The t6 API could not be reached."
            if isinstance(sent, str):
                return notice(
                    "The correction was saved, but the photo was not: " + sent,
                    "/movements/" + corrected,
                    "Add the photo again",
                ), 502

        def again(error: str) -> str:
            return correction_page(original, form, error)

        def corrected_at(done: Done) -> str:
            set_status("Correction saved. The original entry stays in the log.")
            return "/log?" + urlencode(
                {"tab": "movements", "drive": done.result["movement"]["drive"] or ""}
            )

        return finish(outcome, corrected_at, again, missing_is_404=False)

    register_photos(app, gateway, csrf, original_of, gateway.project_display)
