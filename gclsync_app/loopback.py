# SPDX-License-Identifier: GPL-3.0-or-later
"""One browser redirect per explicit sign-in. Run on the connection worker."""

from contextlib import suppress
import re
import secrets
import socket
import time
from urllib.parse import parse_qsl

from .client import UserError
from .drive import Cancelled


def _check(cancel, deadline, provider):
    if cancel.is_set():
        raise Cancelled(f"{provider} sign-in cancelled.")
    left = deadline - time.monotonic()
    if left <= 0:
        raise UserError(f"{provider} sign-in timed out. Connect again to retry.")
    return min(left, 0.2)


def _callback(peer, host, state, cancel, deadline, provider):
    # Accept only a short GET to the exact redirect address. A speculative
    # browser connection must not keep a subsequent callback waiting.
    data = bytearray()
    until = min(deadline, time.monotonic() + 1)
    while b"\r\n\r\n" not in data:
        if len(data) >= 16384 or time.monotonic() >= until:
            return
        peer.settimeout(_check(cancel, deadline, provider))
        try:
            block = peer.recv(min(4096, 16384 - len(data)))
        except OSError:
            return
        if not block:
            return
        data.extend(block)
    try:
        line, *headers = data.partition(b"\r\n\r\n")[0].decode("ascii").split("\r\n")
        match = re.fullmatch(r"GET /\?([!-~]+) HTTP/1\.[01]", line)
        if not match or "#" in line or re.search(r"%(?![0-9A-Fa-f]{2})", line):
            return
        hosts = []
        for header in headers:
            name, value = header.split(":", 1)
            if not name or name.strip() != name:
                return
            if name.lower() == "host":
                hosts.append(value.strip())
        if hosts != [host]:
            return
        pairs = parse_qsl(
            match[1], keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=32
        )
        args = dict(pairs)
        if len(args) != len(pairs) or not secrets.compare_digest(args.get("state", ""), state):
            return
        if ("code" in args) == ("error" in args):
            return
        value = args.get("code") or args.get("error") or ""
        if re.fullmatch(r"[!-~]{1,4096}", value):
            return args
    except (TypeError, ValueError):
        # Never echo or log browser input, even on malformed requests.
        return


def _reply(peer, valid):
    status = b"200 OK" if valid else b"400 Bad Request"
    text = (
        b"Return to Gclsync to finish signing in. You can close this tab."
        if valid else b"Invalid sign-in response. Return to Gclsync."
    )
    with suppress(OSError):
        peer.settimeout(0.2)
        peer.sendall(
            b"HTTP/1.1 " + status + b"\r\nConnection: close\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\nCache-Control: no-store\r\n"
            b"Referrer-Policy: no-referrer\r\nContent-Security-Policy: default-src 'none'\r\n"
            b"Content-Length: " + str(len(text)).encode() + b"\r\n\r\n" + text
        )


def receive_code(launch, state, cancel, timeout=180, *, provider="Google"):
    """Launch the browser asynchronously, then return (code, exact redirect URI)."""
    # Microsoft Entra ignores the ephemeral port for a registered http://localhost
    # desktop redirect. Always bind to the literal IPv4 loopback address.
    hostname = {"Google": "127.0.0.1", "Microsoft": "localhost"}[provider]
    deadline = time.monotonic() + timeout
    _check(cancel, deadline, provider)
    if not state or not state.isascii():
        raise UserError(f"Could not start {provider} sign-in.")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(4)
            host = hostname + ":" + str(listener.getsockname()[1])
            uri = "http://" + host + "/"
            launch(uri)
            while True:
                listener.settimeout(_check(cancel, deadline, provider))
                try:
                    peer, _ = listener.accept()
                except (socket.timeout, ConnectionAbortedError):
                    continue
                with peer:
                    args = _callback(peer, host, state, cancel, deadline, provider)
                    _check(cancel, deadline, provider)
                    _reply(peer, bool(args))
                if args:
                    break
    except OSError:
        raise UserError(
            f"Could not receive {provider} sign-in on this computer. Check local networking."
        ) from None
    if args.get("error") == "access_denied":
        raise Cancelled(f"{provider} sign-in cancelled.")
    if "error" in args:
        raise UserError(f"{provider} could not authorize this connection. Sign in again to retry.")
    return args["code"], uri
