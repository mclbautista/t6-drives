"""Real Chromium against a loopback HTTP server and the test API."""

import json
import logging
import os
import re
import threading
import unittest

from playwright.sync_api import expect, sync_playwright
from support import DriveAppCase
from t6.verbs import MovementListInput
from werkzeug.serving import WSGIRequestHandler, make_server

FIRST_SCAN = [
    {"path": "Show A", "kind": "dir"},
    {"path": "Show A/clip1.mov", "kind": "file", "size_bytes": 100},
    {"path": "Show A/clip2.mov", "kind": "file", "size_bytes": 200},
    {"path": "notes.txt", "kind": "file", "size_bytes": 5},
]
SECOND_SCAN = [
    {"path": "Show A", "kind": "dir"},
    {"path": "Show A/clip1.mov", "kind": "file", "size_bytes": 100},
    {"path": "Show A/clip2.mov", "kind": "file", "size_bytes": 250},
    {"path": "Show A/clip3.mov", "kind": "file", "size_bytes": 300},
]


def box(locator):
    found = locator.bounding_box()
    assert found is not None
    return found


class QuietHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        pass


class BrowserTest(DriveAppCase):
    def setUp(self):
        super().setUp()
        # Bind an OS-selected port without changing the production authority guard: translate only this
        # test server's exact authority and same-origin Origin. HTTP tests cover the real Host guard.
        self.server = make_server("127.0.0.1", 0, self.app, request_handler=QuietHandler)
        authority = f"127.0.0.1:{self.server.server_port}"
        app = self.app

        def test_authority(environ, start_response):
            if environ.get("HTTP_HOST") == authority:
                environ["HTTP_HOST"] = "127.0.0.1:5000"
                if environ.get("HTTP_ORIGIN") == f"http://{authority}":
                    environ["HTTP_ORIGIN"] = "http://127.0.0.1:5000"
            return app(environ, start_response)

        self.server.app = test_authority
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.playwright = sync_playwright().start()
        self.addCleanup(self.playwright.stop)
        # CI installs Chromium with Playwright; a machine that has its own sets DRIVES_CHROMIUM.
        browser = self.playwright.chromium.launch(executable_path=os.environ.get("DRIVES_CHROMIUM"))
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 1280, "height": 900})
        self.errors: list[str] = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_projects_and_movements_at_phone_and_desktop_width(self):
        from test_projects import load_projects

        load_projects(self)
        for width in (375, 1280):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.page.goto(self.base + "/")
            self.page.get_by_role("link", name="Projects", exact=True).click()
            expect(self.page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
            for project in ("Synthetic violet", "Synthetic text project"):
                self.page.get_by_role("link", name=project, exact=True).click()
                expect(
                    self.page.get_by_text(
                        "SYN-TEXT" if project.endswith("project") else "SYN-MASTER", exact=True
                    )
                ).to_be_visible()
                self.assertLessEqual(
                    self.page.evaluate("document.documentElement.scrollWidth"), width
                )
                self.page.get_by_role("link", name="All Projects", exact=True).click()
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), width)
            self.page.get_by_role("link", name="Log", exact=True).click()
            if width < 641:
                self.page.get_by_text("Filters", exact=False).first.click()
            self.page.get_by_label("Person", exact=True).fill("Receiver")
            self.page.get_by_role("button", name="Filter", exact=True).click()
            expect(self.page.get_by_text("Synthetic missing", exact=True)).to_be_visible()
            expect(self.page.get_by_text("Unmatched", exact=True)).to_be_visible()
            expect(self.page.get_by_text("Synthetic master", exact=True)).to_have_count(0)
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), width)

    def test_the_four_tabs_stay_on_one_row_without_page_overflow_at_phone_and_desktop_width(self):
        drive = self.api.add_drive(label="Synthetic shell drive")
        self.api.waiting_capture("IN\nSynthetic waiting case")
        for width in (375, 1280):
            self.page.set_viewport_size({"width": width, "height": 900})
            for path in ("/", "/drives", "/projects", "/log", f"/drive/{drive}"):
                self.page.goto(self.base + path)
                tops = self.page.evaluate(
                    "[...document.querySelectorAll('nav[aria-label=Main] a')]"
                    ".map(a => Math.round(a.getBoundingClientRect().top))"
                )
                self.assertEqual(len(tops), 4, (width, path))
                self.assertEqual(len(set(tops)), 1, (width, path, tops))
                self.assertLessEqual(
                    self.page.evaluate("document.documentElement.scrollWidth"), width, (width, path)
                )

    def test_the_self_hosted_font_and_icon_load_without_overflow_at_phone_and_desktop_width(self):
        requested: list[str] = []
        self.page.on("request", lambda request: requested.append(request.url))
        for width in (375, 1280):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.page.goto(self.base + "/")
            self.page.evaluate("document.fonts.load('700 24px \"Maven Pro\"')")
            self.assertTrue(
                self.page.evaluate("document.fonts.check('700 24px \"Maven Pro\"')"),
                "Maven Pro Bold did not load",
            )
            self.assertEqual(
                self.page.evaluate("document.querySelector('link[rel=icon]').href"),
                self.base + "/static/img/t6-mark.png",
            )
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), width)
        self.assertIn(self.base + "/static/fonts/MavenPro-Bold.woff2", requested)
        self.assertEqual([u for u in requested if not u.startswith(self.base)], [])

    def test_a_movement_photo_is_added_and_drawn_at_phone_and_desktop_width(self):
        from unittest.mock import patch

        from support import PHOTO

        env = patch.dict(os.environ, {"T6_DRIVE_PHOTO_DIR": self.directory + "/photos"})
        env.start()
        self.addCleanup(env.stop)
        drive = self.api.add_drive(label="Synthetic photo drive", serial="SYN-PHOTO")
        self.api.capture("OUT\nSYN-PHOTO\nR: Invented Courier")
        movement = self.api.read("movement_list", MovementListInput, drive=drive)["movements"][0]
        path = self.directory + "/synthetic.png"
        with open(path, "wb") as file:
            file.write(PHOTO)
        for width in (375, 1280):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.page.goto(self.base + f"/log?drive={drive}")
            self.page.get_by_label("More for this entry").click()
            self.page.get_by_role("link", name="Photo", exact=True).click()
            self.page.get_by_label("Add a photo (optional)").set_input_files(path)
            self.page.get_by_role("button", name="Add photo", exact=True).click()
            expect(
                self.page.get_by_role("button", name="Replace photo", exact=True)
            ).to_be_visible()
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), width)
            self.page.goto(self.base + f"/log?drive={drive}")
            expect(self.page.locator(".photo-mark")).to_be_visible()
            self.page.goto(self.base + f"/movements/{movement['id']}")
            thumb = self.page.locator(f'img[src="/movements/{movement["id"]}/photo"]')
            expect(thumb).to_be_visible()
            self.page.wait_for_function(
                "document.querySelector('img[src$=\"/photo\"]').naturalWidth > 0", timeout=5000
            )
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), width)
            with patch.dict(os.environ, {"T6_DRIVE_CUSTODIAN_PERSON_ID": self.api.custodian}):
                self.page.goto(self.base + f"/movements/{movement['id']}")
                self.page.get_by_role("button", name="Delete photo", exact=True).click()
            expect(self.page.get_by_role("button", name="Add photo", exact=True)).to_be_visible()

    def test_the_log_row_menu_opens_with_a_click_and_closes_with_escape_or_a_click_outside(self):
        drive = self.api.add_drive(label="Synthetic menu drive", serial="SYN-MENU")
        self.api.capture("OUT\nSYN-MENU\nR: Invented Courier")
        self.page.goto(self.base + f"/log?drive={drive}")
        menu = self.page.get_by_label("More for this entry")
        correct = self.page.get_by_role("link", name="Correct this entry", exact=True)
        expect(correct).to_be_hidden()
        menu.click()
        expect(correct).to_be_visible()
        self.page.keyboard.press("Escape")
        expect(correct).to_be_hidden()
        menu.click()
        expect(correct).to_be_visible()
        self.page.get_by_role("heading", name="Log", exact=True).click()
        expect(correct).to_be_hidden()
        menu.click()
        correct.click()
        expect(self.page).to_have_url(re.compile(r"/movements/[^/]+/correct$"))

    def test_the_log_filters_fold_on_the_phone_and_stay_open_on_the_desktop(self):
        self.page.set_viewport_size({"width": 375, "height": 800})
        self.page.goto(self.base + "/log")
        expect(self.page.get_by_label("Project", exact=True)).to_be_hidden()
        self.page.get_by_text("Filters", exact=False).first.click()
        expect(self.page.get_by_label("Project", exact=True)).to_be_visible()
        expect(self.page.get_by_label("From date")).to_be_visible()
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.page.goto(self.base + "/log")
        expect(self.page.get_by_label("Project", exact=True)).to_be_visible()
        expect(self.page.get_by_role("button", name="Filters")).to_have_count(0)

    def test_a_projects_column_header_sorts_the_table_and_the_address_says_how(self):
        from test_projects import load_projects

        load_projects(self)
        self.page.goto(self.base + "/projects")
        names = self.page.locator("tbody th a")
        expect(names.first).to_have_text("Synthetic violet")
        self.page.get_by_role("link", name="Project", exact=True).click()
        expect(self.page).to_have_url(self.base + "/projects?sort=name&dir=asc")
        expect(names.first).to_have_text("Synthetic text project")
        self.page.get_by_role("link", name="Project", exact=True).click()
        expect(self.page).to_have_url(self.base + "/projects?sort=name&dir=desc")
        expect(names.first).to_have_text("Synthetic violet")
        expect(self.page.locator('th[aria-sort="descending"]')).to_have_count(1)

    def test_the_log_and_projects_pages_do_not_scroll_sideways_at_phone_and_desktop_width(self):
        from test_projects import load_projects

        load_projects(self)
        for width in (375, 1280):
            self.page.set_viewport_size({"width": width, "height": 900})
            for path in (
                "/log",
                "/log?tab=shipments",
                "/projects",
                "/projects/view?project=Synthetic%20violet",
            ):
                self.page.goto(self.base + path)
                self.assertLessEqual(
                    self.page.evaluate("document.documentElement.scrollWidth"), width, (width, path)
                )

    def test_search_and_new_drive_at_phone_and_desktop_width(self):
        drive = self.api.add_drive(
            label="Synthetic phone master " + "x" * 100,
            serial="SYN-PHONE-" + "9" * 80,
            office_location="Synthetic shelf " + "z" * 100,
        )
        for width in (375, 1280):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.page.goto(self.base + "/drives")
            expect(self.page.locator("main input:visible:not(.row-check)")).to_have_count(1)
            self.page.get_by_label("Search", exact=True).fill("phone master")
            self.page.get_by_role("button", name="Find", exact=True).click()
            expect(
                self.page.get_by_role(
                    "link", name="Synthetic phone master " + "x" * 100, exact=True
                )
            ).to_be_visible()
            for path in ("/", "/drives", "/new", f"/drive/{drive}", f"/drive/{drive}/retire"):
                self.page.goto(self.base + path)
                self.assertLessEqual(
                    self.page.evaluate("document.documentElement.scrollWidth"), width, path
                )
            self.page.goto(self.base + "/new")
            self.page.get_by_label("Serial", exact=True).fill("SYN-PHONE-" + "9" * 80)
            self.page.get_by_role("button", name="Continue", exact=True).click()
            expect(self.page).to_have_url(self.base + "/drive/" + drive)

    def test_create_search_edit_promote_assign_and_record_custody(self):
        project = self.api.project("Synthetic show")
        page = self.page
        page.goto(self.base + "/drives")
        page.get_by_role("link", name="New Drive").click()
        page.get_by_role("button", name="Continue", exact=True).click()
        expect(page.get_by_label("Ownership", exact=True)).to_have_value("unknown")
        page.get_by_label("Label", exact=True).fill("synthetic browser drive")
        page.get_by_label("Serial to check", exact=True).fill("browser candidate")
        page.get_by_label("Needs review", exact=True).check()
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_text("Unknown ownership", exact=True)).to_be_visible()
        drive_id = page.url.rsplit("/", 1)[-1]
        self.assertRegex(drive_id, r"^t6d_[0-9a-f]{32}$")
        page.get_by_label("Main").get_by_role("link", name="Drives", exact=True).click()
        page.get_by_label("Search", exact=True).fill("browser candidate")
        page.get_by_role("button", name="Find", exact=True).click()
        expect(page.get_by_text("Serial to check: BROWSER CANDIDATE")).to_be_visible()
        page.get_by_label("Search", exact=True).fill("")
        page.goto(self.base + "/drives?serial=browser+candidate")  # the exact serial filter
        expect(page.get_by_role("link", name="synthetic browser drive", exact=True)).to_have_count(
            0
        )
        page.goto(f"{self.base}/drive/{drive_id}")
        page.get_by_role("link", name="Edit", exact=True).first.click()
        page.get_by_label("Label", exact=True).fill("synthetic corrected label")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(
            page.get_by_role("heading", name="synthetic corrected label", exact=True)
        ).to_be_visible()
        page.get_by_role("button", name="Confirm serial").click()
        expect(page.get_by_text("BROWSER CANDIDATE", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Confirm serial")).to_have_count(0)
        page.get_by_text("Add", exact=True).click()
        page.get_by_label("Project", exact=False).first.select_option(project)
        page.get_by_label("Project use label", exact=True).fill("synthetic master")
        page.get_by_label("Start date", exact=True).fill("2026-11-01")
        page.get_by_role("button", name="Add Project use", exact=True).click()
        expect(page.get_by_text("Project use started")).to_be_visible()
        page.get_by_label("End date", exact=True).first.fill("2026-11-05")
        page.get_by_role("button", name="End", exact=True).click()
        expect(page.get_by_text("Project use ended")).to_be_visible()
        page.goto(f"{self.base}/drive/{drive_id}/custody")
        for kind, status in (("received", "in custody"), ("retired", "retired")):
            page.get_by_label("Kind", exact=True).select_option(kind)
            page.get_by_label("Reason", exact=False).fill("synthetic lost")
            page.get_by_role("button", name="Record movement").click()
            expect(
                page.get_by_text("Custody status: " + status.capitalize(), exact=True)
            ).to_be_visible()
            if kind == "received":
                page.get_by_role("link", name="Retire…", exact=True).click()
        expect(page.locator("#history li")).to_have_count(4)
        page.get_by_label("Main").get_by_role("link", name="Drives", exact=True).click()
        page.get_by_role("link", name="Retired", exact=True).click()
        expect(page.get_by_text("synthetic corrected label", exact=False)).to_be_visible()

    def test_qr_label_scan_lookup_and_dated_catalog(self):
        page = self.page
        page.goto(self.base + "/new")
        page.get_by_role("button", name="Continue", exact=True).click()
        page.get_by_label("Label", exact=True).fill("Synthetic shelf drive")
        page.get_by_label("Office location", exact=True).fill("Office A / Shelf 1")
        expect(page.get_by_label("QR code", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_text("Office A / Shelf 1", exact=True).first).to_be_visible()
        drive_id = page.url.rsplit("/", 1)[-1]
        page.get_by_label("More actions").click()
        page.get_by_role("button", name="Add QR", exact=True).click()
        expect(page.locator(".qr-picture svg")).to_be_visible()
        page.goto(self.base + "/qr/" + drive_id)  # what scanning the printed label opens
        self.assertTrue(page.url.endswith("/drive/" + drive_id))
        page.goto(self.base + "/drives")
        page.get_by_label("Place", exact=True).select_option("SHELF")
        page.get_by_role("button", name="Find", exact=True).click()
        expect(page.get_by_role("link", name="Synthetic shelf drive", exact=True)).to_be_visible()

        page.goto(f"{self.base}/drive/{drive_id}")
        page.get_by_label("More actions").click()
        page.get_by_role("link", name="Contents", exact=True).click()
        expect(page.get_by_text("No scans yet")).to_be_visible()
        for when, entries in (
            ("2026-03-01T09:00", FIRST_SCAN),
            ("2026-03-10T10:00", SECOND_SCAN),
        ):
            page.get_by_label("Scan date and time", exact=True).fill(when)
            page.get_by_label("Manifest file", exact=True).set_input_files(
                {
                    "name": "scan.json",
                    "mimeType": "application/json",
                    "buffer": json.dumps(entries).encode(),
                }
            )
            page.get_by_role("button", name="Save scan", exact=True).click()
        expect(page.locator("li[data-snapshot-id]")).to_have_count(2)
        page.locator("li[data-snapshot-id]").first.get_by_role("link", name="What changed").click()
        expect(
            page.get_by_role("heading", name="Changed by the scan of 2026-03-10")
        ).to_be_visible()
        expect(page.locator("tr.change--added")).to_have_count(1)
        expect(page.locator("tr.change--modified")).to_have_count(1)
        expect(page.locator("tr.change--removed")).to_have_count(1)
        page.get_by_label("Date", exact=True).fill("2026-03-05")
        page.get_by_role("button", name="Show contents", exact=True).click()
        expect(page.get_by_text("From the scan of 2026-03-01", exact=False)).to_be_visible()
        expect(page.get_by_role("cell", name="notes.txt", exact=True)).to_be_visible()
        expect(page.get_by_role("cell", name="Show A/clip3.mov", exact=True)).to_have_count(0)
        page.get_by_label("Date", exact=True).fill("2026-04-01")
        page.get_by_role("button", name="Show contents", exact=True).click()
        expect(page.get_by_role("cell", name="Show A/clip3.mov", exact=True)).to_be_visible()
        expect(page.get_by_role("cell", name="notes.txt", exact=True)).to_have_count(0)

    def test_release_shipment_manifest_and_print_button(self):
        project = self.api.project("Synthetic show")
        first = self.api.add_drive(label="synthetic first", serial="SYN-FIRST")
        self.api.add_drive(label="synthetic second")
        page = self.page
        page.goto(self.base + "/")
        page.goto(self.base + f"/shipments/new?drive={first}")
        expect(page.locator("[data-chips] li")).to_have_count(1)
        page.get_by_label("Recipient").fill("Invented Person")
        page.get_by_label("Project", exact=False).first.select_option(project)
        page.locator("[data-release]").click()
        expect(page.get_by_role("columnheader", name="Serial", exact=True)).to_be_visible()
        expect(page.get_by_role("cell", name="SYN-FIRST", exact=True)).to_be_visible()
        expect(page.locator("tr[data-drive-id]")).to_have_count(1)
        page.evaluate("window.print = () => { window.printed = true }")
        page.get_by_role("button", name="Print manifest", exact=True).click()
        self.assertTrue(page.evaluate("window.printed"))
        page.goto(self.base + "/shipments")
        expect(page.get_by_text("Invented Person", exact=False)).to_be_visible()
        page.get_by_label("Main").get_by_role("link", name="Drives", exact=True).click()
        page.get_by_role("link", name="Released", exact=True).click()
        expect(page.get_by_role("link", name="synthetic first", exact=True)).to_be_visible()

    def test_the_drive_page_menu_disclosures_and_retire_flow_at_phone_and_desktop_width(self):
        project = self.api.project("Synthetic page project")
        drive = self.api.add_drive(
            label="Synthetic page master " + "x" * 80, serial="SYN-PAGE-" + "7" * 60
        )
        self.api.receive(drive, project, on="2026-11-02")
        page = self.page
        for width in (375, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(self.base + f"/drive/{drive}")
            expect(page.get_by_role("link", name="Release", exact=True)).to_be_visible()
            page.get_by_label("More actions").click()
            for name in ("Contents", "Recycle", "Movements"):
                expect(page.get_by_role("link", name=name, exact=True)).to_be_visible()
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            page.keyboard.press("Escape")
            expect(page.get_by_role("link", name="Contents", exact=True)).not_to_be_visible()
            page.get_by_text("Change place or ownership").click()
            page.get_by_text("Add", exact=True).click()
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
        page.get_by_role("link", name="Retire…", exact=True).click()
        expect(page.get_by_role("heading", name="Retire Drive", exact=True)).to_be_visible()

    def new_context(self, **options):
        browser = self.page.context.browser
        assert browser is not None
        return browser.new_context(**options)

    def release_drives(self):
        self.project = self.api.project("Synthetic show")
        self.other = self.api.project("Synthetic other show")
        self.first = self.api.add_drive(label="synthetic first", serial="SYN-FIRST")
        self.second = self.api.add_drive(
            label="synthetic second", serial="SYN-SECOND", qr_code="QR-2"
        )
        self.third = self.api.add_drive(label="synthetic third", serial="SYN-THIRD")

    def paste(self, text):
        self.page.locator("[data-scan-input]").evaluate(
            """(box, text) => {
                const data = new DataTransfer(); data.setData("text", text);
                box.dispatchEvent(new ClipboardEvent("paste", {clipboardData: data, bubbles: true, cancelable: true}));
            }""",
            text,
        )

    def test_release_drives_scans_pastes_and_removes_chips_and_reports_unknown_codes(self):
        self.release_drives()
        page = self.page
        page.goto(self.base + "/shipments/new")
        box = page.get_by_label("Scan or type a serial, label or QR code")
        box.fill("syn-first")
        box.press("Enter")
        expect(page.locator("[data-chips] li")).to_have_count(1)
        expect(page.locator("[data-chips]")).to_contain_text("synthetic first")
        box.fill("NOPE-1")
        page.get_by_role("button", name="Add", exact=True).click()
        expect(page.get_by_text("NOPE-1: no drive with this serial")).to_be_visible()
        expect(page.locator("[data-chips] li")).to_have_count(1)  # nothing was lost
        page.get_by_role("button", name="Dismiss").click()
        expect(page.get_by_text("NOPE-1: no drive with this serial")).to_have_count(0)
        self.paste("SYN-SECOND\nSYN-FIRST\nQR-2\nSYN-THIRD\nBAD-2\n")
        expect(page.locator("[data-chips] li")).to_have_count(3)
        expect(page.get_by_text("BAD-2: no drive with this serial")).to_be_visible()
        page.get_by_role("button", name="Remove synthetic second").click()
        expect(page.locator("[data-chips] li")).to_have_count(2)
        page.get_by_label("Recipient").fill("Invented Person")
        page.get_by_label("Project", exact=False).first.select_option(self.project)
        page.locator("[data-release]").click()
        expect(page.locator("tr[data-drive-id]")).to_have_count(2)
        self.assertEqual(self.api.drive(self.second)["events"], [])

    def test_a_shared_label_adds_nothing_and_the_button_and_add_stay_on_one_line(self):
        self.release_drives()
        self.api.add_drive(label="synthetic first", serial="SYN-TWIN")
        page = self.page
        for width in (375, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(self.base + "/shipments/new")
            expect(page.locator("[data-release]")).to_have_text("Release drives")
            add = page.get_by_role("button", name="Add", exact=True)
            self.assertLess(add.evaluate("b => b.getBoundingClientRect().height"), 48)
            box = page.get_by_label("Scan or type a serial, label or QR code")
            box.fill("synthetic first")
            box.press("Enter")
            expect(
                page.get_by_text("more than one drive has this label; scan the serial")
            ).to_be_visible()
            expect(page.locator("[data-chips] li")).to_have_count(0)
            box.fill("SYN-TWIN")
            box.press("Enter")
            box.fill("SYN-THIRD")
            box.press("Enter")
            expect(page.locator("[data-release]")).to_have_text("Release 2 drives")
            page.get_by_role("button", name="Remove synthetic third").click()
            expect(page.locator("[data-release]")).to_have_text("Release 1 drive")

    def test_a_code_left_in_the_box_is_added_when_releasing_and_an_unknown_one_stops_it(self):
        self.release_drives()
        page = self.page
        page.goto(self.base + "/shipments/new")
        page.get_by_label("Recipient").fill("Invented Person")
        box = page.get_by_label("Scan or type a serial, label or QR code")
        box.fill("NOPE-9")
        page.locator("[data-release]").click()
        expect(page.get_by_text("NOPE-9: no drive with this serial")).to_be_visible()
        self.assertEqual(page.url, self.base + "/shipments/new")
        box.fill("SYN-THIRD")
        page.locator("[data-release]").click()
        expect(page.locator("tr[data-drive-id]")).to_have_count(1)

    def test_pick_from_list_is_the_way_to_release_without_a_scanner(self):
        self.release_drives()
        page = self.page
        page.goto(self.base + "/shipments/new")
        expect(page.locator(f'input[name="drive_id"][value="{self.first}"]')).to_be_hidden()
        page.get_by_text("Pick from list", exact=True).click()
        page.locator(f'.checklist input[value="{self.first}"]').check()
        expect(page.locator("[data-chips] li")).to_have_count(1)
        page.locator(f'.checklist input[value="{self.first}"]').uncheck()
        expect(page.locator("[data-chips] li")).to_have_count(0)
        page.locator(f'.checklist input[value="{self.third}"]').check()
        page.get_by_label("Recipient").fill("Invented Person")
        page.locator("[data-release]").click()
        expect(page.locator("tr[data-drive-id]")).to_have_count(1)
        self.assertEqual(self.api.drive(self.third)["drive"]["status"], "released")

    def test_the_last_recipient_and_project_are_remembered_in_this_browser_only(self):
        self.release_drives()
        page = self.page
        page.goto(self.base + "/shipments/new")
        expect(page.get_by_label("Recipient")).to_have_value("")
        expect(page.locator("[data-last-used]:visible")).to_have_count(0)
        page.get_by_label("Recipient").fill("Invented Person")
        page.get_by_label("Project", exact=False).first.select_option(self.other)
        page.get_by_label("Scan or type a serial, label or QR code").fill("SYN-FIRST")
        page.locator("[data-release]").click()
        expect(page.locator("tr[data-drive-id]")).to_have_count(1)
        page.goto(self.base + "/shipments/new")
        expect(page.get_by_label("Recipient")).to_have_value("Invented Person")
        expect(page.get_by_label("Project", exact=False).first).to_have_value(self.other)
        expect(page.locator("[data-last-used]:visible")).to_have_count(2)
        expect(page.get_by_label("Date")).not_to_have_value("")
        page.goto(self.base + "/custody/receive")
        expect(page.get_by_label("Person (optional)")).to_have_value("Invented Person")
        # The server never depends on it: a browser without the memory sees an empty form.
        fresh = self.new_context().new_page()
        fresh.goto(self.base + "/shipments/new")
        expect(fresh.get_by_label("Recipient")).to_have_value("")

    def test_without_javascript_the_scan_box_posts_to_the_server_and_keeps_the_drives(self):
        self.release_drives()
        context = self.new_context(java_script_enabled=False)
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.base + "/shipments/new")
        box = page.get_by_label("Scan or type a serial, label or QR code")
        box.fill("SYN-FIRST")
        # The box takes several lines, so without JavaScript Enter starts a new line; Add sends them.
        page.get_by_role("button", name="Add", exact=True).click()
        expect(page.locator("[data-chips] li")).to_have_count(1)
        page.get_by_label("Scan or type a serial, label or QR code").fill("NOPE-1")
        page.get_by_role("button", name="Add", exact=True).click()
        expect(page.get_by_text("NOPE-1: no drive with this serial")).to_be_visible()
        expect(page.locator("[data-chips] li")).to_have_count(1)
        page.get_by_role("button", name="Remove synthetic first").click()
        expect(page.locator("[data-chips] li")).to_have_count(0)
        page.get_by_label("Scan or type a serial, label or QR code").fill("QR-2")
        page.get_by_role("button", name="Add", exact=True).click()
        page.get_by_label("Recipient").fill("Invented Person")
        page.locator("[data-release]").click()
        expect(page.locator("tr[data-drive-id]")).to_have_count(1)

    def test_record_custody_for_a_pile_of_drives_shows_each_result(self):
        self.release_drives()
        page = self.page
        page.goto(self.base + "/custody/receive")
        self.paste("SYN-FIRST\nSYN-SECOND\n")
        expect(page.locator("[data-chips] li")).to_have_count(2)
        page.get_by_label("Project", exact=False).first.select_option(self.project)
        page.get_by_role("button", name="Record custody", exact=True).click()
        expect(page.get_by_role("heading", name="Custody recorded")).to_be_visible()
        expect(page.locator("[data-results] li")).to_have_count(2)
        expect(page.get_by_text("Done", exact=True)).to_have_count(2)
        page.get_by_role("link", name="Record more").click()
        expect(page.get_by_role("heading", name="Record custody")).to_be_visible()
        page.locator("[data-scan-input]").fill("SYN-FIRST")
        page.locator("[data-scan-input]").press("Enter")
        expect(page.locator("[data-chips] li")).to_have_count(1)
        page.get_by_label("Project", exact=False).first.select_option(self.project)
        page.get_by_role("button", name="Record custody", exact=True).click()
        expect(page.get_by_text("Refused", exact=True)).to_have_count(1)
        expect(page.get_by_text("Cannot receive a Drive (in custody)")).to_be_visible()

    def test_release_and_receive_forms_do_not_scroll_sideways_at_phone_and_desktop_width(self):
        self.release_drives()
        long = self.api.add_drive(label="synthetic " + "long-label-" * 8, serial="SYN-" + "L" * 40)
        for width in (375, 1280):
            self.page.set_viewport_size({"width": width, "height": 900})
            for url in ("/shipments/new", "/custody/receive"):
                self.page.goto(self.base + url + f"?drive={long}&drive={self.first}")
                self.page.locator("[data-scan-input]").fill("NOPE-" + "9" * 40)
                self.page.get_by_role("button", name="Add", exact=True).click()
                self.page.get_by_text("Pick from list", exact=True).click()
                expect(self.page.locator("[data-chips] li")).to_have_count(2)
                self.assertEqual(
                    self.page.evaluate(
                        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
                    ),
                    0,
                    (width, url),
                )

    def test_today_corrections_and_place_at_phone_and_desktop_width(self):
        project = self.api.project("Synthetic exceptions project")
        drive = self.api.add_drive(
            label="Synthetic exception master " + "x" * 100, serial="SYN-EXC-" + "9" * 80
        )
        self.api.add_drive(label="Synthetic spare", serial="SYN-SPARE")
        self.api.capture("OUT\nSYN-EXC-" + "9" * 80 + "\nR: Invented Courier", message=1)
        self.api.waiting_capture("OUT\n" + "NOWHERE-" * 20 + "\nR: Invented Courier", message=2)
        movement = self.api.read("movement_list", MovementListInput)["movements"][0]["id"]
        for width in (375, 1280):
            page = self.page
            page.set_viewport_size({"width": width, "height": 900})
            for path in (
                "/",
                "/exceptions/report",
                f"/movements/{movement}/correct",
                f"/log?tab=movements&drive={drive}",
                f"/drive/{drive}",
            ):
                page.goto(self.base + path)
                self.assertLessEqual(
                    page.evaluate("document.documentElement.scrollWidth"), width, path
                )
            page.goto(self.base + "/")
            photo = page.locator("img.capture-photo")
            expect(photo).to_be_visible()
            page.wait_for_function(
                "document.querySelector('img.capture-photo').naturalWidth > 0", timeout=5000
            )
            self.assertEqual(photo.evaluate("e => e.getBoundingClientRect().width"), 48)
            page.get_by_role("button", name="Skip", exact=True).click()
            expect(page.get_by_role("status")).to_contain_text("Left waiting")
            expect(page.get_by_role("button", name="New drive", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="Not a drive", exact=True)).to_be_visible()
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
        page = self.page
        page.set_viewport_size({"width": 375, "height": 900})
        page.goto(self.base + "/")
        page.get_by_label("Project", exact=True).select_option(project)
        page.get_by_role("button", name="Set Project", exact=True).click()
        expect(page.locator('[data-item="project"]')).to_have_count(0)
        page.get_by_text("Other…", exact=True).click()
        page.get_by_label("Drive label or serial").fill("SYN-SPARE")
        page.get_by_role("button", name="Type it", exact=True).click()
        expect(page.get_by_role("status")).to_contain_text("Approved")
        expect(page.locator("[data-capture]")).to_have_count(0)
        page.goto(self.base + f"/drive/{drive}")
        page.get_by_text("Change place or ownership").click()
        page.get_by_label("Place", exact=True).select_option("SHELF")
        page.get_by_role("button", name="Save place and ownership").click()
        page.set_viewport_size({"width": 1280, "height": 900})  # the phone row keeps to two lines
        page.goto(self.base + "/?q=SYN-EXC")
        expect(page.get_by_text("T6 owned", exact=True)).to_be_visible()
        page.get_by_label("Place", exact=True).select_option("SHELF")
        page.get_by_role("button", name="Find", exact=True).click()
        expect(page).to_have_url(re.compile(r"office_location=SHELF"))
        expect(
            page.get_by_role("link", name="Synthetic exception master", exact=False)
        ).to_be_visible()

    def seed_table(self):
        project = self.api.project("Synthetic table project")
        alpha = self.api.add_drive(label="Synthetic alpha", serial="SYN-ALPHA")
        beta = self.api.add_drive(label="Synthetic beta", serial="SYN-BETA")
        self.api.receive(alpha, project, on="2026-11-02")
        self.api.assign(alpha, project, "Synthetic reel", "master")
        return alpha, beta

    def test_the_search_box_has_focus_and_typing_swaps_the_table_and_the_address(self):
        _, beta = self.seed_table()
        page = self.page
        page.goto(self.base + "/drives")
        search = page.get_by_label("Search", exact=True)
        expect(search).to_be_focused()
        page.evaluate("window.sameDocument = true")
        page.keyboard.type("alph")
        expect(page.get_by_role("link", name="Synthetic beta", exact=True)).to_have_count(0)
        expect(page.get_by_role("link", name="Synthetic alpha", exact=True)).to_be_visible()
        expect(page).to_have_url(self.base + "/drives?q=alph")
        self.assertTrue(page.evaluate("window.sameDocument"))
        search.fill("")
        expect(page.get_by_role("link", name="Synthetic beta", exact=True)).to_be_visible()
        self.assertTrue(page.evaluate("window.sameDocument"))
        # An exact serial typed or scanned opens that Drive.
        page.keyboard.type("syn-beta")
        expect(page).to_have_url(f"{self.base}/drive/{beta}")

    def test_clicking_a_serial_copies_it_and_says_so(self):
        self.seed_table()
        self.page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        self.page.goto(self.base + "/drives")
        self.page.get_by_role("button", name="SYN-ALPHA", exact=True).click()
        expect(self.page.get_by_text("Copied", exact=True)).to_be_visible()
        self.assertEqual(self.page.evaluate("navigator.clipboard.readText()"), "SYN-ALPHA")
        expect(self.page.locator(".copied").first).to_have_text("")

    def test_the_row_height_toggle_is_remembered(self):
        self.seed_table()
        page = self.page
        page.goto(self.base + "/drives")
        row = page.locator(".drives-table tbody tr").first
        compact = page.get_by_role("button", name="Compact", exact=True)
        comfortable = page.get_by_role("button", name="Comfortable", exact=True)
        expect(comfortable).to_have_attribute("aria-pressed", "true")
        self.assertAlmostEqual(box(row)["height"], 44, delta=1)
        compact.click()
        self.assertAlmostEqual(box(row)["height"], 36, delta=1)
        self.assertEqual(page.evaluate("localStorage.getItem('drives.density')"), "compact")
        page.reload()
        expect(compact).to_have_attribute("aria-pressed", "true")
        self.assertAlmostEqual(box(row)["height"], 36, delta=1)
        comfortable.click()
        page.reload()
        self.assertAlmostEqual(box(row)["height"], 44, delta=1)

    def test_the_drives_table_fits_at_phone_and_desktop_width(self):
        self.seed_table()
        self.api.add_drive(label="Synthetic long " + "x" * 120, serial="SYN-LONG-" + "9" * 80)
        page = self.page
        for width in (375, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(self.base + "/drives")
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
        page.set_viewport_size({"width": 375, "height": 900})
        page.goto(self.base + "/drives")
        row = page.locator(".drives-table tbody tr").filter(has_text="Synthetic alpha")
        label = box(row.get_by_role("link", name="Synthetic alpha", exact=True))
        pill = box(row.locator(".pill"))
        since = box(row.locator(".c-since"))
        project = box(row.locator(".c-project"))
        self.assertLess(abs(label["y"] - pill["y"]), 12)
        self.assertGreater(since["y"], label["y"] + label["height"] - 1)
        self.assertLess(abs(since["y"] - project["y"]), 12)
        self.assertLess(box(row)["height"], 90)

    def keys(self, text, gap_ms, enter=True):
        """Dispatch `text` to the page one key at a time, `gap_ms` apart, then Enter."""
        self.page.evaluate(
            """async ([text, gap, enter]) => {
              const wait = ms => new Promise(r => setTimeout(r, ms));
              const send = key => document.body.dispatchEvent(
                new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
              for (const ch of text) { send(ch); if (gap) await wait(gap); }
              if (enter) send("Enter");
            }""",
            [text, gap_ms, enter],
        )

    def test_command_bar_opens_with_ctrl_or_cmd_k_and_closes_with_escape(self):
        self.seed_table()
        page = self.page
        page.goto(self.base + "/projects")
        self.assertEqual(page.get_by_role("dialog").count(), 0)
        page.keyboard.press("Control+k")
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("combobox")).to_be_focused()
        for action in ("Release drives", "Record custody", "New drive", "Reload from sheet"):
            expect(dialog.get_by_role("option", name=action)).to_be_visible()
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        page.keyboard.press("Meta+k")
        expect(page.get_by_role("dialog")).to_be_visible()

    def test_command_bar_filters_drives_projects_and_actions_in_groups(self):
        self.seed_table()
        page = self.page
        page.goto(self.base + "/log")
        page.keyboard.press("Control+k")
        dialog = page.get_by_role("dialog")
        dialog.get_by_role("combobox").fill("synth")
        expect(dialog.get_by_role("option", name="Synthetic alpha")).to_be_visible()
        expect(dialog.get_by_role("option", name="Synthetic table project")).to_be_visible()
        expect(dialog.get_by_role("option", name="Release drives")).to_have_count(0)
        for group in ("Drives", "Projects"):
            expect(dialog.get_by_role("group", name=group)).to_be_visible()
        dialog.get_by_role("combobox").fill("release")
        expect(dialog.get_by_role("group", name="Actions")).to_be_visible()
        expect(dialog.get_by_role("option", name="Release drives")).to_be_visible()
        expect(dialog.get_by_role("option", name="Synthetic alpha")).to_have_count(0)
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 1280)

    def test_command_bar_arrows_and_enter_open_the_chosen_result(self):
        _, beta = self.seed_table()
        page = self.page
        page.goto(self.base + "/projects")
        page.keyboard.press("Control+k")
        dialog = page.get_by_role("dialog")
        dialog.get_by_role("combobox").fill("synthetic")
        first = dialog.get_by_role("option").first
        expect(first).to_have_attribute("aria-selected", "true")
        expect(dialog.get_by_role("option", name="Synthetic beta")).to_be_visible()
        page.keyboard.press("ArrowDown")
        expect(first).to_have_attribute("aria-selected", "false")
        expect(dialog.get_by_role("option", name="Synthetic beta")).to_have_attribute(
            "aria-selected", "true"
        )
        page.keyboard.press("ArrowUp")
        expect(first).to_have_attribute("aria-selected", "true")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        expect(page).to_have_url(f"{self.base}/drive/{beta}")
        page.keyboard.press("Control+k")
        page.get_by_role("dialog").get_by_role("combobox").fill("record cust")
        page.keyboard.press("Enter")
        expect(page).to_have_url(self.base + "/custody/receive")

    def test_command_bar_actions_reach_their_pages(self):
        self.seed_table()
        page = self.page
        for name, path in (
            ("Release drives", "/shipments/new"),
            ("New drive", "/new"),
            ("Reload from sheet", "/exceptions/reload"),
        ):
            page.goto(self.base + "/")
            page.keyboard.press("Control+k")
            page.get_by_role("dialog").get_by_role("option", name=name).click()
            expect(page).to_have_url(self.base + path)

    def test_a_fast_burst_ending_in_enter_opens_the_scanned_drive(self):
        alpha, beta = self.seed_table()
        page = self.page
        page.goto(self.base + "/projects")
        self.keys("SYN-BETA", 5)
        expect(page).to_have_url(f"{self.base}/drive/{beta}")
        page.goto(self.base + "/log")
        self.keys(f"{self.base}/qr/{alpha}", 5)
        expect(page).to_have_url(f"{self.base}/drive/{alpha}")

    def test_a_scan_with_no_matching_drive_says_so_and_stays(self):
        self.seed_table()
        page = self.page
        page.goto(self.base + "/projects")
        self.keys("SYN-NOPE", 5)
        expect(page.get_by_role("status")).to_contain_text("No Drive with SYN-NOPE")
        self.assertTrue(page.url.endswith("/projects"))

    def test_slow_typing_or_typing_in_a_field_is_not_a_scan(self):
        _, beta = self.seed_table()
        page = self.page
        page.goto(self.base + "/projects")
        self.keys("SYN-BETA", 90)
        page.wait_for_timeout(400)
        self.assertTrue(page.url.endswith("/projects"))
        page.goto(self.base + "/drives")
        search = page.get_by_label("Search", exact=True)
        expect(search).to_be_focused()
        page.keyboard.type("SYN-ALPH")
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        self.assertNotIn(f"/drive/{beta}", page.url)

    def test_the_phone_scan_button_falls_back_to_the_drives_search_box(self):
        self.seed_table()
        page = self.page
        page.add_init_script("delete window.BarcodeDetector")
        page.set_viewport_size({"width": 375, "height": 800})
        page.goto(self.base + "/projects")
        scan = page.get_by_role("button", name="Scan", exact=True)
        expect(scan).to_be_visible()
        scan.click()
        expect(page).to_have_url(re.compile(r"/drives$"))
        expect(page.get_by_label("Search", exact=True)).to_be_focused()
        page.get_by_label("Search", exact=True).evaluate("e => e.blur()")
        page.get_by_role("button", name="Scan", exact=True).click()
        expect(page.get_by_label("Search", exact=True)).to_be_focused()
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 375)
        page.set_viewport_size({"width": 1280, "height": 800})
        expect(page.get_by_role("button", name="Scan", exact=True)).to_be_hidden()

    def test_the_phone_scan_falls_back_when_the_camera_is_refused(self):
        self.seed_table()
        page = self.page
        page.add_init_script(
            "window.BarcodeDetector = class { async detect() { return []; } };"
            "navigator.mediaDevices.getUserMedia = () => Promise.reject(new Error('denied'));"
        )
        page.set_viewport_size({"width": 375, "height": 800})
        page.goto(self.base + "/drives")
        page.get_by_label("Search", exact=True).evaluate("e => e.blur()")
        page.get_by_role("button", name="Scan", exact=True).click()
        expect(page.get_by_label("Search", exact=True)).to_be_focused()

    def test_the_phone_scan_opens_the_drive_the_camera_reads(self):
        _, beta = self.seed_table()
        page = self.page
        page.add_init_script(
            """window.BarcodeDetector = class { async detect() { return [{ rawValue: "SYN-BETA" }]; } };
            navigator.mediaDevices.getUserMedia = async () => {
              const c = document.createElement("canvas"); c.width = 32; c.height = 32;
              c.getContext("2d").fillRect(0, 0, 32, 32);
              return c.captureStream(5);
            };"""
        )
        page.set_viewport_size({"width": 375, "height": 800})
        page.goto(self.base + "/projects")
        page.get_by_role("button", name="Scan", exact=True).click()
        expect(page).to_have_url(f"{self.base}/drive/{beta}")

    def test_hovering_a_drive_row_prefetches_its_page(self):
        alpha, _ = self.seed_table()
        page = self.page
        page.goto(self.base + "/drives")
        self.assertEqual(page.locator('link[rel="prefetch"]').count(), 0)
        page.locator(".drives-table tbody tr").filter(has_text="Synthetic alpha").hover()
        expect(page.locator(f'link[rel="prefetch"][href="/drive/{alpha}"]')).to_have_count(1)
        page.locator(".drives-table tbody tr").filter(has_text="Synthetic alpha").hover()
        expect(page.locator('link[rel="prefetch"]')).to_have_count(1)

    def test_without_javascript_the_header_search_jumps_to_the_drives_list(self):
        self.seed_table()
        browser = self.page.context.browser
        assert browser is not None
        context = browser.new_context(
            java_script_enabled=False, viewport={"width": 375, "height": 800}
        )
        self.addCleanup(context.close)
        plain = context.new_page()
        plain.goto(self.base + "/projects")
        search = plain.get_by_label("Find a Drive")
        expect(search).to_be_visible()
        expect(plain.get_by_role("button", name="Scan", exact=True)).to_be_hidden()
        search.fill("alph")
        search.press("Enter")
        expect(plain).to_have_url(self.base + "/drives?q=alph")
        expect(plain.get_by_role("link", name="Synthetic alpha", exact=True)).to_be_visible()
        self.assertLessEqual(plain.evaluate("document.documentElement.scrollWidth"), 375)

    def test_selecting_rows_shows_a_sticky_bar_that_counts_clears_and_releases(self):
        self.release_drives()
        for number in range(25):  # more rows than fit, so the bar has to stay in view
            self.api.add_drive(label=f"synthetic filler {number:02}", serial=f"SYN-F{number:02}")
        page = self.page
        bar = page.locator("[data-batch-bar]")
        for width in (375, 1280):
            page.set_viewport_size({"width": width, "height": 700})
            page.goto(self.base + "/drives")
            expect(bar).to_be_hidden()
            page.get_by_label("Select synthetic first").check()
            expect(bar).to_be_visible()
            expect(page.locator("[data-batch-count]")).to_have_text("1 selected")
            row = page.locator(".drives-table tbody tr").filter(has_text="synthetic first")
            self.assertNotEqual(
                row.evaluate("e => getComputedStyle(e).backgroundColor"),
                page.locator(".drives-table tbody tr")
                .filter(has_text="synthetic third")
                .evaluate("e => getComputedStyle(e).backgroundColor"),
            )
            if width > 640:  # the header row, and its select-all box, is not shown on a phone
                page.get_by_label("Select every Drive shown").check()
                expect(page.locator("[data-batch-count]")).to_have_text("28 selected")
                page.get_by_label("Select every Drive shown").uncheck()
                expect(bar).to_be_hidden()
            page.get_by_label("Select synthetic first").check()
            page.get_by_label("Select synthetic third").check()
            self.assertAlmostEqual(box(bar)["y"] + box(bar)["height"], 700, delta=2)  # sticky
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            for name in ("Receive", "Set place…", "Release…"):  # the labels stay on one line
                self.assertLess(box(bar.get_by_role("button", name=name))["height"], 46, name)
                lines = bar.get_by_role("button", name=name).evaluate(
                    "b => { const r = document.createRange(); r.selectNodeContents(b); "
                    "return r.getClientRects().length; }"
                )
                self.assertEqual(lines, 1, f"{name} wraps at {width}px")  # not even mid-word
            bar.get_by_role("button", name="Clear").click()
            expect(bar).to_be_hidden()
            expect(page.get_by_label("Select synthetic first")).not_to_be_checked()
            page.get_by_label("Select synthetic first").check()
            page.keyboard.press("Escape")
            expect(bar).to_be_hidden()
        page.get_by_label("Select synthetic second").check()
        page.get_by_label("Select synthetic third").check()
        page.get_by_role("button", name="Release…").click()
        expect(page.get_by_role("heading", name="Release drives")).to_be_visible()
        expect(page.locator("[data-chips] li")).to_have_count(2)
        expect(page.locator("[data-chips]")).to_contain_text("synthetic second")
        expect(page.locator("[data-chips]")).to_contain_text("synthetic third")

    def test_the_selection_survives_a_live_search_for_the_rows_still_shown(self):
        self.release_drives()
        page = self.page
        page.goto(self.base + "/drives")
        page.get_by_label("Select synthetic first").check()
        page.get_by_label("Select synthetic second").check()
        page.get_by_label("Search").fill("synthetic fir")
        expect(page.locator(".drives-table tbody tr")).to_have_count(1)
        expect(page.get_by_label("Select synthetic first")).to_be_checked()
        expect(page.locator("[data-batch-count]")).to_have_text("1 selected")

    def test_batch_set_place_and_receive_show_each_drives_result_at_phone_and_desktop_width(self):
        self.release_drives()
        page = self.page
        for width in (375, 1280):
            page.set_viewport_size({"width": width, "height": 800})
            page.goto(self.base + "/drives")
            page.get_by_label("Select synthetic first").check()
            page.get_by_label("Select synthetic second").check()
            page.get_by_label("Place to set").select_option("SHELF")
            page.get_by_role("button", name="Set place…").click()
            expect(page.get_by_role("heading", name="Place set")).to_be_visible()
            expect(page.locator("[data-results] li")).to_have_count(2)
            expect(page.get_by_text("Done", exact=True)).to_have_count(2)
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
        self.assertEqual(
            sorted(d["office_location"] for d in self.api.drives() if d["office_location"]),
            ["SHELF", "SHELF"],
        )
        page.goto(self.base + "/drives")
        page.get_by_label("Select synthetic first").check()
        page.get_by_label("Select synthetic third").check()
        page.get_by_label("Project to receive into").select_option(self.project)
        page.get_by_role("button", name="Receive", exact=True).click()
        expect(page.get_by_role("heading", name="Custody recorded")).to_be_visible()
        expect(page.get_by_text("Done", exact=True)).to_have_count(2)
        page.goto(self.base + "/drives")
        page.get_by_label("Select synthetic first").check()
        page.get_by_label("Select synthetic second").check()
        page.get_by_label("Project to receive into").select_option(self.project)
        page.get_by_role("button", name="Receive", exact=True).click()
        expect(page.get_by_text("Done", exact=True)).to_have_count(1)  # second; first is in custody
        expect(page.get_by_text("Refused", exact=True)).to_have_count(1)

    def test_the_log_has_the_same_selection_and_bar(self):
        self.release_drives()
        self.api.capture("OUT\nSYN-FIRST\nR: Invented Courier")
        self.api.capture("IN\nSYN-FIRST\nR: Invented Courier", message=2)
        page = self.page
        page.goto(self.base + "/log")
        expect(page.locator("[data-batch-bar]")).to_be_hidden()
        page.get_by_label("Select every movement shown").check()
        expect(page.locator("[data-batch-count]")).to_have_text("1 selected")  # one Drive, two rows
        expect(page.locator("tr[data-movement] .row-check:checked")).to_have_count(2)
        page.get_by_role("button", name="Release…").click()
        expect(page.locator("[data-chips] li")).to_have_count(1)

    def test_without_javascript_the_checkboxes_and_the_bar_post_as_a_plain_form(self):
        self.release_drives()
        context = self.new_context(java_script_enabled=False)
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.base + "/drives")
        expect(page.locator("[data-batch-bar]")).to_be_visible()
        expect(page.locator("[data-select-all]")).to_be_hidden()
        page.get_by_label("Select synthetic first").check()
        page.get_by_label("Select synthetic third").check()
        page.get_by_label("Place to set").select_option("BOX")
        page.get_by_role("button", name="Set place…").click()
        expect(page.get_by_text("Done", exact=True)).to_have_count(2)
        page.get_by_role("link", name="Back to Drives").click()
        page.get_by_label("Select synthetic second").check()
        page.get_by_role("button", name="Release…").click()
        expect(page.locator("[data-chips] li")).to_have_count(1)

    def test_a_write_made_while_the_api_is_down_is_queued_and_lands_once_after_recovery(self):
        page = self.page
        page.goto(self.base + "/new")
        page.get_by_role("button", name="Continue", exact=True).click()
        page.get_by_label("Label", exact=True).fill("synthetic queued drive")
        self.api.stop()
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_role("status")).to_contain_text("queued")
        page.get_by_role("link", name="Waiting to send").click()
        expect(page.get_by_text("Waiting: New Drive", exact=False)).to_be_visible()
        page.goto(self.base + "/drives")
        expect(page.get_by_role("alert")).to_contain_text("unavailable")
        self.api.start()
        page.goto(self.base + "/drives")
        expect(page.get_by_text("synthetic queued drive", exact=False)).to_be_visible()
        expect(page.get_by_role("link", name="Waiting to send")).to_have_count(0)
        page.goto(self.base + "/outbox")
        expect(page.get_by_text("Nothing is waiting")).to_be_visible()
        self.assertEqual(len(self.api.drives()), 1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.ERROR)
    unittest.main()
