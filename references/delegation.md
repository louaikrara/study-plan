# Delegation and recovery

## Inventory and assignments

The inventory indexes non-hidden regular files, skipping symlinks, generated root outputs and dependency folders. Check for explicitly supplied hidden or linked sources separately. Limit reading to relevant course and exam materials. Poppler pdfinfo is optional. For locked files use only a supplied credential through secure input. Do not include credentials in briefs, logs, shell arguments or generated files. Where possible make approved private page extracts for workers. Delete temporary sensitive extracts after use. Record inaccessible sources and continue.

Create exams/assignments.json under .exam-prep with path, content hash, page span, predicted assessment ID, owner, units, attempt and status. Group statements, continuation photos and solutions. Exact duplicates share a report. Compare near duplicates by year, question text, numbers and diagrams before counting. Track question aliases even across differently cropped scans. Keep uncertain matches separate and flag them.

## Prepare documents before dispatch

Run `python3 "$S/scripts/doc_prep.py" prepare --root "$ROOT"` after inventory. Python 3.10+ needs no additional packages. Detect optional Poppler tools and installed PDF libraries. Check searchable, scanned/handwritten and diagram-heavy page classifications, using `--overrides` for corrections. Disclose missing tools and use host-native reading where possible. Record unreadable pages as evidence gaps.

Run `scripts/queue_manager.py plan --prep-manifest "$ROOT/.exam-prep/prep/manifest.json" --root "$ROOT"` with approved assignments and limits. Add `--no-exams` for course-only runs. Extract text once per SHA-256 with explicit page boundaries under `.exam-prep/prep/<sha256>/`. Analyze duplicate content once and retain aliases. Split PDFs above 20 pages by default (`--split-threshold`), then respect the tighter batch ceilings below. Give workers only assigned ranges via `read-cache` and relevant scan or diagram renders alongside text. Remove registered renders after validation unless the student chose keep. Preserve originals and text caches.

## Workload estimation and rolling dispatch

Use the reusable queue helper (`scripts/queue_manager.py`) and persist queue state at `.exam-prep/queue.json` (parent is the sole writer). Never generate subject-specific orchestration scripts for routine batching or dispatch; keep student-provided practical (TP) code registered in `.exam-prep/inventory.json` distinct from runner-created helper scripts.

### Partial returns and escalation

Derive the queue configuration from validated intake via `approved_escalation_config_from_intake`. Persist accepted slices across restarts and retry only missing or rejected slices within the original lineage budget after confirmed termination. Escalate an uncertain or repeatedly failing slice only to a stronger compatible model already approved for that work. Check provider consent and spending tier again at dispatch. If blocked, record the gap and continue independent work. Never replay accepted siblings.

### Batch sizing and workload estimation

- Score **1.0** unit per text page, **2.0** per ordinary scan or photo, **3.0** per dense or handwritten page, and **+0.5** per correction page.
- Count shared context once per unique context ID; reference it by ID on later batches rather than repeatedly sending unrelated pages.
- Initial targets: 3–5 ordinary photographed files, 2–3 dense handwritten pages (including corrections), 6–10 ordinary text PDF pages (up to 8 correction pages), or 4–6 ordinary scan pages (3–4 correction pages).
- **Hard ceilings override page-count targets:** keep every batch `<= 12.0` units and `<= 5` files (aiming for 6–12 units, allowing smaller tails). Five dense correction pages cost 17.5 units and split into 3 pages (10.5) and 2 pages (7.0).
- Reject any batch over either limit unless it carries an explicit `indivisible_exception` with non-empty `reason`, `coverage_boundary`, and `checkpoint_plan`.
- Group strongly matching statements and corrections before dispatch, split large compilations at coherent boundaries (assessment or exercise ranges), and do not split tiny archives merely to occupy five slots.
- Sample uncertain scans early, prioritize relevant recent papers and long eligible batches to avoid a slow tail, avoid starving older papers (aging promotes skipped older batches), and retain `original_units` alongside measured elapsed time for tuning.

### Rolling five-slot dispatch

- Pass the `resolved` assignment from each applicable reader entry in intake’s `resolved_roles` to the queue. Keep reviewer and final checker assignments for their later stages. Route each source item to its configured reader role (`course_reader` for courses, `td_tp_reader` for TDs/TPs, `exam_reader` for exams/corrections, and `difficult_scan` when visual escalation is required). Never merge distinct material and exam roles in one batch, and never dispatch the retired `solution_specialist` role.
- Enforce one global concurrency cap across readers and retries: `min(5, student_limit, host_capacity, resource_limit)`. The parent never occupies a child slot, and workers cannot delegate further.
- Skip exam and correction batches and their timers when past papers are absent (`has_exams=False`). Keep `difficult_scan` available for visual course, TD and TP slices. Without vision record evidence gaps. Dispatch `course_reader` and `td_tp_reader` batches using their configured assignments (`provider`, `model_id`, `effort`).
- Count `claimed`, `starting`, `running`, `active`, `cancellation_pending`, and `timed_out_unconfirmed` attempts against the cap until host termination is confirmed.
- Before launching, atomically claim the next eligible batch with a unique per-attempt `idempotency_key` and persist `.exam-prep/queue.json`. Reconcile crashes between claim and launch against the host without reusing a spent `idempotency_key`.
- On every per-child terminal event, validate the return, record coverage, queue expensive semantic reconciliation separately (so it never holds a reader slot), release the slot exactly once, and immediately dispatch the next eligible batch within the same event-handling cycle. On simultaneous completions, refill all freed slots exactly once. Ignore duplicate, replayed, and delayed returns without double-releasing or overwriting accepted evidence.
- Do not dispatch while required approvals are pending, data-sharing grants are missing, provider quota is exhausted, or spending/runtime ceilings are reached. Record explicit `idle_reasons` whenever eligible work waits behind idle slots, and preserve accepted outcomes and pending spans durably.
- Use `check_run_integrity` to reject undocumented over-limit batches, retired `solution_specialist` batches, and generated orchestration scripts.

### Group-only hosts and zero-slot fallback

- On `group_only` hosts (results delivered only per whole group), disclose the limitation before dispatch, form small matched-duration groups within the global cap, refill only at the first available group return, and report `execution_mode: "group_only"` with `per_worker_refill_claimed: false`.
- On zero-slot hosts (`effective_cap == 0`), never spawn delegated children or fail silently; record `idle_reasons` with `zero_slot_manual_fallback` and offer the guided manual route.

Use small page renders for triage, higher resolution crops for ambiguous detail. Never discard unreadable formulas or diagrams silently.

## Timer protocol

Run from the subject root (or pass `--root <subject-root>` from any directory; never run from inside `.exam-prep/` without an explicit outer `--root`). Use one ID per attempt. **The parent is the sole writer of shared queue, checkpoint ledger (`.exam-prep/checkpoints.json`), and timer (`.exam-prep/timers/<attempt>.json`) state.** For example, a six-unit scan batch with at most three units between saved checkpoints uses

```sh
python3 "$S/scripts/timer.py" arm b03a1 --root . --model "provider/model@actual-effort" --speed standard --effort high --content-class ordinary_scan --units 6 --largest 3
python3 "$S/scripts/timer.py" progress b03a1 --root . --completed 1 --chunk-id c1
python3 "$S/scripts/timer.py" check b03a1 --root .
python3 "$S/scripts/timer.py" done b03a1 --root .
```

Pass `--now <epoch>` when evaluating against a controlled clock and `--run-ceiling <epoch>` to enforce an overall run ceiling across replacement attempts.

### Cold-start bands and compatible calibration

Cold-start budgets for a standard model at medium effort use gap-free fractional unit bands:
- **`<= 5.0` units** (light): **180 s (3 min) idle / 480 s (8 min) hard**.
- **`> 5.0` to `9.0` units** (standard): **300 s (5 min) idle / 900 s (15 min) hard**.
- **`> 9.0` units or `dense_handwritten`** (heavy): **480 s (8 min) idle / 1500 s (25 min) hard**.

Adjustments account for model speed, effort, largest expected checkpoint, startup overhead, and compatible completed runs via bounded robust medians. Calibration filters strictly on matching model, effort, and normalized content class (`text`, `ordinary_scan`, `dense_handwritten`), so text-only jobs never train scan estimates. Failed/stopped/cancelled runs, cold-start exclusions, and recorded `--human-wait-seconds` are excluded from throughput calibration.

1. At dispatch store host task ID, attempt ID, `next_epoch`, and immovable `hard_epoch` (clamped by `run_ceiling_epoch` when set). Arm an allowed host deadline or one-shot timeout at `next_epoch`, in Unix seconds. Never count a short tool wait returning as a timeout. The script computes and persists deadlines; it cannot wake an agent or cancel provider tasks itself.
2. Only count durable, validated, distinct checkpoints. Workers **never** mutate shared timer, queue, or ledger state directly; they atomically publish immutable versioned chunks solely to `.exam-prep/exams/batches/<attempt_id>/chunks/<chunk_id>.json` (or return chunks for parent persistence when storage is not shared). Material readers emit `topics`, `exercises`, or `tps` lists; exam readers emit `questions` (or `records`). The parent reconciles chunks (`scripts/checkpoints.py reconcile`) and advances idle expiry strictly together with newly accepted durable checkpoints. Empty files, malformed JSON, duplicates, stale versions, out-of-range spans, summary-only chunks with zero extracted items, and heartbeat-only messages never reset idle expiry. The hard deadline and run ceiling never move within an attempt.
3. Nonempty readers cannot close successfully with zero accepted checkpoints or undisposed assigned spans (a summary alone does not count). For an all-unreadable scan or non-question cover-sheet batch (zero questions), a validated span-disposition chunk recording explicit `unreadable` or `excluded` dispositions satisfies the checkpoint requirement and closes cleanly with explicit gaps/exclusions.
4. At idle or hard expiry, use `handle_timeout_or_stall`: reconcile durable chunks first, check for a racing completion, and request host cancellation where supported. Only after **confirmed** termination may the parent close the timer as `stop` (preserving original deadlines) and reassign uncovered spans. Reserve replacement retries atomically against the original lineage budget (default **2** across all descendant splits). When only **1** retry remains for a multi-part split, issue exactly **1** limit-compliant replacement (`<= 12.0` units, `<= 5` files) for the highest-priority eligible span and record all remaining spans as explicit gaps. At **0** retries left, mark unresolved spans `exhausted` with explicit gaps. Never retry `missing_key`, `unsupported_input`, `denied_access`, `missing_grant`, `quota_exhausted`, `spending_ceiling`, or `runtime_ceiling` without a changed condition. Reject stale writes from cancelled attempts.
5. When expiry occurs without confirmed termination (including `cancellation_mode: "unsupported"` or `"fail"`), mark the attempt `timed_out_unconfirmed`, preserve its slot reservation in `queue.json`, quarantine its uncovered spans, and allow free slots to continue. Choosing `abandon_unconfirmed` records the quarantined spans as gaps while keeping the slot reserved until host release; delegated planning and review proceed **only when at least 1 child slot remains free**. When **0** slots remain free (e.g., on a 1-slot uncancellable host), abandoning saves partial reconciled evidence and offers waiting for confirmed host termination or exporting the guided manual handoff rather than exceeding the global cap or substituting a parent-authored draft or self-review. Late returns are accepted at most once if still current and wanted, or archived under `late-archive/` until host release confirms termination.
6. On normal completion close with `done` and retire pending alarms. On crash recovery (`recover_on_resume`), reconcile unlaunched claims (keeping spent `idempotency_key` values retired), keep live host attempts active without duplication, ignore interrupted `.tmp` writes, publish validated/completed attempts so completed workers are never reported as waiting, preserve prior good output revisions, keep unconfirmed attempts blocked across resumes, and report (never auto-delete) nested `.exam-prep` directories and orphaned timers.
7. Respect runtime restrictions. In T3 follow `delegate_task`'s returned `next` and use `task_cancel` for cancellation. Never poll delegated runs or build a background watcher. When timed callbacks or confirmed cancellation are unavailable (`disclose_host_limitations`), disclose the limitation at intake, recommend smaller batches (e.g., `<= 6.0` units / `<= 3` files), evaluate stored deadlines at the next permitted host event or resume, and **never claim an active watchdog that cannot run**.

## Provider routing

On T3 pass explicit provider, model and supported effort options to delegate_task for user-selected settings. Preserve taskId and follow its returned next. Match the host's own rules for inherited planner settings. Prefer fresh contexts sharing the subject folder so each child reads its own small brief. On other hosts use their supported subagent mechanism. A provider's default effort must be labeled as such. If the host cannot spawn a required role, complete independent work and describe the blocker. Do not invent a successful call.

## Worker brief

Send a fresh context with only the approved scope, relevant instructor conventions, assigned paths and pages, return path, checkpoint instructions, deadline and this contract. Never give a worker the full conversation. Do not let workers spawn more agents.

> Analyze every assigned page as evidence. Save under .exam-prep/exams/batches/<attempt>/chunks/, one immutable JSON per completed chunk plus report.json with coverage, gaps and evidence. Course readers extract `topics` (with prerequisites, source locators, page/section spans, required methods, worked/unsolved examples, exclusions and uncertainty). TD/TP readers extract `exercises` and `tps` (with topic references, methods, deliverables, source locators, spans and uncertainty). Difficult scan readers follow the underlying source schema. Exam readers extract `questions` with assessment ID, date, type, professor if known, statement and correction paths, page or photo, question and subpart, explicit marks or null, topic, skill tested, required technique, constraints, rubric, in-scope status, aliases and confidence. Distinguish printed facts from inferences. Detect duplicates, missing pages, missing references and illegible symbols. Never fill invented marks. Save new completed chunks before recording progress. Return a short receipt with path, coverage counts, issues and remaining IDs. Do not write a study plan.

The parent reconciles accepted immutable `course_reader` and `td_tp_reader` chunks with optional exam evidence via `scripts/curriculum.py reconcile` (`reconcile_material_findings`) and reconciles exam evidence across batches via `scripts/evidence.py`. Flag missing prerequisites, unresolved topic references, missing or unverified source locators, conflicting topic definitions, unreadable gaps, and unmatched exam questions instead of guessing. Keep `course_reader` and `td_tp_reader` findings separate from historical exam counts.

If there is no shared filesystem, transfer only permitted excerpts and require structured returns for the parent to persist verbatim. Compare every assigned page to returned coverage and inspect high-impact ambiguities. Reconcile conflicting marks against the original. Store exams/findings.json and exams/grading-rules.md. Keep distinct assessment counts separate from file counts.
