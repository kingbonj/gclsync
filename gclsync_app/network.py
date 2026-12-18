# SPDX-License-Identifier: GPL-3.0-or-later
"""Cancellable requests transport. No timers or workers outside an active request.

A connection is tracked per request, including when urllib3 reuses a pooled
connection. This lets the controller interrupt a blocked read or write. A late
DNS lookup may return after cancellation, so the transport also checks a
per-request stop flag before sending any bytes. No global socket monkeypatch.
"""

import queue
import socket
import threading
import time

import requests
from urllib3 import connectionpool

_LOCAL = threading.local()
STALL_SECONDS = 45
_WAIT = 0.12
_END = object()


class _Guard:
    def __init__(self):
        self.stopped = threading.Event()
        self.sock = None
        self.last = time.monotonic()

    def check(self, conn):
        self.sock = conn.sock
        if self.stopped.is_set():
            self.abort()
            raise OSError("Request cancelled")
        self.last = time.monotonic()

    def abort(self):
        self.stopped.set()
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass

    def wait(self, cancel):
        from .drive import Cancelled, Stalled

        if cancel.is_set():
            self.abort()
            raise Cancelled("Transfer cancelled.")
        if time.monotonic() - self.last > STALL_SECONDS:
            self.abort()
            raise Stalled("No response from the server. Check the connection and retry.")


class _Connection:
    def connect(self):
        guard = getattr(_LOCAL, "guard", None)
        if guard:
            guard.check(self)
        super().connect()
        if guard:
            guard.check(self)

    def send(self, data):
        guard = getattr(_LOCAL, "guard", None)
        if guard:
            guard.check(self)
        return super().send(data)


def _guard_pool(session, url):
    if not isinstance(session, requests.Session):
        return
    adapter = session.get_adapter(url)
    if type(adapter) is not requests.adapters.HTTPAdapter or getattr(adapter, "_gclsync_guarded", False):
        return
    manager = adapter.poolmanager
    # This mapping is initially shared across PoolManagers. Always copy first.
    classes = dict(manager.pool_classes_by_scheme)
    for scheme, pool in tuple(classes.items()):
        if not issubclass(pool, connectionpool.HTTPConnectionPool):
            continue
        cls = type("InterruptibleConnection", (_Connection, pool.ConnectionCls), {})
        classes[scheme] = type("InterruptiblePool", (pool,), {"ConnectionCls": cls})
    manager.pool_classes_by_scheme = classes
    adapter._gclsync_guarded = True


def request(session, method, url, cancel, **kwargs):
    """Return a requests.Response or raise Cancelled/Stalled without blocking GTK."""
    from .drive import Cancelled, Stalled

    guard = _Guard()
    guard.wait(cancel)
    _guard_pool(session, url)
    ready = threading.Event()
    result = []
    kwargs.setdefault("timeout", (8, 40))
    kwargs.setdefault("allow_redirects", False)

    def run():
        _LOCAL.guard = guard
        try:
            if guard.stopped.is_set():
                return
            response = session.request(method, url, **kwargs)
            if guard.stopped.is_set():
                response.close()
            else:
                response._gclsync_guard = guard
                result.append(response)
        except Exception as exc:
            result.append(exc)
        finally:
            del _LOCAL.guard
            ready.set()

    threading.Thread(target=run, name="gclsync-http", daemon=True).start()
    try:
        while not ready.wait(_WAIT):
            guard.wait(cancel)
        guard.wait(cancel)
    except (Cancelled, Stalled):
        if result and isinstance(result[0], requests.Response):
            result[0].close()
        raise
    value = result[0]
    if isinstance(value, requests.Timeout):
        raise Stalled("The server did not respond in time. Check the connection and retry.") from None
    if isinstance(value, Exception):
        raise value
    return value


def iter_content(response, chunk_size, cancel):
    """One bounded buffer per active stream, with interruptible reads and backpressure."""
    from .drive import Stalled

    guard = getattr(response, "_gclsync_guard", None)
    if not isinstance(guard, _Guard):
        guard = _Guard()
    guard.last = time.monotonic()
    guard.wait(cancel)
    blocks = queue.Queue(maxsize=2)

    def put(value):
        while not guard.stopped.is_set():
            try:
                blocks.put(value, timeout=_WAIT)
                return True
            except queue.Full:
                continue
        return False

    def read():
        try:
            for block in response.iter_content(chunk_size):
                if block and not put(block):
                    return
            put(_END)
        except Exception as exc:
            put(exc)

    threading.Thread(target=read, name="gclsync-stream", daemon=True).start()
    complete = False
    try:
        while True:
            guard.wait(cancel)
            try:
                block = blocks.get(timeout=_WAIT)
            except queue.Empty:
                continue
            guard.wait(cancel)
            if block is _END:
                complete = True
                return
            if isinstance(block, requests.Timeout):
                raise Stalled("Download stalled. Check the connection and retry.") from None
            if isinstance(block, Exception):
                raise block
            yield block
            guard.last = time.monotonic()
    finally:
        if not complete:
            guard.abort()
