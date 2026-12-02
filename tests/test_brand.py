"""Terminal Six brand: self-hosted static assets, tokens, and the print branding."""

import re
import unittest
from pathlib import Path

from support import DriveAppCase

ASSETS = {
    "/static/fonts/MavenPro-Bold.woff2": b"wOF2",
    "/static/fonts/OFL.txt": b"SIL Open Font License",
    "/static/img/t6-mark.png": b"\x89PNG",
    "/static/img/t6-mark-print.png": b"\x89PNG",
    "/static/img/apple-touch-icon.png": b"\x89PNG",
}
LIGHT = (
    "#B80F0A",
    "#800000",
    "#F9F9F9",
    "#FFFFFF",
    "#F3F3F3",
    "#D1D1D1",
    "#9A9A9A",
    "#1A1A1A",
    "#6B6B6B",
)
DARK = ("#0D0D0D", "#161616", "#1E1E1E", "#2E2E2E", "#8A8A8A", "#FF6B66")


class StaticAssetTests(DriveAppCase):
    def test_static_serves_the_font_its_licence_and_the_marks(self):
        for url, start in ASSETS.items():
            with self.web.get(url) as response:
                self.assertEqual(response.status_code, 200, url)
                self.assertIn(start, response.get_data(), url)

    def test_no_page_asks_another_host_for_anything(self):
        drive = self.api.add_drive(label="Synthetic brand drive")
        for url in [
            "/",
            "/new",
            f"/drive/{drive}",
            "/exceptions/report",
            "/outbox",
            "/log?tab=shipments",
        ]:
            html = self.text(url)
            for gone in (
                "fonts.googleapis.com",
                "fonts.gstatic.com",
                "cdn.",
                "https://",
                "http://",
            ):
                self.assertNotIn(gone, html, url)
            self.assertNotRegex(html, r"""(?:src|href|url\()=?["']?//""", url)

    def test_the_shell_links_the_mark_as_icon_and_touch_icon_and_declares_the_font(self):
        html = self.text("/")
        self.assertRegex(html, r'<link rel="icon"[^>]*href="/static/img/t6-mark\.png"')
        self.assertRegex(
            html, r'<link rel="apple-touch-icon"[^>]*href="/static/img/apple-touch-icon\.png"'
        )
        self.assertIn("@font-face", html)
        self.assertIn('font-family: "Maven Pro"', html)
        self.assertIn("/static/fonts/MavenPro-Bold.woff2", html)
        self.assertIn("font-display: swap", html)

    def test_the_stylesheet_carries_the_light_and_dark_tokens_and_no_leftover_blue(self):
        html = self.text("/").upper()
        for token in (*LIGHT, *DARK):
            self.assertIn(token.upper(), html, token)
        for blue in ("#0969DA", "#0550AE", "#58A6FF", "#1F6FEB"):
            self.assertNotIn(blue, html)
        dark = html.split("PREFERS-COLOR-SCHEME: DARK", 1)[1]
        for token in DARK:
            self.assertIn(token, dark, token)

    def test_the_manifest_and_the_qr_label_carry_the_print_mark_and_terminal_six(self):
        project = self.api.project("Synthetic brand project")
        drive = self.api.add_drive(
            label="Synthetic print drive", serial="SYN-PRINT", ownership_known=False
        )
        response = self.submit(
            "/shipments/new",
            drive_id=[drive],
            project=project,
            party_kind="studio",
            party="Invented Studio",
            on="2026-11-03",
        )
        manifest = self.text(response.headers["Location"])
        self.submit(f"/drive/{drive}/qr", form=f"/drive/{drive}/qr")
        label = self.text(f"/drive/{drive}/qr")
        for html in (manifest, label):
            self.assertIn("/static/img/t6-mark-print.png", html)
            self.assertIn("TERMINAL SIX", html)
            self.assertTrue(re.search(r"print-brand", html))

    def test_the_image_copies_the_static_folder(self):
        dockerfile = (Path(__file__).resolve().parent.parent / "Dockerfile").read_text()
        self.assertIn("COPY static ./static", dockerfile)


if __name__ == "__main__":
    unittest.main()
