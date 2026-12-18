# SPDX-License-Identifier: GPL-3.0-or-later
"""Real HTTP stalls with local socket pairs. No listening port or network access."""

from contextlib import ExitStack
import socket
import threading
import time
import unittest
from unittest.mock import patch
import requests
from urllib3.connection import HTTPConnection
from gclsync_app import network
from gclsync_app.drive import Cancelled, Stalled


class StopTests(unittest.TestCase):
    url = "http://gclsync.invalid/example"

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.local, self.peer = socket.socketpair()
        self.peer.settimeout(1.5)
        self.addCleanup(self.local.close)
        self.addCleanup(self.peer.close)
        stack.enter_context(patch.object(HTTPConnection, "_new_conn", return_value=self.local))
        stack.enter_context(patch("socket.getaddrinfo", side_effect=AssertionError("no internet")))
        self.session = stack.enter_context(requests.Session())
        self.session.trust_env = False
        self.cancel = threading.Event()

    def interrupt(self):
        timer = threading.Timer(0.12, self.cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)

    def eof(self):
        # A blocked worker must not retain a live HTTP connection after Cancel.
        received = b""
        while True:
            chunk = self.peer.recv(4096)
            if not chunk:
                break
            received += chunk
        self.assertIn(b"GET /example ", received)

    def test_cancel_stalled_headers_closes_socket(self):
        self.interrupt()
        start = time.monotonic()
        with self.assertRaises(Cancelled):
            network.request(self.session, "GET", self.url, self.cancel)
        self.assertLess(time.monotonic() - start, 1.5)
        self.eof()

    def test_cancel_blocked_read_closes_socket(self):
        self.peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 4096\r\n\r\nabcd")
        with network.request(self.session, "GET", self.url, self.cancel, stream=True) as response:
            self.interrupt()
            with self.assertRaises(Cancelled):
                list(network.iter_content(response, 2048, self.cancel))
        self.eof()

    def test_timeout_without_user_input(self):
        with patch.object(network, "STALL_SECONDS", 0.16), self.assertRaises(Stalled):
            network.request(self.session, "GET", self.url, self.cancel)
        self.eof()

    def test_cancel_before_connect_does_not_send_late_mutation(self):
        wait = threading.Event()
        started = threading.Event()

        def delayed():
            started.set()
            wait.wait(3)
            return self.local

        with patch.object(HTTPConnection, "_new_conn", side_effect=delayed):
            self.interrupt()
            try:
                with self.assertRaises(Cancelled):
                    network.request(self.session, "POST", self.url, self.cancel, data=b"payload")
                self.assertTrue(started.is_set())
                self.cancel.clear()
            finally:
                wait.set()
            self.assertEqual(self.peer.recv(128), b"")

    def test_pre_cancelled_no_call(self):
        self.cancel.set()
        with patch.object(self.session, "request") as call, self.assertRaises(Cancelled):
            network.request(self.session, "POST", self.url, self.cancel, data=b"payload")
        call.assert_not_called()
