"""The Drives list as a dense table: columns, filters, saved views, sorting, scan redirect, paging."""

import re
import unittest
from datetime import UTC, datetime, timedelta
from html import unescape
from urllib.parse import urlencode

from support import DriveAppCase
from t6.verbs import DriveOverdueInput, DriveReleaseInput


def days_ago(days: int) -> str:
    """A date `days` before today as the page counts ages (`present.relative_age` uses the UTC day)."""
    return (datetime.now(UTC).date() - timedelta(days=days)).isoformat()


def rows(html: str) -> list[str]:
    body = html.split("<tbody", 1)[1] if "<tbody" in html else ""
    return re.findall(r"<tr\b.*?</tr>", body, re.DOTALL)


def cells(row: str) -> list[str]:
    found = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.DOTALL)
    return [re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", c))).strip() for c in found]


class TableCase(DriveAppCase):
    def out_view(self) -> str:
        """The view's label, with the threshold the API reports."""
        days = self.api.read("drive_overdue", DriveOverdueInput)["threshold_days"]
        return f"Out more than {days} days"

    def release(self, drive: str, project: str, party: str, on: str) -> None:
        self.api.write(
            "drive_release",
            DriveReleaseInput,
            drives=[drive],
            project=project,
            party=party,
            party_kind="studio",
            on=on,
        )

    def seed(self):
        """A in custody on a shelf, B out 40 days to a studio, C untouched, D out 5 days and flagged."""
        one, two = self.api.project("Synthetic one"), self.api.project("Synthetic two")
        a = self.api.add_drive(label="Beta drive", serial="SYN-A", office_location="SHELF 1")
        b = self.api.add_drive(label="Alpha drive", serial="SYN-B")
        c = self.api.add_drive(label="Gamma drive")
        d = self.api.add_drive(label="Delta drive", serial="SYN-D", needs_review=True)
        self.api.receive(a, one, on=days_ago(28))
        self.api.assign(a, one, "A1", "master")
        self.release(b, two, "Invented Studio", days_ago(40))
        self.api.assign(b, two, "B1", "backup")
        self.release(d, two, "Invented Courier", days_ago(5))
        self.ids = [a, b, c, d]
        return one, two, a, b, c, d

    def shown(self, query: str = "") -> list[str]:
        html = self.text("/drives" + query)
        return [i for i in re.findall(r'href="/drive/(t6d_[0-9a-f]+)"', html) if i in self.ids]


class ColumnTests(TableCase):
    def test_the_table_has_the_five_columns_and_plain_cells(self):
        _, _, a, b, c, d = self.seed()
        html = self.text("/drives")
        head = re.search(r"<thead>(.*?)</thead>", html, re.DOTALL)
        assert head is not None
        self.assertEqual(
            [
                re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", t))).strip()
                for t in re.findall(r"<th\b[^>]*>(.*?)</th>", head.group(1), re.DOTALL)
            ],
            ["", "Drive", "Status", "With / at", "Since", "Project"],  # "" is the selection column
        )
        by_id = {i: cells(r)[1:] for r in rows(html) for i in self.ids if f'href="/drive/{i}"' in r}

        def plain(row):  # the status cell may carry a "T6 owned" tag after the pill
            return [row[0], row[1].removesuffix(" T6 owned"), *row[2:]]

        self.assertEqual(
            plain(by_id[a]), ["Beta drive SYN-A", "In custody", "SHELF 1", "28 d", "Synthetic one"]
        )
        self.assertEqual(
            plain(by_id[b]),
            ["Alpha drive SYN-B", "Released", "Invented Studio", "40 d", "Synthetic two"],
        )
        self.assertEqual(plain(by_id[c])[1:], ["Unknown", "—", "—", "—"])
        self.assertEqual(by_id[d][3], "5 d")

    def test_since_has_the_full_date_in_its_title_and_the_serial_does_not_repeat_the_project(self):
        _, _, a, *_ = self.seed()
        html = self.text("/drives")
        row = next(r for r in rows(html) if f'href="/drive/{a}"' in r)
        when = datetime.fromisoformat(days_ago(28))
        self.assertIn(f'title="{when:%A} {when.day} {when:%B %Y}"', row)
        drive_cell = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.DOTALL)[0]
        self.assertNotIn("Synthetic one", drive_cell)

    def test_a_text_only_project_shows_its_plain_name(self):
        c = self.api.add_drive(label="Legacy drive")
        self.api.legacy_assignment(c, "SYN LEGACY")
        row = rows(self.text("/drives"))[0]
        self.assertEqual(cells(row)[-1], "SYN LEGACY (name only)")

    def test_the_serial_is_a_copy_control_and_an_uncertain_one_is_marked(self):
        self.api.add_drive(label="Doubtful", serial="SYN-OK", suspected_serial="MAYBE-9")
        html = self.text("/drives")
        self.assertRegex(html, r'<button[^>]*data-copy="SYN-OK"')
        self.assertIn("Serial to check: MAYBE-9", html)


class FilterTests(TableCase):
    def test_status_chips_are_the_only_status_control(self):
        self.seed()
        html = self.text("/drives")
        self.assertNotIn("More filters", html)
        self.assertNotIn("<summary", html)
        self.assertNotIn('name="status"', re.sub(r'<input type="hidden"[^>]*>', "", html))
        for name in ("All", "In custody", "Released", "Unknown", "Retired"):
            self.assertRegex(html, rf'<a[^>]*class="chip[^"]*"[^>]*>{name}</a>')
        current = self.text("/drives?status=released")
        self.assertRegex(current, r'<a[^>]*aria-current="true"[^>]*>Released</a>')
        self.assertNotRegex(current, r'<a[^>]*aria-current="true"[^>]*>All</a>')

    def test_filters_combine(self):
        _one, two, a, b, c, d = self.seed()
        self.assertEqual(self.shown("?status=released"), [b, d])
        self.assertEqual(self.shown("?status=in+custody"), [a])
        self.assertEqual(self.shown("?status=unknown"), [c])
        self.assertEqual(self.shown("?review=yes"), [d])
        self.assertEqual(self.shown(f"?project={two}"), [b])
        self.assertEqual(self.shown(f"?project={two}&status=released&review=yes"), [])
        self.assertEqual(self.shown("?status=released&q=delta"), [d])
        self.assertEqual(self.shown("?office_location=shelf"), [a])

    def test_the_filter_row_has_a_project_select_a_place_select_and_the_ready_made_views(self):
        one, *_ = self.seed()
        html = self.text("/drives")
        self.assertRegex(html, r'<select[^>]*name="project"')
        self.assertRegex(html, r'<select[^>]*name="office_location"')
        self.assertIn(f'<option value="{one}"', html)
        self.assertIn("Any Project", html)
        self.assertIn("Any place", html)
        for name in (self.out_view(), "Needs review", "Unknown status"):
            self.assertRegex(html, rf'<a[^>]*href="/drives\?[^"]*"[^>]*>{name}</a>')
        self.assertEqual(
            html.count('name="status"'), html.count('<input type="hidden" name="status"')
        )

    def test_out_more_than_the_overdue_threshold_view(self):
        b = self.seed()[3]
        html = self.text("/drives")
        link = re.search(
            r'<a[^>]*href="(/drives\?[^"]*)"[^>]*>' + re.escape(self.out_view()) + "</a>", html
        )
        assert link is not None
        self.assertEqual(self.shown(unescape(link.group(1))[len("/drives") :]), [b])

    def test_needs_review_and_unknown_status_views(self):
        *_, c, d = self.seed()
        html = self.text("/drives")
        for name, expected in (("Needs review", [d]), ("Unknown status", [c])):
            link = re.search(rf'<a[^>]*href="(/drives\?[^"]*)"[^>]*>{name}</a>', html)
            assert link is not None, name
            self.assertEqual(self.shown(unescape(link.group(1))[len("/drives") :]), expected, name)

    def test_without_the_overdue_answer_the_view_names_no_number(self):
        from unittest.mock import patch

        from t6.apps.server.app import Response

        self.seed()
        original = self.api.api

        def no_overdue(request):
            if request.path == "/v1/drive/overdue":
                return Response(503, {"error": "down"})
            return original(request)

        with patch.object(self.api, "api", side_effect=no_overdue):
            html = self.text("/drives")
        self.assertIn(">Out too long</a>", html)
        self.assertNotRegex(html, r"Out more than \d+")

    def test_the_active_saved_view_is_marked(self):
        self.seed()
        for name, query in (
            ("Needs review", "?review=yes"),
            ("Unknown status", "?status=unknown"),
            (self.out_view(), "?status=released&overdue=1"),
        ):
            html = self.text("/drives" + query)
            views = re.search(r'<nav[^>]*aria-label="Views".*?</nav>', html, re.DOTALL)
            assert views is not None
            self.assertRegex(views.group(), rf'<a[^>]*aria-current="true"[^>]*>{name}</a>', name)

    def test_a_chip_clears_the_out_too_long_view(self):
        self.seed()
        html = self.text("/drives?status=released&overdue=1")
        chip = re.search(r'<a[^>]*href="([^"]*)"[^>]*>In custody</a>', html)
        assert chip is not None
        self.assertNotIn("overdue", chip.group(1))


class SortTests(TableCase):
    def test_sorting_by_drive_is_server_side_and_marked(self):
        _, _, a, b, c, d = self.seed()
        self.assertEqual(self.shown("?sort=drive"), [b, a, d, c])
        self.assertEqual(self.shown("?sort=drive&dir=desc"), [c, d, a, b])
        asc = self.text("/drives?sort=drive")
        self.assertRegex(asc, r'<th[^>]*aria-sort="ascending"[^>]*>\s*<a[^>]*>Drive')
        desc = self.text("/drives?sort=drive&dir=desc")
        self.assertRegex(desc, r'<th[^>]*aria-sort="descending"[^>]*>\s*<a[^>]*>Drive')
        self.assertEqual(len(re.findall(r"<th[^>]*aria-sort=", asc)), 1)

    def test_sorting_by_since_puts_undated_drives_last_in_both_directions(self):
        _, _, a, b, c, d = self.seed()
        self.assertEqual(self.shown("?sort=since"), [b, a, d, c])
        self.assertEqual(self.shown("?sort=since&dir=desc"), [d, a, b, c])
        self.assertRegex(
            self.text("/drives?sort=since&dir=desc"),
            r'<th[^>]*aria-sort="descending"[^>]*>\s*<a[^>]*>Since',
        )

    def test_a_header_link_toggles_the_direction_and_keeps_the_filters(self):
        self.seed()
        html = self.text("/drives?sort=drive&status=released&page=2")
        link = re.search(r'<th[^>]*aria-sort="ascending"[^>]*>\s*<a[^>]*href="([^"]*)"', html)
        assert link is not None
        href = unescape(link.group(1))
        self.assertIn("dir=desc", href)
        self.assertIn("sort=drive", href)
        self.assertIn("status=released", href)
        self.assertNotIn("page=", href)

    def test_an_unknown_sort_is_ignored(self):
        _, _, a, b, c, d = self.seed()
        self.assertEqual(self.shown("?sort=nonsense"), [a, b, c, d])
        self.assertNotRegex(self.text("/drives?sort=nonsense"), r"<th[^>]*aria-sort=")


class ScanRedirectTests(TableCase):
    def test_an_exact_serial_goes_straight_to_the_drive(self):
        _, _, a, *_ = self.seed()
        for query in ("SYN-A", " syn-a "):
            response = self.web.get("/drives?" + urlencode({"q": query}))
            self.assertEqual(response.status_code, 303, query)
            self.assertEqual(response.headers["Location"], "/drive/" + a)

    def test_an_exact_qr_code_goes_straight_to_the_drive(self):
        drive = self.api.add_drive(label="Coded", qr_code="QR-77")
        response = self.web.get("/drives?q=QR-77")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/drive/" + drive)

    def test_a_partial_or_uncertain_serial_lists_instead(self):
        self.seed()
        self.api.add_drive(label="Doubtful", suspected_serial="MAYBE-9")
        self.assertEqual(self.web.get("/drives?q=SYN").status_code, 200)
        self.assertEqual(self.web.get("/drives?q=MAYBE-9").status_code, 200)
        self.assertEqual(self.web.get("/drives?q=nothing+here").status_code, 200)


class PagingTests(TableCase):
    def test_paging_keeps_every_filter_and_the_sort(self):
        self.ids = [
            self.api.add_drive(label=f"Paged {i:03d}", needs_review=(i % 2 == 0))
            for i in range(120)
        ]
        html = self.text("/drives?review=yes&sort=drive&dir=desc")
        self.assertIn("Page 1 of 2", html)
        link = re.search(r'<a class="btn" href="([^"]*)">Next</a>', html)
        assert link is not None
        href = unescape(link.group(1))
        for part in ("review=yes", "sort=drive", "dir=desc", "page=2"):
            self.assertIn(part, href)
        page1 = self.shown("?review=yes&sort=drive&dir=desc")
        page2 = self.shown("?review=yes&sort=drive&dir=desc&page=2")
        self.assertEqual(len(page1), 50)
        self.assertEqual(len(page2), 10)
        labels = [
            d["label"]
            for d in sorted(self.api.drives(), key=lambda d: d["label"], reverse=True)
            if d["needs_review"]
        ]
        by_id = {d["id"]: d["label"] for d in self.api.drives()}
        self.assertEqual([by_id[i] for i in page1 + page2], labels)

    def test_the_api_sorts_filters_and_pages_every_view(self):
        """No view reads every Drive: the sorted and out-too-long views ask t6 for one page."""
        import json
        from unittest.mock import patch

        self.seed()
        original = self.api.api
        asked: list[dict] = []

        def recording(request):
            if request.path == "/v1/drive/list":
                asked.append(json.loads(request.body or b"{}"))
            return original(request)

        for query, expected in (
            ("?sort=since&dir=desc", {"sort": "since", "dir": "desc", "offset": 0}),
            ("?status=released&overdue=1", {"overdue": True, "status": "released", "offset": 0}),
        ):
            asked.clear()
            with patch.object(self.api, "api", side_effect=recording):
                self.web.get("/drives" + query)
            lists = [a for a in asked if a.get("limit") != 1]  # not the practice-flag read
            self.assertTrue(lists, query)
            for body in lists:
                self.assertEqual(body.get("limit"), 50, query)
                self.assertEqual({k: body.get(k) for k in expected}, expected, query)


class NoScriptSearchTests(TableCase):
    def test_a_plain_get_search_works_and_the_form_posts_nothing_hidden_by_script(self):
        self.seed()
        html = self.text("/drives")
        form = re.search(r'<form[^>]*action="/drives"[^>]*>', html)
        assert form is not None
        self.assertNotIn('method="post"', form.group(0).lower())
        self.assertIn('name="q"', html)
        self.assertIn("autofocus", html)
        self.assertEqual(self.shown("?q=alpha"), [self.ids[1]])


if __name__ == "__main__":
    unittest.main()
