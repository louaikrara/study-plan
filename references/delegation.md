# Delegation and recovery

## Inventory and assignments

The inventory indexes non-hidden regular files, skipping symlinks, generated root outputs and dependency folders. Check for explicitly supplied hidden or linked sources separately. Limit reading to relevant course and exam materials. Poppler pdfinfo is optional. For locked files use only a supplied credential through secure input. Do not include credentials in briefs, logs, shell arguments or generated files. Where possible make approved private page extracts for workers. Delete temporary sensitive extracts after use. Record inaccessible sources and continue.

Create exams/assignments.json under .exam-prep with path, content hash, page span, predicted assessment ID, owner, units, attempt and status. Group statements, continuation photos and solutions. Exact duplicates share a report. Compare near duplicates by year, question text, numbers and diagrams before counting. Track question aliases even across differently cropped scans. Keep uncertain matches separate and flag them.

Estimate one unit per text page, two per photo or scan, three per dense handwritten or diagram-heavy page. Add half a unit for a correction page. Sample the slowest type early. Give the heaviest group to the least-loaded eligible reader first. Target 6–12 units per batch. Split huge scans by logical pages and reconcile overlapping questions once. Cap live workers at agreed concurrency and host capacity. Let fast workers take the next queued batch. Use small page renders for triage, higher resolution crops for ambiguous detail. Never discard unreadable formulas or diagrams silently.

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
