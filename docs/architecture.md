# Architecture & State Layout

This document explains how `study-plan` separates your original study materials, its durable working state, and its deterministic helper scripts.

## Directory Layout Inside a Subject Folder

When you run `$study-plan` inside a subject directory (for example `linear-algebra/`), your original files remain untouched:

```text
<your-subject-folder>/
├── lectures/                     # Your original files (never modified or renamed)
├── past-exams/                   # Your original files (never modified or renamed)
├── STUDY_PLAN.md                 # Reviewed standalone study plan
├── STUDY_CHECKLIST.md            # Desktop checklist with percent-encoded links
├── STUDY_CHECKLIST_MOBILE.txt    # 54-column phone checklist with matching IDs
└── .exam-prep/                   # Durable internal state & checkpoints
    ├── HANDOFF.md                # Compact human/agent resume summary
    ├── state.json                # Phase, gates, task IDs, model settings
    ├── student-profile.json      # Intake constraints, days, scope, held IDs, aliases
    ├── inventory.json            # SHA-256 hashes, sizes, page counts, duplicates, deltas
    ├── inventory.previous.json   # Automatic backup of prior inventory scan
    ├── tasks.json                # Single source of truth for checklist rendering
    ├── validation.json           # Machine-readable output of checklist.py
    ├── quality.md                # Semantic verification findings
    ├── courses/                  # Page-addressed course analysis by the main agent
    ├── exams/                    # Worker batch reports, findings, grading rules
    ├── planning/                 # Planner brief, draft, independent review, decisions
    ├── timers/                   # Per-attempt deadline records managed by timer.py
    └── history/                  # Timestamped backups created before checklist updates
```

## Runtime Helper Scripts

All scripts live in `scripts/` inside the installed skill folder and require only Python 3.10+ (standard library only):

1. **`scripts/inventory.py`**
   - Walks the subject directory while ignoring hidden entries, symlinks, `node_modules`, `__pycache__`, and root generated outputs (`STUDY_PLAN.md`, `STUDY_CHECKLIST.md`, `STUDY_CHECKLIST_MOBILE.txt`, `STUDY_PLAN_GEMINI.md`, `study-plan.zip`).
   - Emits normalized POSIX-style relative paths (`dir/file.pdf`) across Linux, macOS, and Windows.
   - Computes SHA-256 content hashes, detects exact duplicates, reuses cached PDF page counts by content hash, optionally calls `pdfinfo` if present, and writes `.exam-prep/inventory.json` atomically.
2. **`scripts/timer.py`**
   - Computes conservative idle and hard deadlines for delegated batches (`arm`, `progress`, `check`, `done`, `stop`) blended with prior completed runs for the same model and effort.
   - Persists attempt JSON files under `.exam-prep/timers/`.
   - Does **not** run background daemons or cancel tasks itself; the host runtime owns wakeups and cancellation.
3. **`scripts/checklist.py`**
   - `progress`: Reads checked task IDs (`[x]` / `[X]`) from both `STUDY_CHECKLIST.md` and `STUDY_CHECKLIST_MOBILE.txt`.
   - `build`: Validates `student-profile.json`, `inventory.json`, `tasks.json`, and `STUDY_PLAN.md`; refuses to silently drop previously checked IDs; backs up existing checklists to `.exam-prep/history/<UTC>/`; and atomically writes synchronized `STUDY_CHECKLIST.md` and `STUDY_CHECKLIST_MOBILE.txt`.
   - `verify`: Re-validates all constraints and asserts both rendered checklists match `tasks.json` byte-for-byte.

## Validation Rules Enforced by `checklist.py`

- Daily capacity: sum of scheduled minutes per day never exceeds the day's declared budget; `extra` tasks are tallied separately.
- Prerequisite ordering: every task listed in `needs` must already be completed or appear earlier in the checklist.
- Scope safety: every task topic must be in `topics` and not in `excluded`; diagnostics require explicit `diagnostic: true`.
- Held-question isolation: canonical question IDs (resolved through `aliases`) listed in `held` may appear **first** only in a `mock` task, and thereafter only in `correction` or `retry` tasks; every held ID must be scheduled.
- Portable Markdown & links: UTF-8 encoding, balanced inline code backticks, no raw `$`, `\`, triple emphasis, or HTML tags, and strictly local percent-encoded POSIX relative links that resolve inside the subject folder.
