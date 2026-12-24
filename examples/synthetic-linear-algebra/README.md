# Synthetic Example: Introductory Linear Algebra (v1.2.0)

This folder contains a **100% synthetic** v1.2.0 subject workspace demonstrating how `study-plan` indexes source files (including spaces, parentheses, and UTF-8 characters in filenames), enforces unseen mock-question isolation, and builds synchronized desktop and mobile checklists with window coordinates and a schedule index.

## Contents

- `notes/ch 1 (vectors).md` — Synthetic lecture notes on linear independence and span.
- `notes/ch 2 — matrices.md` — Synthetic lecture notes on Gaussian elimination and determinants.
- `exams/exam-2025.md` — Synthetic past paper holding only Question 1 (`ex2025-q1`, used for practice).
- `exams/exam-2025-question-2.md` — Held Question 2 (`ex2025-q2`) in its own file, reserved for the Day 2 timed mock (`T04`) and its correction (`T05`); it is not linked from `STUDY_PLAN.md`.
- `sample-state/student-profile.json` — v1.2.0 intake profile with availability windows (D1/D2, 09:00–10:00 UTC), one held question `ex2025-q2` with an alias.
- `sample-state/tasks.json` — Single source of truth used by `scripts/checklist.py`, with window/start/end coordinates, recovery hints (`stuck`), and a mock pacing rule.
- `expected-outputs/` — Verified `STUDY_PLAN.md` (with schedule-index and study-window lines), `STUDY_CHECKLIST.md`, and `STUDY_CHECKLIST_MOBILE.txt`.

A frozen clean v1.1.0 copy of this subject is preserved separately under `tests/fixtures/v1.1.0-synthetic-linear-algebra/` for migration tests; do not edit that fixture.

## Try It Locally (Without Modifying This Folder)

Copy this example to a temporary directory and run the helper scripts:

```bash
TMP_DEMO="$(mktemp -d)"
cp -R examples/synthetic-linear-algebra/* "$TMP_DEMO/"
mkdir -p "$TMP_DEMO/.exam-prep"
cp "$TMP_DEMO/sample-state/student-profile.json" "$TMP_DEMO/.exam-prep/"
cp "$TMP_DEMO/sample-state/tasks.json" "$TMP_DEMO/.exam-prep/"
cp "$TMP_DEMO/expected-outputs/STUDY_PLAN.md" "$TMP_DEMO/STUDY_PLAN.md"

(cd "$TMP_DEMO" && python3 "$OLDPWD/scripts/inventory.py")
(cd "$TMP_DEMO" && python3 "$OLDPWD/scripts/checklist.py" build)
(cd "$TMP_DEMO" && python3 "$OLDPWD/scripts/checklist.py" verify)
```
