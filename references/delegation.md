# Delegation and recovery

## Inventory and assignments

The inventory indexes non-hidden regular files, skipping symlinks, generated root outputs and dependency folders. Check for explicitly supplied hidden or linked sources separately. Limit reading to relevant course and exam materials. Poppler pdfinfo is optional. For locked files use only a supplied credential through secure input. Do not include credentials in briefs, logs, shell arguments or generated files. Where possible make approved private page extracts for workers. Delete temporary sensitive extracts after use. Record inaccessible sources and continue.

Create exams/assignments.json under .exam-prep with path, content hash, page span, predicted assessment ID, owner, units, attempt and status. Group statements, continuation photos and solutions. Exact duplicates share a report. Compare near duplicates by year, question text, numbers and diagrams before counting. Track question aliases even across differently cropped scans. Keep uncertain matches separate and flag them.

## Workload estimation and rolling dispatch

Use the reusable queue helper (`scripts/queue_manager.py`) and persist queue state at `.exam-prep/queue.json` (parent is the sole writer). Never generate subject-specific orchestration scripts for routine batching or dispatch; keep student-provided practical (TP) code registered in `.exam-prep/inventory.json` distinct from runner-created helper scripts.

### Batch sizing and workload estimation

- Score **1.0** unit per text page, **2.0** per ordinary scan or photo, **3.0** per dense or handwritten page, and **+0.5** per correction page.
- Count shared context once per unique context ID; reference it by ID on later batches rather than repeatedly sending unrelated pages.
- Initial targets: 3–5 ordinary photographed files, 2–3 dense handwritten pages (including corrections), 6–10 ordinary text PDF pages (up to 8 correction pages), or 4–6 ordinary scan pages (3–4 correction pages).
- **Hard ceilings override page-count targets:** keep every batch `<= 12.0` units and `<= 5` files (aiming for 6–12 units, allowing smaller tails). Five dense correction pages cost 17.5 units and split into 3 pages (10.5) and 2 pages (7.0).
- Reject any batch over either limit unless it carries an explicit `indivisible_exception` with non-empty `reason`, `coverage_boundary`, and `checkpoint_plan`.
- Group strongly matching statements and corrections before dispatch, split large compilations at coherent boundaries (assessment or exercise ranges), and do not split tiny archives merely to occupy five slots.
- Sample uncertain scans early, prioritize relevant recent papers and long eligible batches to avoid a slow tail, avoid starving older papers (aging promotes skipped older batches), and retain `original_units` alongside measured elapsed time for tuning.

### Rolling five-slot dispatch

- Enforce one global concurrency cap across readers, solution specialists, and retries: `min(5, student_limit, host_capacity, resource_limit)`. The parent never occupies a child slot, and workers cannot delegate further.
- Count `claimed`, `starting`, `running`, `active`, `cancellation_pending`, and `timed_out_unconfirmed` attempts against the cap until host termination is confirmed.
- Before launching, atomically claim the next eligible batch with a unique per-attempt `idempotency_key` and persist `.exam-prep/queue.json`. Reconcile crashes between claim and launch against the host without reusing a spent `idempotency_key`.
- On every per-child terminal event, validate the return, record coverage, queue expensive semantic reconciliation separately (so it never holds a reader slot), release the slot exactly once, and immediately dispatch the next eligible batch within the same event-handling cycle. On simultaneous completions, refill all freed slots exactly once. Ignore duplicate, replayed, and delayed returns without double-releasing or overwriting accepted evidence.
- Do not dispatch while required approvals are pending, data-sharing grants are missing, provider quota is exhausted, or spending/runtime ceilings are reached. Record explicit `idle_reasons` whenever eligible work waits behind idle slots, and preserve accepted outcomes and pending spans durably.
- Use `check_run_integrity` to reject undocumented over-limit batches and generated orchestration scripts.

### Group-only hosts and zero-slot fallback

- On `group_only` hosts (results delivered only per whole group), disclose the limitation before dispatch, form small matched-duration groups within the global cap, refill only at the first available group return, and report `execution_mode: "group_only"` with `per_worker_refill_claimed: false`.
- On zero-slot hosts (`effective_cap == 0`), never spawn delegated children or fail silently; record `idle_reasons` with `zero_slot_manual_fallback` and offer the guided manual route.

Use small page renders for triage, higher resolution crops for ambiguous detail. Never discard unreadable formulas or diagrams silently.

## Timer protocol

Run from the subject root. Use one ID per attempt. The parent arms and closes it. For example, a six-unit batch with at most three units between saved checkpoints uses

```sh
python3 "$S/scripts/timer.py" arm b03a1 --model "provider/model@actual-effort" --speed standard --effort high --units 6 --largest 3
python3 "$S/scripts/timer.py" progress b03a1 --completed 1
python3 "$S/scripts/timer.py" check b03a1
python3 "$S/scripts/timer.py" done b03a1
```

Use fast, standard or slow based on observed model latency, standard if unknown. Map supported effort to low, medium, high, deep or default for estimation only. The helper blends conservative starting estimates with completed runs of that actual model and effort. Use largest planned checkpoint interval, up to full batch if no intermediate reporting. Apply the student's overall time and cost ceiling separately.

1. At dispatch store host task ID, attempt ID, next_epoch and hard_epoch in state. Arm an allowed host deadline or one-shot timeout at next_epoch, in Unix seconds. Never count a short tool wait returning as a timeout. The script computes and persists deadlines. It cannot wake an agent or cancel provider tasks itself.
2. Only count durable, distinct completed chunks. With shared files let the worker run progress after each saved chunk using an increasing count. Otherwise the parent records delivered checkpoints. Use a single progress writer. At a permitted deadline event run check. Continue at the returned next deadline if there is new progress. With hard-only host support use hard_epoch. The hard deadline never moves.
3. At idle or hard expiry first recover finished output and handle a completion racing the event. If still running, cancel by host task ID, confirm termination before reassigning, mark stop instead of done, preserve all completed evidence and split only outstanding chunks. Retry with the authorized model or approved fallback. Retain the retry count of the original group across splits. Never retry a missing key or inaccessible source blindly. On exhaustion save a gap and proceed with independent work.
4. On normal completion close with done and retire pending alarms. On a failed attempt use stop. For planner, review and optional check use input page equivalents plus expected output sections as units and milestones as checkpoints. A new planner must still match the main settings.
5. Respect runtime restrictions. In T3 follow delegate_task's returned next and use task_cancel for cancellation. Never poll delegated runs or build a background watcher. If timed callbacks or cancellation are unavailable, tell the student in intake that automatic replacement is limited, use smaller assignments and evaluate stored deadlines at the next host event or resume. Do not claim an active watchdog on such hosts.

## Provider routing

On T3 pass explicit provider, model and supported effort options to delegate_task for user-selected settings. Preserve taskId and follow its returned next. Match the host's own rules for inherited planner settings. Prefer fresh contexts sharing the subject folder so each child reads its own small brief. On other hosts use their supported subagent mechanism. A provider's default effort must be labeled as such. If the host cannot spawn a required role, complete independent work and describe the blocker. Do not invent a successful call.

## Worker brief

Send a fresh context with only the approved scope, relevant instructor conventions, assigned paths and pages, return path, checkpoint instructions, deadline and this contract. Never give a worker the full conversation. Do not let workers spawn more agents.

> Analyze every assigned page as evidence. Save under .exam-prep/exams/batches/<attempt>/, one JSON per completed chunk plus report.json with coverage, gaps and evidence. For each assessment give ID, date, type, professor if known, statement and correction paths, page or photo, question and subpart, explicit marks or null, topic, skill tested, required technique, constraints, rubric, in-scope status, aliases and confidence. Distinguish printed facts from inferences. Detect duplicates, missing pages and illegible symbols. Never fill invented marks. Audit only mathematical or logical errors in solutions. Respect instructor conventions including notation, terminology, indexing and grading choices. For each demonstrable issue cite exact location, expected answer, counterexample or derivation, correction and confidence. If uncertain flag for specialist verification. Save new completed chunks before recording progress. Return a short receipt with path, coverage counts, issues and remaining IDs. Do not write a study plan.

For suspected errors in course answers, the main agent identifies the precise claim after its own course analysis and sends only that claim, evidence and conventions to an authorized exam worker for the same bounded check. A second subagent may verify disputed math. Leave unresolved claims unconfirmed. Never delegate interpretation of the course itself.

If there is no shared filesystem, transfer only permitted excerpts and require structured returns for the parent to persist verbatim. Compare every assigned page to returned coverage and inspect high-impact ambiguities. Reconcile conflicting marks against the original. Store exams/findings.json and exams/grading-rules.md. Keep distinct assessment counts separate from file counts.
