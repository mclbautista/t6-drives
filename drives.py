"""Drives: the inventory list, its filters and paging, and the command bar's Drive search."""

import math
from collections.abc import Callable, Mapping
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
