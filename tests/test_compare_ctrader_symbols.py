"""Offline tests for the cTrader symbol comparison used by GitHub Actions."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compare_ctrader_symbols.py"


def snapshot(broker, entries, *, account=100, day=1):
    return {
        "broker": broker,
        "account_id": account,
        "environment": "demo",
        "generated_at": f"2026-12-{day:02d}T01:17:00Z",
        "symbols": [dict(symbol_id=i, symbol_name=name, enabled=enabled) for i, name, enabled in entries],
    }


class CompareSnapshotsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.repo = root / "repo"
        self.reports = self.repo / "reports/forex/ctrader"
        self.fresh = root / "fresh"
        self.summary = root / "summary"
        self.pr_body = root / "body"
        self.output = root / "output"
        self.reports.mkdir(parents=True)
        self.fresh.mkdir()
        self.git("init", "-q")
        self.git("commit", "--allow-empty", "-qm", "initial commit")

    def git(self, *args):
        subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
            cwd=self.repo, check=True, capture_output=True,
        )

    def write(self, directory, data):
        path = directory / f"{data['broker']}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def publish(self, data):
        path = self.write(self.reports, data)
        self.git("add", str(path.relative_to(self.repo)))
        self.git("commit", "-qm", "snapshot")
        return path

    def run_compare(self, broker="all"):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--broker", broker, "--input-dir", str(self.fresh),
             "--pr-body", str(self.pr_body)], cwd=self.repo,
            env={**os.environ, "GITHUB_STEP_SUMMARY": str(self.summary), "GITHUB_OUTPUT": str(self.output)},
            capture_output=True, text=True,
        )

    def test_all_brokers_and_distinct_changes(self):
        self.publish(snapshot("pepperstone", [(7, "RETURN", True)]))
        previous = self.publish(snapshot("pepperstone", [
            (3, "DISABLE", True), (4, "ENABLE", False), (5, "MISSING", True),
            (6, "OLD", True),
        ], day=2))
        ic = [(1, "EURUSD", True), (2, "USDJPY", False)]
        ic_path = self.publish(snapshot("icmarkets", ic))
        before = ic_path.read_bytes()
        self.write(self.fresh, snapshot("icmarkets", ic[::-1], day=3))
        fresh = self.write(self.fresh, snapshot("pepperstone", [
            (1, "NEW<ON>", True), (2, "NEW-OFF", False), (3, "DISABLE", False),
            (4, "ENABLE", True), (6, "RENAMED", True), (7, "RETURN", False),
        ], day=3))
        result = self.run_compare()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), "changed=true\n")
        text = self.summary.read_text()
        self.assertIn("### icmarkets", text)
        self.assertIn("Check succeeded — no changes.", text)
        self.assertIn("### pepperstone", text)
        for category, name in (
            ("First seen (enabled)", "NEW&lt;ON&gt;"), ("First seen (disabled)", "NEW-OFF"),
            ("Disabled (true → false)", "DISABLE"), ("Re-enabled (false → true)", "ENABLE"),
            ("Missing from broker response", "MISSING"),
            ("Reappeared in broker response", "RETURN"), ("Renamed (same symbol ID)", "OLD"),
        ):
            self.assertIn(f"**{category}: 1**\n- <code>{name}</code>", text)
        self.assertEqual(self.pr_body.read_text(), text)
        self.assertEqual(ic_path.read_bytes(), before)
        self.assertEqual(previous.read_bytes(), fresh.read_bytes())

    def test_no_changes_does_not_replace_snapshot(self):
        entries = [(1, "EURUSD", True)]
        path = self.publish(snapshot("icmarkets", entries))
        before = path.read_bytes()
        self.write(self.fresh, snapshot("icmarkets", entries, day=2))
        result = self.run_compare("icmarkets")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.output.read_text(), "changed=false\n")
        self.assertIn("Check succeeded — no changes.", self.summary.read_text())

    def test_initial_snapshot_is_published(self):
        fresh = self.write(self.fresh, snapshot("pepperstone", [(1, "NEW", True)]))
        result = self.run_compare("pepperstone")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Baseline: none (initial snapshot)", self.summary.read_text())
        self.assertEqual((self.reports / fresh.name).read_bytes(), fresh.read_bytes())

    def test_invalid_or_missing_broker_blocks_both_updates(self):
        entries = [(1, "EURUSD", True)]
        ic_path = self.publish(snapshot("icmarkets", entries))
        pepper_path = self.publish(snapshot("pepperstone", entries))
        before = (ic_path.read_bytes(), pepper_path.read_bytes())
        self.write(self.fresh, snapshot("icmarkets", [(1, "EURUSD", False)], day=2))
        for bad in (None, snapshot("pepperstone", []), snapshot("pepperstone", entries * 2),
                    snapshot("pepperstone", entries, account=200),
                    snapshot("pepperstone", [(1, "EURUSD", "true")])):
            with self.subTest(bad=bad):
                if bad is not None:
                    self.write(self.fresh, bad)
                result = self.run_compare()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("pepperstone: unable to compare", result.stderr)
                self.assertEqual((ic_path.read_bytes(), pepper_path.read_bytes()), before)
                self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
