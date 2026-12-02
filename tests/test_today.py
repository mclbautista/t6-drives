"""Today: the working queue of posts to approve, things to fix and overdue Drives, against the real API."""

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from support import DriveAppCase
from t6.verbs import (
    Done,
    DriveExceptionsInput,
    DriveInboxInput,
    DriveOverdueInput,
    DriveReleaseInput,
    MovementListInput,
    Refused,
)
from test_corrections import CorrectionCase
from test_plain_pages import ID_PATTERN, visible

from app import create_app

SHEET_ID = "1SyntheticSheetId" + "x" * 20


def section(html: str, name: str) -> str:
    found = re.search(rf'<section[^>]*data-group="{name}".*?</section>', html, re.DOTALL)
    assert found is not None, name
    return found.group(0)


def rows_of(html: str, name: str) -> list[str]:
    return re.findall(r"<li[^>]*data-item=.*?</li>", section(html, name), re.DOTALL)


class TodayCase(CorrectionCase):
    def overdue_drive(self, label: str = "Synthetic late", serial: str = "SYN-LATE") -> str:
        drive = self.api.add_drive(label=label, serial=serial)
        project = self.api.project("Synthetic late project " + serial)
        manila = datetime.now(timezone(timedelta(hours=8))).date()
        self.api.write(
            "drive_release",
            DriveReleaseInput,
            drives=[drive],
            project=project,
            party="Invented Recipient",
            party_kind="contact",
            on=(manila - timedelta(days=40)).isoformat(),
        )
        return drive

    def script(self, path: str, method: str, model: Any, **change: Any) -> None:
        """Answer one read from core's own answer with a field changed, as the page cases do."""
        answer = self.api.read(method, model)
        answer.update(change)
        self.api.answers[path] = Done(result=answer).model_dump(mode="json")


class TodayShellTests(TodayCase):
    def test_the_top_of_the_page_has_the_three_counts_and_the_two_header_actions(self):
        self.api.waiting_capture("IN\nSynthetic waiting case", message=1)
        self.api.import_exception(
            workbook="synthetic.xlsx", sheet="Log", row=7, reason="bad row", detail="x"
        )
        html = self.text("/")
        text = visible(html)
        self.assertIn("<h1>Today</h1>", html)
        for words in ("1 to approve", "1 to fix", "0 overdue"):
            self.assertIn(words, text)
        self.assertRegex(
            html, r'<a class="btn btn--primary" href="/shipments/new">Release drives</a>'
        )
        self.assertRegex(html, r'<a class="btn" href="/custody/receive">Record custody</a>')
        self.assertNotRegex(text, ID_PATTERN)

    def test_a_scanned_label_still_lands_on_the_drive_page_not_today(self):
        drive = self.api.add_drive(label="Synthetic scanned", serial="SYN-QRT")
        self.api.edit_drive(drive, qr_code="SYNQRT")
        self.assertEqual(self.web.get("/qr/SYNQRT").headers["Location"], f"/drive/{drive}")

    def test_the_old_inbox_and_exceptions_addresses_redirect_to_their_section(self):
        for old, new in (("/inbox", "/#approve"), ("/exceptions", "/#fix")):
            response = self.web.get(old)
            self.assertEqual(response.status_code, 302, old)
            self.assertEqual(response.headers["Location"], new, old)

    def test_reload_and_unknown_project_names_are_reached_by_a_footer_link_not_on_the_queue(self):
        html = self.text("/")
        footer = html.split("</main>", 1)[0].rsplit("<footer", 1)[1]
        self.assertIn('href="/exceptions/reload"', footer)
        self.assertIn('href="/exceptions/report"', footer)
        queue = html.split("<footer", 1)[0]
        self.assertNotIn("Project names the sheet uses", queue)
        self.assertNotIn("Reload now", queue)


class ApproveSectionTests(TodayCase):
    def test_a_post_is_one_compact_row_with_photo_text_direction_recipient_age_and_link(self):
        capture = self.api.waiting_capture("OUT\nSynthetic case\nR: Invented Courier")
        html = self.text("/")
        (row,) = rows_of(html, "approve")
        self.assertIn(f'data-capture="{capture}"', row)
        self.assertRegex(
            row,
            rf'<img class="capture-photo" src="/captures/{capture}/photo"[^>]*width="48"[^>]*height="48"',
        )
        text = visible(row)
        for words in ("Synthetic case", "OUT", "Invented Courier", " d"):
            self.assertIn(words, text)
        self.assertIn("2 November 2026", row)  # the full date, on hover
        self.assertIn('href="https://t.me/c/1/1"', row)
        self.assertEqual(len(re.findall(r"<form", row)), 2)  # New / Not a drive / Skip, and Other

    def test_a_post_without_a_photo_reserves_no_space_and_shows_no_broken_image(self):
        self.api.waiting_capture("IN\nSynthetic text case")
        answer = self.api.read("drive_inbox", DriveInboxInput)
        answer["items"][0]["photo_reference"] = None
        self.api.answers["/v1/drive/inbox"] = Done(result=answer).model_dump(mode="json")
        (row,) = rows_of(self.text("/"), "approve")
        self.assertNotIn("<img", row)
        self.assertNotIn("No photo", visible(row))
        self.assertNotIn("capture-photo", row)

    def test_the_top_guess_is_the_primary_button_with_its_confidence_and_exact_mark(self):
        first = self.api.add_drive(label="Synthetic blue master", serial="SYN-BLUE")
        second = self.api.add_drive(label="Synthetic blue backup", serial="SYN-BACKUP")
        capture = self.api.waiting_capture("IN\nSynthetic blue case")
        answer = self.api.read("drive_inbox", DriveInboxInput)
        answer["items"][0]["guesses"] = [
            {"drive": first, "confidence": 0.95, "reason": "Same label", "exact": True},
            {"drive": second, "confidence": 0.6, "reason": "Similar case", "exact": False},
        ]
        self.api.answers["/v1/drive/inbox"] = Done(result=answer).model_dump(mode="json")
        (row,) = rows_of(self.text("/"), "approve")
        primary = re.findall(r'<button class="btn btn--primary[^"]*"[^>]*>(.*?)</button>', row)
        self.assertEqual(len(primary), 1)
        self.assertIn("Synthetic blue master", primary[0])
        self.assertIn("95%", primary[0])
        self.assertIn("✓", primary[0])
        self.assertIn(f'name="drive" value="{first}"', row)
        self.assertIn("60%", row)
        self.assertNotIn("✓ Exact", row.split("60%")[1])
        self.assertIn("Same label", row)  # why, on hover
        response = self.submit(f"/inbox/{capture}/0/approve", form="/", choice="drive", drive=first)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/#approve")
        del self.api.answers["/v1/drive/inbox"]
        self.assertIn("Approved", self.text("/"))
        log = self.api.read("movement_list", MovementListInput)["movements"]
        self.assertEqual([(m["drive"], m["direction"]) for m in log], [(first, "IN")])

    def test_skip_explains_itself_and_keeps_the_post_waiting(self):
        capture = self.api.waiting_capture("IN\nSynthetic uncertain case")
        html = self.text("/")
        self.assertIn('value="none">Skip</button>', html)
        self.assertNotIn(">None</button>", html)
        self.assertIn("leave it waiting", visible(html).lower())
        for _ in range(2):
            response = self.submit(f"/inbox/{capture}/0/approve", form="/", choice="none")
            self.assertEqual(response.status_code, 303)
            html = self.text("/")
            self.assertIn("Left waiting. You can choose later.", html)
            self.assertIn(f'data-capture="{capture}"', html)
        self.assertEqual(self.api.drives(), [])

    def test_other_reveals_a_typed_label_or_serial_and_a_miss_is_shown(self):
        drive = self.api.add_drive(label="Synthetic typed case", serial="SYN-TYPED")
        capture = self.api.waiting_capture("IN\nUncertain case")
        html = self.text("/")
        self.assertRegex(html, r"<details[^>]*>\s*<summary[^>]*>Other…</summary>")
        self.assertIn("Drive label or serial", html)
        url = f"/inbox/{capture}/0/approve"
        refused = self.submit(url, form="/", choice="drive", typed="No such drive")
        self.assertEqual(refused.status_code, 400)
        self.assertIn("Drive not found", refused.get_data(as_text=True))
        self.assertEqual(
            self.submit(url, form="/", choice="drive", typed="SYN-TYPED").status_code, 303
        )
        log = self.api.read("movement_list", MovementListInput, drive=drive)["movements"]
        self.assertEqual(len(log), 1)

    def test_new_drive_and_not_a_drive_settle_only_the_chosen_item(self):
        capture = self.api.waiting_capture("IN\nSynthetic case\nSynthetic cable")
        html = self.text("/")
        self.assertIn('value="new">New drive</button>', html)
        self.assertIn('value="not_a_drive">Not a drive</button>', html)
        self.submit(f"/inbox/{capture}/1/approve", form="/", choice="not_a_drive")
        html = self.text("/")
        self.assertIn("Marked as not a drive.", html)
        self.assertIn("Synthetic case", html)
        self.assertNotIn("Synthetic cable", html)
        self.submit(f"/inbox/{capture}/0/approve", form="/", choice="new")
        self.assertEqual(self.only_drive()["label"], "Synthetic case")

    def test_an_approval_while_the_api_is_down_waits_to_send_and_lands_once(self):
        capture = self.api.waiting_capture("IN\nSynthetic delayed case")
        hidden = self.fields("/")
        self.api.mode = "down"
        response = self.submit(f"/inbox/{capture}/0/approve", hidden=hidden, choice="new")
        self.assertEqual(response.status_code, 202)
        self.assertIn("Inbox choice", visible(self.text("/outbox")))
        self.api.mode = "up"
        self.assertNotIn(f'data-capture="{capture}"', self.text("/"))
        self.assertEqual(self.only_drive()["label"], "Synthetic delayed case")
        self.assertEqual(len(self.api.drives()), 1)


class FixSectionTests(TodayCase):
    def test_a_movement_without_a_project_has_an_inline_picker_and_set_project(self):
        project = self.api.project("Synthetic todo project")
        _drive, movement = self.released_drive()
        html = self.text("/")
        (row,) = [r for r in rows_of(html, "fix") if f'data-movement="{movement}"' in r]
        self.assertIn("has no Project", visible(row))
        self.assertIn(f'<option value="{project}"', row)
        self.assertIn("Set Project", row)
        self.assertIn('<img class="thumb"', row)
        response = self.submit(f"/movements/{movement}/project", form="/", project=project)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/#fix")
        self.assertNotIn(f'data-movement="{movement}"', self.text("/"))
        log = self.movements(drive=_drive)
        self.assertEqual(log[1]["project"], {"page_id": project, "text": None})

    def test_a_sheet_problem_names_the_tab_and_row_and_links_to_a_google_sheet_only(self):
        self.api.import_exception(
            workbook=SHEET_ID, sheet="Synthetic Show Tab", row=9, reason="bad row", detail="x"
        )
        self.api.import_exception(
            workbook="synthetic.xlsx", sheet="Log", row=4, reason="other row", detail="y"
        )
        google, plain = rows_of(self.text("/"), "fix")[:2]
        if "Synthetic Show Tab" not in google:
            google, plain = plain, google
        self.assertIn("Synthetic Show Tab", google)
        self.assertIn("row 9", google)
        self.assertIn("bad row", google)
        self.assertIn(f'href="https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"', google)
        self.assertIn("Open the sheet", google)
        self.assertNotIn("<a ", plain)

    def two_unnamed_movements(self) -> tuple[str, str]:
        first = self.api.add_drive(label="Synthetic one", serial="SYN-ONE")
        second = self.api.add_drive(label="Synthetic two", serial="SYN-TWO")
        self.api.capture("OUT\nSYN-ONE\nR: Invented Courier", message=1)
        self.api.capture("OUT\nSYN-TWO\nR: Invented Courier", message=2)
        return first, second

    def test_unrelated_movements_without_a_project_get_no_batch_button(self):
        self.two_unnamed_movements()
        html = self.text("/")
        self.assertEqual(len(rows_of(html, "fix")), 2)
        self.assertNotIn("Set Project for all", html)
        self.assertNotIn('action="/movements/project"', html)

    def test_movements_sharing_a_sheet_project_name_are_set_together_in_one_action(self):
        project = self.api.project("Synthetic batch project")
        first, second = self.two_unnamed_movements()
        answer = self.api.read("movement_list", MovementListInput, needs_project=True)
        for movement in answer["movements"]:
            movement["project"] = {"page_id": None, "text": "Synthetic Sheet Name"}
        self.api.answers["/v1/movement/list"] = Done(result=answer).model_dump(mode="json")
        html = self.text("/")
        batch = re.search(r'<form[^>]*action="/movements/project"[^>]*>.*?</form>', html, re.DOTALL)
        assert batch is not None
        self.assertIn("Set Project for all 2", batch.group(0))
        movements = re.findall(r'name="movement" value="([^"]+)"', batch.group(0))
        self.assertEqual(len(movements), 2)
        del self.api.answers["/v1/movement/list"]
        response = self.submit("/movements/project", form="/", project=project, movement=movements)
        self.assertEqual((response.status_code, response.headers["Location"]), (303, "/#fix"))
        self.assertIn("Project set on 2 movements.", self.text("/"))
        self.assertEqual(
            self.api.read("movement_list", MovementListInput, needs_project=True)["movements"], []
        )
        for drive in (first, second):
            corrected = [m for m in self.movements(drive=drive) if m["corrects"]]
            self.assertEqual([m["project"]["page_id"] for m in corrected], [project])

    def test_a_batch_reports_how_many_were_set_and_which_rows_were_refused(self):
        project = self.api.project("Synthetic batch project")
        self.two_unnamed_movements()
        real = [m["id"] for m in self.movements()]
        response = self.submit(
            "/movements/project",
            form="/",
            project=project,
            movement=[real[0], "t6m_" + "0" * 32],
        )
        text = visible(response.get_data(as_text=True))
        self.assertEqual(response.status_code, 400)
        self.assertIn("Project set on 1 of 2 movements.", text)
        self.assertIn("Movement 2:", text)

    def test_a_batch_posts_one_write_per_row_with_its_own_key_and_repeating_it_adds_nothing(self):
        project = self.api.project("Synthetic batch project")
        self.api.add_drive(label="Synthetic one", serial="SYN-ONE")
        self.api.add_drive(label="Synthetic two", serial="SYN-TWO")
        self.api.capture("OUT\nSYN-ONE\nR: Invented Courier", message=1)
        self.api.capture("OUT\nSYN-TWO\nR: Invented Courier", message=2)
        movements = [m["id"] for m in self.movements()]
        hidden = self.fields("/")
        for _ in range(2):
            response = self.submit(
                "/movements/project", hidden=hidden, project=project, movement=movements
            )
            self.assertEqual(response.status_code, 303)
        self.assertEqual(len([m for m in self.movements() if m["corrects"]]), 2)

    def test_setting_a_project_while_the_api_is_down_waits_to_send_and_lands_once(self):
        project = self.api.project("Synthetic queued project")
        drive, movement = self.released_drive()
        hidden = self.fields("/")
        self.api.mode = "down"
        response = self.submit(f"/movements/{movement}/project", hidden=hidden, project=project)
        self.assertEqual(response.status_code, 202)
        self.api.mode = "up"
        self.web.get("/outbox")
        corrected = [m for m in self.movements(drive=drive) if m["corrects"]]
        self.assertEqual(len(corrected), 1)
        self.assertNotIn(f'data-movement="{movement}"', self.text("/"))


class OverdueSectionTests(TodayCase):
    def test_an_overdue_drive_shows_holder_days_out_and_an_open_link(self):
        drive = self.overdue_drive()
        html = self.text("/")
        (row,) = rows_of(html, "overdue")
        text = visible(row)
        for words in ("Synthetic late", "SYN-LATE", "Invented Recipient", "40 days"):
            self.assertIn(words, text)
        self.assertIn(f'href="/drive/{drive}"', row)
        self.assertIn("Open drive", row)

    def test_the_threshold_is_read_from_the_api_answer_never_fixed_in_the_page(self):
        self.overdue_drive()
        self.assertIn("after 30 days", visible(self.text("/")))
        self.script("/v1/drive/overdue", "drive_overdue", DriveOverdueInput, threshold_days=45)
        text = visible(self.text("/"))
        self.assertIn("after 45 days", text)
        self.assertNotIn("after 30 days", text)

    def test_the_threshold_is_stated_when_nothing_is_overdue_but_something_else_waits(self):
        self.api.waiting_capture("IN\nSynthetic waiting case")
        self.script("/v1/drive/overdue", "drive_overdue", DriveOverdueInput, threshold_days=21)
        self.assertIn("after 21 days", visible(self.text("/")))


class AllClearTests(TodayCase):
    def test_nothing_waiting_is_one_calm_card_with_the_time_of_the_last_import(self):
        html = self.text("/")
        self.assertEqual(html.count("All clear"), 1)
        self.assertNotIn("Nothing to do.", html)
        self.assertNotIn("Nothing to approve.", html)
        self.assertEqual(html.count('class="card'), 1)
        self.assertIn("No import has run yet", visible(html))

    def test_the_all_clear_card_names_when_the_sheets_were_last_loaded(self):
        from test_projects import load_projects

        load_projects(self)
        # The reload may leave rows to fix; this case is about the day when none are left.
        self.script("/v1/drive/exceptions", "drive_exceptions", DriveExceptionsInput, exceptions=[])
        text = visible(self.text("/"))
        self.assertIn("All clear", text)
        self.assertRegex(text, r"Last import (just now|\d+ (min ago|h ago)|today|\d+ d)")

    def test_a_pending_item_replaces_the_all_clear_card(self):
        self.api.waiting_capture("IN\nSynthetic waiting case")
        self.assertNotIn("All clear", self.text("/"))


class SharedReadsTests(TodayCase):
    def test_a_failed_read_is_remembered_so_the_error_page_does_not_read_again(self):
        self.api.mode = "down"
        before = len(self.api.requests)
        response = self.web.get("/")
        self.assertEqual(response.status_code, 503)
        reads = [p for p in self.api.requests[before:] if p == "/v1/drive/inbox"]
        self.assertEqual(len(reads), 1)

    def test_one_page_reads_each_queue_source_once_for_the_page_and_the_badge(self):
        self.api.waiting_capture("IN\nSynthetic waiting case")
        before = len(self.api.requests)
        self.text("/")
        taken = self.api.requests[before:]
        for path in ("/v1/drive/inbox", "/v1/drive/exceptions", "/v1/drive/overdue"):
            self.assertEqual(taken.count(path), 1, path)

    def test_the_badge_and_the_page_agree_on_every_kind_of_work(self):
        self.api.waiting_capture("IN\nSynthetic waiting case", message=1)
        self.api.import_exception(
            workbook="synthetic.xlsx", sheet="Log", row=7, reason="bad row", detail="x"
        )
        self.overdue_drive()
        html = self.text("/")
        counts = [int(n) for n in re.findall(r'<span class="stat"><b>(\d+)</b>', html)]
        badge = re.search(r'<span class="count-badge"[^>]*>(\d+)</span>', html)
        assert badge is not None
        self.assertEqual(sum(counts), int(badge.group(1)))
        self.assertEqual(counts, [1, 1, 1])


class ReportPageTests(DriveAppCase):
    def test_the_unknown_project_names_report_page_lists_names_and_offers_the_reload(self):
        from test_projects import load_projects

        load_projects(self)
        html = self.text("/exceptions/report")
        self.assertIn("Project names the sheet uses that T6 does not know", html)
        for name in ("Synthetic text project", "Synthetic violet"):
            self.assertIn(f"<li>{name}</li>", html)
        self.assertIn('href="/exceptions/reload"', html)

    def test_before_any_reload_the_report_page_says_so(self):
        self.assertIn("No reload has run.", self.text("/exceptions/report"))


class AttentionHonestyTests(TodayCase):
    """When the answer for "needs a person" cannot be read, the pages say so; they do not show nothing."""

    def refuse_overdue(self) -> None:
        self.api.answers["/v1/drive/overdue"] = Refused(
            rule="synthetic", reason="Synthetic refusal."
        ).model_dump(mode="json")

    def test_the_overdue_view_says_it_cannot_tell_instead_of_listing_nothing(self):
        self.overdue_drive("Synthetic stale drive", "SYN-STALE")
        self.refuse_overdue()
        response = self.web.get("/drives?overdue=1")
        self.assertEqual(response.status_code, 200)
        text = visible(response.get_data(as_text=True))
        self.assertIn("Can't tell which Drives are out too long right now", text)
        self.assertNotIn("No Drives match these filters", text)
        self.assertNotIn("Synthetic stale drive", text)

    def test_the_today_badge_shows_a_question_mark_when_the_count_is_not_available(self):
        self.refuse_overdue()
        response = self.web.get("/drives")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertRegex(
            html, r'<span class="count-badge"[^>]*title="Count not available"[^>]*>\?</span>'
        )

    def test_a_working_api_shows_no_question_mark(self):
        self.assertNotIn("Count not available", self.text("/drives"))


class AttentionCacheTests(TodayCase):
    """The queue is read once for a few seconds, and again after any write the app makes."""

    def setUp(self):
        super().setUp()
        self.app = create_app(self.api.client(), self.outbox + ".cached", retry_interval=0)
        self.web = self.app.test_client()

    def reads(self, path: str = "/v1/drive/inbox") -> int:
        return self.api.requests.count(path)

    def test_pages_in_a_row_read_the_queue_once_and_the_overdue_view_reuses_it(self):
        self.overdue_drive()
        for url in ("/", "/drives", "/drives?status=released&overdue=1", "/log", "/projects"):
            self.assertEqual(self.web.get(url).status_code, 200, url)
        self.assertEqual(self.reads(), 1)
        self.assertEqual(self.reads("/v1/drive/overdue"), 1)
        self.assertIn("Synthetic late", self.text("/drives?overdue=1"))

    def test_a_write_makes_the_next_page_read_the_queue_again(self):
        self.web.get("/")
        self.assertEqual(self.reads(), 1)
        posted = self.submit("/new", label="Synthetic cached write", serial="SYN-CACHE")
        self.assertEqual(posted.status_code, 303)
        self.web.get("/")
        self.assertEqual(self.reads(), 2)
