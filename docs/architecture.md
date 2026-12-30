# Architecture & State Layout

This document explains how `study-plan` separates your original study materials, its durable working state, its authoritative distribution manifest, and its deterministic helper scripts.

## Distribution & Packaging (`distribution-manifest.json`)

[`distribution-manifest.json`](../distribution-manifest.json) is the single authoritative source declaring explicit `local`, `web`, `release`, and `disposition` memberships for every tracked runtime helper, reference, asset, and legal file ([MIT License](../LICENSE))—plus explicit `non_packaged` rules for documentation, examples, tests, tooling, and CI config.

- `tools/build_release.py` reads directly from `distribution-manifest.json` to emit deterministic `study-plan-v<version>.zip` (local coding-agent bundle, 30 files including all 19 Python helpers), `study-plan-web-skill-v<version>.zip` (strictly plain-text web bundle: `study-plan/SKILL.md`, `study-plan/LICENSE.txt`), `STUDY_PLAN_GEMINI.md`, `STUDY_PLAN_BASIC_CHAT.md`, and `SHA256SUMS.txt`.
- `tools/audit_repo.py` mechanically verifies `install.sh` (`SKILL_FILES`), `install.ps1` (`$SkillFiles`), Python syntax-check coverage, web-package isolation, undeclared tracked files, pinned download URLs, canonical MIT `LICENSE` integrity, `agents/openai.yaml` discovery metadata, `GLOSSARY.md` domain terms, Track 2/Track 3 contract guards (progressive plan, language, bidi, workflow directives, and split portable preview checks), and (with `--dist-dir`) built archive contents and checksums.
- Both installers (`install.sh` and `install.ps1`) share a unified monotonic **progress bar** (`0% → 100%`) with UTF-8, ASCII, piped, `NO_COLOR`, and `TERM=dumb` (Bash) fallbacks, PowerShell download/extraction overlay suppression, automatic backups, staging syntax checks, and actionable failure diagnostics.

## Directory Layout Inside a Subject Folder

When you run `$study-plan` inside a subject directory (for example `linear-algebra/`), your original files remain untouched:

```text
<your-subject-folder>/
├── lectures/                     # Your original files (never modified or renamed)
├── tds/                          # Tutorial sheets (never modified or renamed)
├── tps/                          # Practical/lab sheets (never modified or renamed)
├── past-exams/                   # Optional past papers (never modified or renamed)
├── Linear Algebra plan.md
├── Linear Algebra plan mobile.txt
├── Linear Algebra exam patterns.md   # Only when past papers exist
└── .exam-prep/
    ├── state.json
    ├── student-profile.json
    ├── intake-map.json
    ├── inventory.json
    ├── artifacts.json
    ├── progress.json
    ├── queue.json
    ├── checkpoints.json
    ├── prep/<sha256>/            # Cached per-page text & doc-prep metadata
    ├── timers/                   # Per-attempt deadline state
    ├── planning/                 # Graph, rationale, review, zed-preview.json
    ├── synthesis/                # Recurrence matrix & ranked priorities
    ├── history/                  # Dated pre-update backups
    └── archive/                  # Retired manifest-owned outputs
```

## Eight Differentiated Roles

Intake renders a compact role-assignment table covering only applicable roles, with explicit per-provider sharing consent and spending authorization before dispatch:

- **Main orchestrator** (`High`): current session, sole writer of shared state and approvals.
- **Course reader** (`Medium`): extracts course map, topics, and foundations.
- **TD/TP reader** (`Medium`): extracts exercises, labs, and deliverables.
- **Exam reader** (`High`): extracts past papers and corrections (omitted when no exams exist).
- **Difficult scan reader** (`High + vision`): handwriting, scans, and diagrams across all sources.
- **Fresh planner** (`Match main`): isolated draft using inherited settings or explicit intake override.
- **Independent reviewer** (`High`): executes the five mandatory audits with cited evidence.
- **Final checker** (`Medium + vision`): verifies staged outputs and preview evidence when triggered.

## From Intake to Publication

1. **[Intake](../references/intake.md)** resolves the module root and conflicts, discloses host capabilities, validates per-role model choices, and obtains explicit sharing consent. It confirms standalone Arabic, English, or French output language (verbatim source titles), assumes zero prior knowledge by default, and tracks any student-declared `mastered_topics` separately from exclusions.
2. **Document preparation & [delegation](../references/delegation.md)**: `scripts/doc_prep.py` uses Python 3.10+ stdlib only (detecting optional Poppler tools or already-installed PDF libraries) to extract text once per SHA-256 under `.exam-prep/prep/<sha256>/`, split PDFs above 20 pages into bounded slices, and manage disposable visual renders (`remove` after validation by default). `scripts/queue_manager.py` runs up to five rolling slots, enforces unit/file ceilings, persists accepted slices across restarts, and retries only missing or rejected slices within the original lineage budget.
3. **Evidence reconciliation**: the parent reconciles source aliases, corrections, and duplicate sittings. For each comparable group, a topic counts the union of sittings that test its question types. Unknown comparability and unreadable sources remain explicit evidence gaps. Instructor guidance changes selection independently of historical counts.
4. **[Planning & five mandatory audits](../references/planning.md)**: `scripts/synthesis.py` persists `prerequisite-graph.json` (recursive zero-prior-knowledge chains) and `selection-rationale.json` (private reading justifications plus per-exercise **distinct learning value**, skipping unexcused repetitive drills). A fresh planner drafts, and an independent reviewer verifies all five mandatory audits — `evidence`, `foundations`, `minimality`, `coverage`, and `progression` — with concrete cited proof. Canonical **SHA-256 semantic digest** checks automatically invalidate approvals if the plan, graph, selection, synthesis, or planning profile changes (ignoring timestamps and run bookkeeping).
5. **[Publication](../references/outputs.md)**: emits one progressive two-section plan (`Essential — 80/20` and `Beyond 80/20 — Road to Excellence`) with a framed plain manual **Essential milestone** checkbox, inline missing-foundation callouts, disjoint targeted readings, inline-code Unicode math, and zero generated Unicode bidi controls; a matching 44-character plain-text mobile checklist; and a separate exam pattern report when past papers exist. On-disk checkmarks and notes are imported before replacing owned outputs, unrelated files stay untouched, and run summaries report wall time vs. summed worker time, cache hits, skipped duplicates, slice retries, escalations, and provider-reported usage (marking missing counters `unavailable`).

## Preview Checks & Opt-in Native PDF Navigation

Default outputs are 100% portable and target Zed Markdown preview with relative `#page=N` links and visible literal filenames, ranges, and locators.

- **Zed preview gate (`scripts/zed_preview.py`)**: records verdicts in `.exam-prep/planning/zed-preview.json` across `wide_pane`, `narrow_pane`, `formulas`, `arabic_latin_bidi`, `ordinary_links`, `portable_pdf_references`, `checkbox_toggle`, and `layout_spacing` (plus optional `native_pdf_navigation`, verified with the `validate` CLI subcommand). Any required `fail` blocks clean completion; `unverified` checks require explicit disclosure. Historical records using `links_and_pdf_jumps` remain preserved unchanged.
- **Opt-in Linux + Zed + Okular (`scripts/native_pdf.py`)**: Linux users may explicitly opt in (`setup`, `register`, `relink`, `unregister`, `uninstall`, `status`) to one-click jumps via the dedicated `study-plan-pdf://` scheme. Running `register` enables native links for that subject in both the user registry and `state.json` so subsequent `publish-module` calls emit them automatically (`--portable-only` overrides for one publish, and `--native-pdf` opts in per command, though clicks still fail closed until `register` authorizes the subject). It leaves `application/pdf`, pre-existing scheme handlers, and `<Module> plan mobile.txt` untouched. Windows and macOS are out of scope for v1.

## Updates and Compatibility

Source fingerprints allow link repair on rename. Changes to evidence, mastered topics, or priorities trigger targeted replanning and renewed independent review when semantic digests change. Day-to-day checking (including the manual Essential milestone) is 100% manual in Zed or mobile; upgrades and rebuilds read on-disk checkmarks and notes directly and preserve task identity via `task_id_map`.

The package version and stored schema versions evolve independently. The local archive retains legacy readers for older state, while new plans require neither schedule indexes nor mock artifacts. See [upgrading and migration](upgrading-and-uninstall.md).
