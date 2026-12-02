"""Key hints and the shortcut sheet link render cleanly; every control stays reachable without JS."""

from support import DriveAppCase


class KeyHintTests(DriveAppCase):
    def setUp(self):
        super().setUp()
        self.drive = self.api.add_drive(label="Synthetic hint", serial="SYN-HINT")

    def test_the_buttons_keep_their_markup_and_the_chips_are_drawn_by_the_stylesheet(self):
        self.api.waiting_capture("IN\nSynthetic hint case", message=1)
        html = self.text("/")
        self.assertNotIn("<kbd", html.split("<main", 1)[1].split("</main>", 1)[0])
        self.assertIn('name="typed"', html)
        self.assertIn('value="not_a_drive"', html)
        self.assertIn('action="/inbox/', html)
        self.assertIn("/* Shortcuts */", html)
        self.assertIn("@media (hover: none) { [data-hint]::after", html)
        self.assertIn('content: attr(data-hint) / ""', html)

    def test_every_page_links_to_the_shortcut_sheet_and_the_search_box_still_posts(self):
        for path in ("/", "/drives", "/projects", "/log", f"/drive/{self.drive}"):
            html = self.text(path)
            self.assertIn("data-shortcuts-open", html, path)
            self.assertIn('action="/drives" method="get"', html, path)
