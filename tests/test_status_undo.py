"""Focus on the next item after an action, and the plain-words status line with a single-use Undo."""

import json
import re
from pathlib import Path
from unittest.mock import patch

from t6.apps.server.app import Response
from t6.verbs import Done, DriveInboxInput, DriveReleaseInput, MovementListInput
from test_plain_pages import ID_PATTERN, visible
from test_today import TodayCase, rows_of

from app import create_app

SHEET_NAME = "Synthetic Sheet Name"


def status_of(html: str) -> str:
    """The text of the status line, or an empty string when the page has none."""
    found = re.search(r'<div class="status-line" role="status"[^>]*>(.*?)</div>', html, re.DOTALL)
    return visible(found.group(1)) if found else ""


def undo_token(html: str) -> str:
    found = re.search(
        r'<form[^>]*action="/undo"[^>]*>.*?name="token" value="([^"]+)"', html, re.DOTALL
    )
    assert found is not None, "no Undo form on the page"
    return found.group(1)


class NextItemFocusTests(TodayCase):
    def test_approving_a_post_goes_to_the_next_waiting_post(self):
        first = self.api.waiting_capture("IN\nSynthetic first case", message=1)
        second = self.api.waiting_capture("IN\nSynthetic second case", message=2)
        shown = re.findall(r'data-capture="([^"]+)" data-item="(\d+)"', self.text("/"))
        self.assertEqual({c for c, _ in shown}, {first, second})
        (head, head_item), (tail, tail_item) = shown
        response = self.submit(f"/inbox/{head}/{head_item}/approve", form="/", choice="not_a_drive")
        self.assertEqual(response.status_code, 303)
        target = f"item-approve-{tail}-{tail_item}"
        self.assertEqual(response.headers["Location"], "/#" + target)
        self.assertIn(f'id="{target}"', self.text("/"))

    def test_approving_the_last_post_goes_back_to_the_list(self):
        capture = self.api.waiting_capture("IN\nSynthetic only case")
        response = self.submit(f"/inbox/{capture}/0/approve", form="/", choice="not_a_drive")
        self.assertEqual(response.headers["Location"], "/#approve")

    def test_the_last_post_of_several_moves_to_the_one_before_it(self):
        self.api.waiting_capture("IN\nSynthetic first case", message=1)
        self.api.waiting_capture("IN\nSynthetic second case", message=2)
        (head, head_item), (tail, tail_item) = re.findall(
            r'data-capture="([^"]+)" data-item="(\d+)"', self.text("/")
        )
        response = self.submit(f"/inbox/{tail}/{tail_item}/approve", form="/", choice="not_a_drive")
        self.assertEqual(response.headers["Location"], f"/#item-approve-{head}-{head_item}")

    def test_fixing_a_row_goes_to_the_next_row_to_fix(self):
        project = self.api.project("Synthetic focus project")
        self.api.add_drive(label="Synthetic one", serial="SYN-ONE")
        self.api.add_drive(label="Synthetic two", serial="SYN-TWO")
        self.api.capture("OUT\nSYN-ONE\nR: Invented Courier", message=1)
        self.api.capture("OUT\nSYN-TWO\nR: Invented Courier", message=2)
        rows = rows_of(self.text("/"), "fix")
        order = [re.search(r'data-movement="([^"]+)"', r).group(1) for r in rows]  # type: ignore[union-attr]
        self.assertEqual(len(order), 2)
        response = self.submit(f"/movements/{order[0]}/project", form="/", project=project)
        self.assertEqual(response.headers["Location"], f"/#item-fix-{order[1]}")
        self.assertIn(f'id="item-fix-{order[1]}"', self.text("/"))

    def test_fixing_the_only_row_goes_back_to_the_list(self):
        project = self.api.project("Synthetic focus project")
        _drive, movement = self.released_drive()
        response = self.submit(f"/movements/{movement}/project", form="/", project=project)
        self.assertEqual(response.headers["Location"], "/#fix")


class SheetNamedCase(TodayCase):
    def with_sheet_name(self) -> None:
        """Every movement without a Project carries the Project name its sheet gave it."""
        answer = self.api.read("movement_list", MovementListInput, needs_project=True)
        for item in answer["movements"]:
            item["project"] = {"page_id": None, "text": SHEET_NAME}
        self.api.answers["/v1/movement/list"] = Done(result=answer).model_dump(mode="json")

    def set_project(self, sheet: bool = True):
        project = self.api.project("Synthetic undo project")
        drive, movement = self.released_drive()
        if sheet:
            self.with_sheet_name()
        self.submit(f"/movements/{movement}/project", form="/", project=project)
        self.api.answers.pop("/v1/movement/list", None)
        return drive, movement

    def undoable(self, sheet: bool = True):
        """Set a Project and take the Undo token from the page that says so."""
        drive, movement = self.set_project(sheet)
        return drive, movement, undo_token(self.text("/"))


class StatusLineTests(SheetNamedCase):
    def test_setting_a_project_says_what_changed_and_offers_undo(self):
        self.set_project()
        html = self.text("/")
        self.assertIn("Project set on 1 movement.", status_of(html))
        self.assertRegex(html, r'<form[^>]*method="post"[^>]*action="/undo"')
        self.assertIn("Undo", status_of(html))
        # Said once: the next page does not repeat it.
        self.assertEqual(status_of(self.text("/")), "")

    def test_a_status_appears_on_any_page_not_only_today(self):
        _drive, movement = self.released_drive()
        self.submit(f"/movements/{movement}/correct", place="SHELF")
        self.assertIn("Correction saved", status_of(self.text("/log")))

    def test_saving_a_drive_and_setting_its_place_say_so_without_undo(self):
        drive = self.api.add_drive(label="Synthetic place drive", serial="SYN-PLACE")
        page = f"/drive/{drive}"
        self.submit(f"{page}/place", form=page, place="SHELF")
        html = self.text(page)
        self.assertIn("Place saved.", status_of(html))
        self.assertNotIn("/undo", html)
        edit = self.fields(f"{page}/edit")
        self.web.post(
            f"{page}/edit",
            data={
                **edit,
                "label": "Synthetic renamed",
                "serial": "SYN-PLACE",
                "ownership": "unknown",
            },
        )
        html = self.text(page)
        self.assertIn("Saved.", status_of(html))
        self.assertNotIn("/undo", html)

    def test_ending_project_use_says_so_but_has_no_undo(self):
        project = self.api.project("Synthetic status project")
        drive = self.api.add_drive(label="Synthetic ending drive", serial="SYN-END")
        self.api.assign(drive, project, "END-1", "master", start="2026-01-05")
        page = f"/drive/{drive}"
        response = self.submit(
            f"{page}/assignments/1/end", form=page, project=project, end="2026-11-11"
        )
        self.assertEqual(response.status_code, 303)
        html = self.text(page)
        self.assertIn("Ended. The Project use stays in the history.", status_of(html))
        self.assertNotIn("Undo", html)
        self.assertNotIn("/undo", html)

    def test_recycle_and_retire_keep_their_confirm_pages_and_never_offer_undo(self):
        old = self.api.project("Synthetic old show")
        new = self.api.project("Synthetic new show")
        drive = self.api.add_drive(label="Synthetic recycled", serial="SYN-REC")
        self.api.assign(drive, old, "OLD-1", "master", start="2026-01-05")
        page = f"/drive/{drive}"
        for form in (f"{page}/recycle", f"{page}/retire"):
            self.assertNotIn("/undo", self.text(form))
        preview = self.submit(
            f"{page}/recycle/preview", form=f"{page}/recycle", project=new, label="NEW-1"
        ).get_data(as_text=True)
        self.assertNotIn("/undo", preview)
        hidden = dict(re.findall(r'<input type="hidden" name="([a-z_]+)" value="([^"]*)"', preview))
        self.assertEqual(self.web.post(f"{page}/recycle", data=hidden).status_code, 303)
        self.assertNotIn("/undo", self.text(page))
        self.assertNotIn("Undo", self.text(page))


class UndoTests(SheetNamedCase):
    def undo(self, token: str, **extra: str):
        with self.web.session_transaction() as held:
            csrf = held["csrf"]
        return self.web.post("/undo", data={"csrf": csrf, "token": token, **extra})

    def chain(self, drive: str):
        return [m for m in self.movements(drive=drive)]

    def test_undo_makes_the_correcting_write_once_and_says_so(self):
        drive, _movement, token = self.undoable()
        before = self.chain(drive)
        self.assertEqual(len(before), 2)
        self.assertIsNotNone(before[-1]["project"]["page_id"])
        response = self.undo(token)
        self.assertEqual(response.status_code, 303)
        after = self.chain(drive)
        self.assertEqual(len(after), 3)
        self.assertEqual(after[-1]["project"]["text"], SHEET_NAME)
        self.assertEqual(after[-1]["corrects"], before[-1]["id"])
        self.assertIn("Undone.", status_of(self.text(response.headers["Location"])))

    def test_undo_returns_the_row_to_the_fix_list(self):
        _drive, movement, token = self.undoable(sheet=False)
        self.assertNotIn(f'data-movement="{movement}"', self.text("/"))
        self.undo(token)
        self.assertEqual(len(rows_of(self.text("/"), "fix")), 1)

    def test_a_token_works_once(self):
        drive, _movement, token = self.undoable()
        self.assertEqual(self.undo(token).status_code, 303)
        written = len(self.chain(drive))
        replay = self.undo(token)
        self.assertEqual(replay.status_code, 400)
        self.assertIn("already used", replay.get_data(as_text=True))
        self.assertEqual(len(self.chain(drive)), written)

    def test_a_tampered_token_is_refused_without_a_write(self):
        drive, _movement, token = self.undoable()
        written = len(self.chain(drive))
        flipped = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
        for bad in (flipped, "not-a-token", ""):
            response = self.undo(bad)
            self.assertEqual(response.status_code, 400, bad)
            self.assertIn("not valid", response.get_data(as_text=True))
        self.assertEqual(len(self.chain(drive)), written)
        self.assertEqual(self.undo(token).status_code, 303)  # the real one still works

    def test_a_token_older_than_ten_minutes_is_refused_without_a_write(self):
        drive, _movement, token = self.undoable()
        written = len(self.chain(drive))
        import forms

        now = forms.clock()
        with patch("forms.clock", return_value=now + 601):
            response = self.undo(token)
        self.assertEqual(response.status_code, 400)
        self.assertIn("ten minutes", response.get_data(as_text=True))
        self.assertEqual(len(self.chain(drive)), written)
        with patch("forms.clock", return_value=now + 599):
            self.assertEqual(self.undo(token).status_code, 303)

    def test_a_token_from_another_session_is_refused(self):
        drive, _movement, token = self.undoable()
        written = len(self.chain(drive))
        stranger = self.app.test_client()
        page = stranger.get("/").get_data(as_text=True)
        del page
        with stranger.session_transaction() as held:
            csrf = held["csrf"]
        response = stranger.post("/undo", data={"csrf": csrf, "token": token})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.chain(drive)), written)

    def test_undo_without_the_csrf_token_is_forbidden(self):
        drive, _movement, token = self.undoable()
        written = len(self.chain(drive))
        self.assertEqual(self.web.post("/undo", data={"token": token}).status_code, 403)
        self.assertEqual(len(self.chain(drive)), written)
        self.assertEqual(self.web.get("/undo").status_code, 405)

    def test_undo_puts_back_the_sheet_project_name_the_movement_had(self):
        drive, _movement, token = self.undoable()
        self.assertEqual(self.undo(token).status_code, 303)
        last = self.chain(drive)[-1]
        self.assertEqual(last["project"], {"page_id": None, "text": SHEET_NAME})

    def test_undo_clears_the_project_of_a_movement_that_had_none(self):
        drive, _movement, token = self.undoable(sheet=False)
        self.assertEqual(self.undo(token).status_code, 303)
        last = self.chain(drive)[-1]
        self.assertEqual((last["project"], last["corrects"] is not None), (None, True))
        self.assertIn(f'data-movement="{last["id"]}"', self.text("/"))

    def test_the_batch_set_project_offers_one_undo_for_all_rows(self):
        project = self.api.project("Synthetic batch project")
        self.api.add_drive(label="Synthetic one", serial="SYN-ONE")
        self.api.add_drive(label="Synthetic two", serial="SYN-TWO")
        self.api.capture("OUT\nSYN-ONE\nR: Invented Courier", message=1)
        self.api.capture("OUT\nSYN-TWO\nR: Invented Courier", message=2)
        movements = [m["id"] for m in self.movements()]
        self.with_sheet_name()
        self.submit("/movements/project", form="/", project=project, movement=movements)
        del self.api.answers["/v1/movement/list"]
        token = undo_token(self.text("/"))
        self.assertEqual(self.undo(token).status_code, 303)
        for m in self.movements():
            if m["corrects"] and not any(o["corrects"] == m["id"] for o in self.movements()):
                self.assertEqual(m["project"]["text"], SHEET_NAME)
        self.assertEqual(sum(1 for m in self.movements() if m["corrects"]), 4)

    def test_an_undo_while_the_api_is_down_waits_to_send_and_the_token_is_spent(self):
        drive, _movement, token = self.undoable()
        self.api.mode = "down"
        response = self.undo(token)
        self.assertEqual(response.status_code, 202)
        self.assertIn("queued", response.get_data(as_text=True))
        self.api.mode = "up"
        self.assertEqual(self.undo(token).status_code, 400)
        self.assertIn("Project", self.text("/outbox"))
        self.assertEqual(self.chain(drive)[-1]["project"]["text"], SHEET_NAME)  # lands once
        self.assertEqual(len(self.chain(drive)), 3)


class ApprovalUndoCase(TodayCase):
    def undo(self, token: str, web=None):
        web = web or self.web
        with web.session_transaction() as held:
            csrf = held["csrf"]
        return web.post("/undo", data={"csrf": csrf, "token": token})

    def approve(self, choice: str = "new", text: str = "Synthetic undo case") -> str:
        capture = self.api.waiting_capture("IN\n" + text)
        response = self.submit(f"/inbox/{capture}/0/approve", form="/", choice=choice)
        self.assertEqual(response.status_code, 303)
        return capture

    def waiting(self, capture: str) -> bool:
        items = self.api.read("drive_inbox", DriveInboxInput)["items"]
        return any(item["capture"] == capture for item in items)


class ApprovalUndoTests(ApprovalUndoCase):
    def test_approved_and_not_a_drive_offer_undo(self):
        for message, (choice, said, offered) in enumerate(
            (
                ("new", "Approved.", True),
                ("not_a_drive", "Marked as not a drive.", True),
                ("none", "Left waiting.", False),
            ),
            1,
        ):
            capture = self.api.waiting_capture("IN\nSynthetic " + choice, message=message)
            self.submit(f"/inbox/{capture}/0/approve", form="/", choice=choice)
            html = self.text("/")
            self.assertIn(said, status_of(html))
            self.assertEqual("Undo" in status_of(html), offered)
            self.assertEqual('action="/undo"' in html, offered)

    def test_one_press_puts_the_item_back_and_says_so(self):
        for message, choice in enumerate(("new", "not_a_drive"), 1):
            capture = self.api.waiting_capture("IN\nSynthetic " + choice, message=message)
            self.submit(f"/inbox/{capture}/0/approve", form="/", choice=choice)
            response = self.undo(undo_token(self.text("/")))
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["Location"], f"/#item-approve-{capture}-0")
            html = self.text("/")
            self.assertIn("Undone. The item is waiting to be approved again.", status_of(html))
            self.assertNotIn("/undo", html)
            self.assertIn(f'id="item-approve-{capture}-0"', html)
            self.assertTrue(self.waiting(capture))
        self.assertEqual(self.api.drives(), [])  # the Drive that "new" made is gone

    def test_a_newer_record_refuses_the_undo_with_the_reason_in_plain_words(self):
        capture = self.approve()
        token = undo_token(self.text("/"))
        project = self.api.project("Synthetic later project")
        drive = self.only_drive()["id"]
        self.api.write(
            "drive_release",
            DriveReleaseInput,
            drives=[drive],
            project=project,
            party="Invented Recipient",
            party_kind="contact",
        )
        before = self.api.drive(drive)
        response = self.undo(token)
        self.assertEqual(response.status_code, 409)
        text = visible(response.get_data(as_text=True))
        self.assertIn("Not undone: Cannot undo since this Approval", text)
        self.assertIn("Synthetic undo case has a later", text)
        self.assertNotIn("custody event", text)
        self.assertNotRegex(text, ID_PATTERN)
        self.assertEqual(self.api.drive(drive), before)
        self.assertFalse(self.waiting(capture))

    def test_the_button_works_once(self):
        capture = self.approve()
        token = undo_token(self.text("/"))
        self.api.requests.clear()
        self.assertEqual(self.undo(token).status_code, 303)
        self.assertIn("/v1/drive/approve/undo", self.api.requests)
        self.api.requests.clear()
        replay = self.undo(token)
        self.assertEqual(replay.status_code, 400)
        self.assertIn("already used", replay.get_data(as_text=True))
        self.assertNotIn("/v1/drive/approve/undo", self.api.requests)
        self.assertTrue(self.waiting(capture))

    def test_the_old_form_sent_again_after_an_undo_does_not_approve_again(self):
        capture = self.api.waiting_capture("IN\nSynthetic late retry")
        url = f"/inbox/{capture}/0/approve"
        hidden = self.fields("/")
        self.submit(url, hidden=hidden, choice="new")
        self.undo(undo_token(self.text("/")))
        self.submit(url, hidden=hidden, choice="new")
        self.assertTrue(self.waiting(capture))
        self.assertEqual(self.api.drives(), [])


class ApprovalUndoOutboxTests(ApprovalUndoCase):
    def test_an_undo_while_the_api_is_down_waits_to_send_and_lands_once(self):
        capture = self.approve()
        token = undo_token(self.text("/"))
        self.api.mode = "down"
        self.assertEqual(self.undo(token).status_code, 202)
        outbox = visible(self.text("/outbox"))
        self.assertIn("Undo of an Inbox choice", outbox)
        self.assertNotIn("item=", outbox)
        self.assertNotRegex(outbox, ID_PATTERN)
        self.api.mode = "up"
        self.assertIn("Nothing is waiting", self.text("/outbox"))
        self.assertTrue(self.waiting(capture))
        self.assertEqual(self.api.drives(), [])

    def test_an_undo_waits_behind_a_queued_approval_of_the_same_item(self):
        web = create_app(self.api.client(), self.outbox, retry_interval=3600).test_client()
        capture = self.api.waiting_capture("IN\nSynthetic ordered case")
        url = f"/inbox/{capture}/0/approve"
        page = web.get("/").get_data(as_text=True)
        fields = dict(re.findall(r'<input type="hidden" name="(csrf|key)" value="([^"]*)"', page))
        self.assertEqual(web.post(url, data={**fields, "choice": "new"}).status_code, 303)
        token = undo_token(web.get("/").get_data(as_text=True))
        # The same form sent a second time while the API is down.
        self.api.mode = "down"
        self.assertEqual(web.post(url, data={**fields, "choice": "new"}).status_code, 202)
        self.api.mode = "up"
        self.assertEqual(self.undo(token, web).status_code, 202)
        entries = json.loads(Path(self.outbox).read_text())["entries"]
        self.assertEqual([e["verb"] for e in entries], ["drive_approve", "drive_approve_undo"])
        self.text("/outbox")  # the other app retries at once: oldest first
        self.assertIn("Nothing is waiting", self.text("/outbox"))
        self.assertTrue(self.waiting(capture))
        self.assertEqual(self.api.drives(), [])

    def held_app(self):
        """A second app on the same outbox that does not retry by itself."""
        return create_app(self.api.client(), self.outbox, retry_interval=3600).test_client()

    def queued_undo(self, web) -> tuple[str, str, dict[str, str]]:
        """Approve as "new", then press Undo while the API is down; the API is back on return."""
        capture = self.api.waiting_capture("IN\nSynthetic queued undo")
        url = f"/inbox/{capture}/0/approve"
        page = web.get("/").get_data(as_text=True)
        fields = dict(re.findall(r'<input type="hidden" name="(csrf|key)" value="([^"]*)"', page))
        self.assertEqual(web.post(url, data={**fields, "choice": "new"}).status_code, 303)
        token = undo_token(web.get("/").get_data(as_text=True))
        self.api.mode = "down"
        self.assertEqual(self.undo(token, web).status_code, 202)
        self.api.mode = "up"
        return capture, url, fields

    def test_a_new_choice_waits_behind_a_queued_undo_of_the_same_item(self):
        web = self.held_app()
        capture, url, fields = self.queued_undo(web)
        response = web.post(url, data={**fields, "choice": "not_a_drive"})
        self.assertEqual(response.status_code, 202)
        self.assertIn("Nothing is waiting", self.text("/outbox"))  # this app retries at once
        self.assertFalse(self.waiting(capture))  # the new choice landed after the undo
        self.assertEqual(self.api.drives(), [])

    def test_a_queued_undo_does_not_hold_back_another_item(self):
        web = self.held_app()
        self.queued_undo(web)
        other = self.api.waiting_capture("IN\nSynthetic other case", message=2)
        page = web.get("/").get_data(as_text=True)
        fields = dict(re.findall(r'<input type="hidden" name="(csrf|key)" value="([^"]*)"', page))
        response = web.post(f"/inbox/{other}/0/approve", data={**fields, "choice": "not_a_drive"})
        self.assertEqual(response.status_code, 303)
        self.assertFalse(self.waiting(other))

    def test_a_queued_undo_refused_on_retry_shows_why_and_the_item_stays_approved(self):
        capture, _url, _fields = self.queued_undo(self.held_app())
        drive = self.only_drive()["id"]
        self.api.write(
            "drive_release",
            DriveReleaseInput,
            drives=[drive],
            project=self.api.project("Synthetic later project"),
            party="Invented Recipient",
            party_kind="contact",
        )
        outbox = visible(self.text("/outbox"))
        self.assertIn("Failed: Undo of an Inbox choice", outbox)
        self.assertIn("Synthetic queued undo has a later", outbox)
        self.assertNotIn("custody event", outbox)
        self.assertNotRegex(outbox, ID_PATTERN)
        self.assertFalse(self.waiting(capture))
        self.assertEqual(len(self.api.drives()), 1)

    def test_an_undo_whose_answer_was_lost_is_recorded_once(self):
        capture = self.approve()
        token = undo_token(self.text("/"))
        real = self.api.api

        def lose(request):
            """The undo is done, then its answer is lost. It has no confirm, so "lost" mode misses it."""
            response = real(request)
            if request.path == "/v1/drive/approve/undo":
                return Response(503, {"error": "lost"})
            return response

        with patch.object(self.api, "api", lose):
            self.assertEqual(self.undo(token).status_code, 202)
        self.assertTrue(self.waiting(capture))  # it did land, the app just never heard
        self.assertIn("Nothing is waiting", self.text("/outbox"))
        self.assertTrue(self.waiting(capture))
        self.assertEqual(self.api.drives(), [])
