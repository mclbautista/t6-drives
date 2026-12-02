"""Custody screen: append receive, return and retire events through the t6 API. History comes with the Drive."""

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any
from urllib.parse import urlencode

from flask import Flask, abort, render_template, request
from t6.verbs import Done, DriveGetInput, DriveListInput

from forms import finish, new_key, notice, posted_key, scan_state, sub_key
from gateway import ApiUnavailable, Gateway, Queued, describe

VERBS = {"received": "drive_receive", "returned": "drive_return", "retired": "drive_retire"}


RECEIVE_KINDS = {"received": "drive_receive", "returned": "drive_return"}


def write_each(
    gateway: Gateway,
    method: str,
    drive_ids: list[str],
    values_for: Callable[[str], dict[str, Any]],
    key: str,
    form: Mapping[str, str],
    key_name: Callable[[str], str] = lambda drive_id: drive_id,
) -> list[dict[str, str]]:
    """One write for each Drive, each with its own key, none stopping the others: what each came to.

    A form that carries `label.<id>` names the Drives itself; one that does not has them read from the API.
    """
    names: dict[str, str] = {}
    unnamed = [d for d in drive_ids if not form.get("label." + d)]  # a form without its labels
    if unnamed:
        try:
            listed = gateway.read("drive_list", DriveListInput(ids=unnamed))["drives"]
            names = {d["id"]: d["label"] or d["description"] or "" for d in listed}
        except ApiUnavailable:
            pass
    results = []
    for drive_id in drive_ids:
        outcome = gateway.submit(method, values_for(drive_id), sub_key(key, key_name(drive_id)))
        state, reason = "done", ""
        if isinstance(outcome, Queued):
            state = "waiting"
        elif not isinstance(outcome, Done):
            state, reason = "refused", describe(outcome)
        results.append(
            {
                "label": form.get("label." + drive_id) or names.get(drive_id) or "Drive",
                "state": state,
                "reason": reason,
                "drive_id": drive_id,
            }
        )
    return results


def results_page(results: list[dict[str, str]], **page: str):
    """Each Drive's outcome on one page; refused for every Drive is a conflict, anything else is 200."""
    status = 200 if any(r["state"] != "refused" for r in results) else 409
    return render_template("custody_results.html", results=results, **page), status


def register_custody(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
    def receive_form(
        error: str | None = None,
        chosen: list[str] | None = None,
        unknown: list[str] | None = None,
        drives: list[dict[str, Any]] | None = None,
    ):
        if drives is None:
            drives = gateway.read("drive_list", DriveListInput())["drives"]
        form = request.form if request.method == "POST" else request.args
        if chosen is None:  # opened from a link: ?drive=<id> adds that Drive
            known = {d["id"] for d in drives}
            chosen = [d for d in dict.fromkeys(request.args.getlist("drive")) if d in known]
        back = "/custody/receive" + (
            "?" + urlencode([("drive", d) for d in chosen]) if chosen else ""
        )
        return render_template(
            "custody_receive.html",
            drives=drives,
            chosen=chosen,
            unknown=unknown or [],
            form=form,
            back=back,
            today=date.today().isoformat(),
            kinds=RECEIVE_KINDS,
            projects=gateway.projects(),
            error=error,
            csrf=csrf(),
            new_key=new_key,
        )

    @app.route("/custody/receive", methods=["GET", "POST"])
    def receive_drives():
        """Record custody for a pile of Drives: one write for each Drive, each with its own key."""
        if request.method == "GET":
            return receive_form()
        form = request.form
        if form.get("action") == "add" or "remove" in form or form.get("scan", "").strip():
            drives = gateway.read("drive_list", DriveListInput())["drives"]
            chosen, unknown = scan_state(form, drives)
            return receive_form(chosen=chosen, unknown=unknown, drives=drives)
        chosen = list(dict.fromkeys(form.getlist("drive_id")))
        method = RECEIVE_KINDS.get(form.get("kind", ""))
        if method is None:
            abort(400)
        if not chosen:
            return receive_form("Add at least one Drive.", chosen), 400
        key = posted_key(form)
        person = form.get("person", "").strip()

        def values_for(drive_id: str) -> dict[str, Any]:
            values = {"drive": drive_id, "project": form.get("project", "").strip()}
            if form.get("on", "").strip():
                values["on"] = form["on"].strip()
            if person:
                values.update(party=person, party_kind="contact")
            return values

        results = write_each(gateway, method, chosen, values_for, key, form)
        return results_page(results)

    @app.route("/drive/<drive_id>/custody", methods=["GET", "POST"])
    @app.route("/drive/<drive_id>/retire", methods=["GET", "POST"])
    def record_custody(drive_id: str):
        if request.method == "GET":
            drive = gateway.read("drive_get", DriveGetInput(drive=drive_id))["drive"]
            return render_template(
                "custody_form.html",
                drive_id=drive_id,
                label=drive["label"],
                serial=drive["serial"],
                kinds={"retired": "drive_retire"} if request.path.endswith("/retire") else VERBS,
                projects=gateway.projects(),
                csrf=csrf(),
                new_key=new_key,
            )
        form = request.form
        method = VERBS.get(form.get("kind", ""))
        if method is None or (request.path.endswith("/retire") and method != "drive_retire"):
            abort(400)
        values = {"drive": drive_id, "project": form.get("project", "").strip()}
        if method == "drive_retire":
            values["reason"] = form.get(
                "reason", ""
            ).strip()  # a missing reason is for the API to refuse
        for name in ("on",) if method == "drive_retire" else ("on", "party", "party_kind"):
            if form.get(name, "").strip():
                values[name] = form[name].strip()
        outcome = gateway.submit(method, values, posted_key(form))
        return finish(
            outcome,
            lambda done: "/drive/" + drive_id,
            lambda error: notice(error, "/drive/" + drive_id),
        )
