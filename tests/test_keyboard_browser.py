"""Real Chromium: single-key shortcuts, the ? sheet and its off switch."""

import os
import threading

from playwright.sync_api import expect, sync_playwright
from support import DriveAppCase
from t6.verbs import Done, DriveInboxInput
from werkzeug.serving import WSGIRequestHandler, make_server


class QuietHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        pass


class KeyboardBrowserTest(DriveAppCase):
    def setUp(self):
        super().setUp()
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

    def press(self, *keys):
        """A person types slower than a scanner (30 ms between keys), so pause between keys."""
        for key in keys:
            self.page.keyboard.press(key)
            self.page.wait_for_timeout(120)

    def idle(self):
        """No field or row has focus, as after the page loads."""
        self.page.evaluate("document.activeElement && document.activeElement.blur()")

    def guess(self, first):
        """Give the first waiting post one guess, as t6's matcher would."""
        answer = self.api.read("drive_inbox", DriveInboxInput)
        answer["items"][0]["guesses"] = [
            {"drive": first, "confidence": 0.95, "reason": "Same label", "exact": True}
        ]
        self.api.answers["/v1/drive/inbox"] = Done(result=answer).model_dump(mode="json")

    def active_id(self) -> str:
        return str(self.page.evaluate("document.activeElement && document.activeElement.id"))

    def active_text(self) -> str:
        return str(self.page.evaluate("document.activeElement && document.activeElement.innerText"))

    def drives(self, count=3):
        for n in range(count):
            self.api.add_drive(label=f"Synthetic {n}", serial=f"SYN-{n}")

    # Global

    def test_slash_focuses_the_search_box_on_the_drives_page_and_elsewhere(self):
        self.drives(1)
        page = self.page
        page.goto(self.base + "/drives")
        self.idle()
        self.press("/")
        self.assertEqual(self.active_id(), "f-q")
        page.goto(self.base + "/projects")
        self.press("/")
        self.assertEqual(self.active_id(), "h-q")
        self.assertEqual(page.locator("#h-q").input_value(), "")

    def test_g_then_t_d_p_l_switch_pages(self):
        page = self.page
        page.goto(self.base + "/projects")
        for key, path in (("d", "/drives"), ("l", "/log"), ("t", "/"), ("p", "/projects")):
            self.press("g", key)
            page.wait_for_url(self.base + path)
            self.assertEqual(page.evaluate("location.pathname"), path)
            self.idle()  # the Drives page puts the cursor in its search box

    def test_g_then_something_else_does_nothing(self):
        page = self.page
        page.goto(self.base + "/projects")
        self.press("g", "x")
        self.assertEqual(page.evaluate("location.pathname"), "/projects")

    def test_escape_leaves_a_focused_field_and_closes_an_open_menu(self):
        drive = self.api.add_drive(label="Synthetic menu", serial="SYN-MENU")
        page = self.page
        page.goto(self.base + f"/drive/{drive}")
        page.locator("details.more > summary").click()
        self.assertTrue(page.evaluate("document.querySelector('details.more').open"))
        self.press("Escape")
        self.assertFalse(page.evaluate("document.querySelector('details.more').open"))
        page.goto(self.base + "/drives")
        page.wait_for_load_state("networkidle")
        page.locator("#f-q").focus()
        self.assertEqual(self.active_id(), "f-q")
        self.press("Escape")
        self.assertNotEqual(self.active_id(), "f-q")

    # Lists

    def test_j_and_k_move_the_row_focus_and_enter_opens_the_row(self):
        self.drives()
        page = self.page
        page.goto(self.base + "/drives")
        self.idle()
        rows = page.locator(".drives-table tbody tr")
        self.press("j")
        self.assertTrue(rows.nth(0).evaluate("e => e === document.activeElement"))
        self.press("j", "j")
        self.assertTrue(rows.nth(2).evaluate("e => e === document.activeElement"))
        self.press("j")
        self.assertTrue(rows.nth(2).evaluate("e => e === document.activeElement"))
        self.press("k")
        self.assertTrue(rows.nth(1).evaluate("e => e === document.activeElement"))
        self.assertTrue(page.evaluate("document.activeElement.matches(':focus-visible')"))
        href = rows.nth(1).locator("a.c-id").get_attribute("href")
        self.assertTrue(href)
        self.press("Enter")
        page.wait_for_url(self.base + str(href))

    def test_o_opens_the_focused_row_on_projects_and_log(self):
        project = self.api.project("Synthetic keys project")
        used = self.api.add_drive(label="Synthetic used", serial="SYN-USED")
        self.api.assign(used, project, "Synthetic use", "master")
        self.api.add_drive(label="Synthetic one", serial="SYN-ONE")
        self.api.capture("OUT\nSYN-ONE\nR: Invented Courier", message=1)
        page = self.page
        page.goto(self.base + "/projects")
        self.idle()
        self.press("j", "o")
        page.wait_for_url(self.base + "/projects/view*")
        page.goto(self.base + "/log")
        self.idle()
        self.press("j")
        self.assertTrue(page.evaluate("document.activeElement.matches('.log-table tbody tr')"))
        self.press("o")
        page.wait_for_url(self.base + "/drive/*")
        self.assertTrue(project)

    def test_j_moves_across_rows_on_today(self):
        self.api.waiting_capture("IN\nSynthetic first case", message=1)
        self.api.waiting_capture("IN\nSynthetic second case", message=2)
        page = self.page
        page.goto(self.base + "/")
        self.idle()
        ids = page.eval_on_selector_all("[data-capture]", "rows => rows.map(r => r.id)")
        self.press("j")
        self.assertEqual(self.active_id(), ids[0])
        self.press("j")
        self.assertEqual(self.active_id(), ids[1])

    def test_x_selects_and_unselects_the_focused_row_on_drives_and_log(self):
        self.drives()
        self.api.capture("OUT\nSYN-0\nR: Invented Courier", message=1)
        page = self.page
        page.goto(self.base + "/drives")
        self.idle()
        self.press("j", "j", "x")
        expect(page.locator("[data-batch-count]")).to_have_text("1 selected")
        self.assertTrue(
            page.locator(".drives-table tbody tr").nth(1).locator(".row-check").is_checked()
        )
        self.press("x")
        expect(page.locator("[data-batch-bar]")).to_be_hidden()
        page.goto(self.base + "/log")
        self.idle()
        self.press("j", "x")
        expect(page.locator("[data-batch-count]")).to_have_text("1 selected")

    # Today > Approve, end to end by keyboard

    def test_approving_a_queue_by_keyboard_lands_on_the_next_post_each_time(self):
        self.api.add_drive(label="Synthetic known", serial="SYN-KNOWN")
        for n in range(1, 5):
            self.api.waiting_capture(f"IN\nSynthetic case {n}", message=n)
        page = self.page
        page.goto(self.base + "/")
        self.idle()
        ids = page.eval_on_selector_all("[data-capture]", "rows => rows.map(r => r.id)")
        self.assertEqual(len(ids), 4)
        self.press("j")
        self.assertEqual(self.active_id(), ids[0])
        self.press("d")
        expect(page.get_by_role("status")).to_contain_text("Marked as not a drive")
        self.assertEqual(self.active_id(), ids[1])
        self.press("s")
        self.assertEqual(page.locator("[data-capture]").count(), 3)
        self.assertEqual(self.active_id(), ids[2])

    def test_n_starts_a_new_drive_and_t_opens_the_typed_box_on_the_focused_post(self):
        self.api.waiting_capture("IN\nSynthetic first case", message=1)
        page = self.page
        page.goto(self.base + "/")
        self.idle()
        self.press("j", "t")
        self.assertTrue(page.evaluate("document.activeElement.matches('input[name=typed]')"))
        page.goto(self.base + "/")
        self.idle()
        self.press("j", "n")
        expect(page.get_by_role("status")).to_be_visible()

    def test_1_accepts_the_top_guess(self):
        drive = self.api.add_drive(label="Synthetic guess", serial="SYN-GUESS")
        self.api.waiting_capture("IN\nSynthetic guess case", message=1)
        self.guess(drive)
        page = self.page
        page.goto(self.base + "/")
        guess = page.locator("[data-capture] form.q-form button.btn--primary")
        self.assertEqual(guess.count(), 1)
        self.idle()
        self.press("j", "1")
        expect(page.get_by_role("status")).to_be_visible()
        self.assertEqual(len(self.api.drive(drive)["events"]), 1)

    # Drive page and Undo

    def test_r_and_e_act_on_the_drive_page(self):
        drive = self.api.add_drive(label="Synthetic keys", serial="SYN-KEYS")
        page = self.page
        page.goto(self.base + f"/drive/{drive}")
        self.idle()
        self.press("e")
        page.wait_for_url(self.base + f"/drive/{drive}/edit")
        page.goto(self.base + f"/drive/{drive}")
        self.idle()
        self.press("r")
        page.wait_for_url(self.base + f"/drive/{drive}/custody")

    def test_z_clicks_undo_in_the_status_line(self):
        project = self.api.project("Synthetic undo keys")
        self.api.add_drive(label="Synthetic one", serial="SYN-ONE")
        self.api.capture("OUT\nSYN-ONE\nR: Invented Courier", message=1)
        page = self.page
        page.goto(self.base + "/")
        page.get_by_label("Project", exact=True).select_option(project)
        page.get_by_role("button", name="Set Project", exact=True).click()
        expect(page.get_by_role("status")).to_contain_text("Project set on 1 movement.")
        self.idle()
        self.press("z")
        expect(page.get_by_role("status")).to_contain_text("Undone.")
        expect(page.locator("[data-item=project]")).to_have_count(1)

    # The ? sheet and the off switch

    def test_question_mark_opens_the_sheet_and_the_switch_turns_shortcuts_off_for_good(self):
        self.drives(1)
        page = self.page
        page.goto(self.base + "/")
        self.idle()
        self.press("Shift+?")
        sheet = page.get_by_role("dialog", name="Keyboard shortcuts")
        expect(sheet).to_be_visible()
        for text in ("Today", "Drives", "Projects", "Log", "Release", "Edit", "Take back", "Esc"):
            expect(sheet).to_contain_text(text)
        switch = sheet.get_by_label("Single-key shortcuts on")
        expect(switch).to_be_checked()
        switch.uncheck()
        self.press("Escape")
        expect(sheet).to_be_hidden()
        page.reload()
        self.idle()
        self.press("g", "d")
        self.assertEqual(page.evaluate("location.pathname"), "/")
        self.press("/")
        self.assertNotEqual(self.active_id(), "h-q")
        self.press("Shift+?")
        expect(page.get_by_role("dialog", name="Keyboard shortcuts")).to_have_count(0)
        page.get_by_role("button", name="Keyboard shortcuts").click()
        sheet = page.get_by_role("dialog", name="Keyboard shortcuts")
        switch = sheet.get_by_label("Single-key shortcuts on")
        expect(switch).not_to_be_checked()
        switch.check()
        self.press("Escape")
        self.press("g", "d")
        page.wait_for_url(self.base + "/drives")

    def test_shortcuts_still_work_when_storage_is_unavailable(self):
        page = self.page
        page.add_init_script(
            "Object.defineProperty(window, 'localStorage', {get() { throw new Error('no'); }})"
        )
        page.goto(self.base + "/projects")
        self.idle()
        self.press("g", "d")
        page.wait_for_url(self.base + "/drives")

    def test_single_keys_do_nothing_while_typing(self):
        self.drives()
        page = self.page
        page.goto(self.base + "/drives")
        box = page.locator("#f-q")
        box.focus()
        self.press("g", "t", "j", "x", "?")
        self.assertEqual(box.input_value(), "gtjx?")
        self.assertEqual(page.evaluate("location.pathname"), "/drives")
        sort = page.locator("#f-status, select").first
        if sort.count():
            sort.focus()
            self.press("g", "t")
            self.assertEqual(page.evaluate("location.pathname"), "/drives")
        page.goto(self.base + "/log")
        text = page.locator("#f-q")
        text.focus()
        self.press("g", "p")
        self.assertEqual(page.evaluate("location.pathname"), "/log")

    def test_single_keys_do_nothing_inside_a_textarea_or_a_contenteditable(self):
        page = self.page
        page.goto(self.base + "/projects")
        page.evaluate(
            "document.body.insertAdjacentHTML('beforeend',"
            " '<textarea id=ta></textarea><div id=ce contenteditable=true></div>')"
        )
        for selector in ("#ta", "#ce"):
            page.locator(selector).focus()
            self.press("g", "d")
            self.assertEqual(page.evaluate("location.pathname"), "/projects")

    def fire(self, script):
        """Dispatch synthetic keydowns in one page turn, then report after the shortcut delay has passed."""
        return self.page.evaluate(
            """async (script) => {
              const key = (k) => document.dispatchEvent(new KeyboardEvent("keydown", {key: k, bubbles: true}));
              script.forEach(key);
              await new Promise((r) => setTimeout(r, 250));
              return [location.pathname, document.activeElement && document.activeElement.tagName];
            }""",
            script,
        )

    def test_a_scanner_burst_fires_no_shortcut_even_a_two_key_one(self):
        self.drives(2)
        page = self.page
        page.goto(self.base + "/drives")
        page.wait_for_load_state("networkidle")
        self.idle()
        # Keys 0 ms apart, as a scanner types: nothing may act, not even when the burst is two keys.
        path, active = self.fire(["g", "t"])
        self.assertEqual((path, active), ("/drives", "BODY"))
        path, active = self.fire(["j", "j"])
        self.assertEqual((path, active), ("/drives", "BODY"))
        path, active = self.fire(["j", "j", "j", "j"])
        self.assertEqual((path, active), ("/drives", "BODY"))
        # A lone key a person types still acts.
        path, active = self.fire(["j"])
        self.assertEqual((path, active), ("/drives", "TR"))

    def test_a_double_press_of_an_approve_key_submits_once(self):
        for n in range(1, 3):
            self.api.waiting_capture(f"IN\nSynthetic case {n}", message=n)
        page = self.page
        page.goto(self.base + "/")
        self.idle()
        page.evaluate(
            "window.__sent = 0; document.addEventListener('submit', e => { window.__sent++; e.preventDefault(); }, true)"
        )
        page.evaluate(
            "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'j', bubbles: true}))"
        )
        page.wait_for_timeout(100)
        page.evaluate(
            """async () => {
              const key = (k) => document.dispatchEvent(new KeyboardEvent("keydown", {key: k, bubbles: true}));
              key("d");
              await new Promise((r) => setTimeout(r, 80));
              key("d");
              await new Promise((r) => setTimeout(r, 200));
            }"""
        )
        self.assertEqual(page.evaluate("window.__sent"), 1)

    def test_hints_show_on_a_pointer_screen_and_vanish_when_shortcuts_are_off(self):
        drive = self.api.add_drive(label="Synthetic hints", serial="SYN-HINTS")
        page = self.page
        page.goto(self.base + f"/drive/{drive}")
        edit = page.get_by_role("link", name="Edit", exact=True).first
        self.assertEqual(edit.get_attribute("data-hint"), "e")
        shown = 'getComputedStyle(document.querySelector("[data-hint=e]"), "::after").content'
        self.assertTrue(page.evaluate(shown).startswith('"e"'))
        page.evaluate("localStorage.setItem('drives.shortcuts', 'off')")
        page.reload()
        after = 'getComputedStyle(document.querySelector("[data-hint=e]"), "::after").display'
        self.assertEqual(page.evaluate(after), "none")

    def test_hints_are_hidden_on_a_touch_screen(self):
        drive = self.api.add_drive(label="Synthetic touch", serial="SYN-TOUCH")
        browser = self.page.context.browser
        assert browser is not None
        touch = browser.new_page(
            has_touch=True, is_mobile=True, viewport={"width": 390, "height": 800}
        )
        self.addCleanup(touch.close)
        touch.goto(self.base + f"/drive/{drive}")
        after = 'getComputedStyle(document.querySelector("[data-hint=e]"), "::after").display'
        self.assertEqual(touch.evaluate(after), "none")
