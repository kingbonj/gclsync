# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-user desktop registration. Never launch Gclsync, contact GOA or edit defaults."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile


APP = "org.volmar.gclsync"
MIME = "application/x-volmar-gclsync"
FOLDER_MIME = MIME + "-folder"
LAUNCHER = b"""#!/bin/sh
set -eu
unset CDPATH PYTHONHOME PYTHONPATH PYTHONSAFEPATH
export PYTHONNOUSERSITE=1
cd "$HOME/.local/lib/volmar-gclsync"
exec /usr/bin/python3 -B -m gclsync_app "$@"
"""
XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<mime-info xmlns="http://www.freedesktop.org/standards/shared-mime-info">
  <mime-type type="{MIME}">
    <comment>Gclsync Drive reference</comment>
    <glob pattern="*.gclsync"/>
    <icon name="application-x-volmar-gclsync"/>
    <generic-icon name="text-x-generic"/>
  </mime-type>
  <mime-type type="{FOLDER_MIME}">
    <comment>Gclsync Drive folder</comment>
    <glob pattern="*.gclsync-folder"/>
    <icon name="folder"/>
    <generic-icon name="folder"/>
  </mime-type>
</mime-info>
""".encode()


def desktop(launcher, tray=False):
    # The key-file parser removes one layer of backslash escapes before the
    # desktop Exec parser processes quotes.
    exe = str(launcher)
    for char in ("\\", '"', "$", "`"):
        exe = exe.replace(char, "\\" + char)
    exe = exe.replace("\\", "\\\\")
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Gclsync",
        "Comment=Browse Google Drive, OneDrive, Dropbox or Nextcloud and manage offline files",
        f'Exec="{exe}" ' + ("--tray" if tray else "%F"),
        f"Icon={APP}",
        f"StartupWMClass={APP}",
        "Terminal=false",
    ]
    if not tray:
        lines.extend(["Categories=Network;FileTransfer;", f"MimeType={MIME};{FOLDER_MIME};"])
    return ("\n".join(lines) + "\n").encode()


def write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        try:
            stream.write(data)
            stream.close()
            os.chmod(stream.name, mode)
            os.replace(stream.name, path)
        finally:
            Path(stream.name).unlink(missing_ok=True)


def check_runtime():
    missing = []
    try:
        import gi
    except ImportError:
        missing.append("PyGObject (python3-gi)")
    else:
        try:
            gi.require_version("Gtk", "3.0")
        except ValueError:
            missing.append("GTK 3 introspection (gir1.2-gtk-3.0)")
    try:
        import requests  # noqa: F401
    except ImportError:
        missing.append("python3-requests")
    if missing:
        print("Install the missing dependencies before use: " + " ".join(missing), file=sys.stderr)


def inspect_install(lib, manifest, targets):
    for target in (*targets, manifest):
        if any(part.is_symlink() for part in (target, *target.parents)):
            raise SystemExit(f"Refusing a symbolic link in {target}")
    if lib.exists() and not manifest.is_file():
        raise SystemExit(f"Unrecognised installation in {lib}. No files changed.")
    # Only inspect our fixed set of destinations. Never use manifest paths to
    # decide what to delete, even if someone replaces the manifest.
    recorded = json.loads(manifest.read_text()) if manifest.exists() else {}
    if not isinstance(recorded, dict):
        raise SystemExit("Invalid installation record. No files changed.")
    existing = {path for path in targets if path.exists()}
    managed_dirs = {part for name in recorded for part in Path(name).parents if part.is_relative_to(lib)}
    folders = []
    for path in lib.rglob("*"):
        if path.is_symlink():
            raise SystemExit(f"Refusing a symbolic link in {path}")
        if path.is_dir():
            if path not in managed_dirs:
                raise SystemExit(f"Unrecognised directory at {path}. No files changed.")
            folders.append(path)
        elif path != manifest:
            existing.add(path)
    for path in existing:
        if (
            not path.is_file()
            or str(path) not in recorded
            or sha256(path.read_bytes()).hexdigest() != recorded[str(path)]
        ):
            raise SystemExit(f"Unrecognised or modified file at {path}. No files changed.")
    if any(not Path(name).is_relative_to(lib) and Path(name) not in targets for name in recorded):
        raise SystemExit("Desktop paths changed. Use the original XDG directories.")
    return existing, folders


def remove_files(paths, folders):
    for path in paths:
        path.unlink()
    for folder in sorted(folders, reverse=True):
        if not any(folder.iterdir()):
            folder.rmdir()


def previous_install(home, data, config):
    """Upgrade exactly one verified Volmar installation, without merging profiles."""
    predecessors = {
        name: home / f".local/lib/volmar-{name}/.installed.json" for name in ("gsync", "clysync")
    }
    found = [name for name, path in predecessors.items() if os.path.lexists(path)]
    if not found:
        return None
    if len(found) != 1:
        raise SystemExit("Found both Volmar gsync and ClySync installations. No files changed.")
    name = found[0]
    manifest = predecessors[name]
    lib = manifest.parent
    launcher = home / f".local/bin/{name}"
    targets = {
        launcher,
        data / f"icons/hicolor/scalable/apps/org.volmar.{name}.svg",
        data / f"applications/org.volmar.{name}.desktop",
        config / f"autostart/org.volmar.{name}.desktop",
        data / f"mime/packages/org.volmar.{name}.xml",
        data / f"icons/hicolor/scalable/mimetypes/application-x-volmar-{name}.svg",
    }
    existing, folders = inspect_install(lib, manifest, targets)
    if not {launcher, lib / f"{name}_app/__main__.py"} <= existing:
        raise SystemExit(f"Incomplete Volmar {name} installation. No files changed.")
    parents = sorted({data, config})
    # A settings directory and an offline tree are a single logical profile,
    # even when XDG places them under different parents.
    if any(os.path.lexists(p / name) for p in parents) and any(
        os.path.lexists(p / "gclsync") for p in parents
    ):
        raise SystemExit("Refusing to merge previous and current Gclsync profiles. No files changed.")
    moves = []
    for parent in parents:
        old, new = parent / name, parent / "gclsync"
        if not os.path.lexists(old):
            continue
        if old.is_symlink() or not old.is_dir() or os.path.lexists(new):
            raise SystemExit(f"Cannot safely move {old} to {new}. No files changed.")
        known = set()
        if parent == data:
            known.update({"offline", "Recovered", "accounts.json"})
        if parent == config:
            known.add("settings.json")
        if any(item.name not in known or item.is_symlink() for item in old.iterdir()):
            raise SystemExit(f"Unrecognised {name} profile in {old}. No files changed.")
        moves.append((old, new))
    return moves, existing, folders, manifest


def migrate(moves, existing, folders, manifest):
    # In-place renames preserve the inode checks used by the offline file index.
    moved = []
    try:
        for old, new in moves:
            if os.path.lexists(new):
                raise FileExistsError(f"Profile already exists at {new}")
            old.rename(new)
            moved.append((old, new))
    except OSError:
        for old, new in reversed(moved):
            new.rename(old)
        raise
    remove_files(existing, folders)
    manifest.unlink()
    manifest.parent.rmdir()
    print("Upgraded the previous Volmar installation to Gclsync.")


def main(install):
    if os.geteuid() == 0:
        raise SystemExit("Run this script as your desktop user without sudo.")
    home = Path.home()
    if "%" in str(home):
        # GLib checks the executable's existence before expanding %%.
        raise SystemExit("The desktop cannot launch Gclsync from a HOME containing %.")
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    for directory in (home, data, config):
        if (
            not directory.is_absolute()
            or ".." in directory.parts
            or any(ord(c) < 32 for c in str(directory))
        ):
            raise SystemExit("Check HOME, XDG_DATA_HOME and XDG_CONFIG_HOME.")
    lib = home / ".local/lib/volmar-gclsync"
    manifest = lib / ".installed.json"
    launcher = home / ".local/bin/gclsync"
    icon = data / f"icons/hicolor/scalable/apps/{APP}.svg"
    menu = data / f"applications/{APP}.desktop"
    startup = config / f"autostart/{APP}.desktop"
    mime = data / f"mime/packages/{APP}.xml"
    file_icon = data / "icons/hicolor/scalable/mimetypes/application-x-volmar-gclsync.svg"
    targets = {launcher, menu, startup, mime, icon, file_icon}
    existing, folders = inspect_install(lib, manifest, targets)
    if not install and not manifest.exists():
        print("Gclsync is already uninstalled.")
        return
    previous = previous_install(home, data, config) if install else None
    caches = [
        ("/usr/bin/update-mime-database", data / "mime"),
        ("/usr/bin/update-desktop-database", data / "applications"),
    ]
    if not all(shutil.which(command) for command, _ in caches):
        raise SystemExit("Install shared-mime-info and desktop-file-utils first.")
    files = {}
    if install:
        src = Path(__file__).resolve().parent / "gclsync_app"
        if src.is_symlink():
            raise SystemExit(f"Refusing a symbolic link in {src}")
        for path in src.rglob("*"):
            if path.is_symlink():
                raise SystemExit(f"Refusing a symbolic link in {path}")
            if path.is_file() and (
                path.suffix in {".py", ".css", ".png", ".svg"} or path.name == "COPYING"
            ):
                files[lib / path.relative_to(src.parent)] = path.read_bytes()
        for name in ("__init__.py", "__main__.py", "icons/gclsync.svg"):
            if lib / "gclsync_app" / name not in files:
                raise SystemExit(f"Missing gclsync_app/{name}. No files changed.")
        check_runtime()
        files.update(
            {
                launcher: LAUNCHER,
                menu: desktop(launcher),
                startup: desktop(launcher, True),
                icon: files[lib / "gclsync_app/icons/gclsync.svg"],
                mime: XML,
            }
        )
        files[file_icon] = files[icon]
        for path, content in files.items():
            write(path, content, 0o755 if path == launcher else 0o644)
        hashes = {str(path): sha256(body).hexdigest() for path, body in files.items()}
        write(manifest, json.dumps(hashes, sort_keys=True).encode(), 0o600)
        if previous:
            migrate(*previous)
    remove_files(existing - files.keys(), folders)
    if not install:
        manifest.unlink()
        lib.rmdir()
    # The desktop may already have cached hicolor before we added the
    # scalable icons. Refresh this user's cache on both install and removal.
    hicolor = data / "icons/hicolor"
    if hicolor.is_dir() and not hicolor.is_symlink():
        updater = shutil.which("gtk-update-icon-cache")
        if updater and (hicolor / "icon-theme.cache").exists():
            subprocess.run([updater, "--force", "--ignore-theme-index", str(hicolor)], check=True)
        else:
            os.utime(hicolor, None)
    for command, directory in caches:
        if directory.is_dir():
            subprocess.run([command, str(directory)], check=True)
    print(
        "Installed Gclsync. Open it from the applications menu. Gclsync always starts disconnected."
        if install
        else "Removed Gclsync. Offline files and account data are unchanged."
    )


if __name__ == "__main__":
    if sys.argv[1:] not in (["install"], ["uninstall"]):
        raise SystemExit("Run install.sh or uninstall.sh.")
    try:
        main(sys.argv[1] == "install")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Gclsync desktop setup failed: {exc}")
