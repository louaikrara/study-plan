# Output contract

In the subject root keep the student-facing files. Save structured inputs under .exam-prep. In a new run, preserve any unrelated existing files. Before updates back up the old plan, structured inputs, reports and outputs together in a dated history directory. Never overwrite student edits without reconciling them.

## Module-named simplified outputs (#23)

For a confirmed module name (e.g. `POO`), `scripts/checklist.py publish-module --root <subject> --module "<Module>"` publishes exact root-level deliverables derived from `.exam-prep/planning/study-plan.json` and `.exam-prep/synthesis/`:

- `<Module> plan.md` — concise checklist grouped by topic, with `Revision: <n>` directly below the title, one short recurrence line immediately between each topic heading and its checkboxes (e.g. `**5/6 exams** · Method overriding 5× · Constructor order 4×`), optional work separated under `## Optional work`, exclusions noted separately, and evidence gaps disclosed.
- `<Module> plan mobile.txt` — phone-friendly plain-text copy with the exact same title, revision, topic order, task IDs, order, and completion status (`validate_module_parity`). Contains no Markdown links (`](`) and preserves intact literal brackets, spaces, and non-Latin filenames.
- `<Module> exam patterns.md` — included whenever past papers exist (rendered by `scripts/synthesis.py` `render_module_exam_patterns_md`). Reports question type, typical formulation, meaningful variants, frequency and denominator, years/sittings, priority, and linked evidence while separating historical recurrence from upcoming exam guidance. Without past papers, omit the report and disclose unavailable recurrence in the plan and mobile checklist. With only unreadable papers, publish the report explaining the evidence gap without fabricating a ratio (never `0/0`).

Links use validated relative paths with percent-encoding (spaces, `[` as `%5B`, `]` as `%5D`, `(` as `%28`, `)` as `%29`, and UTF-8 bytes for non-Latin text), replacing `[`/`]` with `(`/`)` in display labels. PDF links append `#page=<N>` fragment targets where a positive starting page is known; `scripts/markdown_lint.py` validates `#page=<N>` strictly on existing `.pdf` files. Always print visible page ranges (`p. N` / `pp. A–B`) and exercise/subpart identifiers. Missing, unsafe, or non-existent references are flagged explicitly (`Missing reference (...)`) rather than guessed or linked into `.exam-prep/`.

Publication preserves legacy progress from existing checklists and `.exam-prep/progress.json` before writing, protects originals and unrelated files, keeps internal artifacts private inside `.exam-prep/`, and retires/archives only manifest-owned obsolete outputs (`STUDY_PLAN.md`, `STUDY_CHECKLIST.md`, `STUDY_CHECKLIST_MOBILE.txt`, `STUDY_SOLUTIONS.md`, `EXAM_PATTERNS.md`, `STUDY_MOCK_*.md`, `STUDY_MARKING_*.md`, plus any superseded report on a transition to no-exam) under `.exam-prep/archive/`. Unowned files at root are never deleted.

## Plan (legacy v1.2.0)

STUDY_PLAN.md is the reviewed stand-alone plan in the student's language. Include scope, target, time and assumptions, ranked topics with evidence, prerequisites, drills with locators, gates, daily schedule, corrections, contingency, omissions and ranked extras. Keep held questions anonymous until scheduled. Use UTF-8 headings, bullets, Unicode math and relative percent-encoded file links. Validate Markdown with `scripts/markdown_lint.py`, which parses balanced fenced code blocks first (excluding them from inline-code, prose and link checks), then balanced inline code spans (preserving literal syntax such as `#include <stdio.h>`, `List<T>`, `\n` and `$HOME`), then prose linting and link validation. No HTML, raw LaTeX, raw dollar signs, backslashes or triple emphasis outside code. Reject unbalanced fence or inline-code delimiters and never execute code examples. Permit balanced fenced code in `STUDY_SOLUTIONS.md`, `STUDY_MOCK_<id>.md`, `STUDY_MARKING_<id>.md`, `EXAM_PATTERNS.md` and practical/TP sections (H2+ headings) of `STUDY_PLAN.md`; disallow fenced code in `STUDY_CHECKLIST.md`. Disallow Markdown tables in `STUDY_CHECKLIST.md`, and reject prose tables wider than 4 columns or 100 characters per line elsewhere. In prose spell out currency when necessary. Test Markdown structure and link targets. Only claim a Zed preview test if actually run.

Use an exact budget summary in the plan, one bullet per ordered day ID even when zero, then total optional minutes. The numerator is scheduled study including mocks and corrections. Denominator is net capacity after breaks and buffer. Label the last bullet as extra time in surrounding prose. In v1.2.0 plans also include per-task schedule index lines (`- T01 | D1/W1 | 0–25 | 25 min`).

- D1 | 25/30 min
- +10 min

## Checklists and mobile layouts (v1.2.0)

Both `STUDY_CHECKLIST.md` and `STUDY_CHECKLIST_MOBILE.txt` emit a visible plain-text `Revision: <n>` line directly below the title to support deterministic progress-sync and undo checks.

- **Bracketed filenames**: Do not rename originals or create alias files. For source or artifact filenames containing literal `[` or `]`, replace `[` and `]` in Markdown display labels with `(` and `)` (zero backslashes), encode the link target with `%5B` and `%5D` (standard percent-encoding), and keep intact literal brackets in plain-text mobile output. The original file resolves unchanged.
- **Phone layout (`phone_layout`)**: Supports `detailed` (default; intact source names and locators inline under each task) and `compact` (aims for 54 columns in ordinary prose without splitting identifiers or filenames, uses stable short labels like `R1`, and places the source key after the task list). Keep both phone layouts completely free of Markdown links.
- **Persistent label map (`.exam-prep/source-labels.json`)**: Allocates the next unused label on addition, preserves existing labels across renames, reordering, alphabetically earlier additions, and layout switches, and never recycles retired labels. A rendered compact checklist includes only labels actually referenced by tasks in that revision (never dumping unreferenced held sources or keys from the persistent map). Any referenced `STUDY_MARKING_<id>.md` entry is isolated in a separate post-attempt footer (`Post-attempt marking guides`) and appears only when a permitted `correction` or `retry` task in that revision references it.
- **Parity check**: `checklist.py` validates desktop-to-mobile parity after expanding compact source labels, verifying identical title, `Revision: <n>`, task IDs, order, completion states, durations, actions, `refs`, `answer_refs`, gates (`Done when`), recovery hints (`If stuck`), and mock pacing rules (`Pacing`), including Unicode and bracketed paths.

## Structured data

Example student-profile.json fragment. Extend with the actual intake. Day keys are ISO dates or D1, D2 etc in chronological order. The reserved word extra is never a day. Use canonical topic and question IDs. Include aliases across copies. Use null marks for unknowns in evidence. Keep source versions tied to inventory hashes.

```json
{"strategy":"A","days":{"D1":30},"diagnostic":false,
 "topics":["trees"],"excluded":["graphs"],"completed":[],
 "held":[],"aliases":{"photo-copy-q1":"2024-q1"}}
```

Example tasks.json. Use stable IDs that never change meaning. Labels can be localized. All text fields use single-line plain text. Default to one achievable 10–35 minute action per task, shorter when needed. Keep a timed assessment intact. Prefer exact page and subpart over generic reading. Use the PDF viewer's one-based physical pages, including cover sheets.

```json
{"title":"Tree practice","labels":{"extra":"If time remains","done":"Done when","help":"If stuck"},
 "tasks":[
  {"id":"T01","day":"D1","min":25,"kind":"practice","topics":["trees"],"needs":[],
   "action":"Trace the three traversals from memory.",
   "refs":[{"file":"TD 3.pdf","pages":[1,1],"part":"Ex 2 Q1","qid":"td3-e2-q1"}],
   "done":"All three orders match the checked solution.","stuck":"Redraw each subtree separately."},
  {"id":"T02","day":"extra","min":10,"kind":"retry","topics":["trees"],"needs":["T01"],
   "action":"Repeat with the left and right branches exchanged.","refs":[],"self_test":true,
   "done":"Explain which traversal visits the root last."}
 ]}
```

- Kinds are learn, practice, practical, review, diagnostic, mock, correction and retry. Every exercise reference needs part and qid. For a PDF include pages as [first,last]. Other sources need a filename and useful locator. Only original recall, practice or reflection with no source may use self_test. Supply needs for all actual prerequisites. Put extras last, never required for core.
- Use held only for scheduled unseen questions. For mocks and corrections give one reference per question, including qid. Use self_test only for original items with no source. A held ID first appears in a mock reference, then only in correction or retry. Do not leak its content through reading ranges, answer keys, aliases, adjacent photos, draft summaries or the plan. Check these semantically.
- inventory.py reports missing page counts if pdfinfo is absent. Verify those and authorized locked documents with a reader before supplying status indexed and pages in inventory.json. Never invent coverage. Keep original filenames intact (including literal brackets and Unicode): Markdown links use `(` and `)` display labels with `%5B`/`%5D` percent-encoded targets, and plain-text mobile output keeps intact brackets without creating alias files.

## Incremental updates, retirement, renders, handoff, and run reports

`scripts/updates.py` is the deterministic helper for `$study-plan update` (D15, D16). Run it with `--root <subject>` from anywhere valid.

```sh
python3 "$S/scripts/updates.py" classify --change scope --change layout_refresh
python3 "$S/scripts/updates.py" plan --root .
python3 "$S/scripts/updates.py" disable-solutions --root .
python3 "$S/scripts/updates.py" handoff --root . --next-action "Attempt T02."
python3 "$S/scripts/updates.py" register-render --root . --id page-001 --file page-001.png
python3 "$S/scripts/updates.py" cleanup-renders --root . --validated
python3 "$S/scripts/updates.py" report --root . --input run-report-input.json
```

- **Classification first.** Scope, priority order, held set, answer content, core membership, instructional method, core task duration, a deadline reduction that drops a core task, generating/editing solutions, and added/changed/removed sources are **material**: only affected approvals reopen, and a fresh matching planner, independent reviewer, and the selected final-check policy are required. Checkbox sync, unchanged-content renames, unchanged-duration feasible window moves, layout-only refreshes, and disabling/retiring `STUDY_SOLUTIONS.md` with its `answer_refs` are **lightweight**: deterministic and affected semantic checks only, no new draft. A lightweight change that alters coverage, exposure, feasibility, or an academic claim escalates to material. The classification and reason are recorded in `.exam-prep/update-plan.json` before the cheaper path is taken.
- **Smallest refresh.** `plan` rescans sources and refreshes only dependent spans: identical reruns validate with no new agent work, unchanged-content renames relink task references while keeping the source ID, added/changed sources list only their spans for extraction, and removed sources retire their claims. Adding the first past paper to a course-only subject transitions the evidence regime (for example `course_only` to `single_paper`/`mixed`) while preserving the course map and completed tasks byte-for-byte.
- **Retirement.** Disabling answers retires the manifest-owned `STUDY_SOLUTIONS.md` in the same transition: the previous copy is archived privately under `.exam-prep/archive/`, the student-facing file is removed, the artifact registry marks it retired, and `answer_refs` pointing at it are stripped (marking-guide refs on correction/retry tasks stay). Files the registry does not own are never deleted.
- **Handoff.** `handoff` atomically writes a compact `.exam-prep/HANDOFF.md` (subject, remaining time, approved settings, next action, gaps, active jobs, pending decisions, priorities, verified correction issues, weaknesses, exposure state by canonical ID, changes, lookup references). It never dumps raw worker reports and drops credentials, tokens, and private reasoning; long lists are truncated with a count.
- **Disposable renders.** Temporary renders register under `.exam-prep/renders/` (manifest-owned only, separate from durable evidence, restrictive permissions). Post-validation cleanup with the default `remove` retention deletes only manifest-listed copies inside that directory, leaving unrelated user files untouched; `keep` retains them for debugging. The on-disk manifest makes cleanup resumable after an interruption.
- **Run reports.** `report` writes `.exam-prep/run-report.json` plus a concise `.exam-prep/run-summary.md` distinguishing wall time from summed worker time, active processing from user wait and queue delay, with peak concurrency, retries, skipped duplicates, gaps, cache reuse, and requested vs. effective models/efforts (unknowns labeled unavailable). Token and cost counters appear only when the provider actually reported them, with units; missing fields stay unavailable and are never inferred from subscription percentages or quotas.

## Validation sequence

Run in the subject directory (or pass `--root <dir>`).

```sh
python3 "$S/scripts/checklist.py" progress
python3 "$S/scripts/checklist.py" import-progress
python3 "$S/scripts/checklist.py" undo --task T12
python3 "$S/scripts/checklist.py" build
python3 "$S/scripts/checklist.py" verify
python3 "$S/scripts/markdown_lint.py" STUDY_PLAN.md --root .
```

Before any update, merge checked IDs from either existing file with tasks.json and reported progress. On a same-schedule refresh retain rows with checked true. For replanning, archive completed rows with evidence and dates, list IDs in profile.completed, and schedule only the remainder. Do not count completed work against remaining time or treat an attempted mock as unseen. Preserve manual notes separately. The renderer refuses to drop checked IDs silently and backs up existing checklists.

Progress sync is a positive union against the last exported revision recorded in `.exam-prep/progress.json`: a blank box on a stale device never cancels a completion from the other device. `import-progress` (optionally `--md`/`--txt` for device copies) merges checkmarks into `tasks.json`, extracts inline notes from inside task blocks into the task's structured `notes` (rendered back as `Note —` lines and archived visibly in `.exam-prep/student-notes.md`), and archives completed topics (`completed_topics` plus structured `completed_records` for learn tasks) so remaining `prereq_topics` stay satisfied after replanning archives a task. Explicit undo (`undo --task <id>`, e.g. for “mark T12 incomplete and schedule another attempt”) advances `Revision: <n>`, persists `undo_revisions[<id>]`, and keeps mock exposure and attempt history permanently. Importing `[x]` from `file_rev < undo_revision` keeps the task undone, `file_rev >= undo_revision` records a fresh completion, and an unversioned file (including legacy v1.1.0 lists) with `[x]` on an undone ID is recorded as a conflict in `progress.json` requiring confirmation (`import-progress --confirm-conflicts`). `verify` is non-destructive: it validates structure and parity against `tasks.json` and reports unimported checkmarks and inline notes (`unimported_checkmarks`, `unimported_notes`) instead of failing on raw byte mismatch or stripping edits; `build` archives any still-unimported notes visibly before replacement. Migrating a v1.1.0 subject with `python3 "$S/scripts/progress.py" migrate` backs up prior state first, never executes old scratch scripts, preserves checked IDs, source hashes, exposure, aliases and choices, detaches legacy generated deliverables from source inventory into the artifact registry, flags legacy sequential `needs` without inferring prerequisites, and records `validation_mode: v1.1.0` with unverified intervals disclosed until the first schedule rebuild supplies a full v1.2.0 window index.

Resolve validation.json failures and rerun. The script checks declared constraints and matching files. Independently verify the constraints themselves against evidence. Check complete inventory coverage, real page and exercise content, implicit dependencies and exclusions, repeated or leaked questions, mark sums, level and strategy, language, realistic estimates, budget including breaks, held mock start times and exam cutoff. Inspect the actual phone text and Markdown including non-ASCII names. On inconsistent evidence, complicated revisions or unresolved risks, use the preselected extra checker with a fresh context, final files, profile, evidence and validation result. Request only concrete defects with locations and fixes. Save its report and your decisions. Rerun checks after edits. Write semantic findings separately to .exam-prep/quality.md. Report unresolved gaps explicitly.
