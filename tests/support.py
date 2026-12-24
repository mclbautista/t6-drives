"""The real t6 API on a temporary database, served over HTTP for the app under test.

The API code defaults to t6's own `VerbAPI`; a test can script an HTTP answer at the page seam.
A custodian Person holds the one API secret the app
uses. Drives, custody events and Assignments are seeded only by calling verbs through `t6.client.Client`;
Projects are registered in the t6 registry with a Notion page from t6's own Notion fake.

This is the only test file that imports t6 internals; other tests take those names from here.
"""

import base64
import contextlib
import os
import re
import tempfile
import threading
from collections.abc import Callable
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

from flask import Flask
from flask.testing import FlaskClient
from offline import OfflineTestCase
from playwright.sync_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    sync_playwright,
)
from playwright.sync_api import (
    Error as PlaywrightError,
)
from t6.apps.server.app import Request, Response
from t6.apps.server.http import TAILNET_BODY_LIMITS, make_server
from t6.apps.server.queue import JobQueue
from t6.apps.server.verbs import VerbAPI
from t6.client import Client
from t6.drives.practice import apply_live_setting
from t6.drives.sheets import WorkbookSheetSource
from t6.integrations.notion.source import NotionSource
from t6.integrations.notion.testing import FakeNotion, relation, rich_text, title  # noqa: F401
from t6.persons.person import People
from t6.preview import PreviewTokens
from t6.privacy import Person, Registry
from t6.projects.registry import Registered
from t6.projects.registry.sqlite import SqliteProjectRegistry
from t6.verbs import Done, Preview
from werkzeug.serving import WSGIRequestHandler
from werkzeug.serving import make_server as make_wsgi_server

from app import create_app

SECRET = "synthetic-custodian-secret"
RECORDING_CHAT = -1001
# A real 1x1 PNG, so a browser can draw it.
PHOTO = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)


def patch_sheet_sources(sources: Callable[[], tuple[WorkbookSheetSource, WorkbookSheetSource]]):
    """A patch that makes the API read its two sheets from `sources`; the caller starts and stops it."""
    return patch("t6.drives.sheets.configured_sources", side_effect=lambda environ: sources())


class SyntheticAPI:
    """`mode` is "up", "down" (answers 503), or "lost" (does a confirmed write, then answers 503)."""

    def __init__(self, directory: str) -> None:
        self.mode = "up"
        self.requests: list[str] = []
        # Paths that answer 503 while every other path works.
        self.down_paths: set[str] = set()
        # Scripted HTTP answers for page cases such as an exact-match shortlist. Other calls use core.
        self.answers: dict[str, dict[str, Any]] = {}
        self.notion = FakeNotion()
        self.notion.add_snapshot_data_source("projects", "projects")
        self.notion.add_snapshot_data_source("contacts", "contacts")
        self.registry = SqliteProjectRegistry(directory + "/registry")
        people = People(self.registry, PreviewTokens("synthetic-signing-key"))

        def person(page: str, actor: str, kind: str = "staff") -> str:
            return str(
                self.people_write(people, "add", {"page_id": page * 32, "kind": kind}, actor)[
                    "person_id"
                ]
            )

        # No public call makes the first operator: a Telegram ID and the operator seed do.
        boss = person("b", "setup")
        self.people_write(people, "set-telegram", {"person_id": boss, "telegram_id": 7}, "setup")
        people.seed_operators([7])
        custodian = self.custodian = person("c", "setup")
        self.people_write(people, "grant", {"person_id": custodian, "permission": "drives"}, boss)
        self.api = VerbAPI(
            people,
            JobQueue(directory + "/queue"),
            {SECRET: custodian, "synthetic-operator-secret": boss},
            lambda _: self.notion.client(),
            privacy_registry=Registry(people=[Person(name="Invented Client")]),
            data_sources={"projects": "projects", "contacts": "contacts"},
        )
        self.server: ThreadingHTTPServer | None = None
        self.port = 0
        self.start()

    @staticmethod
    def people_write(
        people: People, verb: str, values: dict[str, Any], actor: str
    ) -> dict[str, Any]:
        key = "setup-" + verb + str(sorted(values.items()))
        preview = people.write(verb, values, actor=actor, idempotency_key=key)
        assert isinstance(preview, Preview), preview
        done = people.write(verb, values, actor=actor, idempotency_key=key, confirm=preview.token)
        assert isinstance(done, Done), done
        return done.result

    def handle(self, request: Request) -> Response:
        self.requests.append(request.path)
        if self.mode == "down" or request.path in self.down_paths:
            return Response(503, {"error": "unavailable"})
        if request.path in self.answers:
            return Response(200, self.answers[request.path])
        response = self.api(request)
        # The write is confirmed and done, and then the answer to the confirm is lost on the way back.
        lost = self.mode == "lost" and b'"confirm"' in request.body
        return Response(503, {"error": "lost"}) if lost else response

    def start(self) -> None:
        self.server = server = make_server(
            ("127.0.0.1", self.port),
            self.handle,
            body_limits=TAILNET_BODY_LIMITS,  # as the t6 tailnet listener does
        )
        self.port = server.server_port
        self.thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.005}, daemon=True
        )
        self.thread.start()

    def stop(self) -> None:
        assert self.server is not None
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.server = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def client(self) -> Client:
        return Client(self.url, SECRET, timeout=5)

    def go_live(self) -> None:
        """Live mode is the T6_DRIVE_LIVE setting read when the API starts (t6 ADR 0010)."""
        apply_live_setting(self.registry, {"T6_DRIVE_LIVE": "true"})

    # Seeding and reading, only through verbs.

    def project(self, name: str) -> str:
        page = self.notion.add_page("projects", {"Name": title(name)})
        key = "project-" + name
        registered = self.registry.register(
            actor="setup", idempotency_key=key, notion_page_id=page["id"]
        )
        assert isinstance(registered, Registered)
        return registered.project.id

    def write(self, method: str, model: Any, **values: Any) -> Done:
        client = self.client()
        key = method + str(sorted(values.items(), key=str))
        preview = getattr(client, method)(model(**values, idempotency_key=key))
        assert isinstance(preview, Preview), preview
        done = getattr(client, method)(model(**values, idempotency_key=key, confirm=preview.token))
        assert isinstance(done, Done), done
        return done

    def read(self, method: str, model: Any, **values: Any) -> dict[str, Any]:
        done = getattr(self.client(), method)(model(**values))
        assert isinstance(done, Done), done
        return dict(done.result)

    def drives(self) -> list[dict[str, Any]]:
        from t6.verbs import DriveListInput

        return list(self.read("drive_list", DriveListInput)["drives"])

    def drive(self, drive_id: str) -> dict[str, Any]:
        from t6.verbs import DriveGetInput

        return self.read("drive_get", DriveGetInput, drive=drive_id)

    def add_drive(self, **facts: Any) -> str:
        from t6.verbs import DriveAddInput

        return str(self.write("drive_add", DriveAddInput, **facts).result["drive_ids"][0])

    def receive(self, drive: str, project: str, **values: Any) -> None:
        from t6.verbs import DriveReceiveInput

        self.write("drive_receive", DriveReceiveInput, drive=drive, project=project, **values)

    def legacy_assignment(self, drive: str, text: str) -> None:
        """An Assignment that names its Project only by text, as an import left it, through the public store."""
        from datetime import date

        from t6.drives import Assignment, Ref, Role
        from t6.drives.sqlite import SqliteDriveStore

        SqliteDriveStore(self.registry).add_assignment(
            drive,
            Assignment(
                project=Ref(text=text), label="legacy", role=Role.BACKUP, start=date(2024, 1, 1)
            ),
        )

    def import_exception(self, **fields: Any) -> None:
        """A row the Drive import could not read, left in the t6 database by the import, through the public store."""
        from t6.drives.importer import ReviewItem
        from t6.drives.sqlite import SqliteDriveStore

        SqliteDriveStore(self.registry).record_exceptions([ReviewItem(**fields)])

    def capture(self, text: str, message: int = 1, day: str = "2026-11-02") -> str:
        """A recorded movement fixture: resolve the post, then approve its named Drives through core."""
        from t6.verbs import DriveApproveInput, DriveInboxInput

        capture = self.waiting_capture(text, message, day)
        items = self.read("drive_inbox", DriveInboxInput)["items"]
        waiting = [item for item in items if item["capture"] == capture]
        assert waiting, "Movement fixture needs a valid caption with a named Drive"
        for item in waiting:
            done = self.client().drive_approve(
                DriveApproveInput(
                    capture=capture, item=item["item"], choice="drive", typed=item["text"]
                )
            )
            assert isinstance(done, Done), done
        return capture

    def waiting_capture(self, text: str, message: int = 1, day: str = "2026-11-02") -> str:
        """A synthetic recording post resolved with no guesses, leaving valid Items in the Inbox."""
        from t6.drives.capture import capture_post
        from t6.verbs import DriveCaptureInput

        posted = capture_post(
            self.registry,
            DriveCaptureInput(
                chat_id=RECORDING_CHAT,
                message_id=message,
                sender_telegram_id=7,
                posted_at=datetime.fromisoformat(day + "T10:00:00+08:00"),
                text=text,
                photo=base64.b64encode(PHOTO).decode(),
            ),
        )
        assert isinstance(posted, Done), posted
        capture = str(posted.result["capture"])
        self.resolve_capture(capture)
        return capture

    def resolve_capture(self, capture: str, revision: int = 0) -> None:
        """What t6's worker does with a queued capture; the photo matcher returns no guesses."""
        from t6.apps.worker.client import WorkerJob
        from t6.drives.capture import CaptureResolver
        from t6.integrations.llm.testing import FakeProvider

        provider = FakeProvider()
        provider.reply('{"guesses": [], "label_text": null}')
        payload: dict[str, Any] = {"capture": capture}
        if revision:
            payload["revision"] = revision
        CaptureResolver(self.registry, provider, source=NotionSource(self.notion.client())).handle(
            WorkerJob(1, "main", "drive.capture.resolve", capture, payload, "token", 1)
        )

    def assign(self, drive: str, project: str, label: str, role: str, **values: Any) -> None:
        from t6.verbs import DriveAssignInput

        self.write(
            "drive_assign",
            DriveAssignInput,
            drive=drive,
            project=project,
            label=label,
            role=role,
            **values,
        )

    def edit_drive(self, drive: str, **facts: Any) -> None:
        from t6.verbs import DriveEditInput

        self.write("drive_edit", DriveEditInput, drive=drive, **facts)

    def scan(
        self, drive: str, on: str, entries: list[dict[str, Any]], root_path: str = "Volume"
    ) -> None:
        from t6.verbs import DriveCatalogSnapshotInput

        self.write(
            "drive_catalog_snapshot",
            DriveCatalogSnapshotInput,
            drive=drive,
            captured_on=on,
            root_path=root_path,
            entries=entries,
        )

    def legacy_shipment(self, drive: str, project: str, shipment: str) -> None:
        """A release recorded as the workbook import does it: with a shipment, and no facts kept for it."""
        from datetime import date

        from t6.drives import CustodyEvent, CustodyKind, Party, PartyKind, Ref
        from t6.drives.sqlite import SqliteDriveStore

        SqliteDriveStore(self.registry).append_event(
            drive,
            CustodyEvent(
                kind=CustodyKind.RELEASED,
                on=date(2024, 1, 1),
                party=Party(PartyKind.STUDIO, Ref(text="Invented Studio")),
                project=Ref(page_id=project),
                logged_by=Ref(page_id=self.custodian),
                reason=None,
                shipment_id=shipment,
            ),
        )

    def legacy_undated_receipt(self, drive: str, project: str) -> None:
        """A receipt as the workbook import leaves one: no date, no party, no reason."""
        from t6.drives import CustodyEvent, CustodyKind, Ref
        from t6.drives.sqlite import SqliteDriveStore

        SqliteDriveStore(self.registry).append_event(
            drive,
            CustodyEvent(
                kind=CustodyKind.RECEIVED,
                on=None,
                party=None,
                project=Ref(page_id=project),
                logged_by=Ref(page_id=self.custodian),
                reason=None,
                shipment_id=None,
            ),
        )


class DriveAppCase(OfflineTestCase):
    """The app on a temporary outbox, against `self.api`; `self.web` is its Flask test client."""

    app: Flask
    web: FlaskClient

    def setUp(self) -> None:
        super().setUp()
        env = patch.dict(
            os.environ,
            {
                "T6_NOTION_TOKEN": "synthetic",
                "T6_PREVIEW_SIGNING_KEY": "synthetic-signing-key",
                "T6_DRIVE_RECORDING_CHAT_ID": str(RECORDING_CHAT),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.api = SyntheticAPI(self.directory)
        self.addCleanup(self.stop_api)
        self.outbox = self.directory + "/outbox.json"
        self.app = create_app(self.api.client(), self.outbox, retry_interval=0, attention_seconds=0)
        self.web = self.app.test_client()

    def stop_api(self) -> None:
        if self.api.server is not None:
            self.api.stop()

    def fields(self, url: str) -> dict[str, str]:
        """The hidden CSRF, idempotency key, version and "was" (value when opened) fields a rendered form carries."""
        page = self.web.get(url).get_data(as_text=True)
        found = dict(
            re.findall(
                r'<input type="hidden" name="(csrf|key|expected_version|was_[a-z_]+)" value="([^"]*)"',
                page,
            )
        )
        assert "csrf" in found, "CSRF form token missing"
        return found

    def submit(
        self, url: str, form: str | None = None, hidden: dict[str, str] | None = None, **data: Any
    ):
        """GET the form at `form` (default `url`) for its hidden fields, then POST `data` to `url`.

        `hidden` are hidden fields already taken from a form rendered earlier, for a form opened while the API was up.
        """
        return self.web.post(url, data={**(hidden or self.fields(form or url)), **data})

    def text(self, url: str) -> str:
        return self.web.get(url).get_data(as_text=True)

    def only_drive(self) -> dict[str, Any]:
        drives = self.api.drives()
        assert len(drives) == 1, drives
        return drives[0]


class _QuietHandler(WSGIRequestHandler):
    def log_request(self, code: str | int = "-", size: str | int = "-") -> None:
        pass


class BrowserCase(DriveAppCase):
    """Shared per-class Chromium instance with isolated BrowserContext and 5 ms WSGI server per test."""

    _playwright: Playwright
    _browser: Browser
    context: BrowserContext
    page: Page
    base: str
    errors: list[str]

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls._playwright = sync_playwright().start()
        cls._browser = cls._playwright.chromium.launch(
            executable_path=os.environ.get("DRIVES_CHROMIUM")
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._browser.close()
        cls._playwright.stop()
        super().tearDownClass()

    def setUp(self) -> None:
        super().setUp()
        # Bind an OS-selected port without changing the production authority guard: translate only this
        # test server's exact authority and same-origin Origin. HTTP tests cover the real Host guard.
        self.server = make_wsgi_server("127.0.0.1", 0, self.app, request_handler=_QuietHandler)
        authority = f"127.0.0.1:{self.server.server_port}"
        app = self.app

        def test_authority(environ, start_response):
            if environ.get("HTTP_HOST") == authority:
                environ["HTTP_HOST"] = "127.0.0.1:5000"
                if environ.get("HTTP_ORIGIN") == f"http://{authority}":
                    environ["HTTP_ORIGIN"] = "http://127.0.0.1:5000"
            return app(environ, start_response)

        self.server.app = test_authority
        thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.005}, daemon=True
        )
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.context = self._browser.new_context(viewport={"width": 1280, "height": 900})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.addCleanup(self._capture_failure_screenshot)

    def tearDown(self) -> None:
        self.assertEqual(self.errors, [])

    def _capture_failure_screenshot(self) -> None:
        if not os.environ.get("CI"):
            return
        outcome = getattr(self, "_outcome", None)
        result = getattr(outcome, "result", None)
        if result is None:
            return
        if hasattr(result, "errors") and hasattr(result, "failures"):
            failed = any(t is self for t, _ in (*result.errors, *result.failures))
        else:
            failed = bool(getattr(result, "_excinfo", None))
        if failed:
            out_dir = Path("test-artifacts")
            out_dir.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", self.id())
            with contextlib.suppress(PlaywrightError, OSError):
                self.page.screenshot(path=str(out_dir / f"{safe}.png"), full_page=True)
