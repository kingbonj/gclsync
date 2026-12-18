# SPDX-License-Identifier: GPL-3.0-or-later
"""No calls to the real user's service manager."""

from subprocess import TimeoutExpired
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace
from gclsync_app import legacy


class PreviousIntegration(TestCase):
    def check(self, text="", mounts="", error=None):
        with (
            patch(
                "gclsync_app.legacy.subprocess.run",
                side_effect=error,
                return_value=SimpleNamespace(stdout=text, returncode=0),
            ) as run,
            patch("gclsync_app.legacy.Path.read_text", return_value=mounts),
        ):
            result = legacy.inspect()
        argv = run.call_args.args[0]
        self.assertEqual(argv[:3], ["/usr/bin/systemctl", "--user", "show"])
        self.assertTrue(set(legacy.UNITS).issubset(argv))
        return result

    def test_enabled_and_active_units_and_unrelated_mount(self):
        findings = self.check(
            "Id=google-drive-nemo.service\nLoadState=loaded\n"
            "ActiveState=active\nUnitFileState=static\n\n"
            "Id=google-drive-nemo-reconnect.timer\nLoadState=loaded\n"
            "ActiveState=inactive\nUnitFileState=enabled",
            "1 - fuse.rclone private: rw",
        )
        self.assertEqual(len(findings), 3)
        self.assertNotIn("private:", legacy.report(findings))

    def test_not_found_or_disabled(self):
        findings = self.check(
            "Id=google-drive-nemo.service\nLoadState=not-found\n\n"
            "Id=google-drive-nemo-reconnect.timer\nLoadState=loaded\n"
            "ActiveState=inactive\nUnitFileState=disabled",
            "1 - fuse.sshfs unrelated rw",
        )
        self.assertFalse(findings)

    def test_no_service_manager_is_reported_as_unknown(self):
        self.assertIn("unknown", legacy.report(self.check()))
        self.assertTrue(self.check(error=TimeoutExpired("check", 3)))
