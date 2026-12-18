# SPDX-License-Identifier: GPL-3.0-or-later
"""Volmar's earlier Drive setup. Inspect state only on request, never enter a mount."""

from pathlib import Path
import subprocess

UNITS = (
    "google-drive-nemo.service",
    "google-drive-nemo-reconnect.timer",
    "google-drive-nemo-reconnect.service",
)


def inspect():
    findings = []
    try:
        # Only state properties. Never request command lines, tokens or configuration.
        result = subprocess.run(
            [
                "/usr/bin/systemctl",
                "--user",
                "show",
                "--no-pager",
                "--property=Id,LoadState,ActiveState,UnitFileState",
                *UNITS,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
            text=True,
            check=False,
        )
        known = set()
        for block in result.stdout.strip().split("\n\n"):
            states = dict(s.split("=", 1) for s in block.splitlines() if "=" in s)
            name = states.get("Id")
            if name not in UNITS:
                continue
            known.add(name)
            if states.get("LoadState") == "not-found":
                continue
            active = states.get("ActiveState", "unknown")
            startup = states.get("UnitFileState", "unknown")
            if active not in ("inactive", "failed") or startup in (
                "enabled",
                "enabled-runtime",
                "linked",
                "linked-runtime",
            ):
                findings.append(f"{name} · {active}, {startup}")
        if not known:
            findings.append(
                "The user service manager was unavailable. Legacy startup status is unknown."
            )
    except (OSError, subprocess.TimeoutExpired):
        findings.append("Could not check the old user services.")
    try:
        rows = Path("/proc/self/mountinfo").read_text(errors="replace").splitlines()
        if any(" - fuse.rclone " in row for row in rows):
            findings.append("An rclone mount is present. It may belong to another account or service.")
    except OSError:
        findings.append("Could not check local mount records.")
    return findings


def report(findings):
    return (
        "\n".join(findings) + "\n\nCheck the old Drive setup before using both clients. "
        "Allow pending uploads to finish before retiring a mount. Gclsync makes no changes to those services."
        if findings
        else "No active or enabled Volmar Drive service, reconnect timer or rclone mount detected."
    ) + (
        "\n\nIf Drive appears as a device, also check Files under Google in Online Accounts. "
        "Keep the Google account signed in. This check did not contact Google or open a mount."
    )
