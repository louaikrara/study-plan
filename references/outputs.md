# Output contract

In the subject root keep the student-facing files. Save structured inputs under .exam-prep. In a new run, preserve any unrelated existing files. Before updates back up the old plan, structured inputs, reports and outputs together in a dated history directory. Never overwrite student edits without reconciling them.

## Module-named simplified outputs (#23)

For a confirmed module name (e.g. `POO`), `scripts/checklist.py publish-module --root <subject> --module "<Module>"` publishes exact root-level deliverables derived from `.exam-prep/planning/study-plan.json` and `.exam-prep/synthesis/`:

- `<Module> plan.md` — concise progressive two-section checklist with `Revision: <n>` directly below the title, `## Essential — 80/20` followed by a framed plain manual Essential milestone checkbox between `---` rules (no task ID, no script-computed counter) and `## Beyond 80/20 — Road to Excellence` (localized: `Essentiel — 80/20` / `Au-delà du 80/20 — Vers l'excellence`; `الأساسي — 80/20` / `ما بعد 80/20 — نحو التميز`). Topics are numbered continuously (`1..N`), harder variations and extra exercises for Section 1 topics sit under numbered Section 2 headings reusing exact original titles without repeating Section 1 prerequisites, and an empty Section 2 keeps the milestone and heading with a localized one-line disclosure. Place one short recurrence line between each topic heading and its checkboxes (e.g. `**5/6 exams** · Method overriding 5× · Constructor order 4×`; in Arabic start with the Arabic label and parenthesize counts, e.g. `**التكرار: 5/6 امتحانات** · Insertion ABR (4×) · Parcours infixe (3×)`, keeping Arabic rows concise for Zed 1.34.0). Render disjoint targeted `read` tasks with verbatim section/passage/worked-example labels (and verbatim exercise/subpart/topic labels on `td_tp` and `exam_practice` rows), never leaking private `needed_by_task_ids` or `without_it` justifications. Place compact bold inline missing-foundation callouts (`Missing foundation:`, `Base manquante :`, `أساس مفقود:`) immediately above dependent tasks in addition to the bottom `Evidence gaps` section (ignored as student notes by the progress parser). Use Unicode math (`²`, `×`, `−`, `≤`) and inline code spans only (zero raw `$`, `\`, or HTML outside code).
- `<Module> plan mobile.txt` — phone-width wrapped (~44 chars) plain-text copy wrapping headings, recurrence lines, prose, callouts, gaps, and the framed manual Essential milestone cleanly, with source filenames and page/exercise locators on indented continuation lines at about 44 characters. Split long paths after directory separators and keep each filename intact even when the filename alone exceeds that width. Must match the desktop title, revision, section headings, topic order, milestone framing/state, callouts, verbatim labels, task IDs, order, and completion status (`validate_module_parity`). Contains no Markdown links (`](`) and preserves intact literal brackets, spaces, and non-Latin filenames.
- `<Module> exam patterns.md` — included whenever past papers exist (rendered by `scripts/synthesis.py` `render_module_exam_patterns_md`). Reports question type, typical formulation, meaningful variants, frequency and denominator, years/sittings, priority, and linked evidence while separating historical recurrence from upcoming exam guidance. Without past papers, omit the report and disclose unavailable recurrence in the plan and mobile checklist. With only unreadable papers, publish the report explaining the evidence gap without fabricating a ratio (never `0/0`).

Preserve verbatim original course, chapter, section, topic, exercise, and passage titles across headings, tasks, and links in standalone Arabic, English, or French outputs. Links use validated relative paths with percent-encoding (spaces, `[` as `%5B`, `]` as `%5D`, `(` as `%28`, `)` as `%29`, and UTF-8 bytes for non-Latin text), replacing `[`/`]` with `(`/`)` solely in display labels (literal brackets stay in headings and mobile text). PDF links append `#page=<N>` fragment targets where a positive starting page is known; `scripts/markdown_lint.py` validates `#page=<N>` strictly on existing `.pdf` files and rejects generated Unicode bidi controls (`RLM`, `LRM`, `LRI`, `RLI`, `FSI`, `PDI`) so readers use native text direction. Always print visible page ranges (`p. N` / `pp. A–B`) and exercise/subpart identifiers. Missing, unsafe, or non-existent references are flagged explicitly (`Missing reference (...)`) rather than guessed or linked into `.exam-prep/`.

Publication reads current on-disk `[x]` checkmarks and inline notes directly before writing, protects originals and unrelated files, keeps internal artifacts private inside `.exam-prep/`, and retires/archives only manifest-owned obsolete outputs (`STUDY_PLAN.md`, `STUDY_CHECKLIST.md`, `STUDY_CHECKLIST_MOBILE.txt`, `STUDY_SOLUTIONS.md`, `EXAM_PATTERNS.md`, `STUDY_MOCK_*.md`, `STUDY_MARKING_*.md`, plus any superseded report on a transition to no-exam) under `.exam-prep/archive/`. Unowned files at root are never deleted.

## Publication and validation

Keep the confirmed module name, standalone output language, `mastered_topics`, and exam guidance in `.exam-prep/student-profile.json`. Save the adjudicated study plan separately from the planner draft. Render the candidate with `render_module_outputs` using the effective standalone language, revision and imported on-disk progress. Check each reading, exercise, subpart and prerequisite against the original material. Check exclusions and guidance separately from historical counts. Inspect both device formats, including non-Latin filenames and native right-to-left rendering.

For interactive runs, wait for approval of the adjudicated plan before building checklists and approval of the checklists before publication. Follow [planning](planning.md) for final checks, findings and retries. Preserve the last good files on any blocked gate or failed check.

```sh
python3 "$S/scripts/checklist.py" publish-module --root "$ROOT" --module "$MODULE"
python3 "$S/scripts/checklist.py" verify --root "$ROOT" --module "$MODULE"
python3 "$S/scripts/markdown_lint.py" "$ROOT/$MODULE plan.md" --root "$ROOT"
python3 "$S/scripts/zed_preview.py" gate --root "$ROOT"
```

Record live Zed Markdown preview verification in `.exam-prep/planning/zed-preview.json` via `scripts/zed_preview.py record` (capturing `zed_version`, `platform`, `editor_limitations`, and `pass`/`fail`/`unverified` verdicts for `wide_pane`, `narrow_pane`, `formulas`, `arabic_latin_bidi`, `links_and_pdf_jumps`, `checkbox_toggle`, and `layout_spacing`, plus `validate`). Log known editor quirks such as Zed 1.34.0's reversed multi-line RTL wrapping limitation. Any `fail` verdict blocks clean completion until fixed and rechecked; `unverified` (when Zed is unavailable) permits completion only with explicit disclosure.

Verification renders the exported revision in memory and compares every expected file, including the exam pattern report when applicable. It leaves student edits intact. Resolve differences before claiming success. On delivery, link each output and identify the first actionable task, evidence gaps and unresolved limitations (including any unverified Zed preview checks).

## Progress and updates

Day-to-day checking and unchecking (including the manual Essential milestone checkbox) is 100% manual directly in Zed or mobile, with no active sync engine and no script-computed milestone counter. Read the handoff and state before resuming. The commands below are for inspection and upgrade reconciliation before replanning or replacing owned files; for separate device copies pass `--md` and `--txt` to `import-progress`.

```sh
python3 "$S/scripts/checklist.py" progress --root "$ROOT"
python3 "$S/scripts/checklist.py" import-progress --root "$ROOT"
python3 "$S/scripts/updates.py" plan --root "$ROOT"
```

On upgrade or rebuild, read current on-disk `[x]` checkmarks and inline notes directly (taking the union across desktop and mobile when both exist) without letting stale `progress.json` or `undo_revisions` re-check a task the student unchecked on disk.

- Reuse settled intake answers and unchanged evidence. An unchanged run needs no fresh agents. If verification detects drift, reconcile it before reporting completion.
- Relink unchanged content after renames. Re-extract only affected sources and retire obsolete evidence. Preserve task identities and completed work. When a first exam arrives, retain the course map and resolve newly applicable exam settings.
- Reopen affected approvals for changes to guidance, `mastered_topics`, scope, priorities or sources. Repeat planning, independent review and the selected final checks for material changes.
- For legacy `v1.1.0`–`v2.0.0` subjects, back up state, ignore retired saved `strategy` settings, re-split legacy Excellence plans via `task_id_map`, silently resolve saved `"custom"` language profiles to their base prose language with disclosure, and strip legacy Unicode bidi controls on read inside `scripts/progress.py` (use `scripts/progress.py migrate` for `v1.1.0`). Preserve prior choices, checkmarks, notes, aliases and exposure history. Never execute old scratch scripts.
- Update `.exam-prep/HANDOFF.md` with `scripts/updates.py handoff`. Include the next action, pending decisions and evidence gaps. Use `register-render` and `cleanup-renders` for disposable renders and `report` for elapsed time and provider-reported usage.
