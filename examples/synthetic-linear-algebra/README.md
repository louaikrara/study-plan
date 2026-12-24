# Synthetic Example: Introductory Linear Algebra

This folder contains a **100% synthetic** subject workspace demonstrating how `study-plan` indexes source files (including spaces, parentheses, and UTF-8 characters in filenames), enforces unseen mock-question isolation, and builds synchronized desktop and mobile checklists.

## Contents

- `notes/ch 1 (vectors).md` — Synthetic lecture notes on linear independence and span.
- `notes/ch 2 — matrices.md` — Synthetic lecture notes on Gaussian elimination and determinants.
- `exams/exam-2025.md` — Synthetic past exam with two questions (`ex2025-q1` for practice, `ex2025-q2` reserved as an unseen mock).
- `sample-state/student-profile.json` — Example intake profile (Strategy A, two study days `D1` and `D2`, one held question `ex2025-q2` with an alias).
- `sample-state/tasks.json` — Single source of truth used by `scripts/checklist.py`.
- `expected-outputs/` — Verified `STUDY_PLAN.md`, `STUDY_CHECKLIST.md`, and `STUDY_CHECKLIST_MOBILE.txt`.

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
