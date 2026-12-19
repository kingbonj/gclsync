# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulate GitHub responses. The tests never contact a network or run a package."""

import hashlib
import io
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import requests

from gclsync_app import updates
from gclsync_app.drive import Cancelled, Stalled

_VERSION = "0.10.1"
_NAME = f"gclsync_{_VERSION}_all.deb"
_URL = f"https://github.com/kingbonj/gclsync/releases/download/v{_VERSION}/{_NAME}"
_CDN = "https://release-assets.githubusercontent.com/github-production-release-asset/1?sig=private"
_PACKAGE = b"!<arch>\ndebian-binary   1797595818  0     0     100644  4         `\n2.0\n" + b"." * 90000


def response(status=200, body=b"", **headers):
    r = requests.Response()
    r.status_code = status
    r.raw = io.BytesIO(body)
    r.headers.update(headers)
    return r


def metadata(**changes):
    info = {
        "draft": False,
        "prerelease": False,
        "tag_name": "v" + _VERSION,
        "assets": [
            {
                "name": _NAME,
                "browser_download_url": _URL,
                "state": "uploaded",
                "size": len(_PACKAGE),
                "digest": "sha256:" + hashlib.sha256(_PACKAGE).hexdigest(),
            }
        ],
    }
    info.update(changes)
    return info


class UpdateTests(unittest.TestCase):
    def setUp(self):
        profile = TemporaryDirectory()
        self.addCleanup(profile.cleanup)
        self.folder = Path(profile.name)
        self.dest = self.folder / "chosen name.deb"
        self.cancel = Event()
        self.progress = []
        self.release = updates.Release(
            _VERSION, _NAME, len(_PACKAGE), _URL, hashlib.sha256(_PACKAGE).hexdigest()
        )
        version = patch.object(updates, "__version__", "0.9.9")
        version.start()
        self.addCleanup(version.stop)
        requests_patch = patch.object(requests.Session, "request", autospec=True)
        self.request = requests_patch.start()
        self.addCleanup(requests_patch.stop)

    def check(self, info):
        self.request.return_value = response(body=json.dumps(info).encode())
        return updates.check(self.cancel)

    def download(self, *responses, release=None, progress=None):
        self.request.side_effect = list(responses)
        callback = progress or (lambda *args: self.progress.append(args))
        return updates.download(release or self.release, self.dest, callback, self.cancel)

    def test_stable_numeric_version_and_anonymous_session(self):
        info = metadata()
        info["assets"].insert(0, {"name": "notes.txt"})
        self.assertEqual(self.check(info), self.release)
        session, method, url = self.request.call_args.args
        self.assertEqual(method, "GET")
        self.assertEqual(url, "https://api.github.com/repos/kingbonj/gclsync/releases/latest")
        self.assertFalse(session.trust_env)
        self.assertFalse(self.request.call_args.kwargs["allow_redirects"])
        self.assertNotIn("Authorization", self.request.call_args.kwargs["headers"])
        self.assertNotIn("Authorization", session.headers)

    def test_no_published_update(self):
        self.request.return_value = response(404)
        self.assertIsNone(updates.check(self.cancel))
        for fields in (
            {"draft": True},
            {"prerelease": True},
            {"tag_name": "v0.9.9"},
            {"tag_name": "v0.8.42"},
        ):
            self.assertIsNone(self.check(metadata(**fields)))

    def test_reject_ambiguous_or_incomplete_metadata(self):
        for info in (
            [],
            {},
            metadata(tag_name="v0.12.0-rc1"),
            metadata(tag_name="0.12.0"),
            metadata(assets=None),
            metadata(assets=[]),
            metadata(assets=metadata()["assets"] * 2),
        ):
            with self.subTest(info=info), self.assertRaises(updates.UpdateError):
                self.check(info)
        for changes in (
            {"digest": None},
            {"digest": "md5:bad"},
            {"digest": "sha256:wrong"},
            {"browser_download_url": _URL + "?trick"},
            {"size": -1},
            {"size": True},
            {"size": 1 << 40},
            {"name": "other.deb"},
            {"state": "pending"},
        ):
            info = metadata()
            info["assets"][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(updates.UpdateError):
                self.check(info)

    def test_metadata_limits_and_http_errors(self):
        for r in (
            response(302, Location=_CDN),
            response(429),
            response(500),
            response(body=b"<html>"),
            response(body=b" " * (1024 * 1024 + 1)),
        ):
            self.request.return_value = r
            with self.assertRaises(updates.UpdateError):
                updates.check(self.cancel)

    def test_download_reports_bytes_and_follows_only_github_asset_redirects(self):
        dest = self.download(response(302, Location=_CDN), response(body=_PACKAGE))
        self.assertEqual(dest, self.dest)
        self.assertEqual(self.dest.read_bytes(), _PACKAGE)
        self.assertEqual(list(self.folder.iterdir()), [self.dest])
        self.assertEqual([c.args[2] for c in self.request.call_args_list], [_URL, _CDN])
        for call in self.request.call_args_list:
            self.assertFalse(call.args[0].trust_env)
            self.assertFalse(call.kwargs["allow_redirects"])
        self.assertGreater(len(self.progress), 1)
        self.assertEqual(self.progress[-1][1:], (len(_PACKAGE), len(_PACKAGE)))

    def test_download_blocks_redirects_outside_allowlist(self):
        for url in (
            "",
            "/relative",
            "http://release-assets.githubusercontent.com/1",
            "https://release-assets.githubusercontent.com.evil.invalid/1",
            "https://github.com@evil.invalid/1",
            "https://[unclosed",
        ):
            self.request.reset_mock()
            with self.subTest(url=url), self.assertRaises(updates.UpdateError):
                self.download(response(302, Location=url))
            self.request.assert_called_once()
        with self.assertRaises(updates.UpdateError):
            self.download(*(response(307, Location=_CDN) for _ in range(4)))
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_reject_substituted_release_before_network(self):
        for changes in ({"url": _CDN}, {"filename": "../other.deb"}, {"version": "0.1.1"}):
            with self.assertRaises(updates.UpdateError):
                self.download(release=replace(self.release, **changes))
        self.request.assert_not_called()

    def test_reject_bad_size_digest_or_html_without_leaving_partial_file(self):
        for payload in (_PACKAGE[:-1], _PACKAGE + b"!", _PACKAGE[:-1] + b"!"):
            with self.assertRaises(updates.UpdateError):
                self.download(response(body=payload))
        html = b"<html>Connection failed</html>"
        release = replace(self.release, size=len(html), digest=hashlib.sha256(html).hexdigest())
        with self.assertRaises(updates.UpdateError):
            self.download(response(body=html), release=release)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_cancel_before_or_during_download(self):
        self.cancel.set()
        with self.assertRaises(Cancelled):
            self.download()
        self.request.assert_not_called()
        for threshold in (1, len(_PACKAGE)):
            self.cancel.clear()

            def stop(msg, done, total, threshold=threshold):
                if done >= threshold:
                    self.cancel.set()

            with self.assertRaises(Cancelled):
                self.download(response(body=_PACKAGE), progress=stop)
            self.assertEqual(list(self.folder.iterdir()), [])

    def test_never_overwrite_an_existing_or_racing_destination(self):
        self.dest.symlink_to(self.folder / "missing")
        first = self.download(response(body=_PACKAGE))
        self.assertEqual(first.name, "chosen name (1).deb")
        self.assertEqual(first.read_bytes(), _PACKAGE)
        self.assertTrue(self.dest.is_symlink())
        self.dest.unlink()

        def race(msg, done, total):
            if done == total:
                self.dest.write_text("someone else's file")

        second = self.download(response(body=_PACKAGE), progress=race)
        self.assertEqual(second.name, "chosen name (2).deb")
        self.assertEqual(second.read_bytes(), _PACKAGE)
        self.assertEqual(self.dest.read_text(), "someone else's file")
        self.assertCountEqual(self.folder.iterdir(), [self.dest, first, second])

    def test_timeout_and_network_failure_do_not_disclose_signed_urls(self):
        for problem, expected in (
            (requests.ConnectionError(_CDN), updates.UpdateError),
            (requests.Timeout(_CDN), Stalled),
        ):
            with self.assertRaises(expected) as caught:
                self.download(response(302, Location=_CDN), problem)
            self.assertNotIn("private", str(caught.exception))
            self.assertEqual(list(self.folder.iterdir()), [])
