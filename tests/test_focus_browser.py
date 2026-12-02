"""Real Chromium: focus lands on the next item after an action, and the status line's Undo works."""

import os
import threading

from playwright.sync_api import expect, sync_playwright
from support import DriveAppCase
from t6.verbs import MovementListInput
from werkzeug.serving import WSGIRequestHandler, make_server


class QuietHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        pass


class FocusBrowserTest(DriveAppCase):
    def setUp(self):
        super().setUp()
        # As BrowserTest: translate only this test server's exact authority to the one the app's guard allows.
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
        browser = self.playwright.chromium.launch(executable_path=os.environ.get("DRIVES_CHROMIUM"))
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 1280, "height": 900})
        self.errors: list[str] = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def active_id(self) -> str:
        return str(self.page.evaluate("document.activeElement && document.activeElement.id"))

    def test_focus_lands_on_the_next_post_after_approving_one(self):
        self.api.waiting_capture("IN\nSynthetic first case", message=1)
        self.api.waiting_capture("IN\nSynthetic second case", message=2)
        page = self.page
        page.goto(self.base + "/")
        ids = page.eval_on_selector_all("[data-capture]", "rows => rows.map(r => r.id)")
        self.assertEqual(len(ids), 2)
        page.locator(f"#{ids[0]}").get_by_role("button", name="Not a drive", exact=True).click()
        expect(page.get_by_role("status")).to_contain_text("Marked as not a drive")
        expect(page.locator("[data-capture]")).to_have_count(1)
        self.assertEqual(self.active_id(), ids[1])
        self.assertTrue(page.evaluate("document.activeElement.matches(':focus-visible')"))

    def test_focus_lands_on_the_next_row_after_fixing_one(self):
        project = self.api.project("Synthetic focus project")
        self.api.add_drive(label="Synthetic one", serial="SYN-ONE")
        self.api.add_drive(label="Synthetic two", serial="SYN-TWO")
        self.api.capture("OUT\nSYN-ONE\nR: Invented Courier", message=1)
        self.api.capture("OUT\nSYN-TWO\nR: Invented Courier", message=2)
        page = self.page
        page.goto(self.base + "/")
        ids = page.eval_on_selector_all("[data-item=project]", "rows => rows.map(r => r.id)")
        self.assertEqual(len(ids), 2)
        row = page.locator(f"#{ids[0]}")
        row.get_by_label("Project", exact=True).select_option(project)
        row.get_by_role("button", name="Set Project", exact=True).click()
        expect(page.get_by_role("status")).to_contain_text("Project set on 1 movement.")
        self.assertEqual(self.active_id(), ids[1])

    def test_clicking_undo_puts_the_project_back(self):
        project = self.api.project("Synthetic undo project")
        self.api.add_drive(label="Synthetic one", serial="SYN-ONE")
        self.api.capture("OUT\nSYN-ONE\nR: Invented Courier", message=1)
        page = self.page
        page.goto(self.base + "/")
        page.get_by_label("Project", exact=True).select_option(project)
        page.get_by_role("button", name="Set Project", exact=True).click()
        status = page.get_by_role("status")
        expect(status).to_contain_text("Project set on 1 movement.")
        expect(page.locator("[data-item=project]")).to_have_count(0)
        status.get_by_role("button", name="Undo", exact=True).click()
        expect(page.get_by_role("status")).to_contain_text("Undone.")
        expect(page.locator("[data-item=project]")).to_have_count(1)
        self.assertEqual(
            [m["project"] for m in self.api.read("movement_list", MovementListInput)["movements"]][
                -1
            ],
            None,
        )

    def test_the_status_line_and_undo_stay_in_view_after_the_jump_at_phone_width(self):
        self.api.waiting_capture("IN\nSynthetic first case", message=1)
        for n in range(2, 8):
            self.api.waiting_capture(f"IN\nSynthetic case {n}", message=n)
        page = self.page
        page.set_viewport_size({"width": 375, "height": 700})
        page.goto(self.base + "/")
        ids = page.eval_on_selector_all("[data-capture]", "rows => rows.map(r => r.id)")
        page.locator(f"#{ids[0]}").get_by_role("button", name="Not a drive", exact=True).click()
        status = page.get_by_role("status")
        expect(status).to_contain_text("Marked as not a drive")
        page.evaluate("window.scrollTo(0, 400)")
        top = status.evaluate("e => e.getBoundingClientRect().top")
        self.assertGreaterEqual(top, 0)
        self.assertLess(top, 100)
