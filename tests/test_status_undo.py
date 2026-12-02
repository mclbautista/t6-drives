"""Focus on the next item after an action, and the plain-words status line with a single-use Undo."""

import re
from unittest.mock import patch

from t6.verbs import Done, MovementListInput
from test_plain_pages import visible
from test_today import TodayCase, rows_of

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

    def test_approving_says_so_but_has_no_undo_because_no_verb_can_reverse_it(self):
        capture = self.api.waiting_capture("IN\nSynthetic undo case")
        self.submit(f"/inbox/{capture}/0/approve", form="/", choice="new")
        html = self.text("/")
        self.assertIn("Approved.", status_of(html))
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
