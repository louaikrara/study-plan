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
├── Linear Algebra plan.md
├── Linear Algebra plan mobile.txt
├── Linear Algebra exam patterns.md   # Only when past papers exist
└── .exam-prep/
    ├── state.json
    ├── student-profile.json
    ├── inventory.json
    ├── artifacts.json
    ├── progress.json
    ├── queue.json
    ├── checkpoints.json
    ├── planning/
    ├── synthesis/
    ├── history/
    └── archive/
```

## From intake to publication

1. [Intake](../references/intake.md) resolves the module root and file conflicts. The host discloses capabilities, validates per-role choices and obtains sharing consent. The parent owns shared state and revision-bound approvals.
2. [Delegation](../references/delegation.md) batches courses, TDs, TPs and optional exams under one cap. Workers return immutable extraction chunks. The parent validates role and coverage before crediting progress. Timeouts hold their slots until termination is confirmed.
3. The parent reconciles source aliases, corrections and duplicate sittings. For each comparable group, a topic counts the union of sittings that test its skills. Unknown comparability and unreadable sources remain visible. Guidance changes selection independently of those counts.
4. [Planning](../references/planning.md) selects readings and exercises in prerequisite order. A fresh planner drafts, an independent reviewer challenges and the parent adjudicates. Material changes require renewed review. The final check must match the active revision and policy.
5. [Publication](../references/outputs.md) uses the reviewed task sequence for both devices. The report keeps detailed evidence separate. Import progress before overwriting owned outputs. Preserve unrelated files and back up the previous state before updates.

## Updates and compatibility

Source fingerprints allow link repair on rename. Changes to evidence or priorities can trigger replanning. Verification compares the current outputs without rewriting student edits. Track completion by stable task identity, with explicit undo and separate publication revisions.

The package version and stored schema versions evolve independently. The local archive retains legacy helpers and readers for older state. New plans require neither a schedule index nor mock artifacts. See [migration](upgrading-and-uninstall.md).
