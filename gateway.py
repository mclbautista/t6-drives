"""The one place this app talks to the t6 API: typed reads, and writes that wait in the outbox when the API is down."""

import copy
import logging
import threading
import time
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError
from t6.client import APIError, Client, Unavailable
from t6.verbs import (
    Ambiguous,
    ContactCreateInput,
    Done,
    DriveAddInput,
    DriveApproveInput,
    DriveApproveUndoInput,
    DriveAssignInput,
    DriveCaptureInput,
    DriveCatalogSnapshotInput,
    DriveEditInput,
    DrivePromoteSerialInput,
    DriveReceiveInput,
    DriveRecycleInput,
    DriveReleaseInput,
    DriveReloadInput,
    DriveRetireInput,
    DriveReturnInput,
    DriveUnassignInput,
    MovementCorrectInput,
    MovementPhotoAddInput,
    MovementPhotoRefInput,
    NeedsPerson,
    Outcome,
    Preview,
    Refused,
)

import present
from glossary import PROJECT_USE
from outbox import Outbox

log = logging.getLogger("drives.gateway")
PROJECT_SECONDS = 300.0
ATTENTION_SECONDS = 15.0
WRITES: dict[str, type[BaseModel]] = {
    "contact_create": ContactCreateInput,
    "drive_add": DriveAddInput,
    "drive_approve": DriveApproveInput,
    "drive_approve_undo": DriveApproveUndoInput,
    "drive_edit": DriveEditInput,
    "drive_promote_serial": DrivePromoteSerialInput,
    "drive_assign": DriveAssignInput,
    "drive_unassign": DriveUnassignInput,
    "drive_receive": DriveReceiveInput,
    "drive_return": DriveReturnInput,
    "drive_recycle": DriveRecycleInput,
    "drive_retire": DriveRetireInput,
    "drive_release": DriveReleaseInput,
    "drive_catalog_snapshot": DriveCatalogSnapshotInput,
    "movement_correct": MovementCorrectInput,
    # Giving an unresolved capture a Drive has no preview: the API answers done at once, and the same call is the same write.
    "drive_capture": DriveCaptureInput,
    # A movement photo has no preview either: one call adds, replaces or deletes it.
    "movement_photo_add": MovementPhotoAddInput,
    "movement_photo_delete": MovementPhotoRefInput,
}
# A scan carries its whole manifest, which the Outbox page would print and rewrite on every change, so a scan the API
# cannot take is not queued: the custodian uploads it again, and the same form key keeps it one write.
# A photo is the same: the custodian adds it again when the API is back.
NOT_QUEUED = {"drive_catalog_snapshot", "movement_photo_add", "movement_photo_delete"}
# Writes to one Inbox Item: a later one never overtakes one that is still waiting.
ITEM_WRITES = {"drive_approve", "drive_approve_undo"}
RELOAD_SECONDS = 300.0  # reading every tab of the sheets takes the API minutes
SLOW_SECONDS = 60.0  # saving a scan of thousands of files takes the API longer than a form edit


@dataclass(frozen=True)
class Queued:
    """A write the API could not take: it waits in the outbox and is retried with its key."""


class ApiUnavailable(Exception):
    """The API cannot be reached, or answered something that is not an outcome."""


class ApiRefused(Exception):
    """A read the API answered with something other than its result."""

    def __init__(self, rule: str, reason: str) -> None:
        super().__init__(reason)
        self.rule, self.reason = rule, reason


def call(client: Client, method: str, inputs: BaseModel) -> Outcome | Unavailable:
    """One typed call. A 5xx answer counts as unreachable; the answer's body is never kept or shown."""
    try:
        return getattr(client, method)(inputs)
    except APIError as error:
        status = error.status or 0
        log.warning("t6 API answered HTTP %s", status)
        if status >= 500:
            return Unavailable(f"HTTP {status}")
        return Refused(rule="api", reason="The t6 API did not accept the request.")
    except ValueError:
        log.warning("t6 API answered something that is not an outcome")
        return Unavailable("unreadable answer")


def describe(outcome: Outcome) -> str:
    """What the custodian reads when a write is not done."""
    if isinstance(outcome, Refused) and outcome.rule == "custody":
        return (
            outcome.reason + ". Nothing was recorded; check the custody history on the Drive page."
        )
    if isinstance(outcome, (Refused, NeedsPerson)):
        return outcome.reason
    if isinstance(outcome, Ambiguous):
        return f"More than one {PROJECT_USE} matches; end it from the Drive page."
    return "The t6 API gave an answer this app cannot use."


class Gateway:
    def __init__(
        self,
        client: Client,
        outbox: Outbox,
        retry_interval: float,
        attention_seconds: float = ATTENTION_SECONDS,
    ) -> None:
        self.client, self.outbox, self.retry_interval = client, outbox, retry_interval
        self.attention_seconds = attention_seconds
        self.practice: ContextVar[bool | None] = ContextVar("practice", default=None)
        self._slow = copy.copy(client)
        self._slow.timeout = max(client.timeout, SLOW_SECONDS)
        self._reloader = copy.copy(client)
        self._reloader.timeout = max(client.timeout, RELOAD_SECONDS)
        self._tried = time.monotonic()
        self._projects_lock = threading.Lock()
        self._projects: tuple[float, list[dict[str, Any]], dict[str, dict[str, Any]]] | None = None
        self._attention_lock = threading.Lock()
        self._attention: tuple[float, dict[str, Any]] | None = None
        self._writes = 0  # counts the writes tried, so a read that began before one is not kept

    def read(self, method: str, inputs: BaseModel) -> dict[str, Any]:
        outcome = call(self.client, method, inputs)
        if isinstance(outcome, Unavailable) or (
            isinstance(outcome, Refused) and outcome.rule == "api"
        ):
            raise ApiUnavailable
        if not isinstance(outcome, Done):
            raise ApiRefused(
                getattr(outcome, "rule", "unexpected"),
                getattr(outcome, "reason", "Unexpected answer."),
            )
        if "practice" in outcome.result:
            self.practice.set(outcome.result["practice"])
        return dict(outcome.result)

    def attention(self, build: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """What needs a person, built by `build` and kept for a short while so each page does not read it again.

        A write forgets it. A build that was running when a write happened is returned but not kept.
        """
        with self._attention_lock:
            kept = self._attention
            if kept is not None and time.monotonic() - kept[0] <= self.attention_seconds:
                return kept[1]
            writes = self._writes
        built = build()
        with self._attention_lock:
            if writes == self._writes:
                self._attention = (time.monotonic(), built)
        return built

    def forget_attention(self) -> None:
        with self._attention_lock:
            self._attention = None
            self._writes += 1

    def reload(self, key: str, confirm: str | None = None) -> Outcome:
        """`drive reload`: the preview, or with its token the reload. Never queued: it must run when asked."""
        self.forget_attention()
        try:
            outcome = call(
                self._reloader,
                "drive_reload",
                DriveReloadInput(idempotency_key=key, confirm=confirm),
            )
        finally:
            self.forget_attention()
        if isinstance(outcome, Unavailable):
            raise ApiUnavailable
        return outcome

    def _project_cache(self) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        from t6.verbs import ProjectListInput

        with self._projects_lock:
            if self._projects is None or time.monotonic() - self._projects[0] > PROJECT_SECONDS:
                listed = self.read("project_list", ProjectListInput())["projects"]
                registered = [p for p in listed if p.get("t6_id")]
                by_id = {p["t6_id"]: p for p in registered}
                self._projects = (time.monotonic(), registered, by_id)
            return self._projects[1], self._projects[2]

    def projects(self) -> list[dict[str, Any]]:
        """Registered Projects only, for a short while: a Drive is tied to a T6 Project ID."""
        return self._project_cache()[0]

    def project_display(self, ref: Mapping[str, Any] | None) -> str:
        """A Project reference as the screens show it: its name from the API, or the text an import left.

        Text with no registered Project shows as plain text; `project_is_text_only` says which it is.
        """
        if ref is None or (ref["page_id"] is None and ref["text"] is None):
            return "Unknown Project"
        if ref["text"] is not None:
            return str(ref["text"])
        found = self._project_cache()[1].get(ref["page_id"])
        if found is None:
            return "Unknown Project"
        return str(found["name"])

    def project_is_text_only(self, ref: Mapping[str, Any] | None) -> bool:
        """Whether the reference is only text from the sheet, so a page can mark it as not linked."""
        return present.is_text_only(ref)

    def _send(self, method: str, values: dict[str, Any], key: str) -> Outcome | Unavailable:
        """The verb's preview, then its confirm, both under `key`: sending it again is the same write."""
        model = WRITES[method]
        client = self._slow if method in NOT_QUEUED else self.client
        self.forget_attention()  # even a write that fails may have changed something
        try:
            outcome = call(client, method, model(**values, idempotency_key=key))
            if isinstance(outcome, Preview):
                outcome = call(
                    client, method, model(**values, idempotency_key=key, confirm=outcome.token)
                )
        finally:
            self.forget_attention()  # a read that began during the write must not be kept either
        return outcome

    def preview(self, method: str, values: dict[str, Any], key: str) -> Outcome:
        """What a write would change, for the person to read before confirming. Nothing is written, so nothing is queued."""
        try:
            WRITES[method](**values, idempotency_key=key)
        except ValidationError:
            return Refused(rule="input", reason="Check the values entered.")
        client = self._slow if method in NOT_QUEUED else self.client
        outcome = call(client, method, WRITES[method](**values, idempotency_key=key))
        if isinstance(outcome, Unavailable):
            raise ApiUnavailable
        return outcome

    def _item_waits(self, method: str, values: dict[str, Any]) -> bool:
        """Whether an earlier write to the same Inbox Item is still waiting to be sent."""
        return method in ITEM_WRITES and any(
            entry["state"] == "queued"
            and entry["verb"] in ITEM_WRITES
            and (entry["inputs"]["capture"], entry["inputs"]["item"])
            == (values["capture"], values["item"])
            for entry in self.outbox.entries()
        )

    def submit(self, method: str, values: dict[str, Any], key: str) -> Outcome | Queued:
        """A write. When the API cannot be reached it is queued, and sent again later with the same key."""
        try:
            WRITES[method](**values, idempotency_key=key)
        except ValidationError:
            return Refused(rule="input", reason="Check the values entered.")
        if self._item_waits(method, values):
            self.outbox.add(method, values, key)
            return Queued()
        outcome = self._send(method, values, key)
        if isinstance(outcome, Unavailable) and method in NOT_QUEUED:
            raise ApiUnavailable
        if isinstance(outcome, Unavailable):
            self.outbox.add(method, values, key)
            self._tried = time.monotonic()
            return Queued()
        return outcome

    def retry(self) -> None:
        """Send the queued writes again, oldest first, at most once in `retry_interval`; stop at the first one the API cannot take."""
        if time.monotonic() - self._tried < self.retry_interval or not self.outbox.lock.acquire(
            blocking=False
        ):
            return
        try:
            self._tried = time.monotonic()
            for entry in self.outbox.entries():
                if entry["state"] != "queued":
                    continue
                outcome = self._send(entry["verb"], entry["inputs"], entry["key"])
                if isinstance(outcome, Unavailable):
                    return
                if isinstance(outcome, Done):
                    self.outbox.remove(entry["key"])
                else:
                    self.outbox.fail(entry["key"], describe(outcome))
        finally:
            self.outbox.lock.release()
