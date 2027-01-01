# Bifrost client toolchain benchmark

Measures what the [Bifrost](https://github.com/gobifrost/bifrost) client pays
for `npm run tsc` and `npm run lint` today, against TypeScript 7.0 and oxlint,
on identical source and an equivalent rule configuration.

| Today | Candidate |
| --- | --- |
| TypeScript 5.9.3 (`tsc -b`) | TypeScript 7.0.2, the native compiler |
| ESLint 9.39.5 with upstream's `eslint.config.js` | oxlint 1.96.0 with the same rules (`@shadcn/lint` and the local design rules load as JS plugins) |

## How it works

`.github/workflows/bench.yml` runs on GitHub's standard public-repository
runner, the same size as upstream's CI (4 vCPU). It uses three machines per
mode, three repetitions each, and Node 26.13.1, the version upstream CI uses.

1. **Check out** `gobifrost/bifrost` at a pinned commit and run `npm ci` in
   `client/`.
2. **Prepare the client:** `harness/prepare.py` makes the changes TypeScript 7
   needs, all generated from upstream's own files at run time:
   - removes `baseUrl`, which TypeScript 7 removed;
   - adds `scrollMargin` to one test mock;
   - drops one redundant `?? {}`.

   It then builds `.oxlintrc.json` from `eslint.config.js` with
   `@oxlint/migrate`. ESLint still runs upstream's unmodified config.
3. **Benchmark the CLI scenarios:** `harness/bench.py` covers cold, no-op and
   incremental type-checks, watch mode, full lint, one file, ESLint
   `--cache`/`--concurrency`, and thread counts.
   - It interleaves the tools and alternates their order every repetition.
   - It checks each finding count after timing the command. On the pinned
     client, full runs expect 3,983 from ESLint and 3,993 from oxlint
     (10 additional `react/purity` findings). Native-only oxlint expects 11.
     On `src/pages/ROIReports.tsx`, ESLint expects 41 and oxlint expects 43.
     For another revision, check the file against each full report and set
     `--expect-eslint-one-file` and `--expect-oxlint-one-file` as needed.
4. **Benchmark the editor:** `harness/editor_bench.py` measures time to first
   diagnostics through `tsserver` (TS 5.9) and `tsc --lsp` (TS 7).

The `incremental` mode turns on `incremental` for both compilers. It is a
fairness check, because upstream's tsconfig is not incremental.

Each full or incremental CLI artifact starts with an environment record in
JSON Lines, followed by one record per measurement. The separate editor files
contain only measurements.

## Reproduce a lint comparison

Use all three `results-full-machine-*` artifacts from one successful attempt
on the pinned client. For example, [run 53109079356, attempt 1](https://github.com/MTG-Thomas/bifrost-toolchain-bench/actions/runs/53109079356/attempts/1)
used harness `7d36e75` and upstream `cf1b35d25b1655ffee36d90a54d052cd2681d914`.
From the repository root, download into a fresh directory or start at the
Python command with the artifacts already extracted.

```sh
run=53109079356
gh run download "$run" --pattern 'results-full-machine-*' --dir "results/$run"
python3 harness/summarize_lint.py "results/$run" --run-id "$run" > "results/$run/lint.json"
```

The offline check expects 11 lint measurements per repetition on each of
three distinct 4-vCPU runners. Pass `--reps N` if the run requested a value
other than 3. Missing, duplicate or invalid lint samples stop the summary.
The older run below lacks single-file counts and fails this check. TypeScript,
watch and editor results are outside its scope.

Compare `median_s` for the same scenario across tools. For `lint-cold` in the
example, nine samples per tool give 51.1253 s for ESLint and 3.0779 s for
oxlint. Keep the raw files with the summary, which includes their SHA-256
digests. Record the run attempt and both commits separately because the
JSONL files omit them. Run the offline tests with
`python3 -B -m unittest discover -s harness -b`.

## Results

From [run 46805884689](https://github.com/MTG-Thomas/bifrost-toolchain-bench/actions/runs/46805884689),
at upstream commit `cf1b35d2`. Medians of 9 runs on 4-vCPU runners, with
min–max in brackets:

| Step | Today | Candidate | Faster |
| --- | --- | --- | --- |
| `npm run tsc` (full `tsc -b`) | 39.2 s (28.0–47.9) | 8.1 s (6.6–9.6) | 4.8× |
| `npm run lint` (full) | 54.3 s (42.2–66.5) | 3.4 s (2.7–4.0) | 15.8× |
| Lint one file | 1.5 s | 0.44 s | 3.5× |
| ESLint at its fastest (`--concurrency auto`) vs oxlint | 38.6 s | 3.4 s | 11.2× |
| `incremental` on, one page edited | 7.8 s | 2.4 s | 3.3× |
| `incremental` on, API types (`v1.d.ts`) regenerated | 49.0 s | 11.6 s | 4.2× |
| Editor: open a page → first diagnostics | 6.8 s | 1.4 s | 4.9× |
| ESLint `--cache` warm vs oxlint full run | 0.84 s | 3.4 s | ESLint 4.1× faster |

- **Finding counts:** full runs matched the expected counts of 3,983 for
  ESLint and 3,993 for oxlint. The harness used for these historical timings
  checked only the exit code for single-file runs.
- **Build-mode watch:** TypeScript 7.0.2's `tsc -b --watch` did not detect
  source edits in any of the 9 runs; `tsc -p tsconfig.app.json --watch` did.
