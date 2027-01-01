#!/usr/bin/env python3
"""Check and summarize the lint measurements from one pinned Benchmark run."""

import argparse
import hashlib
import json
import math
import statistics
from pathlib import Path


# The pinned client on the workflow's four-vCPU runners. Check the planned
# series independently of which rows survived the run or artifact download.
FINDINGS = {
    ("eslint9", "lint-cold"): 3983,
    ("eslint9", "lint-cold-concurrency-auto"): 3983,
    ("eslint9", "lint-cold-concurrency-4"): 3983,
    ("eslint9", "lint-cache-create"): 3983,
    ("eslint9", "lint-cache-warm"): 3983,
    ("eslint9", "lint-cache-leaf"): 3983,
    ("eslint9", "lint-one-file"): 41,
    ("oxlint", "lint-cold"): 3993,
    ("oxlint", "lint-cold-threads1"): 3993,
    ("oxlint", "lint-cold-native-only"): 11,
    ("oxlint", "lint-one-file"): 43,
}


def records(data: bytes, path: Path):
    for number, line in enumerate(data.splitlines(), 1):
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"{path}:{number}: invalid JSON") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{number}: expected a JSON object")
        yield row


def lint_samples(rows, path: Path, reps: int):
    seen = set()
    for row in rows:
        scenario, tool, rep = row.get("scenario"), row.get("tool"), row.get("rep")
        if not isinstance(scenario, str) or not isinstance(tool, str):
            raise ValueError(f"{path}: expected a measurement after the environment")
        if tool not in ("eslint9", "oxlint") and not scenario.startswith("lint-"):
            continue
        label = f"{path}: {tool} {scenario} rep {rep}"
        if (tool, scenario) not in FINDINGS or type(rep) is not int or not 1 <= rep <= reps:
            raise ValueError(f"{label}: unexpected measurement")
        if (tool, scenario, rep) in seen:
            raise ValueError(f"{label}: duplicate measurement")
        seen.add((tool, scenario, rep))
        exits = (0,) if tool == "eslint9" else (0, 1)
        if row.get("valid") is not True or type(row.get("exit")) is not int or row["exit"] not in exits:
            raise ValueError(f"{label}: invalid measurement or exit code")
        expected = FINDINGS[tool, scenario]
        if type(row.get("findings")) is not int or row["findings"] != expected:
            raise ValueError(f"{label}: expected {expected} findings, got {row.get('findings')}")
        wall = row.get("wall_s")
        if type(wall) not in (int, float) or not 0 < wall < math.inf:
            raise ValueError(f"{label}: invalid wall_s")
        yield (tool, scenario), wall
    for tool, scenario in FINDINGS:
        for rep in range(1, reps + 1):
            if (tool, scenario, rep) not in seen:
                raise ValueError(f"{path}: missing {tool} {scenario} rep {rep}")


def summarize(directory: Path, run_id: str, reps: int) -> dict:
    if reps < 1:
        raise ValueError("expected at least one repetition")
    files = sorted(directory.rglob("full-machine-*.jsonl"), key=lambda p: p.name)
    names = [p.name for p in files]
    if names != [f"full-machine-{i}.jsonl" for i in (1, 2, 3)]:
        raise ValueError(f"expected one full-machine-N.jsonl for each machine (1, 2, 3), found {names}")

    sources = {}
    versions = None
    times = {key: [] for key in FINDINGS}
    for path in files:
        data = path.read_bytes()
        rows = records(data, path)
        env = next(rows, {})
        if (env.get("kind") != "environment" or env.get("incremental") is not False
                or env.get("nproc") != 4 or type(env.get("reps")) is not int or env["reps"] != reps):
            raise ValueError(f"{path}: expected a full run with 4 CPUs and {reps} repetitions")
        runner = env.get("runner")
        if not isinstance(runner, dict) or runner.get("GITHUB_RUN_ID") != run_id:
            raise ValueError(f"{path}: expected GitHub run {run_id}")
        name = runner.get("RUNNER_NAME")
        if not isinstance(name, str) or not name or name in sources:
            raise ValueError(f"{path}: missing or duplicate runner name")
        sources[name] = {"file": path.name, "sha256": hashlib.sha256(data).hexdigest()}
        tools = {key: env.get(key) for key in ("node", "eslint", "oxlint")}
        if (not all(isinstance(v, str) and v and not v.startswith("error:") for v in tools.values())
                or (versions is not None and tools != versions)):
            raise ValueError(f"{path}: missing or inconsistent tool versions")
        versions = tools

        for key, wall in lint_samples(rows, path, reps):
            times[key].append(wall)

    return {
        "run_id": run_id, "reps": reps, "versions": versions, "sources": sources,
        "lint": [
            {"tool": tool, "scenario": scenario, "findings": FINDINGS[tool, scenario],
             "n": len(values), "median_s": statistics.median(values),
             "min_s": min(values), "max_s": max(values)}
            for (tool, scenario), values in times.items()
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="extracted results-full-machine-* artifacts")
    parser.add_argument("--run-id", required=True, help="expected GitHub Actions run ID")
    parser.add_argument("--reps", type=int, default=3, help="expected repetitions per machine (default 3)")
    args = parser.parse_args()
    try:
        print(json.dumps(summarize(args.directory, args.run_id, args.reps), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
