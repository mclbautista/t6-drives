"""Projects and movement pages backed by workbook reloads through the real API."""

import re
from datetime import datetime
from urllib.parse import urlencode

from openpyxl import Workbook  # type: ignore[import-untyped]
from support import DriveAppCase
from t6.integrations.notion.testing import relation, title
from t6.projects.registry import Registered
from t6.verbs import (
    Done,
    DriveProjectMovementsInput,
    DriveProjectsInput,
    DriveReloadInput,
    MovementCorrectInput,
    PersonGetInput,
    Preview,
)


def load_projects(case: DriveAppCase) -> str:
    project = case.api.project("Synthetic violet project")
    case.api.project("Synthetic empty project")
    client = case.api.client()
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, rows in [
        (
            "Synthetic violet",
            [("Synthetic master", "SYN-MASTER"), ("Synthetic backup", "SYN-BACKUP")],
        ),
        ("Synthetic text project", [("Synthetic text drive", "SYN-TEXT")]),
    ]:
        sheet = workbook.create_sheet(name)
        sheet.append(["HARD DRIVE LABEL", "SERIAL NUMBER"])
        for row in rows:
            sheet.append(row)
    path = case.directory + "/projects.xlsx"
    workbook.save(path)
    tracker = Workbook()
    sheet = tracker.active
    sheet.title = "NOVEMBER 2026"
    sheet.append(["DATE", "PROJECT NAME", "LABEL", "IN/OUT", "RECEIVED BY", "REMARKS"])
    for movement_row in [
        ("2026-11-01", "Synthetic violet", "Synthetic master", "OUT", "Invented Courier", "older"),
        ("2026-11-03", "Synthetic violet", "Synthetic missing", "IN", "Invented Receiver", "newer"),
        (
            "2026-11-02",
            "Synthetic text project",
            "Synthetic text drive",
            "IN",
            "Invented Courier",
            "text",
        ),
    ]:
        sheet.append([datetime.fromisoformat(movement_row[0]), *movement_row[1:]])
    tracker_path = case.directory + "/tracker.xlsx"
    tracker.save(tracker_path)
    preview = client.drive_reload(
        DriveReloadInput(workbook=path, tracker=tracker_path, idempotency_key="reload")
    )
    assert isinstance(preview, Preview), preview
    done = client.drive_reload(
        DriveReloadInput(
            workbook=path, tracker=tracker_path, idempotency_key="reload", confirm=preview.token
        )
    )
    assert isinstance(done, Done), done
    assert done.result["movements_read"] == 3, done
    return project


class ProjectTests(DriveAppCase):
    def test_projects_show_api_counts_including_text_projects(self):
        load_projects(self)
        counts = self.api.read("drive_projects", DriveProjectsInput)["projects"]
        self.assertEqual(
            sorted((p["total"], p["in_house"], p["released"]) for p in counts),
            [(1, 1, 0), (2, 1, 1)],
        )
        response = self.web.get("/projects")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        for item in counts:
            ref = item["project"]
            key = ref["page_id"] or ref["text"]
            row = re.search(
                r'<tr data-project="' + re.escape(key) + r'">(.*?)</tr>', html, re.DOTALL
            )
            self.assertIsNotNone(row)
            assert row is not None
            for name in ("total", "in_house", "released"):
                self.assertIn(f'data-count="{name}">{item[name]}</td>', row.group(1))
        self.assertNotIn("Synthetic empty project", html)
        self.assertIn('href="/projects"', self.text("/drives"))
        self.assertIn('<span class="tag">PRACTICE</span>', html)

    def test_movements_filters_and_unmatched_rows(self):
        load_projects(self)
        response = self.web.get("/log")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Unmatched", html)
        self.assertIn("Synthetic missing", html)
        self.assertIn("Synthetic master", html)
        self.assertLess(html.index("3 Nov 2026"), html.index("2 Nov 2026"))
        self.assertLess(html.index("2 Nov 2026"), html.index("1 Nov 2026"))
        for filters, included, excluded in [
            ({"project": "Synthetic violet"}, "Synthetic master", "Synthetic text drive"),
            ({"person": "Receiver"}, "Synthetic missing", "Synthetic master"),
            ({"q": "older"}, "Synthetic master", "Synthetic missing"),
            (
                {"start": "2026-11-02", "end": "2026-11-02"},
                "Synthetic text drive",
                "Synthetic master",
            ),
            (
                {
                    "project": "Synthetic violet",
                    "person": "Courier",
                    "q": "older",
                    "start": "2026-11-01",
                    "end": "2026-11-01",
                },
                "Synthetic master",
                "Synthetic missing",
            ),
        ]:
            with self.subTest(filters=filters):
                html = self.text("/log?" + urlencode(filters))
                self.assertIn(included, html)
                self.assertNotIn(excluded, html)
        self.assertIn("No movements", self.text("/log?q=absent"))

    def test_project_page_lists_its_drives_and_newest_movements(self):
        load_projects(self)
        for project, label, serial, excluded in [
            ("Synthetic violet", "Synthetic master", "SYN-MASTER", "Synthetic text drive"),
            ("Synthetic text project", "Synthetic text drive", "SYN-TEXT", "Synthetic master"),
        ]:
            with self.subTest(project=project):
                response = self.web.get("/projects/view?" + urlencode({"project": project}))
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn(label, html)
                self.assertIn(serial, html)
                self.assertNotIn(excluded, html)
                self.assertIn("in custody" if project.endswith("project") else "released", html)
                self.assertIn("Movement log", html)
                self.assertIn("Invented Courier", html)
                if project == "Synthetic violet":
                    self.assertIn("released", html)
                    self.assertIn("Synthetic missing", html)
                    self.assertLess(html.index("3 Nov 2026"), html.index("1 Nov 2026"))


class ProjectMovementHistoryTests(DriveAppCase):
    def setUp(self):
        super().setUp()
        self.project = self.api.project("Synthetic history project")
        self.drive = self.api.add_drive(label="Synthetic history drive", serial="SYN-HISTORY")
        self.api.assign(self.drive, self.project, "master", "master")
        self.url = "/projects/view?" + urlencode({"project": self.project})

    def person(self, name):
        page = self.api.notion.add_page("contacts", {"Name": title(name)})
        return self.api.people_write(
            self.api.api.people, "add", {"page_id": page["id"], "kind": "staff"}, "setup"
        )["person_id"]

    def movement(self, number, **facts):
        return {
            "id": "t6m_" + str(number) * 32,
            "drive": self.drive,
            "label": "Synthetic history drive",
            "on": "2026-11-25",
            "direction": "OUT",
            "person": "Invented Courier",
            "recorder": None,
            "place": None,
            "project": {"page_id": self.project, "text": None},
            "origin": None,
            "capture": None,
            "corrects": None,
            "description": None,
            "remarks": None,
            "coordinators": [],
            "to_review": False,
            **facts,
        }

    def test_history_names_the_saved_coordinators_separately_from_recipient_and_receiver(self):
        from test_plain_pages import visible

        earlier = self.person("Invented Earlier Coordinator")
        later = self.person("Invented Later Coordinator")
        receiver = self.person("Invented Receiver")
        self.api.answers["/v1/drive/project-movements"] = {
            "outcome": "done",
            "result": {
                "movements": [
                    self.movement(2, direction="IN", person=receiver, coordinators=[later]),
                    self.movement(1, on="2026-11-20", coordinators=[earlier, later]),
                ]
            },
        }
        response = self.web.get(self.url)
        self.assertEqual(response.status_code, 200)
        text = visible(response.get_data(as_text=True))
        self.assertIn("25 Nov 2026 · IN", text)
        self.assertIn("Receiver: Invented Receiver", text)
        self.assertIn("Coordinator at the time: Invented Later Coordinator", text)
        self.assertIn("20 Nov 2026 · OUT", text)
        self.assertIn("Recipient: Invented Courier", text)
        self.assertIn(
            "Coordinator at the time: Invented Earlier Coordinator, Invented Later Coordinator",
            text,
        )
        self.assertIn("Synthetic history drive", text)
        self.assertLess(text.index("25 Nov 2026"), text.index("20 Nov 2026"))
        for identity in (earlier, later, receiver, self.project, self.drive):
            self.assertNotIn(identity, text)

    def test_only_movements_waiting_for_review_are_marked(self):
        self.api.answers["/v1/drive/project-movements"] = {
            "outcome": "done",
            "result": {
                "movements": [
                    self.movement(2, to_review=True),
                    self.movement(1, on="2026-11-20"),
                ]
            },
        }
        html = self.text(self.url)
        rows = re.findall(r'<li class="card"[^>]*data-movement="[^"]+">(.*?)</li>', html, re.DOTALL)
        self.assertEqual(len(rows), 2)
        self.assertIn('class="chip chip--review">To review</span>', rows[0])
        self.assertNotIn("To review", rows[1])

    def test_missing_people_show_unknown_without_printing_their_ids(self):
        from test_plain_pages import visible

        missing = "t6n_" + "0" * 32
        self.api.answers["/v1/drive/project-movements"] = {
            "outcome": "done",
            "result": {
                "movements": [
                    self.movement(2, direction="IN", person=missing, coordinators=[missing]),
                    self.movement(1, on=None, person=None),
                ]
            },
        }
        response = self.web.get(self.url)
        self.assertEqual(response.status_code, 200)
        text = visible(response.get_data(as_text=True))
        # An ID with no person behind it is a dash; no person at all is "Unknown".
        self.assertIn("Receiver: —", text)
        self.assertIn("Recipient: Unknown", text)
        self.assertEqual(text.count("Coordinator at the time: —"), 1)
        self.assertEqual(text.count("Coordinator at the time: Unknown"), 1)
        self.assertIn("Undated · OUT", text)
        self.assertNotIn(missing, text)

    def test_captured_history_keeps_the_coordinator_after_the_project_changes(self):
        earlier = self.person("Invented Earlier Coordinator")
        later = self.person("Invented Later Coordinator")
        earlier_page = self.api.read("person_get", PersonGetInput, person_id=earlier)["person"][
            "page_id"
        ]
        later_page = self.api.read("person_get", PersonGetInput, person_id=later)["person"][
            "page_id"
        ]
        page = self.api.notion.add_page(
            "projects",
            {
                "Name": title("Synthetic snapshot project"),
                "T6 Post Coordinator": relation(earlier_page),
            },
        )
        registered = self.api.registry.register(
            actor="setup", idempotency_key="snapshot-project", notion_page_id=page["id"]
        )
        assert isinstance(registered, Registered)
        project = registered.project.id
        drive = self.api.add_drive(label="Synthetic snapshot drive", serial="SYN-SNAPSHOT")
        self.api.assign(drive, project, "master", "master")
        self.api.capture("OUT\nSYN-SNAPSHOT\nR: Invented Courier", day="2026-11-20")
        self.api.notion.update_page(page["id"], {"T6 Post Coordinator": relation(later_page)})
        self.api.capture("IN\nSYN-SNAPSHOT", message=2, day="2026-11-25")
        html = self.text("/projects/view?" + urlencode({"project": project}))
        rows = re.findall(r'<li class="card"[^>]*data-movement="[^"]+">(.*?)</li>', html, re.DOTALL)
        self.assertEqual(len(rows), 2)
        self.assertIn("25 Nov 2026 · IN", rows[0])
        self.assertIn("Coordinator at the time: Invented Later Coordinator", rows[0])
        self.assertNotIn("Invented Earlier Coordinator", rows[0])
        self.assertIn("20 Nov 2026 · OUT", rows[1])
        self.assertIn("Coordinator at the time: Invented Earlier Coordinator", rows[1])
        self.assertNotIn("Invented Later Coordinator", rows[1])

    def test_history_shows_only_the_effective_move_and_links_to_its_earlier_entry(self):
        self.api.capture("OUT\nSYN-HISTORY\nR: Invented Courier")
        original = self.api.read(
            "drive_project_movements", DriveProjectMovementsInput, project=self.project
        )["movements"][0]["id"]
        self.api.write(
            "movement_correct",
            MovementCorrectInput,
            movement=original,
            person="Invented Replacement",
        )
        html = self.text(self.url)
        self.assertNotIn(f'data-movement="{original}"', html)
        self.assertIn("Recipient: Invented Replacement", html)
        self.assertNotIn("Invented Courier", html)
        self.assertIn(f'href="/movements/{original}">Correction of the earlier entry</a>', html)


class ProjectSearchTests(DriveAppCase):
    """Search, filters and sorts of the Projects page, from the API's counts."""

    def names(self, query: str = "") -> list[str]:
        """The Projects shown, in order, as the page prints them."""
        html = self.text("/projects" + query)
        return re.findall(r'<tr data-project="[^"]*">\s*<th scope="row"><a [^>]*>([^<]*)</a>', html)

    def sorted_column(self, query: str) -> tuple[str, str]:
        """The one column header that says it is sorted, and the way."""
        html = self.text("/projects" + query)
        found = re.findall(
            r'<th [^>]*aria-sort="(ascending|descending)"[^>]*>(.*?)</th>', html, re.DOTALL
        )
        self.assertEqual(len(found), 1, found)
        return re.sub(r"<[^>]+>|[▲▼↑↓]", "", found[0][1]).strip(), found[0][0]

    def build(self) -> None:
        load_projects(self)  # violet: 2 drives, 1 out; text project: 1 drive, name only
        alpha = self.api.project("Synthetic alpha")
        for number in range(3):
            drive = self.api.add_drive(label=f"Alpha {number}", serial=f"SYN-ALPHA-{number}")
            self.api.assign(drive, alpha, f"A{number}", "backup")

    def test_search_finds_a_project_by_part_of_its_name_in_any_case(self):
        self.build()
        self.assertEqual(self.names("?q=ALPH"), ["Synthetic alpha"])
        self.assertEqual(self.names("?q=text"), ["Synthetic text project"])
        self.assertEqual(self.names("?q=nothing-like-this"), [])
        self.assertIn("No Projects match", self.text("/projects?q=nothing-like-this"))
        self.assertEqual(len(self.names("?q=synthetic")), 3)

    def test_search_finds_a_project_by_its_code(self):
        from t6.integrations.notion.testing import title

        page = self.api.notion.add_page("projects", {"Name": title("Synthetic coded")})
        self.api.registry.register(
            actor="setup", idempotency_key="coded", notion_page_id=page["id"], code="ZQX-77"
        )
        drive = self.api.add_drive(label="Coded drive", serial="SYN-CODED")
        from t6.verbs import ProjectListInput

        registered = self.api.read("project_list", ProjectListInput)["projects"]
        project = next(p["t6_id"] for p in registered if p["name"] == "Synthetic coded")
        self.api.assign(drive, project, "C1", "backup")
        self.assertEqual(self.names("?q=zqx"), ["Synthetic coded"])
        self.assertEqual(self.names("?q=Synthetic+coded"), ["Synthetic coded"])

    def test_filters_narrow_the_list_and_combine(self):
        self.build()
        self.assertEqual(self.names("?out=1"), ["Synthetic violet"])
        self.assertEqual(self.names("?kind=registered"), ["Synthetic alpha"])
        self.assertEqual(
            sorted(self.names("?kind=name_only")),
            ["Synthetic text project", "Synthetic violet"],
        )
        self.assertEqual(self.names("?kind=name_only&out=1"), ["Synthetic violet"])
        self.assertEqual(self.names("?kind=registered&out=1"), [])
        self.assertEqual(self.names("?kind=name_only&q=text"), ["Synthetic text project"])

    def test_sorts_order_the_list_as_named(self):
        self.build()
        self.assertEqual(self.names(), self.names("?sort=latest"))
        self.assertEqual(
            self.names("?sort=az"),
            ["Synthetic alpha", "Synthetic text project", "Synthetic violet"],
        )
        self.assertEqual(
            self.names("?sort=total"),
            ["Synthetic alpha", "Synthetic violet", "Synthetic text project"],
        )
        self.assertEqual(self.names("?sort=out")[0], "Synthetic violet")

    def test_latest_movement_is_the_default_sort_newest_first_with_no_movement_last(self):
        self.build()
        # Alpha goes out on a recording post: a movement on 2026-11-20, newer than violet's 2026-11-03.
        self.api.capture("OUT\nSYN-ALPHA-0\nR: Invented Courier", day="2026-11-20")
        self.assertEqual(
            self.names(""), ["Synthetic alpha", "Synthetic violet", "Synthetic text project"]
        )
        self.assertEqual(self.names(""), self.names("?sort=latest"))
        self.assertEqual(self.sorted_column(""), ("Last movement", "descending"))

    def test_the_other_sorts_still_work_beside_the_default(self):
        self.build()
        self.assertEqual(
            self.names("?sort=az"),
            ["Synthetic alpha", "Synthetic text project", "Synthetic violet"],
        )

    def test_an_unknown_sort_or_filter_value_is_ignored_and_the_form_keeps_what_was_typed(self):
        self.build()
        self.assertEqual(len(self.names("?sort=bogus&kind=bogus")), 3)
        page = self.text("/projects?q=alph&out=1&kind=registered&sort=total")
        for kept in ('value="alph"', 'name="out" value="1" checked', 'name="sort" value="total"'):
            self.assertIn(kept, page)
        self.assertEqual(self.sorted_column(""), ("Last movement", "descending"))

    # Projects as a dense table: columns, sortable headers, one filter row, all in the address.

    def test_the_table_has_the_five_columns_with_numbers_right_aligned(self):
        self.build()
        html = self.text("/projects")
        head = re.search(r"<thead>.*?</thead>", html, re.DOTALL)
        assert head is not None
        names = [
            re.sub(r"<[^>]+>|[▲▼↑↓]", "", h).strip()
            for h in re.findall(r"<th[^>]*>.*?</th>", head.group(0))
        ]
        self.assertEqual(names, ["Project", "Total", "In house", "Out", "Last movement"])
        row = re.search(r'<tr data-project="[^"]*">.*?Synthetic violet.*?</tr>', html, re.DOTALL)
        assert row is not None
        self.assertEqual(len(re.findall(r'<td class="num"', row.group(0))), 3)
        self.assertIn("3 Nov 2026", row.group(0))
        self.assertIn('title="Tuesday 3 November 2026"', row.group(0))
        self.assertRegex(row.group(0), r'<td class="num" data-count="total">2</td>')
        self.assertRegex(row.group(0), r'<td class="num" data-count="released">1</td>')
        self.assertEqual(html.count("Unknown"), 0)

    def test_a_project_with_no_movement_shows_a_dash_and_a_name_only_project_a_mark(self):
        self.build()
        html = self.text("/projects")
        alpha = re.search(
            r'<tr data-project="[^"]*">\s*<th[^>]*><a [^>]*>Synthetic alpha.*?</tr>',
            html,
            re.DOTALL,
        )
        assert alpha is not None
        self.assertIn("—", alpha.group(0))
        self.assertNotIn("not linked", alpha.group(0))
        text = re.search(
            r'<tr data-project="[^"]*">\s*<th[^>]*><a [^>]*>Synthetic text project.*?</tr>',
            html,
            re.DOTALL,
        )
        assert text is not None
        self.assertIn('class="unlinked"', text.group(0))

    def test_header_links_sort_by_each_column_and_flip_the_direction(self):
        self.build()
        self.assertEqual(self.sorted_column("?sort=name&dir=asc"), ("Project", "ascending"))
        self.assertEqual(
            self.names("?sort=name&dir=desc"),
            ["Synthetic violet", "Synthetic text project", "Synthetic alpha"],
        )
        self.assertEqual(
            self.names("?sort=total&dir=asc"),
            ["Synthetic text project", "Synthetic violet", "Synthetic alpha"],
        )
        self.assertEqual(self.names("?sort=out&dir=desc")[0], "Synthetic violet")
        self.assertEqual(self.names("?sort=in_house&dir=asc")[0], "Synthetic alpha")
        self.assertEqual(self.names("?sort=in_house&dir=desc")[-1], "Synthetic alpha")
        self.assertEqual(self.sorted_column("?sort=in_house"), ("In house", "descending"))
        html = self.text("/projects?sort=total&dir=desc&q=synth&kind=registered&out=1")
        flip = "/projects?sort=total&amp;dir=asc&amp;q=synth&amp;kind=registered&amp;out=1"
        self.assertIn(f'href="{flip}"', html)
        self.assertRegex(html, r'href="/projects\?sort=name&amp;dir=asc&amp;q=synth')

    def test_a_project_with_no_movement_stays_last_in_either_direction(self):
        self.build()  # Synthetic alpha has Drives but no movement
        self.assertEqual(self.names("?sort=latest&dir=desc")[-1], "Synthetic alpha")
        self.assertEqual(self.names("?sort=latest&dir=asc")[-1], "Synthetic alpha")
        self.assertEqual(self.names("?sort=latest&dir=asc")[0], "Synthetic text project")

    def test_search_kind_and_has_drives_out_sit_in_one_filter_row_and_stay_in_the_address(self):
        self.build()
        html = self.text("/projects?q=synth&kind=registered&out=1&sort=out&dir=asc")
        form = re.search(r'<form class="filters[^"]*"[^>]*>(.*?)</form>', html, re.DOTALL)
        assert form is not None
        for kept in (
            'name="q"',
            'name="kind"',
            'name="out"',
            'name="sort" value="out"',
            'name="dir" value="asc"',
        ):
            self.assertIn(kept, form.group(1))
        self.assertNotIn('<select id="p-sort"', html)
