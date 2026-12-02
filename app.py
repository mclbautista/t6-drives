"""The Drive web app: a client of the t6 API. It owns no records."""

import base64
import binascii
import hashlib
import logging
import math
import re
import secrets
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote, urlencode

from flask import Flask, Response, abort, g, jsonify, redirect, render_template, request, session
from t6.client import Client
from t6.verbs import (
    ContactFindInput,
    Done,
    DriveCaptureReadInput,
    DriveExceptionsInput,
    DriveFindInput,
    DriveGetInput,
    DriveInboxInput,
    DriveListInput,
    DriveOverdueInput,
    DriveProjectMovementsInput,
    DriveProjectsInput,
    DriveReloadReportInput,
    DriveShipmentsInput,
    MovementListInput,
    PersonGetInput,
    Preview,
    Refused,
)
from t6.vocabulary import DRIVE_ROLES
from werkzeug.exceptions import HTTPException, NotFound

import glossary
import present
from catalog import allow_manifest, register_catalog
from custody import register_custody, results_page, write_each
from forms import finish, new_key, notice, posted_key, redeem_undo, set_status, sub_key, take_status
from gateway import ATTENTION_SECONDS, ApiRefused, ApiUnavailable, Gateway, Queued, describe
from movement_photos import PhotoRefused, allow_photo, chosen_photo, register_photos, send_photo
from outbox import Outbox
from reload import register_reload
from shipments import register_shipments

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


# Sortable Projects columns: the count it sorts by, the direction a first click gives, its heading.
PROJECT_COLUMNS = {
    "name": ("plain", "asc", "Project"),
    "total": ("total", "desc", "Total"),
    "in_house": ("in_house", "desc", "In house"),
    "out": ("released", "desc", "Out"),
    "latest": ("latest_movement", "desc", "Last movement"),
}
PROJECT_SORT_ALIASES = {"az": "name"}  # an address from before the table
LOG_TABS = {"movements": "Movements", "shipments": "Shipments"}
PROJECT_KINDS = {"registered": "Registered", "name_only": "Name only, not linked to a Project yet"}
PLACES = ("TABLE", "CABINET", "SHELF", "BOX")
DRIVE_SORTS = ("drive", "since")
KEEP = "keep"  # a select choice that sends nothing for that fact
ID = re.compile(
    r"[A-Za-z0-9_-]{1,80}"
)  # what an ID in a path may look like; the API judges the rest
PHOTO_TYPES = ("image/png", "image/jpeg", "image/webp")
SHEET_ID = re.compile(r"[A-Za-z0-9_-]{20,}")


def plain_project(name: str) -> str:
    """A Project name as people read it: an import's `Unresolved:` marker is not part of the name."""
    return re.sub(r"^\s*unresolved:\s*", "", name, flags=re.IGNORECASE)


def sheet_url(workbook: str) -> str | None:
    """Where a Google Sheet opens, for a sheet problem; none for a workbook that is not a Google Sheet ID."""
    if SHEET_ID.fullmatch(workbook):
        return f"https://docs.google.com/spreadsheets/d/{workbook}/edit"
    return None


def last_moved(drive: Mapping[str, Any]) -> date | None:
    """The day of a Drive's last custody Movement, or None when it has none or none that is dated."""
    try:
        return date.fromisoformat(drive.get("last_movement_on") or "")
    except ValueError:
        return None


def sort_drives(drives: list[Any], by: str, direction: str) -> list[Any]:
    """Drives by label or by last Movement date; a Drive with none of it goes last either way."""
    flip = direction == "desc"
    if by == "drive":
        named = [d for d in drives if (d.get("label") or "").strip()]
        bare = [d for d in drives if not (d.get("label") or "").strip()]
        named.sort(
            key=lambda d: (d["label"].casefold(), d.get("serial") or "", d["id"]), reverse=flip
        )
        return named + bare
    dated = [(moved, d) for d in drives if (moved := last_moved(d)) is not None]
    undated = [d for d in drives if last_moved(d) is None]
    dated.sort(key=lambda pair: (pair[0], pair[1]["id"]), reverse=flip)
    return [d for _, d in dated] + undated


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
    app.jinja_env.filters["project_name"] = plain_project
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

    def read_attention() -> dict[str, Any]:
        reads = gateway.read
        items = reads("drive_inbox", DriveInboxInput())["items"]
        movements = reads("movement_list", MovementListInput(needs_project=True))["movements"]
        rows = reads("drive_exceptions", DriveExceptionsInput())["exceptions"]
        late = reads("drive_overdue", DriveOverdueInput())
        movements = sorted(movements, key=lambda m: m["on"] or "", reverse=True)
        rows = [
            {**x, "reason": glossary.plain(x["reason"]), "url": sheet_url(x["workbook"])}
            for x in rows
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

    def attention() -> dict[str, Any]:
        """Everything that needs a person, shared by Today, the badge and the overdue view.

        The gateway keeps it for a few seconds and forgets it at every write. A failed read is
        remembered for the request, so an error page does not read again.
        """
        if "attention_error" in g:
            raise g.attention_error
        if "attention" not in g:
            try:
                g.attention = gateway.attention(read_attention)
            except (ApiUnavailable, ApiRefused) as error:
                g.attention_error = error
                raise
        return g.attention  # type: ignore[no-any-return]

    @app.context_processor
    def shell_counts():
        """The Today badge (None when the API cannot answer) and the Waiting to send indicator."""
        today_count: int | None
        try:
            today_count = sum(attention()["counts"].values())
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

    def listed_before() -> dict[str, Any] | None:
        """Today's lists as they were before an action; None when the API cannot say."""
        try:
            return attention()
        except (ApiUnavailable, ApiRefused):
            return None

    @app.get("/health")
    def health():
        # Process/startup readiness only: it never calls the API.
        return "", 204

    PAGE_SIZE = 50
    DRIVE_FILTERS = ("q", "serial", "status", "project", "review", "office_location", "page")

    @app.get("/")
    def today():
        if any(request.args.get(name) is not None for name in DRIVE_FILTERS):
            return redirect("/drives?" + request.query_string.decode("latin-1"), code=302)
        need = attention()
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

    @app.get("/drives")
    def drives_list():
        q = request.args.get("q", "").strip()
        status = request.args.get("status", "")
        project = request.args.get("project", "")
        review = request.args.get("review", "")
        sort = request.args.get("sort", "")
        sort = sort if sort in DRIVE_SORTS else ""
        direction = "desc" if request.args.get("dir") == "desc" else "asc"
        overdue = request.args.get("overdue") == "1"
        if wants_json():
            return command_bar_drives(q)
        if q:
            target = exact_scan(q)
            if target:
                return redirect("/drive/" + target, code=303)
        filters: dict[str, Any] = {
            "q": q or None,
            "serial": request.args.get("serial", "").strip() or None,
            "needs_review": {"yes": True, "no": False}.get(review),
            "project": project or None,
            "status": ("released" if overdue else status) or None,
            "office_location": request.args.get("office_location", "").strip() or None,
        }
        filtered = any(value is not None for value in filters.values())
        raw_page = request.args.get("page", "").strip()
        page = (
            int(raw_page) if raw_page.isascii() and raw_page.isdigit() and int(raw_page) >= 1 else 1
        )
        threshold: int | None
        overdue_unknown = False
        try:
            need = attention()
            threshold = need["threshold_days"]
            overdue_ids = {item["drive_id"] for item in need["overdue"]}
        except (ApiUnavailable, ApiRefused):
            threshold, overdue_ids, overdue_unknown = None, set(), True
        if overdue and overdue_unknown:
            # Say so: an empty list would read as "nothing is out too long".
            drives, total_drives, total_pages, start = [], 0, 1, 0
        elif sort or overdue:
            # The API cannot sort or measure days out, so take every match and page it here.
            everything = gateway.read("drive_list", DriveListInput(**filters))["drives"]
            if overdue:
                everything = [d for d in everything if d["id"] in overdue_ids]
            if sort:
                everything = sort_drives(everything, sort, direction)
            total_drives = len(everything)
            total_pages = max(1, math.ceil(total_drives / PAGE_SIZE))
            page = min(page, total_pages)
            start = (page - 1) * PAGE_SIZE
            drives = everything[start : start + PAGE_SIZE]
        else:
            start = (page - 1) * PAGE_SIZE
            listed = gateway.read(
                "drive_list", DriveListInput(**filters, limit=PAGE_SIZE, offset=start)
            )
            drives = listed["drives"]
            if "total" not in listed:
                # An API older than t6 0.6.22 ignores limit and offset and returns every Drive.
                total_drives = len(drives)
                total_pages = max(1, math.ceil(total_drives / PAGE_SIZE))
                page = min(page, total_pages)
                start = (page - 1) * PAGE_SIZE
                drives = drives[start : start + PAGE_SIZE]
            else:
                total_drives = listed["total"]
                total_pages = max(1, math.ceil(total_drives / PAGE_SIZE))
                if page > total_pages:
                    page = total_pages
                    start = (page - 1) * PAGE_SIZE
                    drives = gateway.read(
                        "drive_list", DriveListInput(**filters, limit=PAGE_SIZE, offset=start)
                    )["drives"]
        start_index = start + 1 if drives else 0
        end_index = start + len(drives)
        return render_template(
            "index.html",
            drives=drives,
            page=page,
            total_pages=total_pages,
            total_drives=total_drives,
            start_index=start_index,
            end_index=end_index,
            filtered=filtered,
            q=q,
            status=status,
            project=project,
            sort=sort,
            direction=direction,
            overdue=overdue,
            overdue_unknown=overdue_unknown and overdue,
            places=PLACES,
            threshold=threshold,
            projects=gateway.projects(),
            display=gateway.project_display,
            csrf=csrf(),
            new_key=new_key,
            today=date.today().isoformat(),
        )

    def wants_json() -> bool:
        """True only when the caller asks for JSON ahead of HTML; a browser page load never does."""
        return request.accept_mimetypes.best_match(["text/html", "application/json"]) == (
            "application/json"
        )

    COMMAND_BAR_LIMIT = 8

    def command_bar_drives(q: str) -> Response:
        """The few Drives the command bar shows for `q`, in plain words, and the exact scan if any."""
        target = exact_scan(q) if q else None
        listed = gateway.read("drive_list", DriveListInput(q=q or None, limit=COMMAND_BAR_LIMIT))
        found = listed["drives"]
        shown = []
        for d in found[:COMMAND_BAR_LIMIT]:
            names = []
            for a in d.get("open_assignments") or []:
                name = plain_project(gateway.project_display(a["project"]))
                if name not in names:
                    names.append(name)
            shown.append(
                {
                    "label": present.drive_label(d["label"]),
                    "serial": d["serial"] or "",
                    "status": present.status_label(d["status"]),
                    "project": ", ".join(names),
                    "url": "/drive/" + str(d["id"]),
                }
            )
        return jsonify(
            {
                "drives": shown,
                "total": listed.get("total", len(found)),
                "exact": "/drive/" + target if target else None,
            }
        )

    def exact_scan(text: str) -> str | None:
        """The one Drive whose accepted serial or QR code is exactly what was typed or scanned."""
        for key in ("serial", "qr_code"):
            try:
                found = gateway.read("drive_find", DriveFindInput(**{key: text}))["matches"]
            except ApiRefused:
                continue
            hits = [m for m in found if m.get("match") in ("accepted", "qr_code")]
            if len(hits) == 1:
                return str(hits[0]["id"])
        return None

    @app.get("/projects")
    def projects_list():
        q = request.args.get("q", "").strip()
        out = request.args.get("out") == "1"
        kind = request.args.get("kind", "")
        kind = kind if kind in PROJECT_KINDS else ""
        sort = request.args.get("sort", "")
        sort = PROJECT_SORT_ALIASES.get(sort, sort)
        sort = sort if sort in PROJECT_COLUMNS else "latest"
        direction = request.args.get("dir", "")
        direction = direction if direction in ("asc", "desc") else PROJECT_COLUMNS[sort][1]
        listed = gateway.read("drive_projects", DriveProjectsInput())["projects"]
        codes = {p["t6_id"]: p.get("project_code") or "" for p in gateway.projects()}
        rows = []
        for item in listed:
            ref = item["project"]
            registered = ref["page_id"] is not None
            name = plain_project(gateway.project_display(ref))
            plain = plain_project(ref["text"]) if ref["text"] is not None else name
            code = codes.get(ref["page_id"], "")
            if q and q.casefold() not in f"{plain} {code}".casefold():
                continue
            if out and not item["released"]:
                continue
            if kind and (kind == "registered") != registered:
                continue
            rows.append(
                {
                    **item,
                    "key": ref["page_id"] or ref["text"],
                    "name": name,
                    "plain": plain,
                    "text_only": present.is_text_only(ref),
                }
            )

        def stamp(row: Mapping[str, Any]) -> float | None:
            """When the newest movement was, or None for a Project with none that can be read."""
            try:
                when = datetime.fromisoformat(row.get("latest_movement") or "")
            except ValueError:
                return None
            return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()

        descending = direction == "desc"
        rows.sort(key=lambda r: r["plain"].casefold())
        if sort == "latest":
            # A Project with no movement, or none that can be read, goes last either way.
            dated = [r for r in rows if stamp(r) is not None]
            undated = [r for r in rows if stamp(r) is None]
            dated.sort(key=lambda r: stamp(r) or 0.0, reverse=descending)
            rows = dated + undated
        elif sort == "name":
            rows.sort(key=lambda r: r["plain"].casefold(), reverse=descending)
        else:
            rows.sort(key=lambda r: r[PROJECT_COLUMNS[sort][0]], reverse=descending)
        if wants_json():
            return jsonify(
                {
                    "projects": [
                        {
                            "name": r["name"],
                            "out": r["released"],
                            "url": "/projects/view?project=" + quote(str(r["key"]), safe=""),
                        }
                        for r in rows[:COMMAND_BAR_LIMIT]
                    ]
                }
            )
        state = {"q": q, "kind": kind, "out": "1" if out else ""}

        def header(column: str) -> dict[str, str]:
            """A column header: where it sorts to, which way it would flip, and its aria-sort."""
            current = column == sort
            flipped = (
                ("asc" if direction == "desc" else "desc")
                if current
                else PROJECT_COLUMNS[column][1]
            )
            query = {"sort": column, "dir": flipped, **{k: v for k, v in state.items() if v}}
            return {
                "href": "/projects?" + urlencode(query),
                "label": PROJECT_COLUMNS[column][2],
                "aria": ("ascending" if direction == "asc" else "descending") if current else "",
                "arrow": ("▲" if direction == "asc" else "▼") if current else "",
            }

        return render_template(
            "projects.html",
            projects=rows,
            q=q,
            out=out,
            kind=kind,
            sort=sort,
            direction=direction,
            headers={column: header(column) for column in PROJECT_COLUMNS},
            kinds=PROJECT_KINDS,
            filtered=bool(q or out or kind),
        )

    @app.get("/projects/view")
    def project_page():
        project = request.args.get("project", "").strip()
        if not project:
            abort(400)
        counts = gateway.read("drive_projects", DriveProjectsInput())["projects"]
        found = next(
            (p for p in counts if project in (p["project"]["page_id"], p["project"]["text"])),
            None,
        )
        if found is None:
            abort(404)
        drives = gateway.read("drive_list", DriveListInput(project=project))["drives"]
        movements = gateway.read(
            "drive_project_movements", DriveProjectMovementsInput(project=project)
        )["movements"]
        return render_template(
            "project.html",
            project=found["project"],
            drives=drives,
            movements=movements,
            display=gateway.project_display,
            project_history=True,
        )

    LOG_FILTERS = ("project", "drive", "person", "q", "start", "end")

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
            # People type a label or serial, not a Drive ID: look at every Drive that matches it.
            matches = gateway.read("drive_list", DriveListInput(q=typed, limit=25))["drives"]
            found: dict[str, Any] = {}
            for match in matches:
                one = {**filters, "drive": match["id"]}
                for movement in gateway.read("movement_list", MovementListInput(**one))[
                    "movements"
                ]:
                    found[movement["id"]] = movement
            movements = list(found.values())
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

    def csrf() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(32)
        return session["csrf"]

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

    # ---- Batch: act on the Drives selected in a table ----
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
        if any(not form.get("version." + d, "").strip() for d in chosen):
            try:
                listed = gateway.read("drive_list", DriveListInput())["drives"]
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

    # People: Contacts found by name or handle, and a new Contact added after a preview and a confirm.
    BACK = re.compile(r"/(?:[^/\\\s][^\\\s]*)?")  # a page of this app, never another site

    def way_back() -> str:
        back = request.values.get("back", "")
        return back if BACK.fullmatch(back) else "/"

    @app.get("/people/find")
    def people_find():
        found = gateway.read(
            "contact_find", ContactFindInput(q=request.args.get("q", "").strip()[:80], limit=20)
        )
        return {
            "people": [
                {"name": c["name"], "handle": c.get("telegram_handle")} for c in found["contacts"]
            ]
        }

    @app.get("/people/new")
    def person_new():
        return render_template(
            "person_new.html",
            back=way_back(),
            csrf=csrf(),
            new_key=new_key,
            preview=None,
        )

    def person_values():
        values = {"name": request.form.get("name", "").strip()}
        for name in ("telegram_handle", "phone"):
            if request.form.get(name, "").strip():
                values[name] = request.form[name].strip()
        return values

    @app.post("/people/new/preview")
    def person_preview():
        values, key = person_values(), posted_key(request.form)
        outcome = gateway.preview("contact_create", values, key)
        if not isinstance(outcome, Preview):
            return finish(
                outcome,
                lambda done: "/",
                lambda error: notice(
                    error, "/people/new?" + urlencode({"back": way_back()}), "Back"
                ),
                missing_is_404=False,
            )
        return render_template(
            "person_new.html",
            back=way_back(),
            csrf=csrf(),
            key=key,
            values=values,
            preview=outcome.plan,
        )

    @app.post("/people/new")
    def person_add():
        outcome = gateway.submit("contact_create", person_values(), posted_key(request.form))
        back = way_back()

        def done(result: Any) -> str:
            name = result.result["contact"]["name"]
            return back + ("&" if "?" in back else "?") + urlencode({"person": name})

        return finish(
            outcome,
            done,
            lambda error: notice(error, "/people/new?" + urlencode({"back": back}), "Back"),
            missing_is_404=False,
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

    register_custody(app, gateway, csrf)
    register_catalog(app, gateway, csrf, helper_token=helper_token)
    register_shipments(app, gateway, csrf)
    register_reload(app, gateway, csrf)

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

    @app.post("/movements/<movement_id>/project")
    def set_movement_project(movement_id):
        """The needs-a-Project list: the Project is a correction that changes nothing else."""
        if not ID.fullmatch(movement_id):
            abort(404)
        values = {"movement": movement_id, "project": request.form.get("project", "").strip()}
        before = listed_before()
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
        before = listed_before()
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
        before = listed_before()
        order = [f"{i['capture']}-{i['item']}" for i in before["items"]] if before else []
        outcome = gateway.submit("drive_approve", values, posted_key(request.form))

        def done(result: Done) -> str:
            # The one verb that takes an approval back, `drive capture undo`, is for the gateway only,
            # and `movement correct` cannot remove the movement an approval made: approving has no Undo.
            set_status(
                {
                    "approved": "Approved. The item is no longer waiting.",
                    "not_a_drive": "Marked as not a drive.",
                    "open": "Left waiting. You can choose later.",
                    "closed": "This item is closed.",
                }[result.result["state"]]
            )
            return next_target("item-approve-", order, f"{capture_id}-{item}", "/#approve")

        return finish(
            outcome,
            done,
            lambda error: notice(error, "/#approve", "Today"),
            missing_is_404=False,
        )

    @app.post("/undo")
    def undo():
        """Put back what a status line's Undo button names, once: the correcting `movement correct`, nothing else."""
        redeemed = redeem_undo(request.form.get("token", ""))
        if isinstance(redeemed, str):
            return notice(redeemed, "/", "Today"), 400
        nonce, pairs = redeemed
        outcomes = [
            gateway.submit(
                "movement_correct",
                {"movement": movement, "project": before},
                sub_key(nonce, movement),
            )
            for movement, before in pairs
        ]
        refused = [describe(o) for o in outcomes if not isinstance(o, (Done, Queued))]
        if refused:
            return notice("Not undone: " + " ".join(refused), "/", "Today"), 409
        if any(isinstance(o, Queued) for o in outcomes):
            return render_template("queued.html"), 202
        set_status("Undone. The Project is back as it was.")
        return redirect("/#fix", code=303)

    @app.get("/exceptions")
    def exceptions():
        return redirect("/#fix", code=302)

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
