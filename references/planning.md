# Evidence to plan

## Parent synthesis

Reconcile courses, TDs, and TPs into `.exam-prep/course-map.json` via `scripts/curriculum.py reconcile`. Give each in-scope topic a stable ID, course reading locator and page span, prerequisite IDs, targeted skill, worked examples, and TD/TP references. Preserve named methods and instructor conventions.

In `.exam-prep/synthesis/` (`scripts/synthesis.py`), record per-topic and per-question-type recurrence across distinct comparable readable sittings (`frequency_matrix` with `by_topic` and `by_family`), TD/TP bridges, instructor grading conventions, and ranked priorities (`topic-priorities.json`). Respect professor guidance, upcoming exam format, and explicit exclusions when ranking and selecting tasks **without changing historical recurrence counts**. With no past exams, use curriculum emphasis and report recurrence as unavailable. If papers exist but cannot establish a readable denominator, flag the evidence gap without fabricating a ratio.

Drop retired scheduling, time budgets, availability windows, diagnostics, generated solutions, mocks, and reserved mock questions from planning.

## Study plan and planner brief

Build the prioritized, budget-free study plan (`scripts/synthesis.py plan`) and compact planner brief (`planning/planner-brief.json` and `planning/planner-brief.md`) carrying student strategy, exam guidance, compact course map, topic/question-type recurrence, ranked priorities, prerequisites, exclusions, coverage gaps, output rules, and paths for deeper lookup. Use the following assignment.

> Write `planning/draft.md` (and structured `study_plan`) as a standalone, budget-free sequence of study tasks grouped by topic. Place real prerequisites immediately before dependent work. For each topic, select precise course readings, introductory TD/TP exercises where useful, representative past exam questions, and variations with distinct learning value—retaining page, exercise, and subpart evidence and avoiding whole-sheet dumps by default. Flag evidence gaps instead of guessing locations. Respect professor guidance and exclusions without rewriting historical counts. Do not include time budgets, daily schedules, diagnostics, solutions, mocks, or reserved questions. Return the plan, omissions, and tradeoffs.

- **80/20 (A).** Select the smallest useful core covering the highest-priority recurring or guidance-emphasized question types (with real prerequisites placed immediately before dependent work) and put remaining in-scope topics, uncommon question types, and extra variations in ranked optional work.
- **Excellence (B).** Start with the exact same core and extend through the full in-scope syllabus, including uncommon question types and harder or distinct variations.
- **Without past exams.** Use curriculum emphasis and learning outcomes, state that recurrence is unavailable, and omit exam-practice tasks without inventing statistics.

## Challenge and decision

1. **Fresh matching planner.** Hand the compact brief to a fresh planner matching the main agent's provider, model, and effort (`scripts/review_flow.py planner-dispatch`). Never author the first draft in the parent context. If matching is impossible (or no delegation slot exists), preserve existing evidence and offer the guided manual workflow—never substitute self-drafting or self-review.
2. **Draft completeness and gate.** Wait for a complete standalone budget-free draft (plan content/tasks, omissions, and tradeoffs; no retired scheduling, diagnostics, solutions, mocks, or reserved questions) and, in interactive mode, a passed `draft` approval gate at the active revision before launching the independent reviewer.
3. **Independent reviewer bundle.** Launch the chosen reviewer in a fresh context (`scripts/review_flow.py reviewer-bundle --simplified`; same model allowed only when context is separate). Pass original student requirements, course map, synthesis products, raw/excluded/merged source subparts, access to cited and disputed sources, draft, and rubric. Strip any planner self-evaluation before dispatch. Save the brief, bundle, and full review under `.exam-prep/planning/`.

> Independently test the draft against the evidence. Try to disprove its major priorities and task selection. Check prerequisites, guidance and exclusions (without mutating historical counts), strategy fit (80/20 vs. Excellence), omissions, source locators (pages, exercises, subparts), technical accuracy, and evidence gaps. Treat instructor conventions as fixed. Audit family formation against raw, excluded, and merged source subparts: check for false merges, missed variants, old-syllabus weighting, denominator membership, and missed TD/TP transformations. Trace every core family to a task or justified gap, and sample excluded or merged evidence for omissions. Do not add a separate agent for this audit. For each actionable finding provide `id`, `impact`, `location`, `evidence`, and `smallest_fix`. Even on a clean review, log concrete non-empty `checked_evidence` and stated limits. Do not rewrite the plan.

4. **Adjudication and routing.** The main agent records `accept`, `modify`, or `reject` for every finding in `.exam-prep/planning/decisions.json` and `.exam-prep/planning/decisions.md` (`scripts/review_flow.py adjudicate --budget-free`) with reason and evidence. Apply accepted/modified changes (never rejected deltas) and recheck priority traceability (`validate_priority_traceability`). Send major rewrites back to the fresh matching planner and require independent re-review of all material changes. Preserve draft and review separately from the final plan.

## Revision-bound approvals and final checks

- **Revision-bound gates.** Enforce active revision and stage before gated transitions (`scripts/review_flow.py` wrapping `scripts/intake.py`): block checklist build before `adjudicated_plan` approval and block publication before final `checklists` approval. Never reuse a prior revision's approval after a material revision bump. On any blocked transition or validation failure, preserve the last known good deliverables unchanged.
- **Final-check routing.** Log the selected policy and reason for every run:
  - **`automatic`** — runs a fresh final checker on high-risk conditions (`disputed_math`, `difficult_math`, `major_revision`, or `uncertain_coverage`). Low-risk runs still require independent draft review, deterministic validation, and parent semantic verification.
  - **`always`** — runs a fresh final checker on every new or materially revised output set.
  - **`scripts_only`** — omits the additional final checker, while still requiring independent draft review, deterministic validation, and parent semantic verification.
- **Final-check bundle and failures.** Use `scripts/review_flow.py final-check-outcome --budget-free` for module plan findings. Give the final checker the effective profile, ranked families and gaps, adjudication decisions, staged plan, deliverables, source references, and deterministic results. If a triggered `automatic` or requested `always` check cannot finish (missing, failed, or timed out), record `unverified_final_check`, identify the failed stage, and offer an approved retry—never report overall success or silently downgrade to `scripts_only`. A missing independent draft review blocks a verified result under every policy.
