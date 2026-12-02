"""The jump-anywhere command bar's data: Drives and Projects as JSON, and the plain search fallback."""

import re

from support import DriveAppCase

JSON = {"Accept": "application/json"}


class CommandBarDataTests(DriveAppCase):
    def seed(self):
        project = self.api.project("Synthetic jump project")
        alpha = self.api.add_drive(label="Synthetic alpha", serial="SYN-ALPHA")
        beta = self.api.add_drive(label="Synthetic beta", serial="SYN-BETA")
        self.api.receive(alpha, project, on="2026-11-02")
        self.api.assign(alpha, project, "Synthetic reel", "master")
        return alpha, beta

    def test_drives_answer_json_with_plain_words_and_a_link_each(self):
        alpha, beta = self.seed()
        response = self.web.get("/drives?q=synthetic", headers=JSON)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.mimetype == "application/json")
        found = response.get_json()
        self.assertIsNone(found["exact"])
        self.assertEqual(
            sorted(d["label"] for d in found["drives"]), ["Synthetic alpha", "Synthetic beta"]
        )
        by_label = {d["label"]: d for d in found["drives"]}
        self.assertEqual(by_label["Synthetic alpha"]["url"], f"/drive/{alpha}")
        self.assertEqual(by_label["Synthetic alpha"]["serial"], "SYN-ALPHA")
        self.assertEqual(by_label["Synthetic alpha"]["status"], "In custody")
        self.assertEqual(by_label["Synthetic alpha"]["project"], "Synthetic jump project")
        for drive in found["drives"]:
            for field in ("label", "serial", "status", "project"):
                self.assertNotIn(alpha, drive[field] or "")
                self.assertNotIn(beta, drive[field] or "")

    def test_an_exact_serial_names_its_drive_instead_of_redirecting(self):
        _, beta = self.seed()
        response = self.web.get("/drives?q=SYN-BETA", headers=JSON)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["exact"], f"/drive/{beta}")
        html = self.web.get("/drives?q=SYN-BETA")
        self.assertEqual(html.status_code, 303)
        self.assertEqual(html.headers["Location"], f"/drive/{beta}")

    def test_the_drives_answer_is_short_and_empty_when_nothing_matches(self):
        for number in range(12):
            self.api.add_drive(label=f"Synthetic bulk {number}", serial=f"SYN-BULK-{number}")
        found = self.web.get("/drives?q=bulk", headers=JSON).get_json()
        self.assertEqual(len(found["drives"]), 8)
        self.assertEqual(found["total"], 12)
        none = self.web.get("/drives?q=nothing-like-this", headers=JSON).get_json()
        self.assertEqual((none["drives"], none["exact"], none["total"]), ([], None, 0))

    def test_projects_answer_json_with_names_and_a_link(self):
        self.seed()
        found = self.web.get("/projects?q=jump", headers=JSON)
        self.assertEqual(found.status_code, 200)
        projects = found.get_json()["projects"]
        self.assertEqual([p["name"] for p in projects], ["Synthetic jump project"])
        self.assertTrue(projects[0]["url"].startswith("/projects/view?project="))
        self.assertEqual(self.web.get(projects[0]["url"]).status_code, 200)
        self.assertNotRegex(projects[0]["name"], r"t6[a-z]?_|[0-9a-f]{32}")
        self.assertEqual(self.web.get("/projects?q=zzz", headers=JSON).get_json()["projects"], [])

    def test_a_browser_request_still_gets_the_html_pages(self):
        self.seed()
        for url in ("/drives?q=synthetic", "/projects?q=jump"):
            for accept in ("text/html,application/xhtml+xml,*/*;q=0.8", "text/html", "*/*"):
                response = self.web.get(url, headers={"Accept": accept})
                self.assertEqual(response.mimetype, "text/html", (url, accept))
        self.assertEqual(self.web.get("/drives").mimetype, "text/html")

    def test_every_page_header_has_a_plain_search_form_to_the_drives_list(self):
        for url in ("/", "/drives", "/projects", "/log", "/new"):
            html = self.text(url)
            top = html.split("<header", 1)[1].split("</header>", 1)[0]
            form = re.search(
                r'<form[^>]*action="/drives"[^>]*method="get"[^>]*>(.*?)</form>', top, re.DOTALL
            )
            assert form is not None, url
            self.assertIn('name="q"', form.group(1), url)
            self.assertIn("Find a Drive", form.group(1), url)
