"""Row selection on Drives and Log, and the batch Release, Receive and Set place actions."""

import json
import re
import unittest
from urllib.parse import parse_qs, urlparse

from support import DriveAppCase
from t6.verbs import Done, DriveListInput
from test_plain_pages import BANNED, ID_PATTERN, visible
from test_release_receive import chips


class BatchCase(DriveAppCase):
    def setUp(self):
        super().setUp()
        self.one = self.api.project("Synthetic one")
        self.a = self.api.add_drive(label="Synthetic A", serial="SYN-A")
        self.b = self.api.add_drive(label="Synthetic B", serial="SYN-B")
        self.c = self.api.add_drive(label="Synthetic C", serial="SYN-C")

    def post(self, action, drives, page="/drives", **data):
        """Post the batch form as the page renders it: its hidden fields, a label for each Drive."""
        labels = {d["id"]: d["label"] for d in self.api.drives()}
        extra = {f"label.{d}": labels.get(d, "") for d in drives}
        return self.submit(
            f"/drives/batch/{action}", form=page, drive_id=list(drives), **extra, **data
        )

    def events(self, drive):
        return self.api.drive(drive)["events"]

    def place_of(self, drive):
        return self.api.drive(drive)["drive"]["office_location"]


class SelectionColumnTests(BatchCase):
    def test_drives_rows_have_a_checkbox_each_and_a_batch_bar_with_its_four_actions(self):
        html = self.text("/drives")
        rows = html.split("<tbody", 1)[1].split("</tbody>", 1)[0]
        for drive in (self.a, self.b, self.c):
            self.assertRegex(rows, rf'type="checkbox"[^>]*name="drive_id"[^>]*value="{drive}"')
        self.assertEqual(rows.count('name="drive_id"'), 3)
        self.assertIn("data-select-all", html)
        bar = html.split("data-batch-bar", 1)[1]
        for action in ("Release…", "Receive", "Set place…", "Clear"):
            self.assertIn(action, bar)
        self.assertIn('id="batch-form"', html)
        self.assertRegex(bar, r'<option value="">Choose a Project</option>')
        self.assertRegex(
            bar, r'<option value="">Choose a place</option><option value="none">No place'
        )

    def test_log_rows_with_a_drive_have_a_checkbox_and_the_same_bar(self):
        self.api.capture("OUT\nSYN-A\nR: Invented Courier")
        html = self.text("/log")
        self.assertIn(f'name="drive_id" value="{self.a}"', html)
        self.assertIn("data-select-all", html)
        self.assertIn("data-batch-bar", html)
        for action in ("Release…", "Receive", "Set place…", "Clear"):
            self.assertIn(action, html.split("data-batch-bar", 1)[1])

    def test_the_shipments_tab_has_no_selection(self):
        self.assertNotIn('id="batch-form"', self.text("/log?tab=shipments"))

    def test_the_bar_and_rows_show_no_ids_or_system_words(self):
        for url in ("/drives", "/log"):
            text = visible(self.text(url))
            self.assertEqual(ID_PATTERN.findall(text), [], url)
            self.assertEqual([w for w in BANNED if w in text.lower()], [], url)


class BatchReleaseTests(BatchCase):
    def test_release_opens_the_shipment_form_with_each_selected_drive_added_once(self):
        response = self.post("release", [self.a, self.c, self.a])
        self.assertEqual(response.status_code, 303)
        target = urlparse(response.headers["Location"])
        self.assertEqual(target.path, "/shipments/new")
        self.assertEqual(parse_qs(target.query)["drive"], [self.a, self.c])
        self.assertEqual(chips(self.text(response.headers["Location"])), [self.a, self.c])

    def test_release_with_nothing_selected_says_so_and_goes_nowhere(self):
        response = self.post("release", [])
        self.assertEqual(response.status_code, 400)
        self.assertIn("Select at least one Drive", response.get_data(as_text=True))

    def test_a_release_post_without_the_csrf_token_is_refused(self):
        response = self.web.post("/drives/batch/release", data={"drive_id": [self.a]})
        self.assertEqual(response.status_code, 403)


class BatchReceiveTests(BatchCase):
    def receive(self, drives, **data):
        return self.post("receive", drives, project=self.one, **data)

    def test_every_selected_drive_is_received_once_and_the_result_lists_each(self):
        response = self.receive([self.a, self.b, self.a], on="2026-11-02")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        for drive in (self.a, self.b):
            [event] = self.events(drive)
            self.assertEqual((event["kind"], event["on"]), ("received", "2026-11-02"))
        self.assertEqual(self.events(self.c), [])
        results = html.split("data-results", 1)[1].split("</ul>", 1)[0]
        self.assertEqual(results.count("Done"), 2)
        self.assertIn("Synthetic A", results)
        self.assertIn("Synthetic B", results)
        self.assertNotRegex(visible(html), r"t6d_[0-9a-f]+")

    def test_a_refused_drive_is_shown_with_its_reason_beside_the_ones_that_were_done(self):
        self.api.receive(self.a, self.one)  # A is already in custody
        html = self.receive([self.a, self.b]).get_data(as_text=True)
        results = html.split("data-results", 1)[1].split("</ul>", 1)[0]
        self.assertEqual(results.count("Done"), 1)
        self.assertEqual(results.count("Refused"), 1)
        self.assertEqual(len(self.events(self.b)), 1)
        self.assertEqual(len(self.events(self.a)), 1)
        self.assertIn("result-why", results)

    def test_when_every_drive_is_refused_the_page_says_so_with_a_conflict_status(self):
        self.api.receive(self.a, self.one)
        response = self.receive([self.a])
        self.assertEqual(response.status_code, 409)
        self.assertIn("Refused", response.get_data(as_text=True))

    def test_with_the_api_down_each_write_waits_with_its_own_key_and_lands_once(self):
        hidden = self.fields("/drives")
        self.api.mode = "down"
        data = {
            **hidden,
            "project": self.one,
            "drive_id": [self.a, self.b],
            f"label.{self.a}": "Synthetic A",
            f"label.{self.b}": "Synthetic B",
        }
        html = self.web.post("/drives/batch/receive", data=data).get_data(as_text=True)
        results = html.split("data-results", 1)[1].split("</ul>", 1)[0]
        self.assertEqual(results.count("Waiting to send"), 2)
        self.assertIn("Synthetic A", results)
        with open(self.outbox) as handle:
            keys = [entry["key"] for entry in json.load(handle)["entries"]]
        self.assertEqual(len(set(keys)), 2)
        self.web.post("/drives/batch/receive", data=data)  # the same form again, the same writes
        with open(self.outbox) as handle:
            self.assertEqual(len(json.load(handle)["entries"]), 2)
        self.api.mode = "up"
        self.web.get("/outbox")
        self.assertEqual([len(self.events(d)) for d in (self.a, self.b)], [1, 1])

    def test_no_project_chosen_is_refused_and_nothing_is_recorded(self):
        response = self.post("receive", [self.a], project="")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Choose a Project", response.get_data(as_text=True))
        self.assertEqual(self.events(self.a), [])

    def test_nothing_selected_is_asked_for_again(self):
        response = self.receive([])
        self.assertEqual(response.status_code, 400)
        self.assertIn("Select at least one Drive", response.get_data(as_text=True))

    def test_a_missing_csrf_token_or_key_is_refused(self):
        data = {"drive_id": [self.a], "project": self.one}
        self.assertEqual(self.web.post("/drives/batch/receive", data=data).status_code, 403)
        hidden = self.fields("/drives")
        del hidden["key"]
        self.assertEqual(
            self.web.post("/drives/batch/receive", data={**hidden, **data}).status_code, 400
        )
        self.assertEqual(self.events(self.a), [])

    def test_a_form_posted_from_another_origin_is_refused(self):
        response = self.web.post(
            "/drives/batch/receive",
            data={**self.fields("/drives"), "drive_id": [self.a], "project": self.one},
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(response.status_code, 403)

    def test_the_log_page_form_works_the_same_way(self):
        self.api.capture("OUT\nSYN-A\nR: Invented Courier")
        response = self.post("receive", [self.b], page="/log", project=self.one)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.events(self.b)), 1)


class BatchPlaceTests(BatchCase):
    def set_place(self, drives, place="SHELF", page="/drives", **data):
        return self.post("place", drives, page=page, place=place, **data)

    def test_each_selected_drive_gets_the_place_and_the_result_lists_each(self):
        response = self.set_place([self.a, self.b, self.a])
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [self.place_of(d) for d in (self.a, self.b, self.c)], ["SHELF", "SHELF", None]
        )
        results = html.split("data-results", 1)[1].split("</ul>", 1)[0]
        self.assertEqual(results.count("Done"), 2)
        self.assertNotRegex(visible(html), r"t6d_[0-9a-f]+")

    def test_a_drive_changed_since_the_page_was_read_is_refused_and_the_rest_are_done(self):
        version = {d["id"]: d["version"] for d in self.api.drives()}
        self.api.edit_drive(self.a, remarks="Synthetic edit after the page was read")
        data = {f"version.{d}": version[d] for d in (self.a, self.b)}
        html = self.set_place([self.a, self.b], **data).get_data(as_text=True)
        results = html.split("data-results", 1)[1].split("</ul>", 1)[0]
        self.assertEqual((results.count("Done"), results.count("Refused")), (1, 1))
        self.assertIsNone(self.place_of(self.a))
        self.assertEqual(self.place_of(self.b), "SHELF")

    def test_a_blank_place_clears_it_and_an_unknown_place_is_refused_up_front(self):
        self.set_place([self.a])
        self.assertEqual(self.place_of(self.a), "SHELF")
        self.set_place([self.a], place="none")  # "No place", chosen on purpose
        self.assertIn(self.place_of(self.a), (None, ""))
        for bad in ("ATTIC", ""):  # an unknown place, and the "Choose a place" default
            self.set_place([self.a], place="SHELF")
            response = self.set_place([self.a], place=bad)
            self.assertEqual(response.status_code, 400, bad)
            self.assertIn("Choose a place", response.get_data(as_text=True))
            self.assertEqual(self.place_of(self.a), "SHELF", bad)  # nothing was cleared
        self.assertEqual(self.post("place", [self.a]).status_code, 400)  # no place sent at all

    def test_with_the_api_down_each_write_waits_with_its_own_key_and_lands_once(self):
        hidden = self.fields("/drives")
        self.api.mode = "down"
        data = {
            **hidden,
            "place": "BOX",
            "drive_id": [self.a, self.b],
            f"label.{self.a}": "Synthetic A",
        }
        html = self.web.post("/drives/batch/place", data=data).get_data(as_text=True)
        results = html.split("data-results", 1)[1].split("</ul>", 1)[0]
        self.assertEqual(results.count("Waiting to send"), 2)
        with open(self.outbox) as handle:
            keys = [entry["key"] for entry in json.load(handle)["entries"]]
        self.assertEqual(len(set(keys)), 2)
        self.web.post("/drives/batch/place", data=data)
        with open(self.outbox) as handle:
            self.assertEqual(len(json.load(handle)["entries"]), 2)
        self.api.mode = "up"
        self.web.get("/outbox")
        self.assertEqual([self.place_of(d) for d in (self.a, self.b)], ["BOX", "BOX"])

    def test_the_keys_of_one_form_differ_between_receive_and_place_for_the_same_drive(self):
        hidden = self.fields("/drives")
        self.api.mode = "down"
        base = {**hidden, "drive_id": [self.a], "project": self.one, "place": "BOX"}
        self.web.post("/drives/batch/receive", data=base)
        self.web.post("/drives/batch/place", data=base)
        with open(self.outbox) as handle:
            keys = [entry["key"] for entry in json.load(handle)["entries"]]
        self.assertEqual(len(set(keys)), 2)

    def test_a_missing_csrf_token_is_refused_and_nothing_is_changed(self):
        response = self.web.post("/drives/batch/place", data={"drive_id": [self.a], "place": "BOX"})
        self.assertEqual(response.status_code, 403)
        self.assertIsNone(self.place_of(self.a))

    def test_from_the_log_each_drive_is_checked_against_the_version_read_at_submit(self):
        self.api.capture("OUT\nSYN-A\nR: Invented Courier")
        hidden = self.fields("/log")
        listed = self.api.read("drive_list", DriveListInput)
        for drive in listed["drives"]:  # the API's list says Drive A is at another version
            if drive["id"] == self.a:
                drive["version"] = "stale0000000"
        self.api.answers["/v1/drive/list"] = Done(result=listed).model_dump(mode="json")
        data = {**hidden, "place": "BOX", "drive_id": [self.a, self.b]}
        html = self.web.post("/drives/batch/place", data=data).get_data(as_text=True)
        results = html.split("data-results", 1)[1].split("</ul>", 1)[0]
        self.assertEqual((results.count("Done"), results.count("Refused")), (1, 1))
        self.assertIsNone(self.place_of(self.a))
        self.assertEqual(self.place_of(self.b), "BOX")

    def test_the_result_page_offers_a_way_back(self):
        html = self.set_place([self.a]).get_data(as_text=True)
        self.assertRegex(html, r'href="/drives"')
        self.assertIsNone(re.search(r"Custody recorded", html))


if __name__ == "__main__":
    unittest.main()
