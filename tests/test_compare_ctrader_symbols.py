"""Offline tests for the cTrader symbol comparison used by GitHub Actions."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "compare_ctrader_symbols.py"


def snapshot(broker, entries, *, account=100, day=1, info=None):
    """Schema 1 unless info maps each symbol ID to its symbol_info (schema 2)."""
    data = {
        "broker": broker,
        "account_id": account,
        "environment": "demo",
        "generated_at": f"2026-12-{day:02d}T01:17:00Z",
        "symbols": [dict(symbol_id=i, symbol_name=name, enabled=enabled) for i, name, enabled in entries],
    }
    if info is not None:
        data["schema_version"] = 2
        for row in data["symbols"]:
            row["symbol_info"] = info[row["symbol_id"]]
    return data


def symbol_info(symbol_id, **fields):
    return {"symbolId": str(symbol_id), "digits": 5, "pipPosition": 4, **fields}


def infos(entries):
    return {i: symbol_info(i) for i, _, _ in entries}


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

    def test_case_1_identical_v1_ids_are_not_written(self):
        entries = [(1, "EURUSD", True)]
        path = self.publish(snapshot("icmarkets", entries))
        before = path.read_bytes()
        self.write(self.fresh, snapshot("icmarkets", entries, day=2))
        result = self.run_compare("icmarkets")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), "changed=false\n")
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn("Schema", self.summary.read_text())

    def test_case_3_v1_to_v2_transition_is_one_count_line(self):
        entries = [(1, "EURUSD", True), (2, "USDJPY", False)]
        path = self.publish(snapshot("icmarkets", entries))
        fresh = self.write(self.fresh, snapshot("icmarkets", entries, day=2, info=infos(entries)))
        result = self.run_compare("icmarkets")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), "changed=true\n")
        text = self.summary.read_text()
        self.assertIn("Changes detected.", text)
        self.assertEqual(text.count("Schema v1 → v2"), 1)
        self.assertIn("Schema v1 → v2: symbol metadata added for 2 symbols.\n", text)
        self.assertIn("**Symbol info changed: 0**\n", text)
        self.assertEqual(path.read_bytes(), fresh.read_bytes())

    def test_case_5_v2_symbol_info_change_is_listed(self):
        entries = [(1, "EURUSD", True), (2, "USDJPY", True)]
        path = self.publish(snapshot("icmarkets", entries, info=infos(entries)))
        changed = {**infos(entries), 1: symbol_info(1, digits=4)}
        fresh = self.write(self.fresh, snapshot("icmarkets", entries, day=2, info=changed))
        result = self.run_compare("icmarkets")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), "changed=true\n")
        text = self.summary.read_text()
        self.assertIn("**Symbol info changed: 1**\n- <code>EURUSD</code> (ID 1)\n", text)
        self.assertNotIn("Schema", text)
        self.assertEqual(path.read_bytes(), fresh.read_bytes())

    def test_case_7_invalid_v2_fresh_rows_block_write(self):
        entries = [(1, "EURUSD", True)]
        path = self.publish(snapshot("pepperstone", entries, info=infos(entries)))
        before = path.read_bytes()
        mutations = (
            ("missing", lambda data: data["symbols"][0].pop("symbol_info")),
            ("mismatch", lambda data: data["symbols"][0]["symbol_info"].update(symbolId="2")),
            ("not an object", lambda data: data["symbols"][0].update(symbol_info="10001")),
        )
        for case, mutate in mutations:
            with self.subTest(case=case):
                data = snapshot("pepperstone", entries, day=2, info=infos(entries))
                mutate(data)
                self.write(self.fresh, data)
                result = self.run_compare("pepperstone")
                self.assertEqual(result.returncode, 1)
                self.assertIn("pepperstone: unable to compare symbol snapshots (invalid symbol info)", result.stderr)
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse(self.output.exists())

    def test_case_8_v2_baseline_refuses_v1_downgrade(self):
        entries = [(1, "EURUSD", True)]
        path = self.publish(snapshot("pepperstone", entries, info=infos(entries)))
        before = path.read_bytes()
        self.write(self.fresh, snapshot("pepperstone", entries, day=2))
        result = self.run_compare("pepperstone")
        self.assertEqual(result.returncode, 1)
        self.assertIn("pepperstone: unable to compare symbol snapshots (schema downgrade refused)", result.stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(self.output.exists())

    def test_t_h_non_canonical_symbol_id_fails_closed(self):
        # T-H: the compare must not accept a symbolId that is not the canonical decimal
        # string of symbol_id. Each case is a fresh v2 row for symbol_id 10.
        entries = [(10, "EURUSD", True)]
        path = self.publish(snapshot("pepperstone", entries, info=infos(entries)))
        before = path.read_bytes()
        mutations = (
            ("leading_zero", lambda info: info.update(symbolId="010")),
            ("trailing_space", lambda info: info.update(symbolId="10 ")),
            ("json_number", lambda info: info.update(symbolId=10)),
        )
        for case, mutate in mutations:
            with self.subTest(case=case):
                data = snapshot("pepperstone", entries, day=2, info=infos(entries))
                mutate(data["symbols"][0]["symbol_info"])
                self.write(self.fresh, data)
                result = self.run_compare("pepperstone")
                self.assertEqual(result.returncode, 1)
                self.assertIn("pepperstone: unable to compare symbol snapshots (invalid symbol info)", result.stderr)
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse(self.output.exists())
                self.assertFalse(self.pr_body.exists())

    def test_unsupported_schema_version_blocks_write(self):
        path = self.publish(snapshot("icmarkets", [(1, "EURUSD", True)]))
        before = path.read_bytes()
        data = snapshot("icmarkets", [(1, "EURUSD", False)], day=2)
        data["schema_version"] = 3
        self.write(self.fresh, data)
        result = self.run_compare("icmarkets")
        self.assertEqual(result.returncode, 1)
        self.assertIn("icmarkets: unable to compare symbol snapshots (unsupported schema version)", result.stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
