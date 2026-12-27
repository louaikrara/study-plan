# Output contract

In the subject root keep the student-facing files. Save structured inputs under .exam-prep. In a new run, preserve any unrelated existing files. Before updates back up the old plan, structured inputs, reports and outputs together in a dated history directory. Never overwrite student edits without reconciling them.

## Module-named simplified outputs (#23)

For a confirmed module name (e.g. `POO`), `scripts/checklist.py publish-module --root <subject> --module "<Module>"` publishes exact root-level deliverables derived from `.exam-prep/planning/study-plan.json` and `.exam-prep/synthesis/`:

- `<Module> plan.md` — concise checklist grouped by topic, with `Revision: <n>` directly below the title, one short recurrence line immediately between each topic heading and its checkboxes (e.g. `**5/6 exams** · Method overriding 5× · Constructor order 4×`), optional work separated under `## Optional work`, exclusions noted separately, and evidence gaps disclosed.
- `<Module> plan mobile.txt` — phone-friendly plain-text copy with the exact same title, revision, topic order, task IDs, order, and completion status (`validate_module_parity`). Contains no Markdown links (`](`) and preserves intact literal brackets, spaces, and non-Latin filenames.
- `<Module> exam patterns.md` — included whenever past papers exist (rendered by `scripts/synthesis.py` `render_module_exam_patterns_md`). Reports question type, typical formulation, meaningful variants, frequency and denominator, years/sittings, priority, and linked evidence while separating historical recurrence from upcoming exam guidance. Without past papers, omit the report and disclose unavailable recurrence in the plan and mobile checklist. With only unreadable papers, publish the report explaining the evidence gap without fabricating a ratio (never `0/0`).

Links use validated relative paths with percent-encoding (spaces, `[` as `%5B`, `]` as `%5D`, `(` as `%28`, `)` as `%29`, and UTF-8 bytes for non-Latin text), replacing `[`/`]` with `(`/`)` in display labels. PDF links append `#page=<N>` fragment targets where a positive starting page is known; `scripts/markdown_lint.py` validates `#page=<N>` strictly on existing `.pdf` files. Always print visible page ranges (`p. N` / `pp. A–B`) and exercise/subpart identifiers. Missing, unsafe, or non-existent references are flagged explicitly (`Missing reference (...)`) rather than guessed or linked into `.exam-prep/`.

Publication preserves legacy progress from existing checklists and `.exam-prep/progress.json` before writing, protects originals and unrelated files, keeps internal artifacts private inside `.exam-prep/`, and retires/archives only manifest-owned obsolete outputs (`STUDY_PLAN.md`, `STUDY_CHECKLIST.md`, `STUDY_CHECKLIST_MOBILE.txt`, `STUDY_SOLUTIONS.md`, `EXAM_PATTERNS.md`, `STUDY_MOCK_*.md`, `STUDY_MARKING_*.md`, plus any superseded report on a transition to no-exam) under `.exam-prep/archive/`. Unowned files at root are never deleted.

## Publication and validation

Keep the confirmed module name, language, mixing instructions and exam guidance in `.exam-prep/student-profile.json`. Save the adjudicated study plan separately from the planner draft. Render the candidate with `render_module_outputs` using the effective language, revision and imported progress. Check each reading, exercise, subpart and prerequisite against the original material. Check exclusions and guidance separately from historical counts. Inspect both device formats, including non-Latin filenames and right-to-left text. Disclose any preview checks you could not run.

For interactive runs, wait for approval of the adjudicated plan before building checklists and approval of the checklists before publication. Follow [planning](planning.md) for final checks, findings and retries. Preserve the last good files on any blocked gate or failed check.

```sh
python3 "$S/scripts/checklist.py" publish-module --root "$ROOT" --module "$MODULE"
python3 "$S/scripts/checklist.py" verify --root "$ROOT" --module "$MODULE"
```

Verification renders the exported revision in memory and compares every expected file, including the exam pattern report when applicable. It leaves student edits intact. Resolve differences before claiming success. On delivery, link each output and identify the first actionable task, evidence gaps and unresolved limitations.

## Progress and updates

Read the handoff and state before resuming. Import any device edits before replanning or replacing files. For separate device copies pass `--md` and `--txt` to the import command.

```sh
python3 "$S/scripts/checklist.py" progress --root "$ROOT"
python3 "$S/scripts/checklist.py" import-progress --root "$ROOT"
python3 "$S/scripts/updates.py" plan --root "$ROOT"
```

Combine positive checkmarks and preserve notes. Blank boxes on a stale device cannot undo completed work. Only on explicit request use `python3 "$S/scripts/checklist.py" undo --root "$ROOT" --task T12` with the requested ID. An older checkmark cannot reverse an undo. Confirm unversioned conflicts before using `--confirm-conflicts`. Republish and verify after synchronizing progress.

- Reuse settled intake answers and unchanged evidence. An unchanged run needs no fresh agents. If verification detects drift, reconcile it before reporting completion.
- Relink unchanged content after renames. Re-extract only affected sources and retire obsolete evidence. Preserve task identities and completed work. When a first exam arrives, retain the course map and resolve newly applicable exam settings.
- Reopen affected approvals for changes to guidance, strategy, scope, priorities or sources. Repeat planning, independent review and the selected final checks for material changes.
- For legacy subjects, back up state and use `scripts/progress.py migrate` for v1.1.0 before replacing owned outputs. Preserve prior choices, checkmarks, notes, aliases and exposure history. Never execute old scratch scripts.
- Update `.exam-prep/HANDOFF.md` with `scripts/updates.py handoff`. Include the next action, pending decisions and evidence gaps. Use `register-render` and `cleanup-renders` for disposable renders and `report` for elapsed time and provider-reported usage.
