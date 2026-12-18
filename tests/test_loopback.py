# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulate a browser with real local sockets. No Google account or remote traffic."""

from concurrent.futures import ThreadPoolExecutor
import errno
from queue import Queue
import socket
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from gclsync_app.client import UserError
from gclsync_app.drive import Cancelled
from gclsync_app.loopback import receive_code


class CallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Some isolated desktop harnesses disable even their loopback device.
        try:
            with socket.socket() as listener, socket.socket() as probe:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                probe.settimeout(1)
                probe.connect(listener.getsockname())
        except OSError as exc:
            if exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL):
                raise unittest.SkipTest("loopback is disabled") from None
            raise

    def setUp(self):
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.pool.shutdown)
        self.cancel = Event()
        self.addCleanup(self.cancel.set)
        self.launches = Queue()

    def start(self, timeout=5):
        self.result = self.pool.submit(
            receive_code, self.launches.put, "one_time_state", self.cancel, timeout
        )
        self.uri = self.launches.get(timeout=2)
        parsed = urlsplit(self.uri)
        self.assertEqual(self.uri, f"http://127.0.0.1:{parsed.port}/")
        self.address = parsed.hostname, parsed.port
        self.host = parsed.netloc

    def request(self, path, host=None, method="GET"):
        with socket.create_connection(self.address, timeout=2) as conn:
            header = f"{method} {path} HTTP/1.1\r\nHost: {host or self.host}\r\n\r\n"
            conn.sendall(header.encode())
            with conn.makefile("rb") as stream:
                reply = stream.read()
            self.assertIn(b"Cache-Control: no-store", reply)
            self.assertIn(b"Referrer-Policy: no-referrer", reply)
            self.assertNotIn(b"Location:", reply)
            self.assertNotIn(b"one_time_state", reply)
            self.assertNotIn(b"private", reply)
            return int(reply.split()[1])

    def assert_closed(self):
        self.assertTrue(self.launches.empty())
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(self.address, timeout=1).close()

    def test_invalid_callbacks_are_ignored_then_one_valid_code_is_returned(self):
        self.start()
        valid = "/?code=4%2Fprivate-code&state=one_time_state&scope=drive&authuser=0"
        for path in (
            "/favicon.ico",
            "/other" + valid,
            self.uri + valid[1:],
            "/?code=private",
            "/?code=private&state=wrong",
            "/?error=access_denied&state=wrong",
            "/?state=one_time_state&code=",
            "/?state=one_time_state&code=%0D%0A",
            "/?state=one_time_state&code=bad%xx",
            "/?state=one_time_state&code=" + "x" * 4097,
            valid + "&state=wrong",
            valid + "&%63ode=other",
            valid + "&error=access_denied",
            valid + "#fragment",
        ):
            with self.subTest(path=path[:40]):
                self.assertEqual(self.request(path), 400)
        self.assertEqual(self.request(valid, "localhost"), 400)
        self.assertEqual(self.request(valid, self.host + "\r\nHost: invalid"), 400)
        self.assertEqual(self.request(valid, method="POST"), 400)
        self.assertEqual(self.request(valid), 200)
        self.assertEqual(self.result.result(timeout=2), ("4/private-code", self.uri))
        self.assert_closed()

    def test_denied_and_failed_consent_do_not_reveal_browser_input(self):
        for error, kind in (("access_denied", Cancelled), ("private-error", UserError)):
            self.start()
            self.request(f"/?state=one_time_state&error={error}&error_description=private")
            with self.assertRaises(kind) as failure:
                self.result.result(timeout=2)
            self.assertNotIn("private", str(failure.exception))
            self.assert_closed()

    def test_cancel_while_peer_holds_incomplete_request(self):
        self.start()
        with socket.create_connection(self.address, timeout=2) as browser:
            browser.sendall(b"GET /?code=private HTTP/1.1\r\n")
            time.sleep(0.05)
            self.cancel.set()
            with self.assertRaises(Cancelled):
                self.result.result(timeout=1)
        self.assert_closed()

    def test_timeout_and_pre_cancel_do_not_leave_a_listener(self):
        self.start(timeout=0.1)
        with self.assertRaisesRegex(UserError, "timed out"):
            self.result.result(timeout=1)
        self.assert_closed()
        self.cancel.set()
        launch = Mock()
        with patch("socket.socket") as new, self.assertRaises(Cancelled):
            receive_code(launch, "state", self.cancel)
        new.assert_not_called()
        launch.assert_not_called()

    def test_browser_launch_failure_closes_the_listener(self):
        def fail(uri):
            self.address = ("127.0.0.1", urlsplit(uri).port)
            raise UserError("Browser unavailable")

        with self.assertRaisesRegex(UserError, "Browser unavailable"):
            receive_code(fail, "state", self.cancel)
        self.assert_closed()
