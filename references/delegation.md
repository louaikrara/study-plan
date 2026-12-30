# Delegation and recovery

Follow [`../SKILL.md`](../SKILL.md#core-rules) for `--root`, Python 3.10+ stdlib helpers, privacy, and untrusted-evidence boundaries.

## Inventory and assignments

- Index non-hidden regular files while skipping symlinks, generated root outputs, and dependency folders; check explicitly supplied hidden or linked sources separately.
- Scope reading to relevant course and exam materials.
- For locked files, accept only a supplied credential via secure input; keep credentials out of briefs, logs, shell arguments, and generated files. Make approved private page extracts for workers where possible and delete temporary sensitive extracts after use. Record inaccessible sources and continue.
- Write `.exam-prep/exams/assignments.json` with path, content hash, page span, predicted assessment ID, owner, units, attempt, and status. Group statements, continuation photos, and solutions; share one report for exact duplicates; compare near duplicates by year, question text, numbers, and diagrams before counting; track question aliases across differently cropped scans; keep uncertain matches separate and flagged.

## Document preparation

Run `python3 "$S/scripts/doc_prep.py" prepare --root "$ROOT"` after inventory. Detect optional Poppler tools (including `pdfinfo`) and installed PDF libraries, check searchable, scanned/handwritten, and diagram-heavy classifications (using `--overrides` for corrections), disclose missing tools, and fall back to host-native reading where possible.

- Extract text once per SHA-256 with explicit page boundaries under `.exam-prep/prep/<sha256>/`; analyze duplicate content once and retain aliases.
- Split PDFs above 20 pages by default (`doc_prep.py prepare --split-threshold <N>`).
- Use small page renders for triage and higher-resolution crops for ambiguous detail; record unreadable pages, formulas, and diagrams as evidence gaps rather than discarding them silently.
- Supply workers only their assigned ranges via `doc_prep.py read-cache` plus relevant scan or diagram renders alongside text. Preserve originals and text caches (disposable render retention follows [`../SKILL.md`](../SKILL.md#core-rules)).
- Then run `python3 "$S/scripts/queue_manager.py" plan --prep-manifest "$ROOT/.exam-prep/prep/manifest.json" --root "$ROOT"` with approved assignments and limits (add `--no-exams` for course-only runs).

## Batch sizing and workload estimation

- **Unit weights:** `1.0` per text page, `2.0` per ordinary scan or photo, `3.0` per dense or handwritten page, and `+0.5` per correction page.
- **Shared context:** Count once per unique context ID and reference by ID on later batches rather than resending unrelated pages.
- **Initial targets:** 3–5 ordinary photographed files, 2–3 dense handwritten pages (including corrections), 6–10 ordinary text PDF pages (up to 8 correction pages), or 4–6 ordinary scan pages (3–4 correction pages).
- **Hard ceilings (override page-count targets):** Keep every batch `<= 12.0` units and `<= 5` files (aim for 6–12 units, allowing smaller tails). Example: five dense correction pages cost 17.5 units and split into 3 pages (10.5) and 2 pages (7.0).
- Reject over-limit batches unless they carry an explicit `indivisible_exception` with non-empty `reason`, `coverage_boundary`, and `checkpoint_plan`.
- Group strongly matching statements and corrections before dispatch, split large compilations at coherent assessment or exercise boundaries, and leave tiny archives intact instead of splitting merely to occupy five slots.
- Sample uncertain scans early, prioritize relevant recent papers and long eligible batches to avoid slow tails, use aging to keep older papers from starving, and retain `original_units` alongside measured elapsed time for tuning.

## Rolling five-slot dispatch

Use `scripts/queue_manager.py` with durable queue state at `.exam-prep/queue.json`. **The parent is the sole writer** of `.exam-prep/queue.json`, `.exam-prep/checkpoints.json`, and `.exam-prep/timers/<attempt_id>.json`. Keep routine batching and dispatch inside `scripts/queue_manager.py` (no generated subject-specific orchestration scripts), keeping student-provided TP code registered in `.exam-prep/inventory.json` distinct from runner-created helper scripts.

- **Roles:** Pass each applicable reader's `resolved` entry from intake's `resolved_roles` to the queue (`course_reader` for courses, `td_tp_reader` for TDs/TPs, `exam_reader` for exams/corrections, `difficult_scan` for visual escalation). Hold reviewer and final checker assignments for later stages. Keep material and exam roles in separate batches, and exclude the retired `solution_specialist` role.
- **No-exam runs (`has_exams=False`):** Skip exam and correction batches and their timers while keeping `course_reader`, `td_tp_reader`, and `difficult_scan` (for visual course/TD/TP slices) active using their configured `provider`, `model_id`, and `effort`. Without vision, record evidence gaps.
- **Global cap:** Enforce `min(5, student_limit, host_capacity, resource_limit)` across readers and retries. The parent occupies zero child slots, and workers spawn zero further agents. Count `claimed`, `starting`, `running`, `active`, `cancellation_pending`, and `timed_out_unconfirmed` attempts against the cap until host termination is confirmed.
- **Atomic claims:** Before launching, claim the next eligible batch atomically with a unique per-attempt `idempotency_key` and persist `.exam-prep/queue.json`. Reconcile crashes between claim and launch against the host while keeping spent `idempotency_key` values retired.
- **Terminal-event refill:** On each per-child terminal event, validate the return, record coverage, queue expensive semantic reconciliation separately (so it never holds a reader slot), release the slot exactly once, and immediately dispatch the next eligible batch within the same event-handling cycle. On simultaneous completions, refill all freed slots once. Ignore duplicate, replayed, and delayed returns without double-releasing or overwriting accepted evidence.
- **Dispatch gates:** Pause dispatch while required approvals are pending, data-sharing grants are missing, provider quota is exhausted, or spending/runtime ceilings are reached. Record explicit `idle_reasons` whenever eligible work waits behind idle slots, and persist accepted outcomes and pending spans durably.
- **Integrity check:** Run `python3 "$S/scripts/queue_manager.py" check-integrity --root "$ROOT"` (`check_run_integrity`) to reject undocumented over-limit batches, retired `solution_specialist` batches, and generated orchestration scripts.

### Group-only and zero-slot hosts

- **`group_only` hosts** (results delivered only per whole group): disclose the limitation before dispatch, form small matched-duration groups within the global cap, refill only at the first available group return, and report `execution_mode: "group_only"` with `per_worker_refill_claimed: false`.
- **Zero-slot hosts (`effective_cap == 0`):** Keep delegation disabled, fail visibly, record `idle_reasons` with `zero_slot_manual_fallback`, and offer the guided manual route.

### Provider routing

On T3, pass explicit provider, model, and supported effort options to `delegate_task` for user-selected settings, preserve `taskId`, and follow its returned `next`. Match host rules for inherited planner settings and prefer fresh contexts sharing the subject folder so each child reads only its small brief. On other hosts, use their supported subagent mechanism. Label provider default effort explicitly. If the host cannot spawn a required role, complete independent work and report the blocker without inventing a successful call.

## Worker brief and chunk schema

Dispatch each worker in a fresh context with only approved scope, relevant instructor conventions, assigned paths and pages, return path, checkpoint instructions, deadline, and the brief below (no full conversation, no child spawning).

> Analyze every assigned page as evidence. Save under .exam-prep/exams/batches/<attempt_id>/chunks/, one immutable JSON per completed chunk plus report.json with coverage, gaps and evidence. Course readers extract `topics` (with prerequisites, source locators, page/section spans, required methods, worked/unsolved examples, exclusions and uncertainty). TD/TP readers extract `exercises` and `tps` (with topic references, methods, deliverables, source locators, spans and uncertainty). Difficult scan readers follow the underlying source schema. Exam readers extract `questions` with assessment ID, date, type, professor if known, statement and correction paths, page or photo, question and subpart, explicit marks or null, topic, skill tested, required technique, constraints, rubric, in-scope status, aliases and confidence. Distinguish printed facts from inferences. Detect duplicates, missing pages, missing references and illegible symbols. Never fill invented marks. Save new completed chunks before recording progress. Return a short receipt with path, coverage counts, issues and remaining IDs. Do not write a study plan.

- **Atomic versioned chunks:** Workers atomically publish immutable versioned chunks solely to `.exam-prep/exams/batches/<attempt_id>/chunks/<chunk_id>.json` (or return chunks for parent persistence when storage is unshared); exam readers emit `questions` (or `records`).
- **No shared filesystem:** Transfer only permitted excerpts and require structured returns for the parent to persist verbatim.

## Reconciliation

- Reconcile accepted immutable `course_reader` and `td_tp_reader` chunks with optional exam evidence via `python3 "$S/scripts/curriculum.py" reconcile` (`reconcile_material_findings`), keeping material findings separate from historical exam counts.
- Reconcile exam evidence across batches via `python3 "$S/scripts/evidence.py"`.
- Flag missing prerequisites, unresolved topic references, missing or unverified source locators, conflicting topic definitions, unreadable gaps, and unmatched exam questions instead of guessing.
- Compare every assigned page against returned coverage, inspect high-impact ambiguities, reconcile conflicting marks against the original, store `.exam-prep/exams/findings.json` and `.exam-prep/exams/grading-rules.md`, and keep distinct assessment counts separate from file counts.

## Timer protocol, retries, and recovery

Run `timer.py` from the subject root (or pass an explicit outer `--root <subject-root>` from any directory); never run with `.exam-prep/` as `--root` (per the sole-writer rule above). Example for a six-unit scan batch with at most three units between saved checkpoints:

```sh
python3 "$S/scripts/timer.py" arm b03a1 --root . --model "provider/model@actual-effort" --speed standard --effort high --content-class ordinary_scan --units 6 --largest 3
python3 "$S/scripts/timer.py" progress b03a1 --root . --completed 1 --chunk-id c1
python3 "$S/scripts/timer.py" check b03a1 --root .
python3 "$S/scripts/timer.py" done b03a1 --root .
```

Pass `--now <epoch>` to evaluate against a controlled clock and `--run-ceiling <epoch>` to enforce an overall run ceiling across replacement attempts.

### Cold-start bands and compatible calibration

Standard model at medium effort (gap-free fractional unit bands):

| Band | Units | Idle | Hard |
| --- | --- | --- | --- |
| Light | `<= 5.0` | 180 s (3 min) | 480 s (8 min) |
| Standard | `> 5.0` to `9.0` | 300 s (5 min) | 900 s (15 min) |
| Heavy | `> 9.0` or `dense_handwritten` | 480 s (8 min) | 1500 s (25 min) |

Adjust for model speed, effort, largest expected checkpoint, startup overhead, and compatible completed runs via bounded robust medians. Calibrate strictly on matching model, effort, and normalized content class (`text`, `ordinary_scan`, `dense_handwritten`) so text-only jobs never train scan estimates. Exclude failed/stopped/cancelled runs, cold-start exclusions, and recorded `--human-wait-seconds`.

### Deadlines, partial returns, escalation, and crash recovery

Derive queue escalation config from validated intake via `approved_escalation_config_from_intake`.

1. **Arming:** Store host task ID, attempt ID (one ID per attempt), `next_epoch`, and immovable `hard_epoch` (clamped by `run_ceiling_epoch` when set). Arm an allowed host deadline or one-shot timeout at `next_epoch` in Unix seconds. Count only elapsed `next_epoch`/`hard_epoch` deadlines as timeouts; keep waiting when a short tool wait returns. The script computes and persists deadlines; it cannot wake an agent or cancel provider tasks itself.
2. **Checkpoint advancement:** Reconcile chunks with `python3 "$S/scripts/checkpoints.py" reconcile` and advance idle expiry strictly alongside newly accepted durable, validated, distinct checkpoints. Reject empty files, malformed JSON, duplicates, stale versions, out-of-range spans, summary-only chunks with zero extracted items, and heartbeat-only messages as non-advancing. Keep the hard deadline and run ceiling fixed within an attempt.
3. **Zero-item closure:** Nonempty readers require accepted checkpoints and disposed assigned spans before closing (a summary alone fails). For an all-unreadable scan or non-question cover-sheet batch (zero questions), a validated span-disposition chunk recording explicit `unreadable` or `excluded` dispositions satisfies closure with explicit gaps/exclusions.
4. **Timeout, retries, and escalation:**
   - **Timeout and cancellation:** At idle or hard expiry, run `handle_timeout_or_stall`: reconcile durable chunks first, check for a racing completion, and request host cancellation where supported. Close the timer as `stop` (preserving original deadlines) and reassign uncovered spans only after **confirmed** termination.
   - **Lineage retry budget:** Persist accepted slices across restarts and **retry only missing or rejected slices** (never replay accepted siblings), reserving retries atomically against the original lineage budget (default **2** across all descendant splits). With **1** retry left on a multi-part split, issue exactly **1** limit-compliant replacement (`<= 12.0` units, `<= 5` files) for the highest-priority eligible span and record remaining spans as explicit gaps. At **0** retries left, mark unresolved spans `exhausted` with explicit gaps.
   - **Escalation:** Escalate an uncertain or repeatedly failing slice only to a stronger compatible model **already approved** in intake, re-checking provider consent and spending tier at dispatch; if blocked, record the gap and continue independent work.
   - **Non-retryable errors and stale writes:** Skip retries for `missing_key`, `unsupported_input`, `denied_access`, `missing_grant`, `quota_exhausted`, `spending_ceiling`, or `runtime_ceiling` unless the condition changed. Reject stale writes from cancelled attempts.
5. **Unconfirmed expiry:** On expiry without confirmed termination (including `cancellation_mode: "unsupported"` or `"fail"`), mark the attempt `timed_out_unconfirmed`, keep its slot reserved in `queue.json`, quarantine uncovered spans, and let free slots continue. `abandon_unconfirmed` records quarantined spans as gaps while keeping the slot reserved until host release. Proceed to delegated planning and review only while at least 1 child slot remains free; with **0** free slots (e.g., a 1-slot uncancellable host), save partial reconciled evidence and offer waiting for confirmed host termination or exporting the guided manual handoff (never exceed the global cap or substitute a parent-authored draft or self-review). Accept late returns at most once if still current and wanted, or archive under `late-archive/` until host release confirms termination.
6. **Completion and crash recovery:** Close normal completion with `done` and retire pending alarms. On `recover_on_resume`, reconcile unlaunched claims (keeping spent `idempotency_key` values retired), keep live host attempts active without duplication, ignore interrupted `.tmp` writes, publish validated/completed attempts so completed workers are never reported as waiting, preserve prior good output revisions, keep unconfirmed attempts blocked across resumes, and report (never auto-delete) nested `.exam-prep` directories and orphaned timers.
7. **Runtime restrictions:** Stop after launch and wait on `delegate_task`'s returned `next` (cancel via `task_cancel`); never poll delegated runs or build background watchers. When timed callbacks or confirmed cancellation are unavailable (`disclose_host_limitations`), disclose the limitation at intake, recommend smaller batches (e.g., `<= 6.0` units / `<= 3` files), evaluate stored deadlines at the next permitted host event or resume, and never claim an active watchdog that cannot run.

**Done when:** every assigned span has accepted evidence or a recorded gap/exclusion, `python3 "$S/scripts/queue_manager.py" check-integrity --root "$ROOT"` exits 0, `python3 "$S/scripts/curriculum.py" reconcile` completes with zero unresolved errors (plus `evidence.py`, `.exam-prep/exams/findings.json`, and `.exam-prep/exams/grading-rules.md` when past exams exist), `.exam-prep/synthesis/` outputs are saved, and all pending alarms are retired or unconfirmed attempts explicitly disclosed.
