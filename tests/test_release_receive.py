"""Release Drives and Record custody over a pile of Drives: scan-to-add without JavaScript."""

import json
import re
import unittest

from support import DriveAppCase
from test_plain_pages import BANNED, ID_PATTERN, visible


def chips(html: str) -> list[str]:
    """The Drive IDs a rendered form will post as its added Drives (chips, not the checklist)."""
    block = html.split("data-chips", 1)[1].split("</ul>", 1)[0] if "data-chips" in html else ""
    return re.findall(r'name="drive_id" value="([^"]+)"', block)


class ReleaseFormTests(DriveAppCase):
    def setUp(self):
        super().setUp()
        self.one = self.api.project("Synthetic one")
        self.a = self.api.add_drive(label="Synthetic A", serial="SYN-A")
        self.b = self.api.add_drive(label="Synthetic B", serial="SYN-B", qr_code="QR-B")
        self.c = self.api.add_drive(label="Synthetic C", serial="SYN-C")

    def add(self, scan, drives=(), **data):
        return self.submit("/shipments/new", action="add", scan=scan, drive_id=list(drives), **data)

    def test_the_drive_in_the_link_is_already_added_and_unknown_ones_are_ignored(self):
        html = self.text(f"/shipments/new?drive={self.a}&drive=t6d_{'0' * 32}")
        self.assertEqual(chips(html), [self.a])
        self.assertIn("Synthetic A", html.split("data-chips", 1)[1])
        self.assertEqual(chips(self.text("/shipments/new")), [])

    def test_the_form_is_called_release_drives_and_asks_for_a_recipient_in_plain_words(self):
        html = self.text("/shipments/new")
        self.assertIn("<h1>Release drives</h1>", html)
        self.assertIn("Recipient", html)
        self.assertIn("data-person-picker", html)
        self.assertIn("Add new person", html)
        self.assertIn("Pick from list", html)
        for gone in ("page ID or name", "Party (", "Existing party kind"):
            self.assertNotIn(gone, html)

    def test_scanning_a_serial_a_label_or_a_qr_code_adds_that_drive(self):
        for code, drive in (
            ("SYN-A", self.a),
            ("syn-a", self.a),
            ("Synthetic B", self.b),
            ("QR-B", self.b),
            ("https://drives.example/qr/QR-B", self.b),
            (self.c, self.c),
        ):
            response = self.add(code)
            self.assertEqual(response.status_code, 200, code)
            self.assertEqual(chips(response.get_data(as_text=True)), [drive], code)

    def test_adding_keeps_the_drives_already_added_and_duplicates_collapse(self):
        html = self.add("SYN-B", [self.a]).get_data(as_text=True)
        self.assertEqual(chips(html), [self.a, self.b])
        html = self.add("SYN-A\nSYN-A", [self.a, self.b]).get_data(as_text=True)
        self.assertEqual(chips(html), [self.a, self.b])

    def test_the_scan_box_takes_several_lines_without_javascript(self):
        for url in ("/shipments/new", "/custody/receive"):
            html = self.text(url)
            self.assertRegex(
                html, r'<textarea id="f-scan" name="scan"[^>]*data-scan-input></textarea>'
            )
        html = self.add("SYN-A\nSYN-B\nSYN-C").get_data(as_text=True)
        self.assertEqual(chips(html), [self.a, self.b, self.c])

    def test_a_pasted_list_adds_every_matching_drive(self):
        html = self.add("SYN-A\r\nSYN-C\n\nQR-B\n").get_data(as_text=True)
        self.assertEqual(chips(html), [self.a, self.c, self.b])
        self.assertNotIn('<li class="scan-error">', html)

    def test_an_unknown_code_is_shown_next_to_the_chips_and_nothing_is_lost(self):
        html = self.add("SYN-C\nNOPE-1", [self.a]).get_data(as_text=True)
        self.assertEqual(chips(html), [self.a, self.c])
        self.assertIn("NOPE-1: no drive with this serial", html)
        self.assertNotIn("SYN-C: no drive with this serial</li>", html)

    def test_a_label_shared_by_two_drives_adds_neither_and_says_to_scan_the_serial(self):
        twin = self.api.add_drive(label="Synthetic A", serial="SYN-TWIN")
        html = self.add("Synthetic A\nSYN-C", [self.b]).get_data(as_text=True)
        self.assertEqual(chips(html), [self.b, self.c])
        self.assertIn("Synthetic A: more than one drive has this label; scan the serial", html)
        self.assertEqual(chips(self.add("SYN-TWIN").get_data(as_text=True)), [twin])
        self.assertEqual(chips(self.add("SYN-A").get_data(as_text=True)), [self.a])

    def test_the_release_button_counts_the_added_drives(self):
        self.assertIn(">Release drives</button>", self.text("/shipments/new"))
        self.assertIn(">Release 1 drive</button>", self.text(f"/shipments/new?drive={self.a}"))
        html = self.add("SYN-A\nSYN-B").get_data(as_text=True)
        self.assertIn(">Release 2 drives</button>", html)

    def test_a_code_is_never_echoed_unescaped(self):
        html = self.add("<b>x</b>").get_data(as_text=True)
        self.assertNotIn("<b>x</b>", html)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;: no drive with this serial", html)

    def test_removing_a_chip_without_javascript_drops_that_drive_only(self):
        response = self.submit("/shipments/new", drive_id=[self.a, self.b], remove=self.a)
        self.assertEqual(chips(response.get_data(as_text=True)), [self.b])

    def test_a_drive_ticked_in_the_list_is_added_too(self):
        html = self.text(f"/shipments/new?drive={self.a}")
        self.assertRegex(html, rf'type="checkbox" name="drive_id" value="{self.a}"[^>]* checked')
        self.assertNotRegex(html, rf'type="checkbox" name="drive_id" value="{self.b}"[^>]* checked')

    def release(self, drives, **data):
        fields = {"project": self.one, "person": "Invented Person", "on": "2026-11-03", **data}
        return self.submit("/shipments/new", form="/shipments/new", drive_id=drives, **fields)

    def test_releasing_to_a_person_is_one_shipment_with_a_manifest(self):
        response = self.release([self.a, self.b])
        self.assertEqual(response.status_code, 303)
        location = response.headers["Location"]
        self.assertRegex(location, r"^/shipments/shipment-[0-9a-f]{32}$")
        html = self.text(location)
        self.assertIn("contact: Invented Person", html)
        self.assertEqual(len(re.findall(r"<tr data-drive-id=", html)), 2)
        self.assertIn("Print manifest", html)

    def test_releasing_one_drive_from_its_link_makes_a_shipment_too(self):
        page = f"/shipments/new?drive={self.a}"
        response = self.submit(
            "/shipments/new",
            form=page,
            drive_id=chips(self.text(page)),
            project=self.one,
            person="Invented Person",
        )
        self.assertEqual(response.status_code, 303)
        self.assertRegex(response.headers["Location"], r"^/shipments/shipment-")
        self.assertEqual(self.api.drive(self.a)["drive"]["status"], "released")

    def test_a_studio_can_receive_instead_of_a_person(self):
        response = self.release([self.a], person="", studio="Invented Studio")
        self.assertIn("studio: Invented Studio", self.text(response.headers["Location"]))

    def test_a_recipient_is_needed_and_the_chips_stay_on_the_form(self):
        response = self.release([self.a, self.b], person="")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Choose the Recipient", html)
        self.assertEqual(chips(html), [self.a, self.b])
        self.assertEqual(self.api.drive(self.a)["events"], [])

    def test_a_code_still_in_the_scan_box_is_added_when_releasing(self):
        response = self.release([self.a], scan="SYN-C")
        self.assertEqual(response.status_code, 200)  # the form is shown again to be checked
        self.assertEqual(chips(response.get_data(as_text=True)), [self.a, self.c])
        self.assertEqual(self.api.drive(self.c)["events"], [])


class ReceiveTests(DriveAppCase):
    URL = "/custody/receive"

    def setUp(self):
        super().setUp()
        self.one = self.api.project("Synthetic one")
        self.a = self.api.add_drive(label="Synthetic A", serial="SYN-A")
        self.b = self.api.add_drive(label="Synthetic B", serial="SYN-B")
        self.c = self.api.add_drive(label="Synthetic C", serial="SYN-C")

    def events(self, drive):
        return self.api.drive(drive)["events"]

    def record(self, drives, kind="received", **data):
        return self.submit(
            self.URL, action="record", kind=kind, drive_id=drives, project=self.one, **data
        )

    def test_the_form_has_the_scan_box_the_list_and_the_two_kinds(self):
        html = self.text(self.URL)
        for shown in ("Record custody", "Pick from list", "data-person-picker"):
            self.assertIn(shown, html)
        for kind in ("received", "returned"):
            self.assertIn(f"<option>{kind}</option>", html)
        self.assertNotIn("<option>retired</option>", html)
        self.assertEqual(chips(self.text(f"{self.URL}?drive={self.b}")), [self.b])

    def test_scanning_and_pasting_work_as_on_the_release_form(self):
        html = self.submit(
            self.URL, action="add", scan="SYN-A\nSYN-B\nNOPE", drive_id=[self.c]
        ).get_data(as_text=True)
        self.assertEqual(chips(html), [self.c, self.a, self.b])
        self.assertIn("NOPE: no drive with this serial", html)

    def test_every_drive_gets_its_own_event_and_the_result_lists_each(self):
        response = self.record([self.a, self.b, self.a], on="2026-11-02")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        for drive in (self.a, self.b):
            [event] = self.events(drive)
            self.assertEqual((event["kind"], event["on"]), ("received", "2026-11-02"))
        self.assertEqual(self.events(self.c), [])
        self.assertIn("Synthetic A", html)
        self.assertIn("Synthetic B", html)
        self.assertEqual(html.count("Done"), 2)
        self.assertNotRegex(html, r"t6d_[0-9a-f]+</")

    def test_one_refused_drive_does_not_stop_the_others_and_is_shown_with_its_reason(self):
        self.record([self.a])
        html = self.record([self.a, self.b]).get_data(as_text=True)  # A is already in custody
        self.assertEqual(len(self.events(self.a)), 1)
        self.assertEqual(len(self.events(self.b)), 1)
        self.assertIn("Refused", html)
        self.assertIn("Cannot receive a Drive (in custody)", html)
        self.assertEqual(html.count("Done"), 1)

    def test_returning_uses_the_return_write(self):
        self.record([self.a])
        self.api.write(
            "drive_release",
            __import__("t6.verbs", fromlist=["x"]).DriveReleaseInput,
            drives=[self.a],
            project=self.one,
            party="Invented Studio",
            party_kind="studio",
        )
        self.record([self.a], kind="returned", person="Invented Person")
        self.assertEqual(
            [e["kind"] for e in self.events(self.a)], ["received", "released", "returned"]
        )
        self.assertEqual(self.events(self.a)[-1]["party"]["ref"]["text"], "Invented Person")

    def test_a_shared_label_is_not_guessed_on_the_receive_form_either(self):
        self.api.add_drive(label="Synthetic A", serial="SYN-TWIN")
        html = self.submit(self.URL, action="add", scan="Synthetic A", drive_id=[]).get_data(
            as_text=True
        )
        self.assertEqual(chips(html), [])
        self.assertIn("more than one drive has this label; scan the serial", html)

    def test_when_nothing_is_added_the_form_comes_back_with_a_reason(self):
        response = self.record([])
        self.assertEqual(response.status_code, 400)
        self.assertIn("Add at least one Drive", response.get_data(as_text=True))

    def test_when_the_api_is_down_each_write_waits_with_its_own_key_and_lands_once(self):
        hidden = self.fields(self.URL)
        self.api.mode = "down"
        data = {
            **hidden,
            "action": "record",
            "kind": "received",
            "project": self.one,
            "drive_id": [self.a, self.b],
            f"label.{self.a}": "Synthetic A",
            f"label.{self.b}": "Synthetic B",
        }
        response = self.web.post(self.URL, data=data)
        html = response.get_data(as_text=True)
        results = html.split("data-results", 1)[1].split("</ul>", 1)[0]
        self.assertEqual(results.count("Waiting to send"), 2)
        self.assertIn("Synthetic A", html)
        with open(self.outbox) as handle:
            keys = [entry["key"] for entry in json.load(handle)["entries"]]
        self.assertEqual(len(keys), 2)
        self.assertEqual(len(set(keys)), 2)
        self.web.post(self.URL, data=data)  # the same form again is the same writes
        with open(self.outbox) as handle:
            self.assertEqual(len(json.load(handle)["entries"]), 2)
        self.api.mode = "up"
        self.web.get("/outbox")
        self.assertEqual([len(self.events(d)) for d in (self.a, self.b)], [1, 1])

    def test_the_drive_page_link_preselects_the_kind_on_the_single_drive_form(self):
        url = f"/drive/{self.a}/custody"
        self.assertIn("<option selected>returned</option>", self.text(url + "?kind=returned"))
        self.assertNotIn("<option selected>", self.text(url))

    def test_the_single_drive_forms_still_work(self):
        url = f"/drive/{self.a}/custody"
        response = self.submit(url, kind="received", project=self.one)
        self.assertEqual(response.headers["Location"], "/drive/" + self.a)
        response = self.submit(
            f"/drive/{self.a}/retire", kind="retired", project=self.one, reason="dead"
        )
        self.assertEqual(response.headers["Location"], "/drive/" + self.a)

    def test_the_pages_with_chips_errors_and_results_show_no_id_and_no_system_word(self):
        pages = [
            self.web.get(f"{self.URL}?drive={self.a}"),
            self.submit(self.URL, action="add", scan="NOPE", drive_id=[self.a]),
            self.record([self.a]),
            self.record([self.a]),  # refused: already in custody
            self.web.get(f"/shipments/new?drive={self.a}"),
        ]
        for page in pages:
            text = visible(page.get_data(as_text=True))
            self.assertEqual(ID_PATTERN.findall(text), [])
            self.assertEqual([w for w in BANNED if w in text.lower()], [])


if __name__ == "__main__":
    unittest.main()
