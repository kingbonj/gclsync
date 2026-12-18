# SPDX-License-Identifier: GPL-3.0-or-later
"""Inspect real Debian archives without installing packages or touching a user profile."""

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from gclsync_app import __version__

SOURCE = Path(__file__).resolve().parents[1]
APP = "org.volmar.gclsync"
NAME = f"gclsync_{__version__}_all.deb"


@unittest.skipUnless(os.name == "posix" and shutil.which("dpkg-deb"), "requires dpkg-deb")
class PackagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name)
        cls.env = {
            "HOME": tmp.name,
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C.UTF-8",
            "SOURCE_DATE_EPOCH": "1704067200",
            "DBUS_SESSION_BUS_ADDRESS": "disabled:",
        }
        cls.deb = cls.build("first build", 0o022)
        cls.tree = cls.base / "extracted"
        cls.command("dpkg-deb", "--raw-extract", cls.deb, cls.tree)

    @classmethod
    def command(cls, *args, **kwargs):
        return subprocess.run(
            args, cwd=cls.base, env=cls.env, check=True, capture_output=True, timeout=30, **kwargs
        ).stdout

    @classmethod
    def build(cls, directory, mask):
        folder = cls.base / directory
        cls.command(
            sys.executable, "-IB", SOURCE / "packaging/build_deb.py", "--output-dir", folder, umask=mask
        )
        return folder / NAME

    def test_reproducible_build_and_checksum(self):
        package = self.deb.read_bytes()
        other = self.build("second build", 0o077)
        self.assertEqual(sha256(package).digest(), sha256(other.read_bytes()).digest())
        expected = f"{sha256(package).hexdigest()}  {NAME}\n"
        self.assertEqual(self.deb.with_suffix(".deb.sha256").read_text(), expected)
        self.assertEqual(other.with_suffix(".deb.sha256").read_text(), expected)

    def test_archive_ownership_and_scope(self):
        for option in ("--ctrl-tarfile", "--fsys-tarfile"):
            raw = self.command("dpkg-deb", option, self.deb)
            with tarfile.open(fileobj=BytesIO(raw)) as archive:
                for item in archive:
                    self.assertEqual((item.uid, item.gid, item.mtime), (0, 0, 1704067200))
                    self.assertTrue(item.isfile() or item.isdir())
                    path = Path(item.name)
                    self.assertFalse(path.is_absolute() or ".." in path.parts)
                    if option == "--fsys-tarfile" and item.isfile():
                        self.assertTrue(
                            path.is_relative_to("usr")
                            or path == Path(f"etc/xdg/autostart/{APP}.desktop")
                        )
                    expected = 0o755 if item.isdir() or path == Path("usr/bin/gclsync") else 0o644
                    self.assertEqual(item.mode, expected, item.name)
        control = self.tree / "DEBIAN"
        self.assertEqual({p.name for p in control.iterdir()}, {"control", "conffiles", "md5sums"})
        self.assertEqual((control / "conffiles").read_text(), f"/etc/xdg/autostart/{APP}.desktop\n")
        for field, value in (("Package", "gclsync"), ("Version", __version__), ("Architecture", "all")):
            self.assertEqual(self.command("dpkg-deb", "-f", self.deb, field).decode().strip(), value)
        depends = self.command("dpkg-deb", "-f", self.deb, "Depends").decode()
        for dependency in ("python3-gi", "gir1.2-gtk-3.0", "python3-requests"):
            self.assertIn(dependency, depends)
        for optional in ("nemo", "python3-xlib", "gir1.2-xapp", "ayatana", "gnome-online-accounts"):
            self.assertNotIn(optional, depends)
        recommends = self.command("dpkg-deb", "-f", self.deb, "Recommends").decode()
        self.assertIn("gir1.2-ayatanaappindicator3-0.1", recommends)
        self.assertNotIn("gnome-online-accounts", recommends)
        self.assertIn("gnome-online-accounts", self.command("dpkg-deb", "-f", self.deb, "Suggests").decode())

    def test_onedrive_backend_and_setup_are_included(self):
        guide = self.tree / "usr/share/doc/gclsync/ONEDRIVE-SETUP.md"
        self.assertEqual(guide.read_bytes(), (SOURCE / "ONEDRIVE-SETUP.md").read_bytes())
        for file in ("onedrive.py", "microsoft_login.py"):
            self.assertTrue((self.tree / "usr/share/gclsync/gclsync_app" / file).is_file())

    def test_google_setup_is_documented_without_shipping_client_files(self):
        guide = self.tree / "usr/share/doc/gclsync/GOOGLE-SETUP.md"
        self.assertEqual(guide.read_bytes(), (SOURCE / "GOOGLE-SETUP.md").read_bytes())
        self.assertIn("GNOME Online Accounts", guide.read_text())
        self.assertIn("No Google client credentials", self.command(
            "dpkg-deb", "-f", self.deb, "Description"
        ).decode())
        self.assertFalse(list(self.tree.rglob("*.json")))

    def test_desktop_registration_and_runtime(self):
        share = self.tree / "usr/share"
        menu = share / f"applications/{APP}.desktop"
        tray = self.tree / f"etc/xdg/autostart/{APP}.desktop"
        for entry in (menu, tray):
            self.assertIn(f"Icon={APP}\n", entry.read_text())
            self.assertIn(f"StartupWMClass={APP}\n", entry.read_text())
        self.assertIn('Exec="/usr/bin/gclsync" %F\n', menu.read_text())
        self.assertIn('Exec="/usr/bin/gclsync" --tray\n', tray.read_text())
        self.assertNotIn("OnlyShowIn=", tray.read_text())
        if shutil.which("desktop-file-validate"):
            self.command("desktop-file-validate", menu, tray)
        self.assertIn("*.gclsync-folder", (share / f"mime/packages/{APP}.xml").read_text())
        self.assertTrue((share / f"icons/hicolor/scalable/apps/{APP}.svg").is_file())
        self.assertTrue(
            (share / "icons/hicolor/scalable/mimetypes/application-x-volmar-gclsync.svg").is_file()
        )
        self.assertTrue((share / "doc/gclsync/copyright").is_file())
        installed = share / "gclsync/gclsync_app"
        source = SOURCE / "gclsync_app"
        expected = {
            p.relative_to(source)
            for p in source.rglob("*")
            if p.is_file() and (p.name == "COPYING" or p.suffix in {".py", ".css", ".svg"})
        }
        self.assertEqual(
            {p.relative_to(installed) for p in installed.rglob("*") if p.is_file()}, expected
        )
        for rel in expected:
            self.assertEqual((installed / rel).read_bytes(), (source / rel).read_bytes())

    def test_launcher_ignores_working_directory_and_pythonpath(self):
        (self.base / "gclsync_app.py").write_text("raise RuntimeError('unsafe import')")
        launcher = self.tree / "usr/bin/gclsync"
        result = subprocess.run(
            [launcher, "--check"],
            cwd=self.base,
            env=dict(self.env, PYTHONPATH=str(self.base), PYTHONHOME=str(self.base)),
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        self.assertIn("This check did not contact Google", result.stdout)
        self.assertFalse(list(self.tree.rglob("*.pyc")))
