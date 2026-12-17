"""Model budget, compaction scope and rejected-switch regression checks."""

from pathlib import Path
import shutil
import subprocess
import unittest

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
import dsh_native as native
import dsh_context


class GatewayBudget(unittest.TestCase):
    def check_case(self, case):
        if not shutil.which("node"):
            self.skipTest("requires Node.js")
        script = Path(__file__).with_name("dsh-compaction.mjs")
        subprocess.run([shutil.which("node"), str(script), case], timeout=10, check=True)

    def test_summary_and_switch_limits(self):
        self.check_case("bounds")

    def test_concurrent_session_isolation_and_cleanup(self):
        self.check_case("isolation")

    def test_explicit_policies_and_missing_metadata(self):
        self.check_case("policies")

    def test_rejected_switch_keeps_unrelated_prompts(self):
        self.check_case("rejected")

    def test_only_confirmed_withdrawal_releases_the_panel(self):
        row = dict(type="rejected", sessionId="session-a", request="dispatch-a")
        trace = dict(session_id="session-a", dsh_request="dispatch-a", dsh_delivery="opened")
        for record in [dict(row, sessionId="session-b"), dict(row, request="dispatch-b")]:
            self.assertFalse(native.project(trace, record, 1))
        self.assertFalse(native.project(dict(trace, prompt_received=True), row, 1))
        self.assertTrue(native.project(trace, row, 1))
        self.assertEqual(trace["dsh_delivery"], "rejected")
        target = {}
        dsh_context.fields(target, {}, trace)
        self.assertNotIn("compact_action", target)
