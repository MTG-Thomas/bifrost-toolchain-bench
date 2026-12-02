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
   - It checks every lint run's finding count: ESLint 3,983, oxlint 3,993
     (oxlint adds 10 `react/purity` findings).
4. **Benchmark the editor:** `harness/editor_bench.py` measures time to first
   diagnostics through `tsserver` (TS 5.9) and `tsc --lsp` (TS 7).

The `incremental` mode turns on `incremental` for both compilers. It is a
fairness check, because upstream's tsconfig is not incremental.

Results are JSON lines in each run's artifacts: one environment record, then one
record per measurement with wall time, CPU time, peak RSS, exit code and load
average.
