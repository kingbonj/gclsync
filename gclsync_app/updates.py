# SPDX-License-Identifier: GPL-3.0-or-later
"""Manual stable release checks. No provider session, persistent state or installer."""

import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import requests

from . import __version__, network
from .client import UserError
from .drive import Cancelled

_LATEST = "https://api.github.com/repos/kingbonj/gclsync/releases/latest"
_DOWNLOAD = "https://github.com/kingbonj/gclsync/releases/download"
_ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
_MAX_METADATA = 1024 * 1024
_MAX_PACKAGE = 64 * 1024 * 1024
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")


class UpdateError(UserError):
    """Safe to display. Never include a signed CDN URL or response body."""


@dataclass(frozen=True)
class Release:
    version: str
    filename: str
    size: int
    url: str
    digest: str


def _version(value):
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise UpdateError("Expected a stable Gclsync version such as 0.3.0.")
    return tuple(map(int, value.split(".")))


def _validate(release):
    if _version(release.version) <= _version(__version__):
        raise UpdateError("This package is not newer than the installed version.")
    filename = f"gclsync_{release.version}_all.deb"
    if (
        release.filename != filename
        or release.url != f"{_DOWNLOAD}/v{release.version}/{filename}"
        or type(release.size) is not int
        or not 0 < release.size <= _MAX_PACKAGE
        or not isinstance(release.digest, str)
        or not re.fullmatch("[0-9a-f]{64}", release.digest)
    ):
        raise UpdateError("GitHub did not provide a valid package URL, size and SHA-256 checksum.")


@contextmanager
def _session():
    try:
        with requests.Session() as session:
            # Keep cloud credentials, .netrc and persistent cookies out of update requests.
            session.trust_env = False
            session.headers.update(
                {"User-Agent": f"gclsync/{__version__}", "Accept-Encoding": "identity"}
            )
            yield session
    except requests.RequestException:
        raise UpdateError("Could not reach GitHub securely. Check your connection and retry.") from None


def _http_status(response):
    if response.status_code in (403, 429):
        raise UpdateError("GitHub denied or rate-limited the request. Try again later.")
    if response.status_code != 200:
        raise UpdateError(f"GitHub returned HTTP {response.status_code}. Check for updates again.")


def check(cancel):
    """Return a verified asset description, or None when there is no newer stable release."""
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}
    with (
        _session() as session,
        network.request(
            session, "GET", _LATEST, cancel, headers=headers, stream=True, allow_redirects=False
        ) as response,
    ):
        if response.status_code == 404:
            return None
        _http_status(response)
        raw = bytearray()
        for chunk in network.iter_content(response, 65536, cancel):
            if len(raw) + len(chunk) > _MAX_METADATA:
                raise UpdateError("The GitHub release description is too large.")
            raw.extend(chunk)
    try:
        info = json.loads(raw)
    except (ValueError, RecursionError):
        raise UpdateError("GitHub returned an unreadable release description.") from None
    if not isinstance(info, dict) or any(type(info.get(k)) is not bool for k in ("draft", "prerelease")):
        raise UpdateError("GitHub returned incomplete release metadata.")
    if info["draft"] or info["prerelease"]:
        return None
    tag = info.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise UpdateError("The latest Gclsync release has an unexpected version tag.")
    version = tag[1:]
    if _version(version) <= _version(__version__):
        return None
    filename = f"gclsync_{version}_all.deb"
    assets = info.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("GitHub returned an incomplete list of release files.")
    matches = [a for a in assets if isinstance(a, dict) and a.get("name") == filename]
    if len(matches) != 1 or matches[0].get("state") != "uploaded":
        raise UpdateError(f"Gclsync {version} has no unique, ready Debian package. Try again later.")
    asset = matches[0]
    digest = asset.get("digest")
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        raise UpdateError("This package has no GitHub SHA-256 checksum. Try again later.")
    release = Release(
        version, filename, asset.get("size"), asset.get("browser_download_url"), digest[7:]
    )
    _validate(release)
    return release


def _asset_url(location):
    try:
        parsed = urlsplit(location)
    except (ValueError, TypeError):
        parsed = None
    if not parsed or parsed.scheme != "https" or parsed.netloc not in _ASSET_HOSTS or parsed.fragment:
        raise UpdateError("GitHub redirected the download to an unexpected location.")
    return location


def _fetch(release, part, progress, cancel):
    url = release.url
    with _session() as session:
        for _ in range(4):
            session.cookies.clear()
            with network.request(
                session, "GET", url, cancel, stream=True, allow_redirects=False
            ) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    url = _asset_url(response.headers.get("Location", ""))
                    continue
                _http_status(response)
                digest = hashlib.sha256()
                done = 0
                with part.open("xb") as output:
                    for chunk in network.iter_content(response, 65536, cancel):
                        done += len(chunk)
                        if done > release.size:
                            raise UpdateError("The package exceeds its published size.")
                        digest.update(chunk)
                        output.write(chunk)
                        progress(f"Downloading {release.filename}", done, release.size)
                if done != release.size or digest.hexdigest() != release.digest:
                    raise UpdateError(
                        "Package size or SHA-256 verification failed. No package was saved."
                    )
                # Check the ar envelope and the required first member, even if a web
                # error page was accidentally uploaded as a release asset.
                with part.open("rb") as stream:
                    header = stream.read(72)
                if not header.startswith(b"!<arch>\ndebian-binary ") or header[68:] != b"2.0\n":
                    raise UpdateError("The downloaded file is not a Debian package.")
                return
    raise UpdateError("Too many GitHub download redirects.")


def download(release, destination: Path, progress, cancel) -> Path:
    """Publish only a complete, verified file. Never replace or execute a local file."""
    _validate(release)
    destination = Path(destination)
    if cancel.is_set():
        raise Cancelled("Download cancelled.")
    if os.path.lexists(destination):
        raise UpdateError("That file already exists. Choose a new filename.")
    try:
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".gclsync-") as tmp:
            part = Path(tmp) / "package"
            _fetch(release, part, progress, cancel)
            if cancel.is_set():
                raise Cancelled("Download cancelled.")
            os.link(part, destination)
    except FileExistsError:
        raise UpdateError("The destination already exists. Choose a new filename.") from None
    except OSError:
        raise UpdateError(
            "Could not save the package. Check free space and choose a local folder."
        ) from None
    return destination
