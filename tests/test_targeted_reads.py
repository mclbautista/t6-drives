"""Pages read only the Drives they need, and the Log's label search reads the movement log once."""

import json
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from support import DriveAppCase


class TargetedReadTests(DriveAppCase):
    def setUp(self):
        super().setUp()
        self.one = self.api.project("Synthetic one")
        self.a = self.api.add_drive(label="Synthetic A", serial="SYN-A")
        self.b = self.api.add_drive(label="Synthetic B", serial="SYN-B")
        self.c = self.api.add_drive(label="Other C", serial="SYN-C")

    @contextmanager
    def asked(self, path):
        """The bodies of every request to `path` while the block runs."""
        original = self.api.api
        bodies: list[dict] = []

        def recording(request):
            if request.path == path:
                bodies.append(json.loads(request.body or b"{}"))
            return original(request)

        with patch.object(self.api, "api", side_effect=recording):
            yield bodies

    def lists(self, bodies):
        return [b for b in bodies if b.get("limit") != 1]  # not the practice-flag read

    def searches(self, bodies):
        return [b for b in bodies if not b.get("needs_project")]  # not the Today badge's read

    def test_place_from_a_page_without_versions_reads_only_the_selected_drives(self):
        # csrf and key only: no version.<id> or label.<id> fields, as from the Log
        hidden = self.fields("/drives")
        with self.asked("/v1/drive/list") as bodies:
            html = self.web.post(
                "/drives/batch/place",
                data={**hidden, "place": "BOX", "drive_id": [self.a, self.b]},
            ).get_data(as_text=True)
        reads = self.lists(bodies)  # the versions, then the labels for the results page
        self.assertTrue(reads)
        self.assertEqual([b.get("ids") for b in reads], [[self.a, self.b]] * len(reads))
        self.assertEqual(html.split("data-results", 1)[1].count("Done"), 2)
        self.assertEqual(self.api.drive(self.a)["drive"]["office_location"], "BOX")

    def test_receive_from_a_page_without_labels_reads_only_those_drives_for_their_names(self):
        hidden = self.fields("/drives")
        data = {**hidden, "project": self.one, "drive_id": [self.a, self.c]}
        data[f"label.{self.a}"] = "Synthetic A"
        with self.asked("/v1/drive/list") as bodies:
            html = self.web.post("/drives/batch/receive", data=data).get_data(as_text=True)
        self.assertEqual([b.get("ids") for b in self.lists(bodies)], [[self.c]])
        self.assertIn("Synthetic A", html)
        self.assertIn("Other C", html)

    def test_adding_a_scanned_drive_reads_the_drive_list_once(self):
        for url in ("/custody/receive", "/shipments/new"):
            hidden = self.fields(url)
            with self.asked("/v1/drive/list") as bodies:
                html = self.web.post(url, data={**hidden, "scan": "SYN-B"}).get_data(as_text=True)
            self.assertEqual(len(self.lists(bodies)), 1, url)
            self.assertRegex(html, rf'value="{self.b}"[^>]*checked', url)

    def test_the_log_searches_a_typed_label_with_one_movement_read(self):
        for message, serial in enumerate(("SYN-A", "SYN-B", "SYN-C"), 1):
            self.api.capture(f"OUT\n{serial}\nR: Invented Courier", message=message)
        with self.asked("/v1/movement/list") as bodies:
            html = self.text("/log?tab=movements&drive=Synthetic")
        searched = self.searches(bodies)
        self.assertEqual(len(searched), 1)
        self.assertEqual(sorted(searched[0]["drives"]), sorted([self.a, self.b]))
        self.assertNotIn("drive", searched[0])
        self.assertIn("Synthetic A", html)
        self.assertIn("Synthetic B", html)
        self.assertNotIn("Other C", html.split("<tbody", 1)[1])

    def test_a_typed_label_that_matches_no_drive_reads_no_movements(self):
        with self.asked("/v1/movement/list") as bodies:
            self.text("/log?tab=movements&drive=nothing-like-this")
        self.assertEqual(self.searches(bodies), [])


if __name__ == "__main__":
    unittest.main()
