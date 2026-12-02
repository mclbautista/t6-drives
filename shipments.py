"""Release a shipment, list shipments and show a shipment's manifest, all through the t6 API."""

from collections.abc import Callable
from datetime import date
from typing import Any
from urllib.parse import urlencode

from flask import Flask, redirect, render_template, request
from t6.verbs import DriveListInput, DriveShipmentInput

from forms import finish, new_key, posted_key, scan_state
from gateway import Gateway


def register_shipments(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
    def release_form(
        error: str | None = None,
        chosen: list[str] | None = None,
        unknown: list[str] | None = None,
        drives: list[dict[str, Any]] | None = None,
    ):
        if drives is None:
            drives = gateway.read("drive_list", DriveListInput())["drives"]
        form = request.form if request.method == "POST" else request.args
        if (
            chosen is None
        ):  # opened from a link: ?drive=<id> adds that Drive (another page links here)
            known = {d["id"] for d in drives}
            chosen = [d for d in dict.fromkeys(request.args.getlist("drive")) if d in known]
        back = "/shipments/new" + (
            "?" + urlencode([("drive", d) for d in chosen]) if chosen else ""
        )
        return render_template(
            "shipment_form.html",
            drives=drives,
            chosen=chosen,
            unknown=unknown or [],
            form=form,
            back=back,
            today=date.today().isoformat(),
            projects=gateway.projects(),
            error=error,
            csrf=csrf(),
            new_key=new_key,
        )

    @app.route("/shipments/new", methods=["GET", "POST"])
    def release_shipment():
        if request.method == "GET":
            return release_form()
        form = request.form
        if form.get("action") == "add" or "remove" in form or form.get("scan", "").strip():
            # Adding, removing or a code left in the scan box: show the Drives again, nothing is released.
            drives = gateway.read("drive_list", DriveListInput())["drives"]
            chosen, unknown = scan_state(form, drives)
            return release_form(chosen=chosen, unknown=unknown, drives=drives)
        chosen = list(dict.fromkeys(form.getlist("drive_id")))
        person, studio = form.get("person", "").strip(), form.get("studio", "").strip()
        if person or studio:
            party, kind = person or studio, "contact" if person else "studio"
        else:  # a form that names the party and its kind itself
            party, kind = form.get("party", "").strip(), form.get("party_kind", "")
            if not kind:
                message = (
                    "Choose the party kind, contact or studio."
                    if party
                    else ("Choose the Recipient.")
                )
                return release_form(message, chosen), 400
        values = {
            "drives": chosen,
            "project": form.get("project", "").strip(),
            "party": party,
            "party_kind": kind,
        }
        for name in ("on", "reason", "recipient"):
            if form.get(name, "").strip():
                values[name] = form[name].strip()
        outcome = gateway.submit("drive_release", values, posted_key(form))
        return finish(
            outcome,
            lambda done: "/shipments/" + done.result["shipment_id"],
            lambda error: release_form(error, chosen),
            missing_is_404=False,
        )

    @app.get("/shipments")
    def shipment_list():
        return redirect("/log?" + urlencode({"tab": "shipments", **request.args.to_dict()}))

    @app.get("/shipments/<key>")
    def shipment_detail(key: str):
        shipment = gateway.read("drive_shipment", DriveShipmentInput(shipment=key))
        return render_template(
            "manifest.html",
            id=shipment["shipment_id"],
            e=shipment["releases"][0]["event"],
            recipient=shipment["recipient"],
            facts_at_release=shipment["facts_at_release"],
            releases=shipment["releases"],
            display=gateway.project_display,
        )
