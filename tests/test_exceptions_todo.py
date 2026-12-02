"""The Today to-do sections, and photos on movements, against the real API."""

import re

from support import PHOTO
from test_corrections import CorrectionCase
from test_projects import load_projects


def group(html: str, name: str) -> str:
    """The markup of one section of the Today queue."""
    found = re.search(rf'<section[^>]*data-group="{name}".*?</section>', html, re.DOTALL)
    assert found is not None, name
    return found.group(0)


def count(html: str, name: str) -> int:
    found = re.search(rf'<section[^>]*data-group="{name}"[^>]*data-count="(\d+)"', html)
    return int(found.group(1)) if found else 0


class TodoListTests(CorrectionCase):
    def test_capture_approvals_and_sheet_problems_are_separate_sections_of_today(self):
        capture = self.api.waiting_capture("IN\nSynthetic waiting case")
        self.api.import_exception(
            workbook="synthetic.xlsx", sheet="Log", row=9, reason="bad row", detail="x"
        )
        html = self.text("/")
        self.assertIn(f'data-capture="{capture}"', group(html, "approve"))
        self.assertNotIn(f'data-capture="{capture}"', group(html, "fix"))
        self.assertIn("bad row", group(html, "fix"))
        self.assertNotIn("bad row", group(html, "approve"))

    def test_the_items_are_grouped_by_what_to_do_with_a_count_for_each_group(self):
        project = self.api.project("Synthetic todo project")
        self.api.waiting_capture("OUT\nSYN-NOWHERE\nR: Invented Courier", message=5)
        self.api.waiting_capture("OUT\nSYN-NOWHERE-2\nR: Invented Courier", message=6)
        self.released_drive()
        html = self.text("/")
        self.assertEqual(count(html, "approve"), 2)
        self.assertEqual(count(html, "fix"), 1)
        self.assertEqual(count(html, "overdue"), html.count('data-item="overdue"'))
        self.assertEqual(len(re.findall(r'data-item="project"', group(html, "fix"))), 1)
        self.assertIn(f'<option value="{project}"', group(html, "fix"))

    def test_each_movement_to_fix_is_one_sentence_and_one_button(self):
        self.released_drive()
        html = self.text("/")
        items = re.findall(r"<li[^>]*data-item=.*?</li>", group(html, "fix"), re.DOTALL)
        self.assertEqual(len(items), 1)
        self.assertEqual(len(re.findall(r'<p class="todo-sentence">', items[0])), 1)
        self.assertEqual(len(re.findall(r'class="btn[^"]*"', items[0])), 1)
        self.assertIn("Set Project", items[0])

    def test_an_item_disappears_when_it_is_done_and_the_count_drops(self):
        project = self.api.project("Synthetic todo project")
        _drive, movement = self.released_drive()
        self.assertEqual(count(self.text("/"), "fix"), 1)
        self.submit(f"/movements/{movement}/project", form="/", project=project)
        html = self.text("/")
        self.assertEqual(count(html, "fix"), 0)
        self.assertNotIn(f'data-movement="{movement}"', html)

    def test_with_nothing_to_do_there_is_no_button_and_no_group(self):
        html = self.text("/")
        self.assertIn("All clear", html)
        self.assertNotIn("<form", html)
        self.assertNotIn('data-group="fix"', html)


class MovementPhotoTests(CorrectionCase):
    def test_a_movement_recorded_from_transmittal_shows_its_photo_and_opens_it(self):
        drive, movement = self.released_drive()
        capture = self.movements(drive=drive)[0]["capture"]
        html = self.text(f"/movements?drive={drive}")
        found = re.search(rf'<li[^>]*id="m-{movement}".*?</li>', html, re.DOTALL)
        assert found is not None
        item = found.group(0)
        self.assertIn(f'<a class="movement-photo" href="/captures/{capture}/photo"', item)
        self.assertIn(f'<img class="thumb" src="/captures/{capture}/photo"', item)
        self.assertEqual(self.web.get(f"/captures/{capture}/photo").data, PHOTO)

    def test_a_movement_loaded_from_the_sheets_has_no_photo(self):
        load_projects(self)
        html = self.text("/movements")
        items = re.findall(r"<li[^>]*data-movement=.*?</li>", html, re.DOTALL)
        self.assertGreater(len(items), 0)
        self.assertEqual([li for li in items if 'class="thumb"' in li], [])

    def test_a_movement_in_the_needs_a_project_list_shows_its_photo_too(self):
        self.released_drive()
        item = group(self.text("/"), "fix")
        self.assertIn('<img class="thumb"', item)
