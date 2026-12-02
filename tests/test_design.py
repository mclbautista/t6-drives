"""Presentation only: every page shares one shell, its stylesheet and its navigation."""

import re
import unittest

from support import DriveAppCase

NAV = ("Today", "Drives", "Projects", "Log")


class DesignTests(DriveAppCase):
    def test_every_page_has_the_shell_the_viewport_the_stylesheet_and_the_nav(self):
        drive = self.api.add_drive(label="Synthetic design drive", serial="SYN-D")
        urls = [
            "/",
            "/drives",
            "/log",
            "/new",
            f"/drive/{drive}",
            f"/drive/{drive}/edit",
            f"/drive/{drive}/custody",
        ]
        for url in [
            *urls,
            "/inbox",
            "/log?tab=shipments",
            "/shipments/new",
            "/custody/receive",
            "/exceptions",
            "/outbox",
        ]:
            response = self.web.get(url)
            html = response.get_data(as_text=True)
            self.assertEqual(response.status_code, 200, url)
            self.assertIn('<html lang="en">', html, url)
            self.assertIn('name="viewport" content="width=device-width, initial-scale=1"', html)
            self.assertIn("<style>", html, url)
            self.assertIn("prefers-color-scheme: dark", html, url)
            self.assertIn("#B80F0A", html.upper(), url)
            self.assertIn("/static/fonts/MavenPro-Bold.woff2", html, url)
            self.assertIn('rel="icon"', html, url)
            nav = html.split('<nav aria-label="Main">', 1)[1].split("</nav>", 1)[0]
            self.assertEqual(re.findall(r"<a [^>]*>([A-Za-z]+)", nav), list(NAV), url)
            self.assertIn('<header class="site', html, url)

    def test_the_current_page_is_marked_in_the_nav(self):
        self.assertIn('<a href="/drives" aria-current="page">Drives</a>', self.text("/drives"))
        self.assertIn('<a href="/" aria-current="page">Today', self.text("/"))

    def test_notice_queued_and_unavailable_pages_keep_their_roles_and_the_shell(self):
        drive = self.api.add_drive(label="Synthetic")
        form = f"/drive/{drive}/custody"
        pages = [
            (self.submit(form, kind="retired", project="t6p_" + "0" * 24), 'role="alert"'),
        ]
        hidden = self.fields("/new")
        self.api.mode = "down"
        pages.append((self.web.get("/drives"), 'role="alert"'))
        pages.append((self.web.post("/new", data={**hidden, "label": "Queued"}), 'role="status"'))
        for response, role in pages:
            html = response.get_data(as_text=True)
            self.assertIn(role, html)
            self.assertIn("<style>", html)
        self.assertEqual([r.status_code for r, _ in pages], [400, 503, 202])
        self.assertIn('class="waiting waiting--queued"', pages[-1][0].get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()


class DrivePageEntryPointTests(DriveAppCase):
    """#27 kept custody and shipment links off the Drive page; #69 puts the next step back in its header."""

    def test_the_header_offers_the_next_custody_step_and_retire_waits_in_the_danger_zone(self):
        drive = self.api.add_drive(label="Synthetic navigation drive")
        html = self.text(f"/drive/{drive}")
        self.assertIn(f'href="/drive/{drive}/custody">Record custody</a>', html)
        self.assertNotIn(">Release shipment</a>", html)
        self.assertEqual(html.count(f'href="/drive/{drive}/retire"'), 1)
        self.assertIn(">Retire…</a>", html)
        self.assertLess(html.index("Record custody</a>"), html.index("Retire…</a>"))
        self.assertEqual(self.web.get(f"/drive/{drive}/retire").status_code, 200)
