"""Batch: act on the Drives selected in a table (release, receive, place)."""

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from flask import Flask, redirect, request
from t6.verbs import DriveListInput

from custody import results_page, write_each
from forms import PLACES, notice, posted_key
from gateway import ApiUnavailable, Gateway


def register_batch(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
    def selected_drives() -> list[str]:
        return list(dict.fromkeys(request.form.getlist("drive_id")))

    def nothing_selected(back: str):
        return notice("Select at least one Drive.", back, "Drives"), 400

    @app.post("/drives/batch/release")
    def batch_release():
        """Release opens the shipment form with the selected Drives added; nothing is written here."""
        chosen = selected_drives()
        if not chosen:
            return nothing_selected("/drives")
        return redirect("/shipments/new?" + urlencode([("drive", d) for d in chosen]), code=303)

    @app.post("/drives/batch/receive")
    def batch_receive():
        chosen = selected_drives()
        if not chosen:
            return nothing_selected("/drives")
        form = request.form
        if not form.get("project", "").strip():
            return notice("Choose a Project to receive the Drives into.", "/drives"), 400
        key = posted_key(form)

        def values_for(drive_id: str) -> dict[str, Any]:
            values: dict[str, Any] = {"drive": drive_id, "project": form.get("project", "").strip()}
            if form.get("on", "").strip():
                values["on"] = form["on"].strip()
            return values

        # The same writes, and the same keys, as Record custody makes for a pile of Drives.
        results = write_each(gateway, "drive_receive", chosen, values_for, key, form)
        return results_page(results, title="Custody recorded")

    @app.post("/drives/batch/place")
    def batch_place():
        chosen = selected_drives()
        if not chosen:
            return nothing_selected("/drives")
        form = request.form
        place = form.get("place", "")
        if place not in ("none", *PLACES):
            return notice("Choose a place, or No place to clear it.", "/drives"), 400
        place = "" if place == "none" else place
        key = posted_key(form)
        # A page that does not carry each Drive's version (the Log) is checked against the version
        # read now. That only protects the short window between this read and the write, not the time
        # the page was open; the Drives page carries its own versions and protects all of it.
        current: dict[str, str] = {}
        unversioned = [d for d in chosen if not form.get("version." + d, "").strip()]
        if unversioned:
            try:
                listed = gateway.read("drive_list", DriveListInput(ids=unversioned))["drives"]
                current = {d["id"]: d["version"] for d in listed}
            except ApiUnavailable:
                pass  # the writes wait to be sent, as they do from the Drive page

        def values_for(drive_id: str) -> dict[str, Any]:
            version = form.get("version." + drive_id, "").strip() or current.get(drive_id)
            return {"drive": drive_id, "office_location": place, "expected_version": version}

        # The same write as the Drive page's place form, with a key of its own for each Drive.
        results = write_each(
            gateway, "drive_edit", chosen, values_for, key, form, lambda d: "place:" + d
        )
        return results_page(results, title="Place set")
