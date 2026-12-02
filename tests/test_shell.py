"""The shell every page shares: black header, four tabs, Today count, Waiting to send, practice stripe."""

import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from support import DriveAppCase
from t6.drives.practice import apply_live_setting
from t6.verbs import DriveReleaseInput

TABS = (("Today", "/"), ("Drives", "/drives"), ("Projects", "/projects"), ("Log", "/log"))


def header(html: str) -> str:
    return html.split("<header", 1)[1].split("</header>", 1)[0]


def tabs(html: str) -> list[tuple[str, str, bool]]:
    """Each main tab as (visible name, href, marked as the current page)."""
    nav = html.split('<nav aria-label="Main">', 1)[1].split("</nav>", 1)[0]
    found = []
    for attrs, inner in re.findall(r"<a ([^>]*)>(.*?)</a>", nav, re.DOTALL):
        href = re.search(r'href="([^"]*)"', attrs)
        assert href is not None
        name = re.sub(
            r"<[^>]*>", "", re.sub(r'<span class="count-badge".*?</span>', "", inner)
        ).strip()
        found.append((name, href.group(1), 'aria-current="page"' in attrs))
    return found


def badge(html: str) -> str | None:
    found = re.search(r'<span class="count-badge"[^>]*>(\d+)</span>', header(html))
    return found.group(1) if found else None


class FourTabNavTests(DriveAppCase):
    def test_every_page_has_the_black_header_mark_wordmark_and_exactly_four_tabs(self):
        drive = self.api.add_drive(label="Synthetic shell drive", serial="SYN-SH")
        urls = [
            "/",
            "/drives",
            "/log",
            "/projects",
            "/new",
            "/exceptions/report",
            "/outbox",
            "/log?tab=shipments",
            f"/drive/{drive}",
            f"/drive/{drive}/edit",
            f"/drive/{drive}/custody",
        ]
        for url in urls:
            html = self.text(url)
            top = header(html)
            self.assertIn("/static/img/t6-mark.png", top, url)
            self.assertIn(">Drives</a>", top.split("<nav", 1)[0].replace("DRIVES", "Drives"), url)
            self.assertEqual([(n, h) for n, h, _ in tabs(html)], list(TABS), url)

    def test_the_wordmark_is_set_in_capitals(self):
        html = self.text("/")
        brand = re.search(r'<a class="brand"[^>]*>(.*?)</a>', html, re.DOTALL)
        assert brand is not None
        self.assertIn("DRIVES", brand.group(1))

    def test_the_active_tab_carries_aria_current_and_no_other_tab_does(self):
        drive = self.api.add_drive(label="Synthetic active drive")
        expected = {
            "/": "Today",
            "/drives": "Drives",
            "/drives?q=x": "Drives",
            "/new": "Drives",
            f"/drive/{drive}": "Drives",
            "/projects": "Projects",
            "/log": "Log",
            "/log?tab=shipments": "Log",
        }
        for url, active in expected.items():
            current = [n for n, _, on in tabs(self.text(url)) if on]
            self.assertEqual(current, [active], url)
        for url in ("/exceptions/report", "/outbox"):
            self.assertEqual([n for n, _, on in tabs(self.text(url)) if on], [], url)

    def test_log_shows_the_movements_page_and_movements_still_works(self):
        for url in ("/log", "/log?tab=movements"):
            html = self.text(url)
            self.assertIn("<h1>Log</h1>", html, url)
            self.assertIn("Movements", html, url)
        self.assertEqual(self.web.get("/movements").headers["Location"], "/log?tab=movements")
        self.assertIn('href="/log"', self.text("/log"))

    def test_every_page_title_sits_in_the_page_head(self):
        drive = self.api.add_drive(label="Synthetic head drive")
        for url in (
            "/",
            "/drives",
            "/log",
            "/projects",
            "/new",
            "/exceptions/report",
            f"/drive/{drive}",
        ):
            html = self.text(url)
            self.assertRegex(html, r'<div class="page-head">\s*(<div[^>]*>\s*)?<h1', url)


class TodayCountTests(DriveAppCase):
    def test_no_badge_when_nothing_is_pending(self):
        for url in ("/", "/drives", "/log", "/projects"):
            self.assertIsNone(badge(self.text(url)), url)

    def test_the_badge_sums_approvals_fix_items_and_overdue_drives_on_every_page(self):
        self.api.waiting_capture("IN\nSynthetic waiting case", message=1)
        self.api.waiting_capture("IN\nSynthetic second case", message=2, day="2026-11-03")
        self.api.import_exception(
            workbook="synthetic.xlsx", sheet="Log", row=7, reason="bad row", detail="x"
        )
        drive = self.api.add_drive(label="Synthetic late", serial="SYN-LATE")
        project = self.api.project("Synthetic late project")
        today = datetime.now(timezone(timedelta(hours=8))).date()
        self.api.write(
            "drive_release",
            DriveReleaseInput,
            drives=[drive],
            project=project,
            party="Invented Recipient",
            party_kind="contact",
            on=(today - timedelta(days=40)).isoformat(),
        )
        for url in ("/", "/drives", "/log", "/projects", "/exceptions/report", "/outbox"):
            self.assertEqual(badge(self.text(url)), "4", url)  # 2 waiting + 1 row + 1 overdue

    def test_the_badge_counts_a_movement_without_a_project_as_a_fix_item(self):
        self.api.add_drive(label="Synthetic no project", serial="SYN-NOPROJ")
        self.api.capture("OUT\nSYN-NOPROJ\nR: Invented Courier", message=1)
        groups = re.findall(r'data-group="(\w+)"[^>]*data-count="(\d+)"', self.text("/"))
        self.assertEqual(dict(groups)["fix"], "1")
        # The same capture also leaves its Drive out past the reminder, so the badge is the
        # to-do page's own total.
        self.assertEqual(badge(self.text("/drives")), str(sum(int(n) for _, n in groups)))

    def test_the_today_page_shows_the_same_counts(self):
        self.api.waiting_capture("IN\nSynthetic waiting case", message=1)
        self.api.import_exception(
            workbook="synthetic.xlsx", sheet="Log", row=7, reason="bad row", detail="x"
        )
        html = self.text("/")
        self.assertIn("<h1>Today</h1>", html)
        text = re.sub(r"<[^>]+>", "", html)
        for words in ("1 to approve", "1 to fix", "0 overdue"):
            self.assertIn(words, text)
        self.assertEqual(badge(html), "2")

    def test_pages_that_do_not_read_the_api_still_render_without_a_badge_when_it_is_down(self):
        self.api.waiting_capture("IN\nSynthetic waiting case", message=1)
        self.assertEqual(badge(self.text("/new")), "1")
        self.api.mode = "down"
        response = self.web.get("/outbox")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(badge(html))
        self.assertEqual([(n, h) for n, h, _ in tabs(html)], list(TABS))


class WaitingToSendIndicatorTests(DriveAppCase):
    def indicator(self, html: str) -> re.Match[str] | None:
        return re.search(
            r'<a class="waiting waiting--(queued|failed)" href="/outbox">(.*?)</a>', header(html)
        )

    def queue(self, label: str) -> None:
        hidden = self.fields("/new")
        self.api.mode = "down"
        self.assertEqual(self.web.post("/new", data={**hidden, "label": label}).status_code, 202)
        self.api.mode = "up"

    def test_absent_when_the_outbox_is_empty(self):
        for url in ("/", "/drives", "/outbox"):
            html = self.text(url)
            self.assertIsNone(self.indicator(html), url)
            self.assertNotIn("Waiting to send", header(html), url)

    def test_amber_and_counted_when_a_write_is_queued(self):
        self.queue("Synthetic queued one")
        self.api.mode = "down"
        for url in ("/outbox", "/new"):
            found = self.indicator(self.text(url))
            assert found is not None, url
            self.assertEqual(found.group(1), "queued")
            self.assertIn("Waiting to send: 1", re.sub(r"<[^>]*>|\s+", " ", found.group(2)).strip())

    def test_red_when_a_write_was_refused(self):
        self.api.mode = "down"
        self.queue_failed()
        found = self.indicator(self.text("/outbox"))
        assert found is not None
        self.assertEqual(found.group(1), "failed")

    def queue_failed(self) -> None:
        self.api.mode = "up"
        self.queue("Second")
        path = Path(self.outbox)
        document = json.loads(path.read_text())
        document["entries"][0].update(state="failed", reason="refused for a test")
        path.write_text(json.dumps(document))

    def test_a_refused_write_wins_over_a_queued_one(self):
        self.queue_failed()
        self.queue("Synthetic another")
        found = self.indicator(self.text("/outbox"))
        assert found is not None
        self.assertEqual(found.group(1), "failed")

    def test_the_old_waiting_to_send_tab_is_gone_from_the_main_nav(self):
        self.queue("Synthetic queued one")
        self.assertNotIn(
            "Waiting to send", self.text("/outbox").split("</nav>", 1)[0].split("<nav", 1)[1]
        )


class PracticeStripeTests(DriveAppCase):
    PAGES = ("/", "/drives", "/log", "/projects", "/new", "/outbox", "/exceptions/report")

    def test_practice_shows_the_hazard_stripe_and_tag_and_no_banner(self):
        for url in self.PAGES:
            html = self.text(url)
            top = header(html)
            self.assertIn('<header class="site practice"', html, url)
            self.assertIn('<span class="tag">PRACTICE</span>', top, url)
            self.assertNotIn("Practice: records are wiped", html, url)

    def test_live_mode_has_neither_stripe_nor_tag(self):
        apply_live_setting(self.api.registry, {"T6_DRIVE_LIVE": "true"})
        for url in self.PAGES:
            html = self.text(url)
            self.assertNotIn("practice", header(html), url)
            self.assertNotIn("PRACTICE", html, url)
            self.assertNotIn("Practice: records are wiped", html, url)


class DrivesRoutesTests(DriveAppCase):
    def test_drives_lists_the_drives(self):
        self.api.add_drive(label="Synthetic listed drive", serial="SYN-L")
        self.assertIn("Synthetic listed drive", self.text("/drives"))

    def test_the_old_search_url_redirects_keeping_every_parameter(self):
        for query in ("q=plain", "status=released", "q=a+b&status=in+custody&page=2", "serial=X1"):
            response = self.web.get("/?" + query)
            self.assertEqual(response.status_code, 302, query)
            self.assertEqual(response.headers["Location"], "/drives?" + query, query)
        for name in ("project", "review", "office_location"):
            response = self.web.get(f"/?{name}=v")
            self.assertEqual(response.headers["Location"], f"/drives?{name}=v", name)

    def test_a_query_with_no_drive_filter_stays_on_today(self):
        self.assertEqual(self.web.get("/?utm=1").status_code, 200)

    def test_a_scanned_label_still_opens_the_drive(self):
        drive = self.api.add_drive(label="Synthetic scanned", serial="SYN-QR")
        self.api.edit_drive(drive, qr_code="SYNQR1")
        response = self.web.get("/qr/SYNQR1")
        self.assertEqual(response.headers["Location"], f"/drive/{drive}")
        self.assertEqual(self.web.get(f"/qr/{drive}").headers["Location"], f"/drive/{drive}")

    def test_pager_and_clear_filter_links_stay_on_drives(self):
        html = self.text("/drives?q=nothing-matches")
        self.assertIn('href="/drives"', html)


if __name__ == "__main__":
    unittest.main()
