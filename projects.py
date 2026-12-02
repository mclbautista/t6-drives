"""Projects: the table of Projects with their Drive counts, and one Project's page."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode

from flask import Flask, abort, jsonify, render_template, request
from t6.verbs import DriveListInput, DriveProjectMovementsInput, DriveProjectsInput

import present
from forms import COMMAND_BAR_LIMIT, wants_json
from gateway import Gateway
from present import plain_project

# Sortable Projects columns: the count it sorts by, the direction a first click gives, its heading.
PROJECT_COLUMNS = {
    "name": ("plain", "asc", "Project"),
    "total": ("total", "desc", "Total"),
    "in_house": ("in_house", "desc", "In house"),
    "out": ("released", "desc", "Out"),
    "latest": ("latest_movement", "desc", "Last movement"),
}
PROJECT_SORT_ALIASES = {"az": "name"}  # an address from before the table
PROJECT_KINDS = {"registered": "Registered", "name_only": "Name only, not linked to a Project yet"}


def register_projects(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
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
