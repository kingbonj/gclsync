# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the architecture-independent Gclsync release and SHA-256 sidecar."""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import APP, MIME, XML, desktop
from gclsync_app import __version__, themes

# Isolated mode ignores PYTHONPATH, the user site and the caller's current
# directory. Only the installed app is added to the system interpreter's path.
LAUNCHER = b"""#!/usr/bin/python3 -IB
# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "share/gclsync"))
runpy.run_module("gclsync_app", run_name="__main__", alter_sys=True)
"""
CONTROL = """Package: gclsync
Version: {version}
Architecture: all
Section: net
Priority: optional
Maintainer: kingbonj <38471159+kingbonj@users.noreply.github.com>
Homepage: https://github.com/kingbonj/gclsync
Installed-Size: {size}
Depends: python3 (>= 3.10), python3-gi, python3-requests, python3-urllib3,
 gir1.2-gtk-3.0, ca-certificates, librsvg2-common, hicolor-icon-theme,
 shared-mime-info, desktop-file-utils
Recommends: gir1.2-ayatanaappindicator3-0.1, python3-xlib
Suggests: gir1.2-xapp-1.0, gnome-online-accounts, gnome-online-accounts-gtk | gnome-control-center
Description: on-demand cloud file access for Linux desktops
 Browse Google Drive, OneDrive, Dropbox and Nextcloud independently or
 together in Gclsync or your file manager.
 Choose files to keep offline and connect manually from the window or panel.
 For Drive sync, configure GNOME Online Accounts or supply a Google Desktop
 app OAuth client. No Google client credentials are bundled.
 For OneDrive, provide a Microsoft desktop application client ID.
"""
COPYRIGHT = b"""Gclsync
Source: https://github.com/kingbonj/gclsync
License: GPL-3.0-or-later

Gclsync is free software distributed under the GNU General Public License,
version 3 or (at your option) any later version. It comes without warranty.
The full licence is in /usr/share/gclsync/gclsync_app/COPYING.
"""


def payload():
    source = ROOT / "gclsync_app"
    if source.is_symlink() or any(p.is_symlink() for p in source.rglob("*")):
        raise ValueError("Refusing symbolic links in the Gclsync source")
    assets = [
        *source.glob("*.py"),
        source / "window.css",
        source / "COPYING",
    ]
    for name in ("gclsync", "welcome", *themes.STATES):
        assets.append(source / "icons" / f"{name}.svg")
        for theme in themes.NAMES:
            for dark in (False, True):
                if name == "busy":
                    assets.extend(themes.busy_frames(theme, dark))
                else:
                    assets.append(themes.tray_icon(theme, dark, name))
    for path in sorted(assets):
        yield "usr/share/gclsync/" + path.relative_to(ROOT).as_posix(), path.read_bytes()

    # Use the same desktop ID and link formats as the per-user installer.
    icon = (source / "icons/gclsync.svg").read_bytes()
    yield "usr/bin/gclsync", LAUNCHER
    yield f"usr/share/applications/{APP}.desktop", desktop("/usr/bin/gclsync")
    yield (
        f"etc/xdg/autostart/{APP}.desktop",
        desktop("/usr/bin/gclsync", True),
    )
    yield f"usr/share/mime/packages/{APP}.xml", XML
    yield f"usr/share/icons/hicolor/scalable/apps/{APP}.svg", icon
    yield f"usr/share/icons/hicolor/scalable/mimetypes/{MIME.replace('/', '-')}.svg", icon
    yield "usr/share/doc/gclsync/copyright", COPYRIGHT
    for guide in ("GOOGLE-SETUP.md", "ONEDRIVE-SETUP.md"):
        yield "usr/share/doc/gclsync/" + guide, (ROOT / guide).read_bytes()


def build(output):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", __version__):
        raise ValueError("Expected a numeric three-part release version")
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
    if epoch < 0:
        raise ValueError("SOURCE_DATE_EPOCH cannot be negative")
    output.mkdir(parents=True, exist_ok=True)
    name = f"gclsync_{__version__}_all.deb"
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=output) as pending:
        stage = Path(tmp) / "package"
        checksums = []
        size = 0
        for rel, data in payload():
            path = stage / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            size += (len(data) + 1023) // 1024
            checksums.append(f"{hashlib.md5(data, usedforsecurity=False).hexdigest()}  {rel}\n")
        size += sum(p.is_dir() for p in stage.rglob("*"))
        control = stage / "DEBIAN"
        control.mkdir()
        (control / "control").write_text(CONTROL.format(version=__version__, size=size))
        (control / "conffiles").write_text(f"/etc/xdg/autostart/{APP}.desktop\n")
        (control / "md5sums").write_text("".join(sorted(checksums)))

        # Neither source timestamps nor the builder's umask should affect the archive.
        for path in [stage, *stage.rglob("*")]:
            path.chmod(0o755 if path.is_dir() or path == stage / "usr/bin/gclsync" else 0o644)
            os.utime(path, (epoch, epoch))
        package = Path(pending) / name
        subprocess.run(
            ["dpkg-deb", "--root-owner-group", "-Zxz", "-z6", "--build", stage, package],
            env={**os.environ, "SOURCE_DATE_EPOCH": str(epoch)},
            check=True,
        )
        checksum = package.with_suffix(".deb.sha256")
        checksum.write_text(f"{hashlib.sha256(package.read_bytes()).hexdigest()}  {name}\n")
        for artifact in (package, checksum):
            artifact.chmod(0o644)
            artifact.replace(output / artifact.name)
    return output / name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    try:
        print(build(parser.parse_args().output_dir))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Unable to build Gclsync: {exc}") from exc
