# Architecture & State Layout

This document explains how `study-plan` separates your original study materials, its durable working state, its authoritative distribution manifest, and its deterministic helper scripts.

## Distribution & Packaging (`distribution-manifest.json`)

[`distribution-manifest.json`](../distribution-manifest.json) is the single authoritative source declaring explicit `local`, `web`, `release`, and `disposition` memberships for every tracked runtime helper, reference, asset, and legal file—plus explicit `non_packaged` rules for documentation, examples, tests, tooling, and CI config.

- `tools/build_release.py` reads directly from `distribution-manifest.json` to emit deterministic `study-plan-v<version>.zip` (local coding-agent bundle, 28 files including all 16 Python helpers), `study-plan-web-skill-v<version>.zip` (strictly plain-text web bundle: `study-plan/SKILL.md`, `study-plan/LICENSE.txt`, `study-plan/NOTICE.txt`), `STUDY_PLAN_GEMINI.md`, `STUDY_PLAN_BASIC_CHAT.md`, and `SHA256SUMS.txt`.
- `tools/audit_repo.py` mechanically verifies `install.sh` (`SKILL_FILES`), `install.ps1` (`$SkillFiles`), Python syntax-check coverage, web-package isolation, undeclared tracked files, pinned download URLs, `LICENSE`/`NOTICE` integrity, `agents/openai.yaml` discovery metadata, and (with `--dist-dir`) built archive contents and checksums.

## Directory Layout Inside a Subject Folder

When you run `$study-plan` inside a subject directory (for example `linear-algebra/`), your original files remain untouched:

```text
<your-subject-folder>/
├── lectures/                     # Your original files (never modified or renamed)
├── tds/                          # Tutorial sheets (never modified or renamed)
├── tps/                          # Practical/lab sheets (never modified or renamed)
├── past-exams/                   # Optional past papers (never modified or renamed)
├── STUDY_PLAN.md                 # Reviewed standalone study plan + schedule index
├── STUDY_CHECKLIST.md            # Desktop checklist with Revision: <n> and %-encoded links
├── STUDY_CHECKLIST_MOBILE.txt    # 54-column phone checklist (detailed or compact layout)
├── STUDY_SOLUTIONS.md            # Optional solutions (never contains protected mock answers)
├── EXAM_PATTERNS.md              # Optional spoiler-free pattern/curriculum report
├── STUDY_MOCK_<id>.md            # Scheduled timed mock paper (stable ID, e.g. M01)
├── STUDY_MARKING_<id>.md         # Post-attempt marking guide (correction/retry only)
└── .exam-prep/                   # Durable internal state & checkpoints (parent is sole writer)
    ├── HANDOFF.md                # Compact spoiler-free resume summary
    ├── state.json                # Phase, revision, approval gates, model settings
    ├── intake-map.json           # Stable internal-key to visible-number map (Quick/Advanced)
    ├── student-profile.json      # Intake constraints, windows, scope, held IDs, aliases
    ├── inventory.json            # SHA-256 hashes, sizes, page counts, duplicates, deltas
    ├── inventory.previous.json   # Automatic backup of prior inventory scan
    ├── artifacts.json            # Generated-artifact registry (separate from source inventory)
    ├── queue.json                # Global rolling queue, idempotency keys, slot reservations
    ├── checkpoints.json          # Reconciled durable checkpoint ledger
    ├── source-labels.json        # Persistent short-label map for compact phone layout
    ├── progress.json             # Last exported revision and revisioned undo state
    ├── student-notes.md          # Visibly archived inline student notes
    ├── tasks.json                # Single source of truth for checklist rendering
    ├── validation.json           # Machine-readable validation output
    ├── quality.md                # Semantic verification findings
    ├── courses/                  # Page-addressed course, TD, and TP map (main agent)
    ├── exams/                    # Worker attempt chunks (batches/<attempt>/chunks/), reports
    ├── synthesis/                # Question bank, families, frequencies, priorities
    ├── planning/                 # Planner brief, draft, independent review, decisions
    ├── timers/                   # Per-attempt adaptive deadline records
    ├── update-plan.json          # Latest incremental classification and refresh plan
    ├── run-report.json           # Detailed run report (wall vs. worker time, usage, gaps)
    ├── run-summary.md            # Concise end-of-run summary
    ├── renders/                  # Manifest-owned disposable renders (removed by default)
    ├── archive/                  # Privately archived retired owned artifacts
    └── history/                  # Timestamped backups created before updates/migrations
```

## Runtime Helper Scripts (16 Stdlib Python 3.10+ Modules)

All 16 helpers live in `scripts/` inside the installed skill folder and use only the Python 3.10+ standard library (zero pip dependencies, zero network calls):

1. **`scripts/subject_state.py`** — Canonical `--root` resolution (rejects writes inside `.exam-prep/` and detects unrelated destination conflicts), atomic JSON/text writes, and versioned state manifest helpers.
2. **`scripts/inventory.py`** — Non-destructive source scanning with SHA-256 fingerprints, optional `pdfinfo` page counting, exact duplicate detection, POSIX-normalized relative paths, and separation from generated deliverables / registered artifacts.
3. **`scripts/intake.py`** — Quick and Advanced numbered interview builder, stable key-to-number map, reply parser, model/effort/inheritance/consent validation, no-exam suppression rules, and revision-bound interactive gate state.
4. **`scripts/curriculum.py`** — Course, TD, and TP curriculum mapping, practical setup/procedure/cleanup metadata, evidence-fallback regime detection, and zero-exam-reader curriculum synthesis.
5. **`scripts/queue_manager.py`** — Workload scoring (1.0 text, 2.0 ordinary scan, 3.0 dense/handwritten, +0.5 correction), `<= 12.0`-unit / `<= 5`-file batch caps (with explicit `indivisible_exception`), global five-slot rolling queue, atomic claim/idempotency keys, `group_only` and zero-slot disclosures, and `check_run_integrity`.
6. **`scripts/checkpoints.py`** — Parent-only durable chunk reconciliation, schema/span/version validation, span-disposition handling for all-unreadable/cover batches, crash recovery (`recover_on_resume`), and `timed_out_unconfirmed` quarantine/abandon logic.
7. **`scripts/timer.py`** — Gap-free cold-start bands (light/standard/heavy), compatible-sample robust-median calibration, immovable `hard_epoch` and `run_ceiling_epoch` enforcement, and persistent per-attempt deadline records (never claims an active watchdog without host callbacks/cancellation).
8. **`scripts/evidence.py`** — Two-stage evidence validation (Stage 1 batch returns preserving `null` unknown marks; Stage 2 cross-batch reconciliation for exact duplicates, detached continuations/corrections, aliases, and per-subpart scope).
9. **`scripts/synthesis.py`** — Exercise-family classification (`exact`, `modified`, `combined` vs. `chapter_only`), readable frequency denominators with indeterminate papers reported separately, shared-mark preservation, TD/TP transfer bridges, and priority ranking.
10. **`scripts/mock_isolation.py`** — Canonical unseen-question reservation across aliases and page spans; rejects bare/unpaged/non-paginated/overlapping exposures and mock `answer_refs`, while permitting strictly disjoint PDF page spans.
11. **`scripts/review_flow.py`** — Fresh matching planner brief/check, independent reviewer bundle (stripping planner self-evaluation and including excluded/merged subparts for family-formation audit), adjudication recording, priority traceability, revision-bound approvals, and `automatic`/`always`/`scripts_only` final-check routing (`unverified_final_check` on failed triggered checks).
12. **`scripts/schedule.py`** — Ordered availability windows (net or gross with breaks deducted once), cutoff clipping, overlap rejection, continuous mock containment (including `continuity: unconfirmed` guard), language-independent schedule index (`- T01 | D1/W1 | 0–25 | 25 min`), and zero-capacity reference-only mode.
13. **`scripts/markdown_lint.py`** — Balanced fenced-code-first and inline-code-aware Markdown linter preserving literal syntax inside code, rejecting raw LaTeX/`$`/`\`/HTML/triple emphasis outside code, disallowing fences and tables in `STUDY_CHECKLIST.md`, capping prose tables (4 cols / 100 chars), and checking percent-encoded relative links.
14. **`scripts/progress.py`** — Revisioned positive-union progress sync (`Revision: <n>`), explicit `undo` preserving exposure/history and flagging unversioned conflicts, inline-note extraction/archiving, completed-topic archival (`completed_topics` / `completed_records`), and safe `v1.1.0` migration (`migrate`) without executing old scratch scripts.
15. **`scripts/checklist.py`** — CLI entry point for `progress`, `import-progress`, `undo`, `build`, and non-destructive `verify`; renders synchronized `STUDY_CHECKLIST.md` and `STUDY_CHECKLIST_MOBILE.txt` (`detailed` or `compact` with persistent `source-labels.json` and post-attempt marking-guide footer).
16. **`scripts/updates.py`** — `classify`, `plan` (smallest refresh and course-only → mixed transition), `disable-solutions` / `retire` (private archiving to `.exam-prep/archive/`), spoiler-safe `handoff`, `register-render` / `cleanup-renders`, and honest `report` (wall vs. summed worker time, provider-reported usage only).

## Core Validation Invariants

- **Availability & schedule index**: task offsets fit strictly inside one usable window without overlap or cutoff overrun; schedule-index lines match `tasks.json` and daily totals even across localized prose.
- **Dependencies & chains**: `needs`, `soft_needs`, and `prereq_topics` remain distinct; cycles and unsatisfied hard prerequisites fail; mastered and archived completed `learn` topics satisfy `prereq_topics`; suspicious chains require justification.
- **Isolation & code-safe Markdown**: canonical held spans cannot leak through bare links, non-paginated files, overlapping PDF ranges, or `STUDY_SOLUTIONS.md`; `mock` tasks forbid `answer_refs` and require `pacing` instead of `stuck` hints. Bracketed filenames use `(` and `)` display labels with `%5B`/`%5D`-encoded targets and keep intact brackets in plain-text mobile output—never renaming originals or creating alias files.
- **Parity & non-destructive verify**: desktop and mobile checklists agree on title, `Revision: <n>`, task IDs, order, completion, durations, actions, locators, gates, recovery hints, and pacing rules after expanding compact source labels. `verify` reports unimported edits and inline notes without failing or stripping them.
