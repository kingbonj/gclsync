# SPDX-License-Identifier: GPL-3.0-or-later
"""One FIFO per service. Only local metadata checks overlap a cloud upload."""

from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from threading import Event, Thread
from types import SimpleNamespace

from gi.repository import GLib

from . import diagnostics
from .batch_upload import BatchUpload
from .client import UserError


@dataclass(eq=False)
class Request:
    batch: BatchUpload
    destination: str
    review: bool
    generation: int
    api: object
    scanned: bool = False

    @property
    def title(self):
        paths = self.batch.paths
        return paths[0].name + (f" and {len(paths) - 1} more" if len(paths) > 1 else "")


class UploadQueue:
    """The GTK thread owns dispatch, consent, cancellation and queue membership."""

    def __init__(self, session):
        self.session = session
        self.ready = deque()
        self.pending = deque()
        self.checking = None
        self.reviewing = False
        self.dirty = False
        self.question = self.dialog = None

    def __len__(self):
        return len(self.ready) + len(self.pending)

    def add(self, paths, parent, destination, review):
        s = self.session
        if not paths or not s.connected or s.stopping or s.exiting:
            return
        self.pending.append(Request(
            BatchUpload(paths, parent), destination, review, s.generation, s.client.api
        ))
        self.pump()
        s.update()

    def _current(self, req):
        s = self.session
        return (s.connected and not s.stopping and not s.exiting
                and s.generation == req.generation and s.client.api is req.api)

    def clear(self):
        self.cancel_question()
        if self.checking:
            self.checking[1].set()
            self.checking = None
        self.pending.clear()
        self.ready.clear()
        self.dirty = False

    def cancel_question(self):
        if self.dialog:
            self.dialog.close()
        if self.question:
            self.question[2].set_result("cancel")
            self.question = None

    def _resolve(self, req, conflict):
        # Only the existing transfer worker sleeps. No polling or GTK calls
        # from that thread, and no provider traffic while waiting for consent.
        answer = Future()
        GLib.idle_add(self._receive, req, conflict, answer)
        return answer.result()

    def _receive(self, req, conflict, answer):
        s = self.session
        if not self._current(req) or s.cancel.is_set():
            answer.set_result("cancel")
            return False
        if s._stall_source:
            GLib.source_remove(s._stall_source)
            s._stall_source = 0
        self.question = req, conflict, answer
        s.waiting = True
        s.status = s._operation = "Upload conflict · " + conflict.path.name
        s.done = s.total = 0
        s.update()
        self.pump()
        return False

    def _ask(self):
        req, conflict, answer = self.question
        self.question = None
        self.reviewing = True
        s = self.session
        try:
            decision = s._resolve_upload(conflict, req.destination)
            if not self._current(req) or s.cancel.is_set():
                decision = "cancel"
            else:
                s._tick(s.serial, "Checking destination names", 0, 0)
            answer.set_result(decision)
        except Exception as error:
            answer.set_exception(error)
        finally:
            self.reviewing = False

    def remove(self, req):
        # A menu can outlive the transition from waiting to active. Never
        # redirect a removal to the active job or another waiting entry.
        for jobs in (self.ready, self.pending):
            if req in jobs:
                jobs.remove(req)
                if self.checking and self.checking[0] is req:
                    self.checking[1].set()
                self.session.log("Removed from queue · " + req.title)
                self.session.update()
                return

    def menu(self):
        return [
            (f"Remove · {r.title} → {r.destination}", lambda req=r: self.remove(req))
            for r in (*self.ready, *self.pending)
        ]

    def pump(self):
        s = self.session
        if self.reviewing or s._modal or s.stopping or s.exiting or not s.connected:
            return
        if self.question:
            self._ask()
            if s.stopping or s.exiting or not s.connected:
                return
        if not s.busy and self.ready:
            req = self.ready.popleft()
            if self._current(req):
                self._start(req)
        if self.pending and not self.checking:
            if self.pending[0].scanned and (not s.busy or s._task_kind == "upload"):
                self._review(self.pending.popleft())
                return
            if not s.busy:
                req = self.pending.popleft()
                s.submit(
                    "Checking local files and folders", lambda: req.batch.scan(s.client),
                    lambda _: self._review(req), kind="upload-scan",
                )
            elif s._task_kind == "upload":
                self._check_behind_upload(self.pending[0])
        if not s.busy and not self.checking and self.dirty:
            self.dirty = False
            s.refresh(sync=False, after_upload=True)

    def _check_behind_upload(self, req):
        # A second drop gets its own cancellation event. Do not touch the
        # transfer's progress, connection pool, serial, token or cancel flag.
        event = Event()
        self.checking = (req, event)
        local = SimpleNamespace(api=req.api, cancel=event, progress=lambda *_: None)
        self.session.update()

        def scan():
            try:
                req.batch.scan(local)
            except Exception as exc:
                GLib.idle_add(self._checked, req, exc)
            else:
                GLib.idle_add(self._checked, req, None)

        Thread(target=scan, name="gclsync-local-scan", daemon=True).start()

    def _checked(self, req, problem):
        if not self.checking or self.checking[0] is not req:
            return False
        self.checking = None
        if req in self.pending:
            if problem or not self._current(req):
                self.pending.remove(req)
                if problem and self._current(req):
                    diagnostics.record("upload-scan", problem)
                    detail = str(problem) if isinstance(problem, UserError) else "Cannot read this selection."
                    self.session.message("Could not queue " + req.title + " · " + detail)
            else:
                # If a different modal opened in the meantime, _plan will
                # present this review once that dialog closes.
                req.scanned = True
        self.pump()
        self.session.update()
        return False

    def _review(self, req):
        if not self._current(req):
            return
        self.reviewing = True
        s = self.session
        try:
            # This selection is awaiting a decision, so it is no longer
            # shown among the requests users can remove from the queue.
            s.update()
            if req.review or req.batch.folders or req.batch.skipped:
                if not s._review_upload(req.batch, req.destination, queued=s.busy or bool(self.ready)):
                    return
            if self._current(req):
                self.ready.append(req)
                if s.busy or len(self.ready) > 1:
                    s.log("Queued · " + req.title + " → " + req.destination)
        finally:
            self.reviewing = False
            s.update()
            self.pump()

    def _start(self, req):
        s = self.session

        def uploaded(counts):
            files, folders = counts
            text = f"Uploaded {files:,} file{'s' if files != 1 else ''}"
            if folders:
                text += f" · {folders:,} folder{'s' if folders != 1 else ''}"
            if req.batch.skipped:
                text += f" · {req.batch.skipped:,} skipped"
            s.log(text + " → " + req.destination)

        s.submit(
            "Upload " + req.title + " → " + req.destination,
            lambda: req.batch.run(s.client, lambda conflict: self._resolve(req, conflict)),
            uploaded, retry="upload", quiet=bool(s.error),
        )
