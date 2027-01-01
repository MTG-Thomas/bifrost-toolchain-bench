#!/usr/bin/env python3
"""Frontend toolchain benchmark for the Bifrost client.

Compares, on identical source and configuration:
  * TypeScript 5.9 (`tsc`, upstream's pinned version) with TypeScript 7.0 (native).
  * ESLint 9 (upstream's pinned version and config) with oxlint (native rules
    plus the same @shadcn/lint and local rules loaded as JS plugins).

Every command runs as a direct child; wall time comes from a monotonic clock,
CPU time and peak RSS from wait4() (which includes waited-for descendants such
as the native binaries the npm launchers start). Each lint run's findings are
counted and checked against the expected totals, so a fast-but-wrong run fails.

Usage:
  bench.py --client DIR --ts7 PATH --oxlint PATH --out results.jsonl [--reps N]
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LEAF = "src/pages/ROIReports.tsx"
HUB = "src/lib/v1.d.ts"
WATCH_DONE = re.compile(rb"Found \d+ errors?\b")


def load1() -> float:
    with open("/proc/loadavg") as handle:
        return float(handle.read().split()[0])


class Bench:
    def __init__(self, args: argparse.Namespace) -> None:
        self.client = os.path.abspath(args.client)
        self.ts5 = ["node", os.path.join(self.client, "node_modules/typescript/bin/tsc")]
        self.ts7 = [os.path.abspath(args.ts7)]
        self.eslint = ["node", os.path.join(self.client, "node_modules/eslint/bin/eslint.js")]
        self.oxlint = [os.path.abspath(args.oxlint)]
        self.out = open(args.out, "a", buffering=1)
        self.tmp = tempfile.mkdtemp(prefix="fe-bench-")
        self.originals = {p: Path(self._p(p)).read_bytes() for p in (LEAF, HUB)}
        self.full_findings = {"eslint9": args.expect_eslint, "oxlint": args.expect_oxlint}
        self.one_file_findings = {"eslint9": args.expect_eslint_one_file, "oxlint": args.expect_oxlint_one_file}
        self.native_findings = args.expect_oxlint_native
        self.failures = 0
        # --incremental: the fairness variant. Upstream's tsconfigs are not
        # incremental, so `tsc -b` re-checks everything on every run; this
        # turns `incremental` on for both compilers to compare best cases.
        self.prefix = "inc-" if args.incremental else ""
        self.tsconfigs = {p: Path(self._p(p)).read_bytes() for p in ("tsconfig.app.json", "tsconfig.node.json")}
        if args.incremental:
            for rel, data in self.tsconfigs.items():
                patched = data.replace(b'"noEmit": true,', b'"noEmit": true,\n\t\t"incremental": true,', 1)
                assert patched != data, f"could not enable incremental in {rel}"
                with open(self._p(rel), "wb") as handle:
                    handle.write(patched)

    def restore_tsconfigs(self) -> None:
        for rel, data in self.tsconfigs.items():
            with open(self._p(rel), "wb") as handle:
                handle.write(data)

    def _p(self, rel: str) -> str:
        return os.path.join(self.client, rel)

    # ---- source edits -------------------------------------------------
    def restore(self) -> None:
        for rel, data in self.originals.items():
            with open(self._p(rel), "wb") as handle:
                handle.write(data)

    def edit_leaf(self, tag: str) -> None:
        # Comment-only change: the file must be re-read and re-checked, but
        # its declaration signature and lint findings stay the same.
        with open(self._p(LEAF), "ab") as handle:
            handle.write(f"\n// bench edit {tag}\n".encode())

    def edit_hub(self, tag: str) -> None:
        # Signature change in the generated API types every service imports,
        # as happens after `npm run generate:types`.
        with open(self._p(HUB), "ab") as handle:
            handle.write(f"\nexport interface BenchHub_{tag} {{ value: number }}\n".encode())

    def rm_buildinfo(self) -> None:
        for path in glob.glob(self._p("*.tsbuildinfo")):
            os.remove(path)

    # ---- measurement ----------------------------------------------------
    def run(self, scenario: str, tool: str, rep: int, cmd: list[str],
            expect_exit: set[int], expected_findings: int | None = None) -> dict:
        """Time the child process, then validate its output outside the measurement."""
        stdout_file = os.path.join(self.tmp, "lint.json") if expected_findings is not None else None
        err_path = os.path.join(self.tmp, "stderr.txt")
        out_handle = open(stdout_file, "wb") if stdout_file else subprocess.DEVNULL
        with open(err_path, "wb") as err:
            l0 = load1()
            t0 = time.perf_counter()
            proc = subprocess.Popen(cmd, cwd=self.client, stdout=out_handle, stderr=err)
            _, status, usage = os.wait4(proc.pid, 0)
            wall = time.perf_counter() - t0
            proc.returncode = os.waitstatus_to_exitcode(status)
        if stdout_file:
            out_handle.close()
        rec = {"scenario": scenario, "tool": tool, "rep": rep, "wall_s": round(wall, 4),
               "user_s": round(usage.ru_utime, 3), "sys_s": round(usage.ru_stime, 3),
               "maxrss_mb": round(usage.ru_maxrss / 1024, 1), "exit": proc.returncode,
               "load1_before": l0, "load1_after": load1(), "cmd": " ".join(cmd[1:] if cmd[0] == "node" else cmd)}
        ok = proc.returncode in expect_exit
        if stdout_file:
            rec["findings"] = self.count(tool, stdout_file)
            ok = ok and rec["findings"] == expected_findings
        if not ok:
            rec["stderr_tail"] = Path(err_path).read_bytes()[-2000:].decode(errors="replace")
            self.failures += 1
        rec["valid"] = ok
        self.out.write(json.dumps(rec) + "\n")
        print(f"{scenario:28s} {tool:14s} rep{rep} {wall:8.2f}s cpu={usage.ru_utime + usage.ru_stime:7.1f}s "
              f"rss={rec['maxrss_mb']:7.0f}MB exit={proc.returncode} {'ok' if ok else 'INVALID'}"
              + (f" findings={rec.get('findings')}" if stdout_file else ""), flush=True)
        return rec

    @staticmethod
    def count(tool: str, path: str | Path) -> int | None:
        """An unreadable report must fail the measurement even when zero findings are expected."""
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            if tool == "eslint9":
                if not isinstance(data, list):
                    return None
                groups = [result["messages"] for result in data]
            else:
                groups = [data["diagnostics"]]
        except (ValueError, KeyError, TypeError):
            return None
        if not all(isinstance(group, list) for group in groups):
            return None
        return sum(map(len, groups))

    # ---- scenarios --------------------------------------------------------
    def typescript(self, rep: int, order: list[str]) -> None:
        tools = {"ts5.9": self.ts5, "ts7.0": self.ts7}
        for name in order:
            tsc = tools[name]
            self.restore()
            self.rm_buildinfo()
            self.run(f"{self.prefix}tsc-cold", name, rep, tsc + ["-b"], {0})
            self.run(f"{self.prefix}tsc-noop", name, rep, tsc + ["-b"], {0})
            self.edit_leaf(f"{rep}")
            self.run(f"{self.prefix}tsc-incr-leaf", name, rep, tsc + ["-b"], {0})
            self.edit_hub(f"{rep}")
            self.run(f"{self.prefix}tsc-incr-hub", name, rep, tsc + ["-b"], {0})
            self.restore()
        if self.prefix:
            self.rm_buildinfo()
            return
        for label, extra in (("single", ["--singleThreaded"]), ("checkers1", ["--checkers", "1"]),
                             ("checkers2", ["--checkers", "2"]), ("checkers8", ["--checkers", "8"])):
            self.rm_buildinfo()
            self.run(f"tsc-cold-{label}", "ts7.0", rep, self.ts7 + ["-b"] + extra, {0})
        self.rm_buildinfo()

    def watch(self, rep: int, name: str, tsc: list[str], mode: list[str], scenario: str,
              init_timeout: float = 300, edit_timeout: float = 90) -> None:
        self.restore()
        self.rm_buildinfo()
        log_path = os.path.join(self.tmp, f"watch-{name}.log")
        log = open(log_path, "wb")
        t0 = time.perf_counter()
        proc = subprocess.Popen(tsc + mode + ["--preserveWatchOutput"], cwd=self.client,
                                stdout=log, stderr=subprocess.STDOUT)

        def wait_for(n: int, timeout: float, since: float) -> float | None:
            deadline = time.perf_counter() + timeout
            while time.perf_counter() < deadline:
                if len(WATCH_DONE.findall(open(log_path, "rb").read())) >= n:
                    return time.perf_counter() - since
                time.sleep(0.02)
            return None

        results = {"init": wait_for(1, init_timeout, t0)}
        if results["init"] is not None:
            time.sleep(1.0)
            t1 = time.perf_counter()
            self.edit_leaf(f"w{rep}")
            results["leaf"] = wait_for(2, edit_timeout, t1)
            if results["leaf"] is not None:
                time.sleep(1.0)
                t2 = time.perf_counter()
                self.edit_hub(f"w{rep}")
                results["hub"] = wait_for(3, edit_timeout, t2)
        proc.terminate()
        _, _, usage = os.wait4(proc.pid, 0)
        log.close()
        self.restore()
        for phase in ("init", "leaf", "hub"):
            if phase not in results:
                continue
            value = results[phase]
            rec = {"scenario": f"{scenario}-{phase}", "tool": name, "rep": rep,
                   "wall_s": None if value is None else round(value, 4),
                   "detected": value is not None, "maxrss_mb": round(usage.ru_maxrss / 1024, 1),
                   "load1_before": load1(), "cmd": " ".join(mode), "valid": value is not None}
            if value is None:
                rec["log_tail"] = open(log_path, "rb").read()[-1500:].decode(errors="replace")
            self.out.write(json.dumps(rec) + "\n")
            print(f"{scenario + '-' + phase:28s} {name:14s} rep{rep} "
                  + ("  not detected" if value is None else f"{value:8.2f}s"), flush=True)

    def lint(self, rep: int, order: list[str]) -> None:
        for name in order:
            self.restore()
            self.lint_tool(name, rep)

    def lint_tool(self, name: str, rep: int) -> None:
        full = self.full_findings[name]
        one_file = self.one_file_findings[name]
        exits = {0} if name == "eslint9" else {0, 1}

        def measure(scenario: str, cmd: list[str], expected: int) -> None:
            self.run(scenario, name, rep, cmd, exits, expected)

        if name == "eslint9":
            nproc = os.cpu_count() or 1
            cache = os.path.join(self.tmp, "eslintcache")
            base = self.eslint + [".", "-f", "json"]
            measure("lint-cold", base, full)
            measure("lint-cold-concurrency-auto", base + ["--concurrency", "auto"], full)
            measure(f"lint-cold-concurrency-{nproc}", base + ["--concurrency", str(nproc)], full)
            if os.path.exists(cache):
                os.remove(cache)
            cached = base + ["--cache", "--cache-location", cache]
            measure("lint-cache-create", cached, full)
            measure("lint-cache-warm", cached, full)
            self.edit_leaf(f"l{rep}")
            measure("lint-cache-leaf", cached, full)
            self.restore()
            measure("lint-one-file", self.eslint + [LEAF, "-f", "json"], one_file)
        else:
            base = self.oxlint + ["-c", ".oxlintrc.json", "-f", "json"]
            measure("lint-cold", base + ["."], full)
            measure("lint-cold-threads1", base + ["--threads", "1", "."], full)
            measure("lint-cold-native-only",
                    self.oxlint + ["-c", ".oxlintrc.native.json", "-f", "json", "."], self.native_findings)
            measure("lint-one-file", base + [LEAF], one_file)


def environment(args: argparse.Namespace) -> dict:
    def sh(cmd: list[str], cwd: str | None = None) -> str:
        try:
            return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60).stdout.strip()
        except Exception as exc:  # noqa: BLE001 - recorded, not fatal
            return f"error: {exc}"
    model = next((line.split(":", 1)[1].strip() for line in open("/proc/cpuinfo") if line.startswith("model name")), "")
    mem = next((line.split()[1] for line in open("/proc/meminfo") if line.startswith("MemTotal")), "")
    return {"kind": "environment", "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "nproc": os.cpu_count(), "cpu_model": model, "mem_total_kb": int(mem or 0),
            "kernel": platform.release(), "node": sh(["node", "--version"]),
            "ts5": sh(["node", "node_modules/typescript/bin/tsc", "--version"], args.client),
            "ts7": sh([os.path.abspath(args.ts7), "--version"], args.client),
            "eslint": sh(["node", "node_modules/eslint/bin/eslint.js", "--version"], args.client),
            "oxlint": sh([os.path.abspath(args.oxlint), "--version"], args.client),
            "runner": {k: os.environ.get(k) for k in ("RUNNER_NAME", "RUNNER_OS", "ImageOS", "ImageVersion", "GITHUB_RUN_ID", "GITHUB_JOB")},
            "load1": load1(), "reps": args.reps, "incremental": args.incremental}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--client", required=True)
    parser.add_argument("--ts7", required=True)
    parser.add_argument("--oxlint", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--expect-eslint", type=int, default=3983)
    parser.add_argument("--expect-oxlint", type=int, default=3993)
    parser.add_argument("--expect-oxlint-native", type=int, default=11)
    parser.add_argument("--expect-eslint-one-file", type=int, default=41)
    parser.add_argument("--expect-oxlint-one-file", type=int, default=43)
    parser.add_argument("--only", choices=["typescript", "lint", "watch"], action="append")
    parser.add_argument("--incremental", action="store_true",
                        help="enable `incremental` in both tsconfigs (fairness variant)")
    args = parser.parse_args()
    bench = Bench(args)
    env = environment(args)
    bench.out.write(json.dumps(env) + "\n")
    print(json.dumps(env, indent=1), flush=True)
    sections = args.only or ["typescript", "lint", "watch"]
    try:
        for rep in range(1, args.reps + 1):
            # Alternate tool order every repetition so drift and warm caches
            # do not systematically favour either side.
            flip = rep % 2 == 0
            if "typescript" in sections:
                bench.typescript(rep, ["ts7.0", "ts5.9"] if flip else ["ts5.9", "ts7.0"])
            if "lint" in sections:
                bench.lint(rep, ["oxlint", "eslint9"] if flip else ["eslint9", "oxlint"])
            if "watch" in sections:
                pairs = [("ts5.9", bench.ts5), ("ts7.0", bench.ts7)]
                for name, tsc in (reversed(pairs) if flip else pairs):
                    bench.watch(rep, name, tsc, ["-p", "tsconfig.app.json", "-w"], "watch-app")
                for name, tsc in (reversed(pairs) if flip else pairs):
                    bench.watch(rep, name, tsc, ["-b", "-w"], "watch-build")
    finally:
        bench.restore()
        bench.restore_tsconfigs()
        bench.rm_buildinfo()
    print(f"invalid measurements: {bench.failures}")
    return 1 if bench.failures else 0


if __name__ == "__main__":
    sys.exit(main())
