"""Exercise the real lint measurement loop with small stand-in commands."""

import argparse
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from bench import Bench, HUB, LEAF


def print_report(report):
    return [sys.executable, "-c", "import sys; print(sys.argv[1])", json.dumps(report)]


class LintTest(unittest.TestCase):
    def test_a_malformed_report_is_distinct_from_zero_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "lint.json"
            for tool, content, expected in [
                ("eslint9", '[{"messages":[]}]', 0),
                ("oxlint", '{"diagnostics":[]}', 0),
                ("eslint9", "{}", None),
                ("oxlint", '{"diagnostics":"x"}', None),
                ("oxlint", "", None),
            ]:
                with self.subTest(tool=tool, content=content):
                    report.write_text(content)
                    self.assertEqual(Bench.count(tool, report), expected)

    def test_one_file_counts_are_independent_of_full_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in (LEAF, HUB, "tsconfig.app.json", "tsconfig.node.json"):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("original")

            results = root / "results.jsonl"
            args = argparse.Namespace(
                client=tmp, ts7="ts7", oxlint="oxlint", out=results, incremental=False,
                expect_eslint=2, expect_oxlint=2, expect_oxlint_native=2,
                expect_eslint_one_file=0, expect_oxlint_one_file=1,
            )
            bench = Bench(args)
            self.addCleanup(shutil.rmtree, bench.tmp)
            with bench.out:
                # Both commands produce a valid project count even on the file.
                bench.eslint = print_report([{"messages": [{}, {}]}])
                bench.oxlint = print_report({"diagnostics": [{}, {}]})
                bench.lint(1, ["eslint9", "oxlint"])

            rows = [json.loads(line) for line in results.read_text().splitlines()]
            self.assertEqual(len(rows), 11)
            self.assertTrue(all(row["findings"] == 2 for row in rows))
            self.assertEqual([(row["tool"], row["scenario"]) for row in rows if not row["valid"]],
                             [("eslint9", "lint-one-file"), ("oxlint", "lint-one-file")])
            self.assertEqual(bench.failures, 2)
