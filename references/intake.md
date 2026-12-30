# One numbered intake

Resolve `--root` first per [`../SKILL.md`](../SKILL.md#core-rules), then run `python3 "$S/scripts/inventory.py" --root "$ROOT" --check-conflicts --json` and inspect saved state, source metadata, and live host capabilities before presenting the form.

## Discovery before the form

- Keep discovery strictly read-only: gather metadata without analyzing material, overwriting an unrelated plan, or sharing source content.
- Read model capabilities solely from live host metadata (pricing, vision support, speed, context limit, effort) and rank solely on measured role criteria.

## Numbered form and reply parsing

Render **one continuous numbered sequence** (`1.`, `2.`, ..., `N.`) with one answerable decision per line, unnumbered section labels, lettered options (`A`, `B`, ...), and visible defaults or suggested assignments. Persist the key-to-number map in `.exam-prep/intake-map.json` via `python3 "$S/scripts/intake.py" --root "$ROOT"`.

- **Clarifications first:** Infer the module name from profile, saved state, folder name, or source metadata. Keep every required decision and authorization visible (never behind a collapsed section), including destination conflicts (`destination_conflict`), module-name conflicts (`module_name`), ambiguous source roles (`source_role:<source_id>`), unavailable session inheritance, and zero-slot delegation clarifications.
- **Reply parsing:** Accept one-message replies combining bulk acceptance (`"accept suggestions"`, `"accept defaults"`, `"rest defaults"`, `"accept defaults except ..."`), individual overrides by role and model name (including `provider/model_id` and `effort`), numbered answers, and natural language.
- **Resume:** Reuse settled choices and suppress already-settled items; ask only about unresolved blockers or real conflicts.

## Preferences, exam guidance, and resume migration

- **Capture:** execution mode (`autonomous` / `interactive`), standalone output language (`A Arabic` / `B English` / `C French` only — original source titles stay verbatim across outputs), optional professor messages/hints, scope, exclusions, exam format, and (when past exams exist) `instructor_continuity`.
- **Zero prior knowledge:** Default to zero prior knowledge with zero prior-knowledge intake questions (mandatory or optional). Persist any student-mentioned known foundations from free text opportunistically as `mastered_topics`, kept separate from `exclusions`.
- **Upgrade/resume migration:** Ignore retired saved `strategy` values without prompting. Silently resolve saved `"custom"` language profiles to their base prose language (`arabic`, `english`, or `french`) and drop legacy mixing fields with disclosure; prompt only if unresolvable.
- **Omit retired questions:** strategy, timing, availability-window, diagnostic, solution-depth, answer-visibility, phone-layout, and render-retention.

## No-exam and role suppression

- **`"no previous exams"` (or zero exam candidates):** Suppress `role_exam_reader` and `instructor_continuity`, ignore stale exam-reader selections, keep `course_reader`, `td_tp_reader`, `reviewer`, `final_checker`, `max_workers`, and `retry_limit`, and record any promised future exam upload. Plan structure and omitted-report handling follow [`planning.md`](planning.md#parent-synthesis) and [`outputs.md`](outputs.md#exam-pattern-report).
- **Reader suppression:** Suppress `role_difficult_scan` only when no source needs visual escalation. Suppress `course_reader` or `td_tp_reader` when no matching materials (or ambiguous files) are present.

## Role assignment, inheritance, and ranking

Display the module name and disclose planner inheritance before work starts. Default the fresh planner to the exact main session unless the student supplies an **explicit intake override**.

- `guaranteed_with_effort`: planner matches the main agent's provider, model, and effort.
- `guaranteed_effort_unreported`: record `"inherited, effort unreported"` and leave observed effort unknown (`null`).
- `unavailable`: disclose the limitation before work starts and offer the guided manual workflow instead of switching silently.

List available models using only names and supported efforts. Render one compact **role-assignment table** with columns for role, target effort, suggested model, supported effort, and provider, containing applicable rows only (role targets below):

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

- **Ranking:** Rank per role by reasoning, vision, context window, extraction reliability, and cost. Match normalized effort labels first. On `minimal → low → medium → high → xhigh/max`, pick the next higher effort for High and the nearest for Medium. Disclose the provider default when efforts are unreported.
- **No-vision fallback:** Flag unresolved scans as evidence gaps and pick the best Medium non-vision final checker with an explicit manual preview requirement.
- **Override prompt:** Ask one numbered `role_assignments` question to accept suggestions or override on one line (e.g., `exam_reader: ModelX high, reviewer: ModelY high`).

## Consent, dispatch blockers, and fallbacks

Ask separately for each provider's sharing grant and for spending authorization; bulk acceptance grants neither.

Block dispatch until every condition passes:

- every applicable role has an assignment (and an effort when the model lists supported efforts),
- every chosen effort is supported by its model,
- every model name is available, known, and unambiguous (no model codes; no silent substitution),
- `difficult_scan` uses a visually capable model,
- every fallback is scoped to the same role (no cross-role fallbacks),
- every cross-provider transfer has an explicit per-provider grant (default `A No`),
- external sharing, new spending, and destructive actions have explicit consent (never inferred).

When rejecting an unsupported effort, list the supported efforts explicitly. For cross-provider transfers, a default `A No` denial triggers one targeted clarification; an explicit denial stands without re-asking permission.

Persist role-scoped ordered `fallbacks`, `max_workers`, `retry_limit`, `final_check_policy`, `spending_limit`, and capability disclosures.

- **Mid-run model disappearance:** Switch only to an approved compatible fallback for that same role; otherwise pause that role with a recovery instruction while independent work continues.
- **Zero delegation capacity (`0`):** Disclose it during intake and offer the guided manual route (`assets/web-skill/SKILL.md` or standalone browser workflow files) without switching silently.

## Interactive approval gates

Keep interactive review gates separate from intake. In **interactive** mode, persist approval state in `.exam-prep/state.json` across the six ordered stages: `intake` → `course_map` → `evidence_synthesis` → `draft` → `adjudicated_plan` → `checklists`.

- Save `pending` status before waiting.
- Rejecting a gate invalidates only that stage and downstream stages while preserving upstream approvals; restarts resume at the exact rejected gate.
- Require approvals bound to the active revision; prior-revision approvals never satisfy a newer revision.
- In **autonomous** mode, skip routine approvals per [`../SKILL.md`](../SKILL.md#core-rules).

**Done when:** `.exam-prep/intake-map.json`, `execution_mode`, output language, `mastered_topics`, exam guidance (plus `instructor_continuity` when exams exist), separate sharing/spending grants, applicable role assignments (or manual fallback), and (in interactive mode) active-revision gate state are persisted with zero unresolved blockers, dispatch-gate failures, or missing disclosures.
