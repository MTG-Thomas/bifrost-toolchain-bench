"""Replay workflow-shaped files without a client checkout or installed linters."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from summarize_lint import FINDINGS, summarize


class SummaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for machine in (1, 2, 3):
            path = self.root / f"results-full-machine-{machine}" / f"full-machine-{machine}.jsonl"
            path.parent.mkdir()
            env = {"kind": "environment", "incremental": False, "reps": 2, "nproc": 4,
                   "node": "v26", "eslint": "v9", "oxlint": "v1",
                   "runner": {"RUNNER_NAME": f"runner-{machine}", "GITHUB_RUN_ID": "123"}}
            rows = [env, {"scenario": "watch-build-leaf", "tool": "ts7.0", "valid": False}]
            for rep in (1, 2):
                for (tool, scenario), count in FINDINGS.items():
                    rows.append({"tool": tool, "scenario": scenario, "rep": rep,
                                 "wall_s": machine * 10 + rep, "valid": True,
                                 "exit": 1 if tool == "oxlint" else 0, "findings": count})
            self.path = path
            self.rows = rows
            self.write(rows)

    def write(self, rows):
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def test_lint_statistics_and_source_digest_with_watch_misses(self):
        data = self.path.read_bytes()
        report = summarize(self.root, "123", 2)
        self.assertEqual(len(report["lint"]), 11)
        cold = next(s for s in report["lint"] if s["scenario"] == "lint-cold" and s["tool"] == "oxlint")
        self.assertEqual(cold, {"tool": "oxlint", "scenario": "lint-cold", "findings": 3993,
                                "n": 6, "median_s": 21.5, "min_s": 11, "max_s": 32})
        self.assertEqual(report["sources"]["runner-3"]["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.path.read_bytes(), data)

    def test_missing_or_duplicated_repetition(self):
        self.write(self.rows[:-1])
        with self.assertRaisesRegex(ValueError, "missing oxlint lint-one-file rep 2"):
            summarize(self.root, "123", 2)
        self.write(self.rows[:-1] + [dict(self.rows[-1], rep=1)])
        with self.assertRaisesRegex(ValueError, "duplicate measurement"):
            summarize(self.root, "123", 2)

    def test_wrong_or_missing_source(self):
        for changes in [{"GITHUB_RUN_ID": "999"}, {"RUNNER_NAME": "runner-1"}]:
            env = self.rows[0]
            self.write([dict(env, runner={**env["runner"], **changes}), *self.rows[1:]])
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                summarize(self.root, "123", 2)
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "each machine"):
            summarize(self.root, "123", 2)

    def test_incompatible_or_appended_run(self):
        for changes in [{"incremental": True}, {"reps": 1}, {"nproc": 8}, {"eslint": "v10"}]:
            self.write([{**self.rows[0], **changes}, *self.rows[1:]])
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                summarize(self.root, "123", 2)
        self.write(self.rows * 2)
        with self.assertRaisesRegex(ValueError, "expected a measurement"):
            summarize(self.root, "123", 2)

    def test_invalid_measurements_and_legacy_counts(self):
        for changes in [{"valid": False}, {"exit": 2}, {"wall_s": float("nan")}, {"wall_s": True},
                        {"findings": 3993}, {"findings": None}, {"rep": 3}]:
            self.write(self.rows[:-1] + [{**self.rows[-1], **changes}])
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                summarize(self.root, "123", 2)

    def test_cli_produces_no_partial_summary_on_truncated_json(self):
        with self.path.open("a") as stream:
            stream.write('{"scenario":')
        script = Path(__file__).with_name("summarize_lint.py")
        result = subprocess.run([sys.executable, script, self.root, "--run-id", "123", "--reps", "2"],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid JSON", result.stderr)
        self.assertEqual(result.stdout, "")
