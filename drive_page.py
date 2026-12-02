"""One Drive: its page, the new and edit forms, place, Project use, recycle and serial promote."""

import math
from collections.abc import Callable, Mapping
from typing import Any

from flask import Flask, redirect, render_template, request
from t6.verbs import Done, DriveGetInput, DriveListInput, Preview, Refused
from t6.vocabulary import DRIVE_ROLES

import present
from forms import KEEP, PLACES, finish, new_key, notice, posted_key, set_status
from gateway import ApiUnavailable, Gateway

# Everything `drive add` and `drive edit` take; `ownership` on the form stands for two inputs.
ADD_FIELDS = (
    "label",
    "serial",
    "suspected_serial",
    "review_note",
    "form_factor",
    "description",
    "brand",
    "model",
    "capacity_tb",
    "format",
    "owner_studio_id",
    "purchase_date",
    "warranty",
    "remarks",
    "office_location",
)
LABELS = {
    "serial": "Serial",
    "suspected_serial": "Serial to check",
    "capacity_tb": "Capacity (TB)",
    "format": "Filesystem",
    "form_factor": "Form factor",
    "owner_studio_id": "Owner Studio (existing reference only)",
    "purchase_date": "Purchase date",
    "review_note": "Review note",
    "office_location": "Office location",
    "qr_code": "QR code",
}
OWNERSHIP_WORDS = {"t6": "T6", "unknown": "Unknown ownership"}
FACT_LABELS = {**LABELS, "ownership": "Ownership", "needs_review": "Needs review"}
EDIT_FACTS = (*ADD_FIELDS, "ownership", "needs_review")
PLACE_FACTS = ("office_location", "ownership")


def ownership_text(drive: Mapping[str, Any]) -> str:
    """Who owns the Drive in words; the one place that decides, for the Details card and the diff."""
    return OWNERSHIP_WORDS.get(
        str(drive.get("ownership")), drive.get("owner_studio_id") or "Studio"
    )


def fact_text(name: str, drive: Mapping[str, Any]) -> str:
    """A Drive fact as the person reads it; a form carries it as `was_<name>` to find later changes."""
    value = drive.get(name)
    if name == "needs_review":
        return "Yes" if value else "No"
    if name == "ownership":
        return ownership_text(drive)
    return "" if value is None else str(value)


def was_facts(drive: Mapping[str, Any], names: tuple[str, ...]) -> dict[str, str]:
    return {name: fact_text(name, drive) for name in names}


def changed_facts(
    form: Mapping[str, str], drive: Mapping[str, Any], names: tuple[str, ...]
) -> list[tuple[str, str, str]]:
    """(field, value when the form was opened, value now) for each fact changed since then."""
    changes = []
    for name in names:
        before = form.get("was_" + name)
        now = fact_text(name, drive)
        if before is not None and before != now:
            changes.append(
                (
                    FACT_LABELS.get(name, name.capitalize()),
                    before or present.MISSING,
                    now or present.MISSING,
                )
            )
    return changes


def register_drive_page(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
    def facts(form: Mapping[str, str]) -> dict[str, Any]:
        """The form as `drive add` inputs; what the form itself cannot judge is left to the API."""
        values: dict[str, Any] = {name: form.get(name, "").strip() or None for name in ADD_FIELDS}
        if values["capacity_tb"] is not None:
            try:
                values["capacity_tb"] = float(values["capacity_tb"])
            except ValueError:
                raise ValueError("Capacity must be a finite positive number.") from None
            if not math.isfinite(values["capacity_tb"]) or values["capacity_tb"] <= 0:
                raise ValueError("Capacity must be a finite positive number.")
        ownership = form.get("ownership", "unknown")
        if ownership not in ("unknown", "t6", "studio") or (
            bool(values["owner_studio_id"]) != (ownership == "studio")
        ):
            raise ValueError("Choose unknown, T6, or Studio with an existing Studio ID.")
        values["ownership_known"] = ownership != "unknown"
        values["needs_review"] = form.get("needs_review") == "on"
        values["label"] = (
            values["label"] or ""
        )  # a missing label is for the API to refuse, with its reason
        return {name: value for name, value in values.items() if value is not None}

    def form_page(
        drive_id: str | None,
        values: Mapping[str, Any],
        error: str | None = None,
        was: Mapping[str, str] | None = None,
        changes: list[tuple[str, str, str]] | None = None,
    ) -> str:
        if was is None and drive_id is not None:
            was = was_facts(values, EDIT_FACTS)
        return render_template(
            "drive_form.html",
            title="Edit Drive" if drive_id else "New Drive",
            editing=drive_id is not None,
            values=values,
            fields=ADD_FIELDS,
            version=values.get("expected_version") or values.get("version"),
            labels=LABELS,
            error=error,
            was=was or {},
            changes=changes,
            csrf=csrf(),
            new_key=new_key,
        )

    def was_in(form: Mapping[str, str]) -> dict[str, str]:
        return {name: form["was_" + name] for name in EDIT_FACTS if "was_" + name in form}

    def drive_record(drive_id: str) -> dict[str, Any]:
        return gateway.read("drive_get", DriveGetInput(drive=drive_id))["drive"]

    def serial_page():
        return render_template("serial_form.html", csrf=csrf(), new_key=new_key)

    @app.route("/new", methods=["GET", "POST"])
    def new_drive():
        if request.method == "GET":
            return serial_page()
        serial = request.form.get("serial", "").strip()
        if serial:
            try:
                matches = gateway.read("drive_list", DriveListInput(serial=serial))["drives"]
            except ApiUnavailable:
                if "label" not in request.form:
                    raise
                # A completed form can still queue drive add; the API judges duplicates on retry.
            else:
                if matches:
                    return redirect("/drive/" + matches[0]["id"], code=303)
        if "label" not in request.form:
            return form_page(None, {"serial": serial})
        try:
            values = facts(request.form)
        except ValueError as error:
            return form_page(None, request.form, str(error)), 400
        outcome = gateway.submit("drive_add", values, posted_key(request.form))
        return finish(
            outcome,
            lambda done: "/drive/" + done.result["drive_ids"][0],
            lambda error: form_page(None, request.form, error),
        )

    @app.route("/drive/<drive_id>/edit", methods=["GET", "POST"])
    def edit(drive_id):
        if request.method == "GET":
            return form_page(drive_id, drive_record(drive_id))
        try:
            checked = facts(request.form)
        except ValueError as error:
            return form_page(drive_id, request.form, str(error), was_in(request.form)), 400
        # A blank clears a fact, so every field is sent; `facts` only judged the form.
        values: dict[str, Any] = {name: request.form.get(name, "").strip() for name in ADD_FIELDS}
        values["ownership_known"] = checked["ownership_known"]
        values["needs_review"] = checked["needs_review"]
        values["expected_version"] = request.form.get("expected_version", "").strip() or None
        outcome = gateway.submit(
            "drive_edit", {"drive": drive_id, **values}, posted_key(request.form)
        )

        def again(error: str) -> str:
            if isinstance(outcome, Refused) and outcome.rule == "drive_changed":
                # The form is the Drive as it is now, with its new version; what was typed is not kept.
                error = "The Drive changed since you opened this form. It is shown again as it is now; check it and save again."
                current = drive_record(drive_id)
                return form_page(
                    drive_id,
                    current,
                    error,
                    changes=changed_facts(request.form, current, EDIT_FACTS),
                )
            return form_page(drive_id, request.form, error, was_in(request.form))

        def saved(done: Done) -> str:
            set_status("Saved. The Drive's details are updated.")
            return "/drive/" + drive_id

        return finish(outcome, saved, again)

    def drive_page(
        drive_id: str,
        error: str | None = None,
        form: Mapping[str, str] | None = None,
    ) -> str:
        """The Drive page; after a refused save, with what changed on the Drive since the form opened."""
        found = gateway.read("drive_get", DriveGetInput(drive=drive_id))
        drive = found["drive"]
        display = gateway.project_display
        return render_template(
            "drive.html",
            d=drive,
            assignments=found["assignments"],
            ownership=ownership_text(drive),
            fields=(*ADD_FIELDS, "qr_code"),
            labels=LABELS,
            csrf=csrf(),
            new_key=new_key,
            now=present.now_strip(drive, found["events"], found["assignments"], display),
            entries=present.history_entries(found["events"], found["assignments"], display),
            was=was_facts(drive, PLACE_FACTS),
            error=error,
            changes=changed_facts(form, drive, PLACE_FACTS) if form is not None else None,
            projects=gateway.projects(),
            display=display,
            roles=DRIVE_ROLES,
            places=PLACES,
        )

    @app.get("/drive/<drive_id>")
    def detail(drive_id):
        return drive_page(drive_id)

    @app.post("/drive/<drive_id>/place")
    def set_place(drive_id):
        """Place and T6 ownership: two facts changed through `drive edit`, nothing else on the Drive."""
        back = "/drive/" + drive_id
        values: dict[str, Any] = {"drive": drive_id}
        place = request.form.get("place", KEEP)
        if place in ("", *PLACES):
            values["office_location"] = place
        elif place != KEEP:
            return notice("Choose TABLE, CABINET, SHELF, BOX or no place.", back), 400
        if "ownership" in request.form:
            ownership = request.form["ownership"]
            if ownership not in ("t6", "unknown"):
                return notice("Choose T6 or unknown ownership.", back), 400
            values["ownership_known"] = ownership == "t6"
        values["expected_version"] = request.form.get("expected_version", "").strip() or None
        outcome = gateway.submit("drive_edit", values, posted_key(request.form))

        def again(error: str) -> str:
            if isinstance(outcome, Refused) and outcome.rule == "drive_changed":
                return drive_page(
                    drive_id,
                    "The Drive changed while you were looking at it. Nothing was saved.",
                    request.form,
                )
            return notice(error, back)

        def placed(done: Done) -> str:
            changed = [
                words
                for key, words in (("office_location", "Place"), ("ownership_known", "Ownership"))
                if key in values
            ]
            set_status(" and ".join(changed).capitalize() + " saved.")
            return back

        return finish(outcome, placed, again)

    @app.post("/drive/<drive_id>/assignments")
    def add_assignment(drive_id):
        values = {"drive": drive_id}
        for name in ("project", "label", "role"):
            values[name] = request.form.get(name, "").strip()
        for name in ("start", "end", "remarks"):
            if request.form.get(name, "").strip():
                values[name] = request.form[name].strip()
        outcome = gateway.submit(
            "drive_assign",
            values,
            posted_key(request.form),
        )
        return finish(
            outcome,
            lambda done: "/drive/" + drive_id,
            lambda error: notice(error, "/drive/" + drive_id),
        )

    @app.post("/drive/<drive_id>/assignments/<int:number>/end")
    def end_assignment(drive_id, number):
        values = {"drive": drive_id, "assignment": number}
        if request.form.get("end", "").strip():
            values["end"] = request.form["end"].strip()
        outcome = gateway.submit("drive_unassign", values, posted_key(request.form))

        def ended(done: Done) -> str:
            # t6 has no verb that reopens an ended Project use, so this has no Undo.
            set_status("Ended. The Project use stays in the history.")
            return "/drive/" + drive_id

        return finish(outcome, ended, lambda error: notice(error, "/drive/" + drive_id))

    @app.get("/drive/<drive_id>/recycle")
    def recycle_form(drive_id):
        drive = gateway.read("drive_get", DriveGetInput(drive=drive_id))["drive"]
        return render_template(
            "recycle.html",
            d=drive,
            projects=gateway.projects(),
            csrf=csrf(),
            new_key=new_key,
            preview=None,
        )

    def recycle_values(drive_id):
        return {
            "drive": drive_id,
            "project": request.form.get("project", "").strip(),
            "label": request.form.get("label", "").strip(),
        }

    @app.post("/drive/<drive_id>/recycle/preview")
    def recycle_preview(drive_id):
        values, key = recycle_values(drive_id), posted_key(request.form)
        outcome = gateway.preview("drive_recycle", values, key)
        if not isinstance(outcome, Preview):
            return finish(
                outcome,
                lambda done: "/drive/" + drive_id,
                lambda error: notice(error, "/drive/" + drive_id + "/recycle", "Back to Recycle"),
            )
        found = gateway.read("drive_get", DriveGetInput(drive=drive_id))
        drive, plan = found["drive"], outcome.plan
        ending = [gateway.project_display(a["project"]) for a in found["assignments"] if a["open"]]
        return render_template(
            "recycle.html",
            d=drive,
            preview={
                "old_label": plan.get("old_label"),
                "label": plan["label"],
                "project": gateway.project_display({"page_id": plan["project_id"], "text": None}),
                "ending": ending,
            },
            values=values,
            key=key,
            csrf=csrf(),
        )

    @app.post("/drive/<drive_id>/recycle")
    def recycle(drive_id):
        outcome = gateway.submit(
            "drive_recycle", recycle_values(drive_id), posted_key(request.form)
        )
        return finish(
            outcome,
            lambda done: "/drive/" + drive_id,
            lambda error: notice(error, "/drive/" + drive_id + "/recycle", "Back to Recycle"),
        )

    @app.post("/drive/<drive_id>/promote")
    def promote(drive_id):
        outcome = gateway.submit(
            "drive_promote_serial", {"drive": drive_id}, posted_key(request.form)
        )
        return finish(
            outcome,
            lambda done: "/drive/" + drive_id,
            lambda error: notice(error, "/drive/" + drive_id),
        )
