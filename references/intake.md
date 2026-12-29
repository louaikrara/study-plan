# The opening conversation

Resolve the subject root once before any write. Run `python3 "$S/scripts/inventory.py" --root "$ROOT" --check-conflicts --json` and inspect saved state, source metadata, and live host capabilities before presenting the form. Never start analysis, overwrite an unrelated plan, or share material during discovery. Never assume pricing, vision support, speed, context limit, or effort from a model name, and never apply hardcoded vendor rankings.

## Single numbered intake form

Render **one continuous numbered sequence** (`1.`, `2.`, ..., `N.`) with one answerable decision per line, unnumbered section labels, lettered options (`A`, `B`, ...), and visible defaults or suggested assignments. Persist the key-to-number map in `.exam-prep/intake-map.json` via `python3 "$S/scripts/intake.py" --root "$ROOT"`.

- **Discovery and clarifications first:** Infer the module name from profile, saved state, folder name, or source metadata. Include destination conflicts (`destination_conflict`), module-name conflicts (`module_name`), ambiguous source roles (`source_role:<source_id>`), unavailable session inheritance, and zero-slot delegation clarifications in the same numbered form. Never hide a required decision or authorization behind a collapsed section.
- **Reply parsing and resume:** Accept one-message replies combining bulk acceptance (`"accept suggestions"`, `"accept defaults"`, `"rest defaults"`, `"accept defaults except ..."`), individual overrides by role and model name (including `provider/model_id` and `effort`), numbered answers, and natural language. On resume, reuse settled choices and suppress already-settled items; follow up only on unresolved blockers or real conflicts.
- **Required preferences and optional exam guidance:** Capture execution mode (`autonomous` / `interactive`), standalone output language (`A Arabic` / `B English` / `C French` only — preserve original source titles verbatim across outputs), optional professor messages/hints, scope, exclusions, exam format, and (when past exams exist) `instructor_continuity`. Assume zero prior knowledge by default with zero new intake questions (mandatory or optional); if the student mentions already-known foundations in free text, persist them opportunistically as `mastered_topics` separately from `exclusions`. On resume or upgrade, ignore retired saved `strategy` values without prompting, and silently resolve saved `"custom"` language profiles to their base prose language (`arabic`, `english`, or `french`) while dropping legacy mixing fields with disclosure (prompting only if unresolvable). Do not ask retired strategy, timing, availability-window, diagnostic, solution-depth, answer-visibility, phone-layout, or render-retention questions.
- **No-exam rules:** Declaring `"no previous exams"` (or zero exam candidates) suppresses `role_exam_reader` and `instructor_continuity`, ignores stale exam-reader selections, preserves `course_reader`, `td_tp_reader`, `reviewer`, `final_checker`, `max_workers`, and `retry_limit`, and records any promised future exam upload. No-exam plans still render the progressive two-section layout with the manual Essential milestone and the one-line empty-Section-2 disclosure when all in-scope work fits in Essential (80/20). Suppress `role_difficult_scan` only when no source needs visual escalation, and suppress `course_reader` or `td_tp_reader` when no matching materials (or ambiguous files) are present.

## Per-role model selection, inheritance, and consent

Display the module and disclose planner inheritance before work. Default to the exact main session unless the student gives an explicit intake override for the fresh planner.

- `guaranteed_with_effort`: planner matches main agent's provider, model, and effort.
- `guaranteed_effort_unreported`: record `"inherited, effort unreported"` and leave observed effort unknown (`null`).
- `unavailable`: disclose the limitation before work starts and offer the guided manual workflow without silently switching.

Keep the available-models list to names and supported efforts. Render one compact role-assignment table with role, target effort, suggested model, supported effort and provider. Include applicable rows only.

| Role | Target | Assignment |
| --- | --- | --- |
| Main orchestrator | High | Read-only current session, show actual effort |
| Course reader | Medium | Course map and foundations |
| TD/TP reader | Medium | Exercises and practical work |
| Exam reader | High | Past papers and corrections |
| Difficult scan reader | High + vision | Handwriting, scans and diagrams across all sources, even without exams |
| Fresh planner | Match main | Isolated draft using inherited settings or explicit override |
| Independent reviewer | High | Challenge all five audits |
| Final checker | Medium + vision | Verify staged outputs |

Rank per role by reasoning, vision, context window, extraction reliability and cost. Match normalized effort labels first. On the minimal → low → medium → high → xhigh/max ladder prefer the next higher effort for High and the nearest for Medium. Disclose provider default when efforts are unreported. Without vision, flag unresolved scans as evidence gaps and use the best Medium non-vision final checker with an explicit manual preview requirement.

Ask one numbered `role_assignments` question to accept suggestions or override on one line, e.g. `exam_reader: ModelX high, reviewer: ModelY high`. Ask separately for each provider's sharing grant and for spending authorization. Bulk acceptance never grants either.

Before dispatch, block:
- missing assignments for any applicable role (or missing effort when the model lists supported efforts),
- unsupported efforts (list supported efforts explicitly),
- unavailable, unknown, or ambiguous model names (no model codes; no silent substitution),
- visually incapable models assigned to `difficult_scan`,
- cross-role fallbacks (a fallback scoped to one role cannot replace another),
- cross-provider transfers lacking an explicit per-provider grant (default `A No`; default denial triggers one targeted clarification, while an explicit denial stands without re-asking permission),
- inferred consent for external sharing, new spending, or destructive actions.

Preserve role-scoped ordered `fallbacks`, `max_workers`, `retry_limit`, `final_check_policy`, `spending_limit`, and honest capability disclosures. If a model disappears mid-run, pick only an approved compatible fallback for that same role; otherwise pause that role with a recovery instruction while independent work continues. If delegation capacity is `0`, disclose it and offer the guided manual route (`assets/web-skill/SKILL.md` or standalone browser workflow files) during intake without switching silently.

## Interactive approval gates

Interactive review gates remain separate from intake. Persist approval state in `.exam-prep/state.json` across the six stages in order: `intake`, `course_map`, `evidence_synthesis`, `draft`, `adjudicated_plan`, and `checklists`.

- **Interactive mode:** Save pending status before waiting; rejecting a gate invalidates only that stage and downstream stages while preserving upstream approvals, and restarts resume at the exact rejected gate. Prior-revision approvals never satisfy a newer revision.
- **Autonomous mode:** Skip routine approvals and proceed directly from intake to delivery.
