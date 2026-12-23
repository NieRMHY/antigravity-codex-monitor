"""Workspace stream regressions independent of a local DSH installation."""

from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "requires Node.js")
class RemoteWorkspaces(unittest.TestCase):
    def check_case(self, scenario):
        script = Path(__file__).with_name("remote-workspaces.mjs")
        subprocess.run([shutil.which("node"), str(script), scenario], timeout=10, check=True)

    def test_native_membership_and_manual_groups(self):
        self.check_case("membership")

    def test_native_membership_changes_and_removal(self):
        self.check_case("refresh")

    def test_independent_grants_and_revocation(self):
        self.check_case("grants")

    def test_legacy_sessions_without_membership(self):
        self.check_case("unassigned")

    def test_badges_no_sidebar_override_disposal_and_fallback(self):
        self.check_case("lifecycle")
