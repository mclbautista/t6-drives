"""Drives: the inventory list, its filters and paging, and the command bar's Drive search."""

import math
from collections.abc import Callable
from datetime import date
from typing import Any

from flask import Flask, Response, jsonify, redirect, render_template, request
from t6.verbs import DriveFindInput, DriveListInput

import present
from attention import attention
from forms import COMMAND_BAR_LIMIT, PLACES, new_key, wants_json
from gateway import ApiRefused, ApiUnavailable, Gateway
from present import plain_project

DRIVE_SORTS = ("drive", "since")
PAGE_SIZE = 50
DRIVE_FILTERS = ("q", "serial", "status", "project", "review", "office_location", "page")


def register_drives(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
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
            need = attention(gateway)
            threshold = need["threshold_days"]
        except (ApiUnavailable, ApiRefused):
            threshold, overdue_unknown = None, True
        if overdue and overdue_unknown:
            # Say so: an empty list would read as "nothing is out too long".
            drives, total_drives, total_pages, start = [], 0, 1, 0
        else:
            # t6 filters out-too-long Drives and sorts, so every view is paged by the API.
            listing = {**filters}
            if overdue:
                listing["overdue"] = True
            if sort:
                listing.update(sort=sort, dir=direction)
            start = (page - 1) * PAGE_SIZE
            listed = gateway.read(
                "drive_list", DriveListInput(**listing, limit=PAGE_SIZE, offset=start)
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
                        "drive_list", DriveListInput(**listing, limit=PAGE_SIZE, offset=start)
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
