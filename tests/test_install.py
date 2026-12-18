# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the actual desktop utilities in a disposable, offline user profile."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

SOURCE = Path(__file__).resolve().parents[1]
APP = "org.volmar.gclsync"
MIME = "application/x-volmar-gclsync"


@unittest.skipUnless(os.name == "posix" and os.geteuid() != 0, "requires an unprivileged user")
@unittest.skipUnless(
    all(
        shutil.which(tool)
        for tool in ("update-mime-database", "update-desktop-database", "desktop-file-validate", "gio")
    ),
    "requires shared-mime-info, desktop-file-utils and gio",
)
class DesktopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "source tree"
        self.src.mkdir()
        for name in ("install.sh", "uninstall.sh", "desktop.py"):
            shutil.copy2(SOURCE / name, self.src / name)
        package = self.src / "gclsync_app"
        shutil.copytree(SOURCE / "gclsync_app", package)
        # Exercise the real launcher without importing GTK, GOA or the Drive client.
        (package / "__init__.py").write_text("")
        (package / "__main__.py").write_text(
            "import json, sys, pathlib\n"
            "(pathlib.Path.home() / 'args').write_text(json.dumps(sys.argv[1:]))\n"
        )
        self.home = self.root / "Home with spaces"
        self.data = self.home / "custom data"
        self.config = self.home / "custom config"
        self.config.mkdir(parents=True)
        self.env = dict(
            HOME=str(self.home),
            PATH="/usr/bin:/bin",
            LC_ALL="C.UTF-8",
            XDG_CONFIG_HOME=str(self.config),
            XDG_DATA_HOME=str(self.data),
            XDG_CACHE_HOME=str(self.home / ".cache"),
            GIO_USE_VFS="local",
            GSETTINGS_BACKEND="memory",
            DBUS_SESSION_BUS_ADDRESS="disabled:",
        )
        self.launcher = self.home / ".local/bin/gclsync"
        self.lib = self.home / ".local/lib/volmar-gclsync"
        self.menu = self.data / f"applications/{APP}.desktop"
        self.autostart = self.config / f"autostart/{APP}.desktop"
        self.args = self.home / "args"

    def command(self, *args, check=True):
        return subprocess.run(
            args, cwd=self.root, env=self.env, check=check, capture_output=True, text=True, timeout=15
        )

    def setup_command(self, action="install", check=True):
        return self.command("/bin/sh", self.src / f"{action}.sh", check=check)

    def test_desktop_registration_and_removal(self):
        defaults = self.config / "mimeapps.list"
        defaults.write_text("[Default Applications]\ntext/plain=unrelated.desktop;\n")
        offline = self.data / "gclsync/Recovered/personal.txt"
        offline.parent.mkdir(parents=True)
        offline.write_text("keep this")
        self.setup_command()
        self.assertFalse(self.args.exists())
        self.assertTrue(os.access(self.launcher, os.X_OK))
        self.command("desktop-file-validate", self.menu, self.autostart)
        self.assertIn(f'Exec="{self.launcher}" --tray\n', self.autostart.read_text())
        for entry in (self.autostart, self.menu):
            self.assertIn(f"Icon={APP}\n", entry.read_text())
            self.assertIn(f"StartupWMClass={APP}\n", entry.read_text())
        self.assertNotIn("MimeType=", self.autostart.read_text())
        self.assertIn(f'Exec="{self.launcher}" %F\n', self.menu.read_text())
        self.assertTrue((self.data / f"icons/hicolor/scalable/apps/{APP}.svg").is_file())
        ref = self.root / "📁 file $(false) #.gclsync"
        ref.write_text("ad" * 32)
        self.assertIn(MIME, self.command("gio", "info", "-a", "standard::content-type", ref).stdout)
        self.assertIn(f"{APP}.desktop", self.command("gio", "mime", MIME).stdout.splitlines()[0])
        folder = self.root / "▸ Camera uploads.gclsync-folder"
        folder.write_text("cd" * 32)
        self.assertIn(
            MIME + "-folder", self.command("gio", "info", "-a", "standard::content-type", folder).stdout
        )
        self.assertIn(
            f"{APP}.desktop", self.command("gio", "mime", MIME + "-folder").stdout.splitlines()[0]
        )
        self.command("gio", "launch", self.menu, ref)
        for _ in range(100):
            if self.args.exists() and self.args.stat().st_size:
                break
            time.sleep(0.02)
        self.assertEqual(json.loads(self.args.read_text()), [str(ref)])
        self.setup_command("uninstall")
        self.setup_command("uninstall")
        for path in (
            self.lib,
            self.launcher,
            self.menu,
            self.autostart,
            self.data / f"mime/packages/{APP}.xml",
            self.data / f"icons/hicolor/scalable/apps/{APP}.svg",
        ):
            self.assertFalse(path.exists(), str(path))
        self.assertNotIn(f"{APP}.desktop", self.command("gio", "mime", MIME, check=False).stdout)
        self.assertEqual(offline.read_text(), "keep this")
        self.assertEqual(defaults.read_text(), "[Default Applications]\ntext/plain=unrelated.desktop;\n")

    @unittest.skipUnless(shutil.which("gtk-update-icon-cache"), "requires GTK icon cache utility")
    def test_existing_icon_cache_includes_new_launcher_and_drops_it_on_uninstall(self):
        icons = self.data / "icons/hicolor"
        seed = icons / "scalable/apps/other-app.svg"
        seed.parent.mkdir(parents=True)
        seed.write_bytes((self.src / "gclsync_app/icons/gclsync.svg").read_bytes())
        self.command("gtk-update-icon-cache", "-f", "-t", icons)
        cache = icons / "icon-theme.cache"
        self.assertNotIn(APP.encode(), cache.read_bytes())
        self.setup_command()
        self.assertIn(APP.encode(), cache.read_bytes())
        self.setup_command("uninstall")
        self.assertNotIn(APP.encode(), cache.read_bytes())
        self.assertIn(b"other-app", cache.read_bytes())
        self.assertTrue(seed.is_file())

    def test_update_and_launcher_import_path(self):
        self.env.pop("XDG_CONFIG_HOME")
        self.env.pop("XDG_DATA_HOME")
        obsolete = self.src / "gclsync_app/obsolete.py"
        obsolete.touch()
        self.setup_command()
        obsolete.unlink()
        self.setup_command()
        self.assertFalse((self.lib / "gclsync_app/obsolete.py").exists())
        self.assertTrue((self.home / f".config/autostart/{APP}.desktop").is_file())
        (self.root / "gclsync_app.py").write_text("raise RuntimeError('unsafe import')")
        self.env["PYTHONPATH"] = str(self.root)
        self.command(self.launcher, "--tray")
        self.assertEqual(json.loads(self.args.read_text()), ["--tray"])
        self.assertFalse(list(self.lib.rglob("*.pyc")))

    def test_does_not_replace_unknown_launcher_or_follow_symlinks(self):
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("existing program")
        self.assertNotEqual(self.setup_command(check=False).returncode, 0)
        self.assertEqual(self.launcher.read_text(), "existing program")
        self.launcher.unlink()
        victim = self.root / "unrelated file"
        victim.write_text("original")
        self.launcher.symlink_to(victim)
        self.assertNotEqual(self.setup_command(check=False).returncode, 0)
        self.assertEqual(victim.read_text(), "original")
        self.assertFalse(self.menu.exists())
        self.assertFalse(self.lib.exists())

    def test_changed_file_blocks_replacement_or_uninstall(self):
        self.setup_command()
        self.menu.write_text("local edits")
        for action in ("install", "uninstall"):
            self.assertNotEqual(self.setup_command(action, check=False).returncode, 0)
            self.assertEqual(self.menu.read_text(), "local edits")
            self.assertTrue(self.launcher.is_file())

    def test_previous_unknown_directory_remains_intact(self):
        self.lib.mkdir(parents=True)
        (self.lib / "old").touch()
        self.assertNotEqual(self.setup_command(check=False).returncode, 0)
        self.assertTrue((self.lib / "old").exists())
        self.assertFalse(self.launcher.exists())

    def legacy_install(self, name="gsync"):
        lib = self.home / f".local/lib/volmar-{name}"
        files = (
            self.home / f".local/bin/{name}",
            lib / f"{name}_app/__main__.py",
            self.data / f"applications/org.volmar.{name}.desktop",
            self.config / f"autostart/org.volmar.{name}.desktop",
            self.data / f"icons/hicolor/scalable/apps/org.volmar.{name}.svg",
            self.data / f"icons/hicolor/scalable/mimetypes/application-x-volmar-{name}.svg",
            self.data / f"mime/packages/org.volmar.{name}.xml",
        )
        hashes = {}
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("previous version")
            hashes[str(path)] = sha256(path.read_bytes()).hexdigest()
        (lib / ".installed.json").write_text(json.dumps(hashes))
        self.legacy_settings = self.config / name / "settings.json"
        self.legacy_edit = self.data / name / "offline/example/Files/draft"
        for path, text in ((self.legacy_settings, "{}"), (self.legacy_edit, "not uploaded")):
            path.parent.mkdir(parents=True)
            path.write_text(text)
        return files

    def check_upgrade(self, name):
        files = self.legacy_install(name)
        inode = self.legacy_edit.stat().st_ino
        self.setup_command()
        self.assertFalse(any(path.exists() for path in files))
        self.assertFalse((self.home / f".local/lib/volmar-{name}").exists())
        self.assertFalse((self.data / name).exists())
        self.assertFalse((self.config / name).exists())
        self.assertTrue(self.launcher.is_file() and self.autostart.is_file())
        self.assertEqual((self.config / "gclsync/settings.json").read_text(), "{}")
        edit = self.data / "gclsync/offline/example/Files/draft"
        self.assertEqual(edit.stat().st_ino, inode)
        self.setup_command()
        self.setup_command("uninstall")
        self.assertEqual(edit.read_text(), "not uploaded")

    def test_gsync_preserves_offline_edits_and_settings(self):
        self.check_upgrade("gsync")

    def test_clysync_preserves_offline_edits_and_settings(self):
        self.check_upgrade("clysync")

    def assert_refused_without_changes(self):
        def snapshot():
            return {path: path.read_bytes() if path.is_file() else None for path in self.home.rglob("*")}

        before = snapshot()
        self.assertNotEqual(self.setup_command(check=False).returncode, 0)
        self.assertEqual(snapshot(), before)

    def test_two_previous_installations_refused_before_writes(self):
        self.legacy_install("gsync")
        self.legacy_install("clysync")
        self.assert_refused_without_changes()

    def test_clysync_refuses_cross_directory_profile_merge(self):
        self.legacy_install("clysync")
        self.legacy_settings.unlink()
        self.legacy_settings.parent.rmdir()
        (self.config / "gclsync").mkdir()
        (self.config / "gclsync/settings.json").write_text("other settings")
        self.assert_refused_without_changes()

    def test_clysync_refuses_changed_launcher(self):
        self.legacy_install("clysync")[0].write_text("local change")
        self.assert_refused_without_changes()

    def test_clysync_refuses_unknown_profile_contents(self):
        self.legacy_install("clysync")
        (self.data / "clysync/unrelated").write_text("keep me")
        self.assert_refused_without_changes()

    def test_previous_brand_refuses_profile_merge(self):
        self.legacy_install()
        new = self.data / "gclsync"
        new.mkdir()
        self.assertNotEqual(self.setup_command(check=False).returncode, 0)
        self.assertTrue(self.legacy_settings.exists())
        self.assertEqual(self.legacy_edit.read_text(), "not uploaded")
        self.assertFalse(self.launcher.exists())

    def test_previous_brand_refuses_changed_files(self):
        launcher = self.legacy_install()[0]
        launcher.write_text("other program")
        self.assertNotEqual(self.setup_command(check=False).returncode, 0)
        self.assertEqual(launcher.read_text(), "other program")
        self.assertFalse(self.launcher.exists())
        self.assertTrue(self.legacy_settings.exists())

    def test_unrelated_gsync_profile_is_untouched(self):
        other = self.config / "gsync/settings.json"
        other.parent.mkdir()
        other.write_text("unrelated")
        self.setup_command()
        self.assertEqual(other.read_text(), "unrelated")
        self.assertFalse((self.config / "gclsync/settings.json").exists())
