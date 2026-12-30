# Output contract

Follow [`../SKILL.md`](../SKILL.md#core-rules) for root layout, `.exam-prep/` privacy, and preserving originals and unrelated files. Before updates, back up the old plan, structured inputs, reports, and outputs together in a dated history directory; reconcile student edits before writing.

## Module outputs

For a confirmed module name (e.g., `POO`), `python3 "$S/scripts/checklist.py" publish-module --root "$ROOT" --module "<Module>"` publishes root-level deliverables derived from `.exam-prep/planning/study-plan.json` and `.exam-prep/synthesis/`.

### Desktop checklist

`<Module> plan.md`:

- Place `Revision: <n>` directly below the title.
- Emit localized progressive headings (`## Essential — 80/20` / `## Beyond 80/20 — Road to Excellence`; `Essentiel — 80/20` / `Au-delà du 80/20 — Vers l'excellence`; `الأساسي — 80/20` / `ما بعد 80/20 — نحو التميز`) separated by a framed plain manual **Essential milestone** checkbox between `---` rules (no task ID, no script-computed counter).
- Number topics continuously (`1..N`). Place harder variations and extra exercises for Section 1 topics under numbered Section 2 headings reusing exact original titles without repeating Section 1 prerequisites. Keep the milestone and Section 2 heading with a localized one-line disclosure when Section 2 is empty.
- Place one short recurrence line between each topic heading and its checkboxes (e.g., `**5/6 exams** · Method overriding 5× · Constructor order 4×`; in Arabic lead with the Arabic label and parenthesize counts, e.g., `**التكرار: 5/6 امتحانات** · Insertion ABR (4×) · Parcours infixe (3×)`, keeping Arabic rows concise for Zed 1.34.0).
- Render disjoint targeted `read` tasks with verbatim section/passage/worked-example labels, and `td_tp` / `exam_practice` rows with verbatim exercise/subpart/question type labels (omitting only redundant enclosing topic repetitions). Keep private `needed_by_task_ids` and `without_it` justifications out of student-facing outputs.
- Consolidate duplicate student-facing missing-TD/TP gap summaries while keeping separate private bridge and practice records.
- Place compact bold inline missing-foundation callouts (`Missing foundation:`, `Base manquante :`, `أساس مفقود:`) immediately above dependent tasks in addition to the bottom `Evidence gaps` section (ignored as student notes by the progress parser).
- Emit Unicode math (`²`, `×`, `−`, `≤`) in inline code spans only, with zero generated raw `$`, `\`, or HTML outside code.

### Mobile checklist

`<Module> plan mobile.txt`:

- Phone-width grouped 44-character Variant B plain-text copy: flush-left checkboxes, blank lines between tasks, `=` / `-` divider rules capped at 28 characters, concise two-line manual Essential milestone, and combined `  <filename> · <pages>` lines at `<= 44` chars (splitting onto separate indented lines at `>= 45`).
- Split long paths after directory separators and keep each filename intact without truncation or lost brackets.
- Strip only known generated formula backtick delimiters: place substantial expressions on 4-space-indented dedicated lines, keep short expressions with their lead-ins, break longer formulas at mathematical boundaries, and preserve literal student backticks and ambiguous text verbatim.
- Match the desktop title, revision, section headings, topic order, milestone framing/state, callouts, verbatim labels, task IDs, order, and completion status (`validate_module_parity`).
- Emit zero Markdown links (`](`) and preserve intact literal brackets, spaces, and non-Latin filenames.

### Exam pattern report

`<Module> exam patterns.md` (rendered by `scripts/synthesis.py` `render_module_exam_patterns_md`):

- **Past papers exist:** Report question type, typical formulation, meaningful variants, frequency and denominator, years/sittings, priority, and linked evidence using evidence-backed topic titles, sitting descriptions, and variant labels (no internal keys or placeholder IDs), keeping historical recurrence separate from upcoming exam guidance.
- **No past papers:** Omit the report and disclose unavailable recurrence in both the plan and mobile checklist.
- **Unreadable papers only:** Publish the report explaining the evidence gap without fabricating a ratio (never `0/0`).

### Titles, links, encoding, and bidi

- Preserve verbatim original course, chapter, section, topic, exercise, and passage titles across headings, tasks, and links in standalone Arabic, English, or French outputs.
- Emit validated relative percent-encoded links (spaces, `[` as `%5B`, `]` as `%5D`, `(` as `%28`, `)` as `%29`, UTF-8 bytes for non-Latin text). Keep the literal filename with extension, exact page range (`p. N` / `pp. A–B`), and passage/question locator visible in both plan and report (replacing `[`/`]` with `(`/`)` inside Markdown link display labels only when the literal filename remains visible; keep literal brackets in headings and mobile text; no custom handlers or absolute paths required).
- Append first-page `#page=<N>` fragments to PDF links when a positive starting page is known; `scripts/markdown_lint.py` validates `#page=<N>` strictly on existing `.pdf` files.
- Keep readers using native text direction; `scripts/markdown_lint.py` rejects generated Unicode bidi controls (`RLM`, `LRM`, `LRI`, `RLI`, `FSI`, `PDI`).
- Flag missing, unsafe, or non-existent references explicitly as `Missing reference (...)` rather than guessing or linking into `.exam-prep/`.

### File ownership and retirement

Before writing, read current on-disk `[x]` checkmarks and inline notes directly (union rule under [Progress, legacy migration, and updates](#progress-legacy-migration-and-updates)). Retire and privately archive only manifest-owned obsolete outputs (`STUDY_PLAN.md`, `STUDY_CHECKLIST.md`, `STUDY_CHECKLIST_MOBILE.txt`, `STUDY_SOLUTIONS.md`, `EXAM_PATTERNS.md`, `STUDY_MOCK_*.md`, `STUDY_MARKING_*.md`, plus any superseded report on a transition to no-exam) under `.exam-prep/archive/`, leaving unowned root files intact.

## Publication and verification

- Store the confirmed module name, standalone output language, `mastered_topics`, and exam guidance in `.exam-prep/student-profile.json`. Save the adjudicated study plan separately from the planner draft.
- Render the candidate with `render_module_outputs` using the effective standalone language, revision, and imported on-disk progress. Verify every reading, exercise, subpart, and prerequisite against original material, exclusions/guidance separate from historical counts, and both device formats (including non-Latin filenames and native right-to-left rendering).
- Enforce the five-audit pass and reviewed **semantic digest** gate in [`planning.md`](planning.md#blocking-audits-and-semantic-digests), and follow [`planning.md`](planning.md#revision-bound-approvals-and-final-checks) for interactive gates, final checks, findings, and retries; preserve last good outputs on any drift, blocked gate, or failed check. Keep historical v2.0.0 records readable and apply current gates to fresh runs.

```sh
python3 "$S/scripts/checklist.py" publish-module --root "$ROOT" --module "$MODULE"
python3 "$S/scripts/checklist.py" verify --root "$ROOT" --module "$MODULE"
python3 "$S/scripts/markdown_lint.py" "$ROOT/$MODULE plan.md" --root "$ROOT"
python3 "$S/scripts/zed_preview.py" gate --root "$ROOT"
```

### Optional Linux + Zed + Okular native PDF navigation

Without opt-in, `publish-module` emits portable links and requires no desktop setup. Registration enables native links on later publishes at the registered root; pass `--portable-only` to override for one publish. v1 supports **Linux + Zed + Okular only** (Windows and macOS are out of scope) via a dedicated `study-plan-pdf://` scheme (`x-scheme-handler/study-plan-pdf`), leaving `application/pdf` and pre-existing handlers untouched:

```sh
python3 "$S/scripts/native_pdf.py" status
python3 "$S/scripts/native_pdf.py" setup
python3 "$S/scripts/native_pdf.py" register --root "$ROOT"
python3 "$S/scripts/checklist.py" publish-module --root "$ROOT" --module "$MODULE" --native-pdf
python3 "$S/scripts/markdown_lint.py" "$ROOT/$MODULE plan.md" --root "$ROOT" --allow-native-pdf-links
```

- **Strict opt-in and reversible removal:** Never run `native_pdf.py setup` automatically during skill installation or publishing. `setup` requires `okular` and `pdfinfo`, refuses foreign scheme bindings or unmanaged target files, and installs only managed per-user files (`~/.local/bin/study-plan-pdf-open`, `~/.local/share/applications/study-plan-pdf.desktop`, and `x-scheme-handler/study-plan-pdf` in `~/.config/mimeapps.list`). `unregister --root "$ROOT"` revokes one subject; `uninstall` removes all managed files, our scheme entry, and `~/.config/study-plan/native-pdf.json` cleanly.
- **Portable primary contract and security:** Keep the standard relative `#page=N` link and visible literal filename/range/locator primary, appending a localized inline Okular action only for validated paged `.pdf` targets (never in `<Module> plan mobile.txt` and never for non-PDF or pageless links). At click time, `native_pdf.py open` enforces single-argument invocation, strict URI validation, user-owned non-symlink registry/root/state/inventory checks, symlink rejection along every path segment, `pdfinfo` page-bound checks, and direct `argv` execution of `okular --page <N> <canonical_pdf>` (failing closed without `xdg-open` fallback if Okular or `pdfinfo` is absent).
- **Relocating a subject folder:** Portable relative links keep working immediately; native links fail safely on the stale registry path until the student runs `python3 "$S/scripts/native_pdf.py" relink --root "<new-path>"`, which restores existing Markdown native links with zero Markdown edits.

### Live Zed preview gate

Record live Zed Markdown preview checks in `.exam-prep/planning/zed-preview.json` via `scripts/zed_preview.py record` (capturing `zed_version`, `platform`, `editor_limitations`, `pass`/`fail`/`unverified` verdicts for required checks `wide_pane`, `narrow_pane`, `formulas`, `arabic_latin_bidi`, `ordinary_links`, `portable_pdf_references`, `checkbox_toggle`, and `layout_spacing`, plus optional `native_pdf_navigation`). Verify schema with `python3 "$S/scripts/zed_preview.py" validate --root "$ROOT"`.

- Preserve historical records using the retired `links_and_pdf_jumps` check unchanged as blocking on failure; never migrate a historical failure to `pass` or `unverified`.
- Log known editor quirks (such as Zed 1.34.0's reversed multi-line RTL wrapping limitation and binary-tab PDF behavior).
- Any required `fail` verdict blocks clean completion (taking precedence over `unverified`) until fixed and rechecked. `unverified` checks and optional `native_pdf_navigation` failures permit completion only with explicit disclosure.

## Progress, legacy migration, and updates

Day-to-day checking and unchecking (including the manual Essential milestone checkbox) is 100% manual directly in Zed or mobile, with zero sync engine and zero script-computed milestone counter. Read handoff and state before resuming. Use the commands below for inspection and upgrade reconciliation before replanning or replacing owned files; pass `--md` and `--txt` to `import-progress` for separate device copies:

```sh
python3 "$S/scripts/checklist.py" progress --root "$ROOT"
python3 "$S/scripts/checklist.py" import-progress --root "$ROOT"
python3 "$S/scripts/updates.py" plan --root "$ROOT"
```

- **On-disk progress union:** On upgrade or rebuild, read current on-disk `[x]` checkmarks and inline notes directly (union across desktop and mobile when both exist) so stale `progress.json` or `undo_revisions` never re-checks a task unchecked on disk; never duplicate generated notes or parse continuations as notes.
- **Incremental updates:** Reuse settled intake answers and unchanged verified evidence slices; re-audit affected topics, dependent study tasks, and checks; skip fresh agents on unchanged runs; reconcile verification drift before reporting completion. Relink unchanged content after renames, re-extract only affected sources, retire obsolete evidence, and preserve task identities and completed work. When a first exam arrives, retain the course map and resolve newly applicable exam settings. Reopen affected approvals and rerun planning, independent review, and selected final checks for material changes to guidance, `mastered_topics`, scope, priorities, or sources.
- **Legacy `v1.1.0`–`v2.0.0` migration:** Back up state, apply the retired-`strategy` and saved `"custom"` language migration rules in [`intake.md`](intake.md#preferences-exam-guidance-and-resume-migration), re-split legacy Excellence plans via `task_id_map`, and strip legacy Unicode bidi controls on read inside `scripts/progress.py` (use `scripts/progress.py migrate` for `v1.1.0`). Preserve prior choices, checkmarks, notes, aliases, and exposure history; leave old scratch scripts unexecuted.
- **Handoff, renders, and telemetry:** Update `.exam-prep/HANDOFF.md` with `scripts/updates.py handoff` (next action, pending decisions, evidence gaps). Manage disposable renders with `register-render` and `cleanup-renders`, and log telemetry with `report` (wall time vs. summed worker time, cache hits, skipped duplicates, slice retries, escalations, and only provider-reported input/output/cached tokens and cost — marking missing values `unavailable` and identifying partial totals explicitly).

**Done when:** in-memory verification renders the exported revision and matches every expected file (including the exam pattern report when applicable) while leaving student edits intact; `checklist.py verify`, `markdown_lint.py` (with `--allow-native-pdf-links` when opt-in native links are active), and (in interactive mode) the `checklists` gate pass; `zed_preview.py gate` returns `ok=True` (`pass` or `pass_with_disclosure`); and delivery links each output plus the first actionable task, evidence gaps, and disclosed limitations (including unverified Zed preview checks).
