"""The Drive page: where the Drive is now, one primary action, one history, edits on request."""

import re
import unittest
from datetime import UTC, date, datetime, timedelta

from support import DriveAppCase
from t6.verbs import DriveReleaseInput, DriveRetireInput

import present


class DrivePageCase(DriveAppCase):
    def setUp(self):
        super().setUp()
        self.project = self.api.project("Synthetic violet")

    def page(self, drive: str) -> str:
        return self.text(f"/drive/{drive}")

    def released(self, **facts) -> tuple[str, str]:
        drive = self.api.add_drive(label="Synthetic master", serial="SYN-MASTER", **facts)
        since = (datetime.now(UTC).date() - timedelta(days=30)).isoformat()
        self.api.receive(drive, self.project, on="2026-09-01")
        self.api.write(
            "drive_release",
            DriveReleaseInput,
            drives=[drive],
            project=self.project,
            party="Invented Courier",
            party_kind="contact",
            on=since,
        )
        return drive, since

    def links(self, html: str) -> list[tuple[str, str]]:
        return [
            (href, re.sub(r"<[^>]+>", "", text).strip())
            for href, text in re.findall(r'<a [^>]*href="([^"]*)"[^>]*>(.*?)</a>', html, re.DOTALL)
        ]


class PrimaryActionTests(DrivePageCase):
    def primary(self, drive: str) -> list[tuple[str, str]]:
        html = self.page(drive)
        return re.findall(r'<a class="btn btn--primary" href="([^"]*)">([^<]*)</a>', html)

    def test_a_drive_in_custody_offers_release(self):
        drive = self.api.add_drive(label="Synthetic in", serial="SYN-IN")
        self.api.receive(drive, self.project)
        self.assertEqual(self.primary(drive), [(f"/shipments/new?drive={drive}", "Release")])

    def test_a_released_drive_offers_receive_back(self):
        drive, _ = self.released()
        self.assertEqual(
            self.primary(drive), [(f"/drive/{drive}/custody?kind=returned", "Receive back")]
        )

    def test_a_drive_with_no_movements_offers_record_custody(self):
        drive = self.api.add_drive(label="Synthetic unknown")
        self.assertEqual(self.primary(drive), [(f"/drive/{drive}/custody", "Record custody")])

    def test_a_retired_drive_offers_no_custody_action(self):
        drive = self.api.add_drive(label="Synthetic gone")
        self.api.receive(drive, self.project)
        self.api.write(
            "drive_retire", DriveRetireInput, drive=drive, project=self.project, reason="dead"
        )
        html = self.page(drive)
        self.assertEqual(self.primary(drive), [])
        shown = re.sub(r"<script>.*?</script>", "", html, flags=re.DOTALL)  # the command bar's list
        for absent in ("Release<", "Receive back", "Record custody"):
            self.assertNotIn(absent, shown)
        self.assertIn(f'href="/drive/{drive}/edit"', html)

    def test_the_header_has_breadcrumb_title_serial_edit_and_more(self):
        drive, _ = self.released()
        html = self.page(drive)
        self.assertIn('<a href="/drives">Drives</a> /', html)
        self.assertRegex(html, r"<h1>Synthetic master</h1>")
        self.assertRegex(
            html,
            r'<button[^>]*data-copy="SYN-MASTER"[^>]*>(<span[^>]*>Serial: </span>)?SYN-MASTER</button>',
        )
        self.assertIn((f"/drive/{drive}/edit", "Edit"), self.links(html))

    def test_the_more_menu_holds_contents_qr_recycle_and_movements_without_javascript(self):
        drive = self.api.add_drive(label="Synthetic menu", ownership_known=False)
        html = self.page(drive)
        menu = html.split('<details class="more"', 1)[1].split("</details>", 1)[0]
        for href, name in (
            (f"/drive/{drive}/catalog", "Contents"),
            (f"/drive/{drive}/recycle", "Recycle"),
            (f"/log?tab=movements&drive={drive}", "Movements"),
        ):
            self.assertIn((href, name), self.links(menu))
        self.assertIn(f'action="/drive/{drive}/qr"', menu)
        self.assertIn(">Add QR<", menu)
        t6 = self.api.add_drive(label="Synthetic t6", ownership_known=True)
        menu = self.page(t6).split('<details class="more"', 1)[1].split("</details>", 1)[0]
        self.assertIn((f"/drive/{t6}/qr", "QR label"), self.links(menu))

    def test_add_qr_from_the_menu_still_posts(self):
        drive = self.api.add_drive(label="Synthetic menu", ownership_known=False)
        response = self.submit(f"/drive/{drive}/qr", form=f"/drive/{drive}")
        self.assertIn(response.status_code, (200, 303))
        self.assertIsNotNone(self.api.drive(drive)["drive"]["qr_code"])


class NowStripTests(DrivePageCase):
    def strip(self, drive: str) -> dict[str, str]:
        html = self.page(drive)
        block = html.split('<dl class="now">', 1)[1].split("</dl>", 1)[0]
        pairs = re.findall(r"<dt>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", block, re.DOTALL)
        return {k: re.sub(r"<[^>]+>", "", v).strip() for k, v in pairs}

    def test_a_released_drive_shows_status_holder_since_project_and_place(self):
        drive, since = self.released(office_location="SHELF")
        self.api.assign(drive, self.project, "master", "master", start="2026-09-02")
        strip = self.strip(drive)
        self.assertIn("Released", strip["Status"])
        self.assertEqual(strip["With"], "Invented Courier")
        self.assertEqual(strip["Since"], f"{present.human_date(since)} · 30 days")
        self.assertEqual(strip["Project"], "Synthetic violet")
        self.assertEqual(strip["Place"], "SHELF")

    def test_a_drive_in_custody_shows_where_it_is_and_no_project_when_none_is_open(self):
        drive = self.api.add_drive(label="Synthetic in", office_location="CABINET")
        self.api.receive(drive, self.project, on="2026-11-02")
        strip = self.strip(drive)
        self.assertIn("In custody", strip["Status"])
        self.assertEqual(strip["At"], "CABINET")
        self.assertEqual(strip["Since"], "2 Nov 2026 · " + present_days("2026-11-02"))
        self.assertEqual(strip["Project"], "No open Project use")
        self.assertEqual(strip["Place"], "CABINET")
        bare = self.api.add_drive(label="Synthetic bare")
        self.api.receive(bare, self.project, on="2026-11-02")
        self.assertEqual((self.strip(bare)["At"], self.strip(bare)["Place"]), ("—", "—"))

    def test_the_details_card_and_the_conflict_table_name_a_studio_owner_alike(self):
        from drive_page import ownership_text

        record = {"ownership": "studio", "owner_studio_id": "studio-1"}
        self.assertEqual(ownership_text(record), "studio-1")
        self.assertEqual(ownership_text({"ownership": "studio", "owner_studio_id": None}), "Studio")

    def test_a_drive_with_no_movements_shows_unknown_and_dashes(self):
        drive = self.api.add_drive(label="Synthetic unknown")
        strip = self.strip(drive)
        self.assertIn("Unknown", strip["Status"])
        self.assertEqual(strip["Since"], "—")


def present_days(day: str) -> str:
    """Days since `day` as the page counts them (from the UTC day, see `present.days_since`)."""
    n = (datetime.now(UTC).date() - date.fromisoformat(day)).days
    return "today" if n == 0 else f"{n} day" + ("" if n == 1 else "s")


class HistoryTests(DrivePageCase):
    def test_custody_and_project_use_are_one_timeline_newest_first_undated_last(self):
        drive, since = self.released()
        self.api.assign(
            drive, self.project, "master", "master", start="2026-09-02", end="2026-09-20"
        )
        self.api.legacy_assignment(drive, "Synthetic text only")  # started 2024-01-01
        html = self.page(drive)
        history = html.split('id="history"', 1)[1].split("</section>", 1)[0]
        order = [
            history.index(present.human_date(since)),
            history.index("20 Sep 2026"),
            history.index("2 Sep 2026"),
            history.index("1 Sep 2026"),
            history.index("1 Jan 2024"),
        ]
        self.assertEqual(order, sorted(order))
        for text in (
            "Released to Invented Courier",
            "Received",
            "Project use started",
            "Project use ended",
        ):
            self.assertIn(text, history)
        self.assertIn(("/log?tab=movements&drive=" + drive, "Full log"), self.links(history))

    def test_a_movement_without_a_date_comes_last_and_internal_ids_and_noise_are_left_out(self):
        drive = self.api.add_drive(label="Synthetic undated")
        self.api.legacy_undated_receipt(drive, self.project)
        self.api.legacy_shipment(drive, self.project, "ship-1")
        html = self.page(drive)
        history = html.split('id="history"', 1)[1].split("</section>", 1)[0]
        text = re.sub(r"<[^>]+>", " ", history)
        for noise in (
            "t6n_",
            "t6d_",
            "t6p_",
            "Recorded by",
            "Unknown reason",
            "Unknown date",
            "Business date",
        ):
            self.assertNotIn(noise, text)
        self.assertLess(text.index("1 Jan 2024"), text.index("—"))
        self.assertIn("Shipment of 1 Jan 2024", text)
        self.assertNotIn("Synthetic undated", text)


class DetailsAndProjectUseTests(DrivePageCase):
    def test_details_card_shows_serial_ownership_place_review_and_one_ids_disclosure(self):
        drive = self.api.add_drive(
            label="Synthetic details",
            serial="SYN-D",
            suspected_serial="SYN-CHECK",
            needs_review=True,
            ownership_known=False,
        )
        html = self.page(drive)
        card = html.split('id="details"', 1)[1].split("</section>", 1)[0]
        for text in ("SYN-D", "SYN-CHECK", "Confirm serial", "Needs review", "Unknown ownership"):
            self.assertIn(text, card)
        self.assertIn((f"/drive/{drive}/edit", "Edit"), self.links(card))
        self.assertEqual(html.count("<summary>Details</summary>"), 1)
        self.assertIn(drive, card.split("<summary>Details</summary>", 1)[1])

    def test_place_and_ownership_are_changed_on_request_through_the_existing_endpoint(self):
        drive = self.api.add_drive(label="Synthetic place", ownership_known=False)
        html = self.page(drive)
        form = html.split(f'action="/drive/{drive}/place"', 1)[0].rsplit("<details", 1)[1]
        self.assertNotIn("open", form.split(">", 1)[0])  # collapsed until asked for
        response = self.submit(
            f"/drive/{drive}/place", form=f"/drive/{drive}", place="BOX", ownership="t6"
        )
        self.assertEqual(response.status_code, 303)
        record = self.api.drive(drive)["drive"]
        self.assertEqual((record["office_location"], record["ownership"]), ("BOX", "t6"))

    def test_project_use_lists_open_uses_with_end_and_add_posting_to_the_existing_endpoints(self):
        drive = self.api.add_drive(label="Synthetic use")
        page = f"/drive/{drive}"
        card = self.page(drive).split('id="project-use"', 1)[1].split("</section>", 1)[0]
        self.assertIn("No open Project use", card)
        added = self.submit(
            page + "/assignments",
            form=page,
            project=self.project,
            label="A1",
            role="master",
            start="2026-11-01",
        )
        self.assertEqual(added.status_code, 303)
        card = self.page(drive).split('id="project-use"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Synthetic violet", card)
        self.assertIn(f'action="/drive/{drive}/assignments/1/end"', card)
        ended = self.submit(page + "/assignments/1/end", form=page, end="2026-11-05")
        self.assertEqual(ended.status_code, 303)
        card = self.page(drive).split('id="project-use"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("/end", card)
        self.assertIn("Project use ended", self.page(drive))

    def test_retire_sits_in_the_danger_zone_as_a_link_to_the_confirm_screen(self):
        drive = self.api.add_drive(label="Synthetic retire")
        html = self.page(drive)
        zone = html.split('class="danger"', 1)[1]
        self.assertIn((f"/drive/{drive}/retire", "Retire…"), self.links(zone))
        self.assertEqual(html.count(f'href="/drive/{drive}/retire"'), 1)


class ConflictDiffTests(DrivePageCase):
    def test_an_edit_conflict_lists_each_changed_field_before_and_now(self):
        drive = self.api.add_drive(label="Synthetic one", brand="Old Brand", remarks="same")
        url = f"/drive/{drive}/edit"
        opened = self.fields(url)
        self.api.edit_drive(drive, brand="Their Brand")
        response = self.submit(url, hidden=opened, label="Mine", brand="My Brand")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 409)
        diff = html.split('id="conflict"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Brand", diff)
        self.assertIn("Old Brand", diff)
        self.assertIn("Their Brand", diff)
        self.assertNotIn("Remarks", diff)
        self.assertNotIn("Label", diff)

    def test_a_place_conflict_rerenders_the_drive_with_before_and_now_for_place(self):
        drive = self.api.add_drive(label="Synthetic raced", office_location="SHELF")
        hidden = self.fields(f"/drive/{drive}")
        self.api.edit_drive(drive, office_location="BOX")
        response = self.submit(f"/drive/{drive}/place", hidden=hidden, place="TABLE")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 409)
        self.assertIn("<h1>Synthetic raced</h1>", html)
        diff = html.split('id="conflict"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Office location", diff)
        self.assertIn("SHELF", diff)
        self.assertIn("BOX", diff)
        self.assertEqual(self.api.drive(drive)["drive"]["office_location"], "BOX")


if __name__ == "__main__":
    unittest.main()
