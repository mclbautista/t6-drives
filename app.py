"""The Drive web app: a client of the t6 API. It owns no records."""

import logging
import re
import secrets

from flask import Flask, abort, g, redirect, render_template, request, session
from t6.client import Client
from t6.verbs import DriveListInput, PersonGetInput
from werkzeug.exceptions import HTTPException, NotFound

import glossary
import present
from attention import attention
from batch import register_batch
from catalog import allow_manifest, register_catalog
from custody import register_custody
from drive_page import register_drive_page
from drives import register_drives
from forms import new_key, take_status
from gateway import ATTENTION_SECONDS, ApiRefused, ApiUnavailable, Gateway
from log import register_log
from movement_photos import allow_photo
from outbox import Outbox
from people import register_people
from projects import register_projects
from reload import register_reload
from shipments import register_shipments
from today import register_today
from undo import register_undo


def create_app(
    client: Client,
    outbox: str,
    *,
    retry_interval: float = 5.0,
    allowed_host: str = "",
    helper_token: str = "",
    attention_seconds: float = ATTENTION_SECONDS,
) -> Flask:
    if allowed_host and (
        allowed_host == "0.0.0.0"
        or any(c in allowed_host for c in "/:*,")
        or allowed_host.split() != [allowed_host]
    ):
        raise RuntimeError(
            "DRIVES_ALLOWED_HOST must be one plain host name or IP address "
            "(no scheme, port, list, wildcard or 0.0.0.0)."
        )
    app = Flask(__name__)
    app.secret_key = secrets.token_bytes(32)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict", MAX_CONTENT_LENGTH=65536
    )
    gateway = Gateway(client, Outbox(outbox), retry_interval, attention_seconds)

    @app.errorhandler(Exception)
    def safe_error(error):
        if isinstance(error, HTTPException):
            return error
        if isinstance(error, ApiUnavailable):
            return render_template("unavailable.html"), 503
        if isinstance(error, ApiRefused):
            if error.rule in ("drive", "shipment"):
                return NotFound()
            return render_template("refused.html", reason=error.reason), 502
        app.logger.error("Unexpected inventory error")
        return "Unexpected inventory error.", 500

    @app.before_request
    def guard():
        # Exact loopback (plus one configured office host) prevents DNS rebinding;
        # never trust forwarded headers.
        authority = request.host.split(":")
        if (
            authority[0] not in ("localhost", "127.0.0.1")
            and not (allowed_host and authority[0].lower() == allowed_host.lower())
        ) or (
            len(authority) > 1
            and (
                len(authority) != 2
                or not authority[1].isascii()
                or not authority[1].isdigit()
                or not 1 <= int(authority[1]) <= 65535
            )
        ):
            abort(400)
        if request.path == "/helper/catalog":
            if not helper_token:
                abort(404)
            allow_manifest(request.path)
            return
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            allow_manifest(
                request.path
            )  # before the form is read: only the scan upload and a photo may be large
            allow_photo(request.path)
            origin = request.headers.get("Origin")
            if origin is not None and origin != request.host_url.rstrip("/"):
                abort(403)
            if not secrets.compare_digest(
                session.get("csrf", ""), request.form.get("csrf", "")
            ) or not session.get("csrf"):
                abort(403)

    @app.before_request
    def retry_queued_writes():
        gateway.practice.set(None)
        if request.path not in ("/health", "/helper/catalog"):
            gateway.retry()

    app.jinja_env.filters["plain"] = glossary.plain
    app.jinja_env.filters["project_name"] = present.plain_project
    app.jinja_env.globals["MISSING"] = present.MISSING
    for helper in (
        present.human_date,
        present.full_date,
        present.relative_age,
        present.status_label,
        present.status_tone,
        present.drive_label,
    ):
        app.jinja_env.filters[helper.__name__] = helper

    def person_name(person: str | None) -> str:
        """A person as people say it: a Person ID is looked up and shown as the name.

        Text that is not an ID passes through unchanged; an empty or unknown person is a dash.
        """
        if not person:
            return present.MISSING
        if not person.startswith("t6n_") and not re.fullmatch(r"[0-9a-fA-F-]{32,36}", person):
            return person
        if "person_names" not in g:
            g.person_names = {}
        names: dict[str, str] = g.person_names
        if person not in names:
            try:
                names[person] = (
                    gateway.read("person_get", PersonGetInput(person_id=person))["person"]["name"]
                    or present.MISSING
                )
            except ApiUnavailable:
                names[person] = present.MISSING
            except ApiRefused as error:
                if error.rule not in {"person", "read"}:
                    raise
                names[person] = present.MISSING
        return names[person]

    app.jinja_env.filters["person_name"] = person_name

    @app.context_processor
    def plain_words():
        return {"words": glossary, "text_only": gateway.project_is_text_only}

    @app.context_processor
    def practice_banner():
        if gateway.practice.get() is None:
            try:
                gateway.read("drive_list", DriveListInput(limit=1))
            except (ApiUnavailable, ApiRefused):
                pass  # An unavailable API cannot supply the practice flag.
        return {"practice": gateway.practice.get()}

    @app.context_processor
    def shell_counts():
        """The Today badge (None when the API cannot answer) and the Waiting to send indicator."""
        today_count: int | None
        try:
            today_count = sum(attention(gateway)["counts"].values())
        except (ApiUnavailable, ApiRefused):
            today_count = None
        entries = gateway.outbox.entries()
        failed = any(e["state"] == "failed" for e in entries)
        return {
            "today_count": today_count,
            "waiting_count": len(entries),
            "waiting_state": "failed" if failed else "queued" if entries else None,
        }

    @app.context_processor
    def status_line():
        """What just changed, said once on the next page (see `set_status`)."""
        return {"status_line": take_status(), "csrf_token": csrf}

    @app.get("/health")
    def health():
        # Process/startup readiness only: it never calls the API.
        return "", 204

    def csrf() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(32)
        return session["csrf"]

    for register in (
        register_today,
        register_drives,
        register_drive_page,
        register_batch,
        register_people,
        register_projects,
        register_log,
        register_undo,
        register_custody,
        register_shipments,
        register_reload,
    ):
        register(app, gateway, csrf)
    register_catalog(app, gateway, csrf, helper_token=helper_token)

    @app.get("/outbox")
    def show_outbox():
        return render_template(
            "outbox.html",
            entries=[glossary.waiting_entry(e) for e in gateway.outbox.entries()],
            csrf=csrf(),
            new_key=new_key,
        )

    @app.post("/outbox/<key>/dismiss")
    def dismiss(key):
        dismissed = gateway.outbox.dismiss(key)
        if dismissed is None:
            abort(404)
        if not dismissed:
            abort(400)
        return redirect("/outbox", code=303)

    return app


if __name__ == "__main__":
    import os

    logging.getLogger("werkzeug").disabled = True
    create_app(Client(), os.environ.get("DRIVES_OUTBOX", "outbox.json")).run(
        host="127.0.0.1", port=5000, debug=False
    )
