"""The Log: Movements and Shipments tabs as dense tables, and the Projects table (#77)."""

import re
from urllib.parse import urlencode

from support import PHOTO, DriveAppCase
from t6.verbs import MovementListInput
from test_projects import load_projects


def rows(html: str, attr: str = "data-movement") -> list[str]:
    return re.findall(rf"<tr[^>]*{attr}=.*?</tr>", html, re.DOTALL)


class LogCase(DriveAppCase):
    def released(self) -> tuple[str, str]:
        drive = self.api.add_drive(label="Synthetic master", serial="SYN-M")
        self.api.capture("OUT\nSYN-M\nR: Invented Courier")
        found = self.api.read("movement_list", MovementListInput, drive=drive)["movements"]
        return drive, found[0]["id"]


class LogTabTests(LogCase):
    def test_the_log_opens_on_movements_with_two_tabs_and_the_two_actions(self):
        html = self.text("/log")
        self.assertIn('<a href="/log?tab=movements" aria-current="page">Movements</a>', html)
        self.assertIn('<a href="/log?tab=shipments">Shipments</a>', html)
        self.assertIn('class="btn btn--primary" href="/shipments/new">Release drives</a>', html)
        self.assertRegex(html, r'<a class="btn" href="/custody/receive">Record custody</a>')
        self.assertEqual(html.count('aria-current="page">'), 2)  # the Log in the nav, the tab

    def test_the_shipments_tab_shows_the_tab_and_keeps_both_actions_visible(self):
        html = self.text("/log?tab=shipments")
        self.assertIn('<a href="/log?tab=shipments" aria-current="page">Shipments</a>', html)
        self.assertIn(">Release drives</a>", html)
        self.assertIn(">Record custody</a>", html)
        # the movement filters belong to the other tab (the header's Drive search is not one)
        self.assertNotIn('name="q"', html.split("</header>", 1)[1])
        self.assertIn(
            '<a href="/log?tab=movements" aria-current="page">', self.text("/log?tab=bogus")
        )

    def test_the_old_movements_and_shipments_addresses_redirect_and_keep_filters(self):
        for old, new in (
            ("/movements", "/log?tab=movements"),
            ("/movements?drive=SYN-M&q=a+b", "/log?tab=movements&drive=SYN-M&q=a+b"),
            ("/shipments", "/log?tab=shipments"),
        ):
            with self.subTest(old=old):
                response = self.web.get(old)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers["Location"], new)
        self.assertEqual(self.web.get("/movements/t6m_unknown").status_code, 404)


class MovementTableTests(LogCase):
    def test_a_movement_is_one_row_with_date_direction_drive_person_project_and_place(self):
        load_projects(self)
        html = self.text("/log")
        head = re.search(r"<thead>.*?</thead>", html, re.DOTALL)
        assert head is not None
        names = re.findall(r"<th[^>]*>(.*?)</th>", head.group(0))
        self.assertEqual(
            [re.sub(r"<[^>]+>", "", n).strip() for n in names],
            [
                "",
                "Date",
                "Direction",
                "Drive",
                "Person",
                "Project",
                "Place",
                "Photo",
                "Actions",
            ],  # "" is the selection column,
        )
        body = rows(html)
        self.assertEqual(len(body), 3)
        newest = body[0]
        self.assertIn("3 Nov 2026", newest)
        self.assertIn('title="Tuesday 3 November 2026"', newest)
        self.assertIn("↙ IN", newest)
        self.assertIn("Synthetic missing", newest)
        self.assertIn("Unmatched", newest)
        self.assertIn("Synthetic violet", newest)
        oldest = body[2]
        self.assertIn("1 Nov 2026", oldest)
        self.assertIn("↗ OUT", oldest)
        self.assertIn('href="/drive/', oldest)

    def test_direction_badges_are_coloured_by_direction(self):
        load_projects(self)
        html = self.text("/log")
        self.assertEqual(html.count('class="dir dir--out"'), 1)
        self.assertEqual(html.count('class="dir dir--in"'), 2)

    def test_a_project_name_is_shown_without_the_unresolved_prefix(self):
        from present import MISSING  # noqa: F401  (the shared dash is the only other marker)

        load_projects(self)
        self.assertNotIn("Unresolved", self.text("/log"))

    def test_the_row_menu_is_plain_links_that_work_without_javascript(self):
        drive, movement = self.released()
        html = self.text(f"/log?drive={drive}")
        row = rows(html)[0]
        menu = re.search(r'<details class="row-menu">(.*?)</details>', row, re.DOTALL)
        assert menu is not None
        self.assertIn(
            f'<a href="/movements/{movement}/correct">Correct this entry</a>', menu.group(1)
        )
        self.assertIn(f'<a href="/movements/{movement}">Photo</a>', menu.group(1))
        self.assertIn("<summary", menu.group(1))
        self.assertEqual(self.web.get(f"/movements/{movement}/correct").status_code, 200)

    def test_a_posted_photo_shows_a_mark_that_opens_it_and_no_photo_shows_none(self):
        drive, _movement = self.released()
        capture = self.api.read("movement_list", MovementListInput, drive=drive)["movements"][0][
            "capture"
        ]
        row = rows(self.text(f"/log?drive={drive}"))[0]
        self.assertIn(f'class="photo-mark" href="/captures/{capture}/photo"', row)
        self.assertEqual(self.web.get(f"/captures/{capture}/photo").data, PHOTO)
        load_projects(self)
        self.assertNotIn("photo-mark", rows(self.text("/log?project=Synthetic+text+project"))[0])

    def test_filters_combine_and_every_filter_stays_in_the_address_and_the_form(self):
        load_projects(self)
        query = {
            "project": "Synthetic violet",
            "person": "Courier",
            "q": "older",
            "start": "2026-11-01",
            "end": "2026-11-01",
            "drive": "SYN-MASTER",
        }
        html = self.text("/log?" + urlencode(query))
        self.assertEqual(len(rows(html)), 1)
        for name, value in query.items():
            if name == "project":
                self.assertRegex(html, r'<option value="Synthetic violet"[^>]* selected')
            else:
                self.assertIn(f'name="{name}"', html)
                self.assertRegex(html, rf'name="{name}"[^>]*value="{value}"')
        self.assertIn('action="/log"', html)
        self.assertIn('name="tab" value="movements"', html)
        self.assertEqual(len(rows(self.text("/log?project=Synthetic+violet"))), 2)
        self.assertIn("No movements", self.text("/log?q=absent"))
        for typed in ("Synthetic master", "syn-master", "SYN-MAS"):
            with self.subTest(drive=typed):
                self.assertEqual(len(rows(self.text("/log?" + urlencode({"drive": typed})))), 1)
        self.assertIn("No movements", self.text("/log?drive=nothing-like-this"))

    def test_the_project_select_lists_registered_and_name_only_projects(self):
        load_projects(self)
        html = self.text("/log")
        select = re.search(r'<select id="f-project".*?</select>', html, re.DOTALL)
        assert select is not None
        self.assertIn("Synthetic violet", select.group(0))
        self.assertIn("Synthetic text project", select.group(0))

    def test_a_corrected_entry_keeps_its_chip_and_the_link_to_the_correction(self):
        drive, movement = self.released()
        response = self.submit(
            f"/movements/{movement}/correct", direction="IN", person="Invented Clerk"
        )
        self.assertEqual(response.status_code, 303)
        row = rows(self.text(f"/log?drive={drive}"))
        self.assertEqual(len(row), 2)
        self.assertEqual(sum("Corrected" in r for r in row), 1)
        self.assertEqual(sum("Correction of" in r for r in row), 1)
        self.assertEqual(sum("Correct this entry" in r for r in row), 1)
