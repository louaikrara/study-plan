# Evidence to plan

Follow [`../SKILL.md`](../SKILL.md#core-rules) for `--root`, privacy, and untrusted-evidence boundaries.

## Parent synthesis

Reconcile courses, TDs, and TPs into `.exam-prep/course-map.json` via `scripts/curriculum.py reconcile`. Assign each in-scope topic a stable ID, course reading locator and page span, prerequisite IDs, targeted skill, worked examples, and TD/TP references; preserve named methods and instructor conventions.

In `.exam-prep/synthesis/` (`scripts/synthesis.py`), record:

- per-topic and per-question-type recurrence across distinct comparable readable sittings (`frequency_matrix` with `by_topic` and `by_family`),
- TD/TP bridges and instructor grading conventions,
- ranked priorities (`topic-priorities.json`).

Apply professor guidance, upcoming exam format, and explicit exclusions when ranking and selecting tasks **without changing historical recurrence counts**. Omit retired scheduling, time budgets, availability windows, diagnostics, generated solutions, mocks, and reserved mock questions.

- **Without past exams:** Rank from curriculum emphasis and learning outcomes, state that recurrence is unavailable, keep the progressive two-section structure and manual Essential milestone (with the empty-Section-2 disclosure when all in-scope work fits in Essential), and omit exam-practice tasks without inventing statistics.
- **Indeterminate denominators:** If papers exist without a readable denominator, flag the evidence gap without fabricating a ratio.

## Persist task-selection evidence

Run `scripts/synthesis.py plan --write` to generate candidate tasks and persist the plan alongside both private artifacts under `.exam-prep/planning/`, or build and validate each explicitly before drafting. Include both artifacts in the planner brief and reviewer bundle, and revalidate against the returned plan before review and publication.

1. Run `prerequisites --write` and `validate-prerequisites` for `prerequisite-graph.json`. Trace recursive prerequisites for each task down to cited beginner foundations, declared `mastered_topics`, or explicit inline missing-foundation evidence gaps. Resolve cycles and broken links.
2. Run `selection --write --require-valid` and `validate-selection` for `selection-rationale.json`. Justify every reading and record each exercise's `distinct_learning_value` across both sections. Skip repetitive drills, passing their covering study task IDs (`covered_by_task_id`) via `--skipped`. Justify intentional repeats explicitly (e.g., timed fluency or a new edge case).

## Study plan and planner brief

Build the prioritized, budget-free progressive study plan (`scripts/synthesis.py plan`) and compact planner brief (`planning/planner-brief.json` and `planning/planner-brief.md`) carrying exam guidance, mastered topics, compact course map, topic/question-type recurrence, ranked priorities, prerequisites, exclusions, evidence gaps, output rules, and paths for deeper lookup.

- **Two-section structure:** Always plan **Essential (80/20)** (highest-priority recurring or guidance-emphasized question types plus prerequisites needed from scratch) → plain manual **Essential milestone** checkbox (no ID or counter) → **Road to Excellence** (remaining in-scope syllabus, harder variations, uncommon skills, and past-paper gaps grouped under numbered topic headings with zero ungrouped orphan tasks and zero repeated Section 1 prerequisites). Empty-Section-2 handling follows Parent synthesis above; rendered headings (`Essential — 80/20` / `Beyond 80/20 — Road to Excellence`) and desktop/mobile formatting live in [`outputs.md`](outputs.md#module-outputs).
- **Zero prior knowledge, mastered topics, and disjoint readings:** Assume zero prior knowledge across both sections with zero prior-knowledge intake questions. Skip unchecked introductory readings and bridging tasks for student-declared `mastered_topics` while keeping dependent exam practice and historical recurrence untouched (update classification per [`../SKILL.md`](../SKILL.md#updates-and-telemetry)). Store private reading justifications (`needed_by_task_ids`, `without_it`) only in private planning JSON, and attach compact bold inline missing-foundation callouts (localized labels in [`outputs.md`](outputs.md#desktop-checklist)) immediately above dependent tasks whenever supplied materials skip a required foundation.

Dispatch the fresh planner with this assignment:

> Write `planning/draft.md` (and structured `study_plan`) as a standalone, budget-free progressive sequence of study tasks grouped by topic into **Essential — 80/20** followed by the framed plain manual **Essential milestone** checkbox and **Beyond 80/20 — Road to Excellence** (continuous topic numbering `1..N`; grouped Section 2 follow-ups reusing exact original titles without repeating Section 1 prerequisites). Assume zero prior knowledge by default, placing real prerequisites immediately before dependent work with simple bridging exercises where helpful, and skipping unchecked intro foundations only for declared `mastered_topics`. Split non-contiguous course readings into disjoint targeted `read` tasks with verbatim passage/section/worked-example labels and private `needed_by_task_ids` + `without_it` justifications inside the private planning JSON (never leaked to student-facing outputs). Retain verbatim exercise and subpart labels, flag missing foundational concepts inline above dependent tasks in addition to Evidence gaps, and avoid whole-sheet dumps by default. Respect professor guidance and exclusions without rewriting historical counts. Do not include time budgets, daily schedules, diagnostics, solutions, mocks, or reserved questions. Return the plan, omissions, and tradeoffs.

## Challenge and decision

1. **Fresh planner:** Dispatch the compact brief via `scripts/review_flow.py planner-dispatch` (passing `--approved-override`, `--grants`, and `--consent` for overrides; default inheritance per [`intake.md`](intake.md#role-assignment-inheritance-and-ranking), or explicit intake override). Keep first-draft authoring out of the parent context. If the approved assignment is unavailable or no delegation slot exists, preserve existing evidence and offer the guided manual workflow instead of self-drafting or self-reviewing.
2. **Draft completeness and gate:** Wait for a complete standalone budget-free draft (plan content/tasks, omissions, and tradeoffs, free of the retired sections listed under Parent synthesis) and, in interactive mode, a passed `draft` gate at the active revision before launching the independent reviewer.
3. **Independent reviewer bundle:** Launch the chosen reviewer in a fresh context via `scripts/review_flow.py reviewer-bundle --simplified` (same model allowed only in a separate context). On fresh runs pass `--require-prerequisite-graph --require-selection-rationale --require-five-audits` to both `reviewer-bundle` and `adjudicate`, and use `validate-review --require-five-audits`. Supply original student requirements, course map, synthesis products, raw/excluded/merged source subparts, reading justifications (`needed_by_task_ids`, `without_it`), access to cited and disputed sources, draft, and rubric — stripping any planner self-evaluation first. Persist brief, bundle, and full review under `.exam-prep/planning/`.

> Independently test the draft against the evidence within this single reviewer role (do not add a separate agent). Try to disprove major priorities and study task selection while treating instructor conventions as fixed. Return a top-level `audits` object containing all five mandatory audits:
>
> - **`evidence`** (`recurrence_counts`, `question_type_merges`, `denominators`, `old_syllabus_weighting`, `source_citations`): verify recurrence counts, question type merges against raw/excluded/merged subparts, readable denominators, old-syllabus exclusions, and source citations.
> - **`foundations`** (`beginner_reachability`, `mastered_topics`, `inline_evidence_gaps`): verify a complete beginner can reach every study task using only preceding material, declared mastered topics, or inline missing-foundation evidence gaps.
> - **`minimality`** (`shorten_passage`, `remove_unneeded_reading`, `replace_with_tighter_passage`): fold every reading task's private `needed_by_task_ids` and `without_it` justification check underneath `minimality`.
> - **`coverage`** (`important_skills`, `missed_variants`, `td_tp_transformations`, `distinct_learning_value`, `repetitive_drills_excluded`): verify no important skills, meaningful variants, TD/TP transformations, or distinct-learning-value exercises are missing and unexcused repetitive drills are excluded.
> - **`progression`** (`essential_to_excellence_order`, `prerequisites_before_dependents`, `cleanest_learning_order`): verify the cleanest learning order across Essential (80/20) and Road to Excellence with prerequisites before dependent study tasks.
>
> Record explicit `status` (`pass`/`fail`) and concrete checked evidence on every audit and sub-check (never vague filler like `"ok"` or `"looks good"`). For each actionable finding provide `id`, `impact`, `location`, `evidence`, and `smallest_fix`. Supply the draft to `validate-review --draft` and `adjudicate --draft` or use the saved reviewer bundle. Before approval, resolve each `requires_resolution` flag by naming live dependent study tasks and explaining the specific step the student could not perform without that passage, and remove readings with no dependent task. Even on a clean review, log concrete non-empty `checked_evidence` and stated limits. Do not rewrite the plan.

4. **Adjudication and routing:** Record `accept`, `modify`, or `reject` for every finding in `.exam-prep/planning/decisions.json` and `.exam-prep/planning/decisions.md` (`scripts/review_flow.py adjudicate --budget-free`) with reason and evidence. Apply accepted/modified changes (never rejected deltas) and recheck priority traceability (`validate_priority_traceability`). Send major rewrites back to the fresh planner and require independent re-review of all material changes. Store draft and review separately from the final plan.

### Blocking audits and semantic digests

- Any missing or failed audit blocks approval.
- At review and adjudication, persist canonical SHA-256 **semantic digests** of the study plan, prerequisite graph, selection rationale, synthesis JSON, and planning-relevant profile fields (including exam guidance); ignore timestamps and run bookkeeping.
- Recheck semantic digests at adjudication, checklist, and publication gates. Any drift invalidates approval automatically even without a material flag — reopen independent review before proceeding.

## Revision-bound approvals and final checks

- **Gates:** Follow [`intake.md`](intake.md#interactive-approval-gates) for six-stage persistence and invalidation. Enforce active revision and stage via `scripts/review_flow.py` wrapping `scripts/intake.py`: block checklist build before `adjudicated_plan` approval and block publication before final `checklists` approval. Reject prior-revision approvals after a material revision bump, and preserve the last known good deliverables on any blocked transition or validation failure.
- **Final-check routing:** Log the selected policy and reason on every run (independent draft review, deterministic validation, and parent semantic verification remain mandatory under all three policies; a missing independent draft review blocks a verified result under every policy):
  - **`automatic`** — runs a fresh final checker on high-risk conditions (`disputed_math`, `difficult_math`, `major_revision`, or `uncertain_coverage`).
  - **`always`** — runs a fresh final checker on every new or materially revised output set.
  - **`scripts_only`** — omits the additional final checker while keeping all mandatory checks above.
- **Final-check bundle and failure handling:** Use `scripts/review_flow.py final-check-outcome --budget-free` for module plan findings. Supply the effective profile, ranked question types and evidence gaps, adjudication decisions, staged plan, deliverables, source references, and deterministic results (including `scripts/markdown_lint.py` and `scripts/zed_preview.py gate` against `.exam-prep/planning/zed-preview.json`). If a triggered `automatic` or requested `always` check fails, times out, or goes missing, record `unverified_final_check`, name the failed stage, and offer an approved retry — never report overall success or silently downgrade to `scripts_only`.

**Done when:** `.exam-prep/planning/prerequisite-graph.json`, `.exam-prep/planning/selection-rationale.json`, `.exam-prep/planning/draft.md`, `.exam-prep/planning/review.json`, and `.exam-prep/planning/decisions.json`/`.md` are saved; `validate_priority_traceability` and all five mandatory audits pass; every `requires_resolution` flag and finding is resolved and adjudicated; reviewed semantic digests match current artifacts; and (in interactive mode) the `draft` gate plus active final-check policy pass without `unverified_final_check`.
