# Regression Benchmark Harness (67 Files / 96 Pages)

This guide documents the reproducible offline regression benchmark for evaluating the `study-plan` v1.2.0 five-slot rolling queue against a benchmark-only simulated v1.1.0 three-group baseline (scenario **C04** and Benchmarks and Release Evidence).

## Fixture layout (zero real student data)

Located under `tests/fixtures/regression-67-file/`:

- `archive_manifest.json` — exactly **67 synthetic assessment files spanning 96 assigned pages**, including:
  - a 14-page multi-year ordinary-scan compilation (`exams/compilation_14p.pdf`) with coherent section boundaries
  - a 5-page dense handwritten correction (`exams/dense_corr_5p.pdf`, 17.5 units, splits into 3p + 2p)
  - detached statement and correction with unrelated filenames (`exams/alpha_sheet.pdf`, `exams/omega_notes.pdf`)
  - detached continuation across separate batches (`exams/part_blue.pdf`, `exams/scan_z9.pdf`)
  - repeated photo (exact byte duplicate: `exams/img_101.jpg`, `exams/img_101_copy.jpg`)
  - competing uncertain scan match (`exams/fuzzy_a.jpg`, `exams/fuzzy_b.jpg`)
  - unreadable scan (`exams/blur_2020.jpg`) and non-question cover sheet (`exams/front_cover.pdf`)
  - six dense handwritten pages, mixed-scope text PDF with excluded legacy topic and protected mock `M01`, ambiguous shared 8-point exercise, planted mathematical error + instructor convention, and 46 ordinary photographed pages
- `ground_truth.json` — independent hand-authored ledger (used **strictly for scoring**, never passed into simulated workers) of all 96 span dispositions, valid cross-batch matches, uncertain matches, exercise families (with sitting denominators and indeterminate assessments), planted math/logic errors, instructor conventions, shared marks, hidden mock questions, known exclusions, and 10 planted deterministic defects with exact expected rejection codes.
- `curriculum/` — separate 3-file synthetic course/TD/TP curriculum set (`lecture-01-graphs-and-queues.md`, `td-01-traversal-and-queues.md`, `tp-01-bfs-queue-lab.md`) serving as the no-exam control with zero exam files.

## Evaluation guarantees

- **No ground-truth leakage**: simulated workers read only their assigned batch items from `archive_manifest.json` (producing Stage 1 returns and durable checkpoint chunks). Observed dispositions, cross-batch duplicate detection, detached pairings, uncertain matches, course-map legacy exclusions, exercise-family frequencies (numerators, readable denominators, and exact canonical indeterminate sitting ID sets), shared-mark allocation, audit/error checks, and hidden-mock hold indices (statement/key sources, aliases, and snippets) are derived strictly through production `scripts/` logic (`evidence`, `synthesis`, `mock_isolation`, `curriculum`). Matching an exercise family requires exact equality of both count and canonical indeterminate sitting IDs (not just counts), and mutation tests verify independent scoring including same-count wrong-ID regressions.
- **Order-independent timing**: simulated startup and work jitter is keyed deterministically by `(seed, batch_id)` so the v1.1.0 baseline and v1.2.0 rolling variants receive bit-identical per-batch timing inputs regardless of dispatch order.
- **Partial retry & interruption hygiene**: partial retries slice only uncovered pages via `checkpoints._compute_uncovered_spans` (e.g., `B026` p.2–4 = `6.0` units, not `8.0`) and route replacements through `DispatchQueue.enqueue_replacement` with full terminal-event, timer, and timing accounting (no duplicate full batch dispatch). Archived late returns after interruption never count as accepted coverage; missing work is re-dispatched through `DispatchQueue` after confirmed host release with sole acceptance verified.
- **Post-run integrity, timers, and reporting**: run integrity (`queue_manager.check_run_integrity`) is checked post-run, every timer file on disk is verified closed on normal completion, and both JSON and Markdown reports include sample count, median, and `[min-max]` ranges, batch duration distributions (`min`/`p50`/`p90`/`max`/`mean`), retry units, actual subpart coverage (`95/95`), and derived family frequency details.
- **Exact defect rejection codes**: all 10 planted deterministic defects assert exact validator rejection codes (including `answer_refs_forbidden_on_mock` and `exam_reader_dispatch`).

## Variants evaluated

All archive variants execute identical input through `tools/benchmark_harness.py` using the production `scripts/` runtime (`queue_manager`, `checkpoints`, `timer`, `evidence`, `synthesis`, `mock_isolation`, `curriculum`, `updates`) and the offline `tests/sim_host.py` fake host/clock:

| Variant | Description |
|---|---|
| `v110_three_group_baseline` | Benchmark-only simulated v1.1.0 three-group wave barrier at the same 5-slot cap (never relaxes v1.2.0 production limits) |
| `v120_rolling_5` | v1.2.0 five-slot event-driven rolling queue with immediate per-child slot refill |
| `v120_one_worker` | Single-slot sequential ceiling (`peak_concurrency == 1`) |
| `v120_delayed_worker` | Injects a slow/delayed worker while the other four slots continue rolling |
| `v120_retry` | Partial durable chunk + stall + confirmed cancellation + bounded retry of uncovered spans only |
| `v120_duplicate` | Replayed terminal events and delayed stale returns verifying idempotency |
| `v120_interruption` | Crash-after-claim recovery, uncancellable `timed_out_unconfirmed` quarantine/abandon, and late return handling |
| `no_exam_control` | Separate course/TD/TP set asserting zero exam-reader dispatches and zero exam-reader timers |

## Cold vs. warm separation

Every variant runs `repeats` **cold** trials (empty timer history, first compatible batch starts with `cold_start=True`) and `repeats` **warm** trials (pre-seeded compatible closed samples per content class, `cold_start=False`) separately. Cold and warm metrics are never merged. Each metric reports `sample_count`, `median`, and `range` (`[min, max]`).

## Reproducible commands

Run the full suite in Markdown:

```bash
python3 tools/benchmark_harness.py --repeats 3 --seed 42 --format markdown
```

Write the full JSON report to a file:

```bash
python3 tools/benchmark_harness.py --repeats 3 --seed 42 --format json --output /tmp/study-plan-benchmark.json
```

Run a quick baseline comparison only:

```bash
python3 tools/benchmark_harness.py --variants v110_three_group_baseline,v120_rolling_5 --repeats 3 --seed 42 --format markdown
```

Run the automated CI and Host regression tests:

```bash
python3 -m unittest tests/test_benchmark_harness.py
python3 -m unittest discover -s tests
python3 tools/audit_repo.py
```

## Limitations

- Deterministic offline simulation validates scheduling, checkpointing, recovery, reconciliation, grading, isolation, and defect rejection behavior only.
- Do **not** claim real-world latency speedups, model quality gains, or cost savings from simulated or single-run outputs. Live runs with identical model settings and environment are required for real latency, token, and cost evidence.
- `tokens` and `cost` are reported as `null` / `unavailable` whenever no live provider usage counters are observed.
- **Canonical indeterminate sitting justification (`FAM_BFS_TRACE`)**: `archive_manifest.json` defines `A_UNC_A` (`exams/fuzzy_a.jpg`, primary `final` scan, `uncertain_scan: true`, no `fragment_kind`) as a canonical sitting with indeterminate readability, and `A_UNC_B` (`exams/fuzzy_b.jpg`, `fragment_kind: "continuation"`) as an ambiguous continuation fragment tying against both `A_UNC_A` and readable 4-page exam `A_P01` (score `0.875`). Per spec **B06** ("Ambiguous matches remain unresolved, visible and uncounted as extra sittings") and **B12** (report readable numerator/denominator plus indeterminate sittings without treating indeterminate papers as negative), `A_UNC_B` is not a canonical sitting and must remain excluded from `indeterminate_sittings`. Accordingly, `ground_truth.json` was corrected for `FAM_BFS_TRACE` from `["A_UNREAD", "A_UNC_B"]` to `["A_UNREAD", "A_UNC_A"]` (matching `FAM_QUEUE_SORT` and `FAM_BFS_PROOF`), and `tools/benchmark_harness.py` requires exact canonical indeterminate ID set matching for `matched: true`.
