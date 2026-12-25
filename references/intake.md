# The opening conversation (v1.2.0)

Resolve the subject root once before any write. Run `python3 "$S/scripts/inventory.py" --root "$ROOT" --check-conflicts --json` and inspect saved state, source metadata, and live host capabilities before asking questions. Never start analysis, overwrite an unrelated plan, or share material during discovery. Resolve aliases from the live catalog only — never assume pricing, vision support, speed, context limit, or effort from a model name, and never apply hardcoded vendor rankings.

## Numbered Quick and Advanced intake

Render **one continuous numbered sequence** (`1.`, `2.`, ..., `N.`) with one answerable decision per line, unnumbered section labels, lettered options (`A`, `B`, ...), compact model codes (`M1`, `M2`, ...), and visible defaults. Persist the key-to-number map in `.exam-prep/intake-map.json` via `python3 "$S/scripts/intake.py" --root "$ROOT"`.

- **Quick view (default):** Show only essential missing decisions (model setup, combined availability + net/gross prompt, scope, current level defaulting to `E Unknown`, strategy, execution, diagnostic defaulting to `A No`), plus any required destination, ambiguous source-role, inheritance, delegation, or cross-provider consent clarifications. Never hide a required decision or authorization behind a collapsed section.
- **Advanced view:** Expose all applicable controls in the same filtered form. Expanding Quick to Advanced appends new numbers without renumbering earlier items and suppresses the duplicate `availability_net_gross` question unless the Quick reply left net/gross ambiguous (in which case append exactly one follow-up number at the end).
- **Reply parsing:** Accept numbered replies, natural language, partial replies, `"accept defaults except ..."`, and `"rest defaults"`. Omitted Quick Q4 resolves to `E Unknown`; required unanswered decisions (such as strategy, execution, availability windows, missing subject, or required clarifications) stay unresolved. Reuse settled profile answers on update or resume, and surface only real conflicts.
- **No-exam & clarification rules:** Ambiguous filenames trigger numbered `source_role:<source_id>` clarifications and destination conflicts trigger a numbered `destination_conflict` clarification before sharing or writing. Declaring `"no previous exams"` (or zero exam candidates) suppresses `role_exam_reader`, `role_difficult_scan`, `instructor_continuity`, and `seen_exposure`, ignores stale reader selections, preserves `role_solution_specialist`, `max_workers`, and `retry_limit`, and records any promised future exam upload. Suppress `role_difficult_scan` when no exam pages require visual escalation.

## Model setup, inheritance, and consent

Display **Main agent** and **Fresh planner** above the form as inherited, read-only rows:

- `guaranteed_with_effort`: planner matches main agent's provider, model, and effort.
- `guaranteed_effort_unreported`: record `"inherited, effort unreported"` and leave observed effort unknown (`null`).
- `unavailable`: disclose the limitation before work starts and offer the guided manual workflow without silently switching.

Offer four mutually exclusive starting choices — **Economy**, **Balanced** (default), **Maximum quality**, and **Manual** — with independent per-role overrides for `exam_reader`, `difficult_scan`, `solution_specialist`, `reviewer`, `final_checker`, and role-scoped ordered `fallbacks`. Selecting Manual configures roles only; it does **not** switch execution style to manual.

Before dispatch, block:
- unsupported efforts (offer supported efforts or provider default explicitly),
- unavailable providers or models (name alternatives; no silent substitution),
- visually incapable models assigned to `difficult_scan`,
- cross-role fallbacks (a fallback scoped to one role cannot replace another),
- cross-provider transfers lacking an explicit per-provider grant (default `A No`; default denial triggers one targeted clarification, while an explicit denial stands without re-asking permission),
- inferred consent for external sharing, new spending, diagnostics, or destructive actions.

Keep **study strategy** (`A`/`B`), **execution** (`autonomous`/`interactive`), **solution depth** (`economy`/`balanced`/`max`, alias `maximum`), **answer visibility** (`none`/`hints`/`hints_and_answers`, alias `hints_answers`/`full`), and **diagnostic** (`none`/`live`/`self_scored`) strictly independent. Downstream helpers normalize `max_quality`/`maximum_quality`, `max`/`maximum`, and `hints_and_answers`/`hints_answers` interchangeably.

If a model disappears mid-run, pick only an approved compatible fallback for that same role; otherwise pause that role with a recovery instruction while independent work continues. If delegation capacity is `0`, disclose it and offer the guided manual route (`assets/web-skill/SKILL.md` or standalone browser workflow files) during intake without switching silently.

## Interactive approval gates and diagnostics

Persist approval state in `.exam-prep/state.json` across the six stages in order: `intake`, `course_map`, `evidence_synthesis`, `draft`, `adjudicated_plan`, and `checklists`.

- **Interactive mode:** Save pending status before waiting; rejecting a gate invalidates only that stage and downstream stages while preserving upstream approvals, and restarts resume at the exact rejected gate. Prior-revision approvals never satisfy a newer revision.
- **Autonomous mode:** Skip routine approvals. The only planned pause between intake and delivery is an opted-in **live diagnostic** run after `course_map` (using mapped concepts only and never held questions). With no usable curriculum, mark the diagnostic `unavailable` and continue without inventing scope. A self-scored diagnostic never pauses an autonomous run.
