"""Single-message intake, per-role model routing, and approval gates."""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any, NamedTuple

try:
    from scripts import markdown_lint, subject_state
except ImportError:
    import markdown_lint
    import subject_state

INTAKE_MAP_FILENAME = "intake-map.json"
ROLES: tuple[str, ...] = (
    "course_reader",
    "td_tp_reader",
    "exam_reader",
    "difficult_scan",
    "reviewer",
    "final_checker",
)
PLANNER_ROLE = "planner"
ROLE_LABELS: dict[str, str] = {
    "course_reader": "Course reader",
    "td_tp_reader": "TD/TP reader",
    "exam_reader": "Exam reader",
    "difficult_scan": "Difficult scan reader",
    "planner": "Fresh planner",
    "reviewer": "Independent reviewer",
    "final_checker": "Final checker",
}
ROLE_DESCRIPTIONS: dict[str, str] = {
    "course_reader": "Reads course materials to map topics, prerequisites, explanations, and page ranges.",
    "td_tp_reader": "Reads TD and TP sheets to map exercises, subparts, targeted skills, and locators.",
    "exam_reader": "Reads past exams and corrections to extract question types, variants, and citations.",
    "difficult_scan": (
        "Reads difficult, scanned, handwritten, or diagram-heavy sources "
        "(course, TD, TP, exam, correction) that need visual support."
    ),
    "planner": (
        "Drafts the study plan in a fresh context from the compact planning brief; "
        "matches the main agent's exact model and thinking effort by default unless explicitly overridden."
    ),
    "reviewer": "Independently reviews the draft study plan, priorities, recurrence, and references.",
    "final_checker": "Runs the final verification check on staged deliverables.",
}
APPROVAL_STAGES: tuple[str, ...] = (
    "intake",
    "course_map",
    "evidence_synthesis",
    "draft",
    "adjudicated_plan",
    "checklists",
)
_COST_TIER_ORDER: dict[str, int] = {"low": 0, "medium": 1, "high": 2}
_REASONING_TIER_ORDER: dict[str, int] = {
    "low": 0,
    "medium": 1,
    "high": 2,
    "xhigh": 3,
    "max": 3,
}
_EXTRACTION_TIER_ORDER: dict[str, int] = {"low": 0, "medium": 1, "high": 2}
_EFFORT_ALIASES: dict[str, str] = {
    "x-high": "xhigh",
    "x_high": "xhigh",
    "extra_high": "xhigh",
    "extra high": "xhigh",
    "x high": "xhigh",
    "extra-high": "xhigh",
    "maximum": "max",
}
_EFFORT_LADDER_RANK: dict[str, int] = {
    "minimal": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "xhigh": 4,
    "max": 4,
}
ROLE_TARGET_EFFORTS: dict[str, str] = {
    "course_reader": "medium",
    "td_tp_reader": "medium",
    "exam_reader": "high",
    "difficult_scan": "high",
    "reviewer": "high",
    "final_checker": "medium",
}
_EXAM_ROLES = frozenset({"exam", "correction"})
_TD_TP_ROLES = frozenset({"td", "tp"})
_VISUAL_CLASSIFICATIONS = frozenset({
    "scanned",
    "scan",
    "ordinary_scan",
    "handwritten",
    "dense_handwritten",
    "scanned_handwritten",
    "scanned_or_handwritten",
    "diagram_heavy",
    "diagram",
    "diagrams",
    "mixed",
    "image",
    "image_heavy",
    "photo",
})


class _InventoryRoleStatus(NamedTuple):
    has_courses: bool
    has_td_tp: bool
    has_exams: bool
    needs_visual: bool
    non_exam_visual: bool
_GENERIC_FOLDER_NAMES = frozenset({
    "tmp",
    "temp",
    "test",
    "subject",
    "module",
    "course",
    "courses",
    "files",
    "materials",
    "exam",
    "exams",
    "desktop",
    "downloads",
    "documents",
    "study-plan",
})
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def load_intake_map(root: str | Path) -> dict[str, Any] | None:
    """Load persisted .exam-prep/intake-map.json if present."""
    canonical = subject_state.resolve_subject_root(root)
    return _load_json(canonical / subject_state.STATE_DIR_NAME / INTAKE_MAP_FILENAME)


def save_intake_map(root: str | Path, form: dict[str, Any]) -> Path:
    """Atomically persist the intake question map to .exam-prep/intake-map.json."""
    state_dir = subject_state.ensure_state_dir(root)
    target = state_dir / INTAKE_MAP_FILENAME
    subject_state.atomic_write_json(target, form)
    return target


def _norm_name(value: Any) -> str:
    return value.strip().casefold() if isinstance(value, str) else ""


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def infer_module_name(
    root: str | Path | None,
    profile: dict[str, Any] | None,
    inventory: dict[str, Any] | None = None,
    saved_state: dict[str, Any] | None = None,
) -> tuple[str | None, str | None, list[str]]:
    """Infer module name from profile, saved state, folder name, or inventory metadata.

    Returns (inferred_name, source, conflict_candidates).
    """
    prof = profile or {}
    state = saved_state or {}

    prof_module = _clean_text(prof.get("module_name"))
    prof_subject = _clean_text(prof.get("subject"))
    state_name = _clean_text(state.get("subject_name"))

    distinct_named: list[str] = []
    seen_norm: set[str] = set()
    for cand in (prof_module, prof_subject, state_name):
        if cand is None:
            continue
        norm = _norm_name(cand)
        if norm not in seen_norm:
            seen_norm.add(norm)
            distinct_named.append(cand)

    if len(distinct_named) > 1:
        return (None, "conflict", distinct_named)

    if prof_module is not None:
        return (prof_module, "profile", [])
    if prof_subject is not None:
        return (prof_subject, "profile", [])
    if state_name is not None:
        return (state_name, "saved_state", [])

    if root is not None:
        folder_name = Path(root).resolve(strict=False).name.strip()
        if folder_name and _norm_name(folder_name) not in _GENERIC_FOLDER_NAMES:
            return (folder_name, "folder", [])

    inv_files = (inventory or {}).get("files") if isinstance(inventory, dict) else None
    if isinstance(inv_files, dict):
        meta_names: list[str] = []
        meta_seen: set[str] = set()
        for entry in inv_files.values():
            if not isinstance(entry, dict):
                continue
            cand = _clean_text(entry.get("module_name") or entry.get("course_title"))
            if cand is None:
                continue
            norm = _norm_name(cand)
            if norm not in meta_seen:
                meta_seen.add(norm)
                meta_names.append(cand)
        if len(meta_names) == 1:
            return (meta_names[0], "metadata", [])
        if len(meta_names) > 1:
            return (None, "conflict", meta_names)

    return (None, None, [])


def _entry_needs_visual_escalation(entry: dict[str, Any]) -> bool:
    if entry.get("needs_visual_escalation") is True:
        return True
    if entry.get("needs_visual_escalation") is False:
        return False
    if (
        entry.get("needs_vision") is True
        or entry.get("scanned") is True
        or entry.get("handwritten") is True
        or entry.get("diagram_heavy") is True
    ):
        return True
    for field in ("classification", "doc_class", "content_class"):
        raw = entry.get(field)
        if isinstance(raw, str):
            norm = raw.strip().casefold().replace("-", "_").replace(" ", "_").replace("/", "_")
            if norm in _VISUAL_CLASSIFICATIONS:
                return True
    return entry.get("file_type") == "image"


def _inventory_role_status(
    inventory: dict[str, Any] | None,
    profile: dict[str, Any],
) -> _InventoryRoleStatus:
    """Return role presence and visual-escalation flags from inventory and profile."""
    explicit_no_exams = profile.get("has_exams") is False or profile.get("no_previous_exams") is True
    files = (inventory or {}).get("files") if isinstance(inventory, dict) else None
    if not isinstance(files, dict) or not files:
        has_exams = False if explicit_no_exams else bool(profile.get("has_exams", False))
        needs_visual = bool(profile.get("needs_visual_escalation", False))
        non_exam_visual = needs_visual and not has_exams
        return _InventoryRoleStatus(True, True, has_exams, needs_visual, non_exam_visual)

    has_course_file = False
    has_td_tp_file = False
    has_ambiguous = False
    exam_entries: list[dict[str, Any]] = []
    non_exam_entries: list[dict[str, Any]] = []
    for entry in files.values():
        if not isinstance(entry, dict):
            continue
        if entry.get("excluded") is True:
            continue
        role = entry.get("role")
        if role == "exclude":
            continue
        if role == "course":
            has_course_file = True
            non_exam_entries.append(entry)
        elif role in _TD_TP_ROLES:
            has_td_tp_file = True
            non_exam_entries.append(entry)
        elif role in _EXAM_ROLES:
            exam_entries.append(entry)
        elif role == "ambiguous" or entry.get("role_ambiguous") is True:
            has_ambiguous = True
            non_exam_entries.append(entry)

    has_courses = has_course_file or has_ambiguous
    has_td_tp = has_td_tp_file or has_ambiguous
    non_exam_visual = any(_entry_needs_visual_escalation(entry) for entry in non_exam_entries)

    if explicit_no_exams or not exam_entries:
        return _InventoryRoleStatus(has_courses, has_td_tp, False, non_exam_visual, non_exam_visual)

    exam_visual = any(_entry_needs_visual_escalation(entry) for entry in exam_entries)
    return _InventoryRoleStatus(has_courses, has_td_tp, True, non_exam_visual or exam_visual, non_exam_visual)


def _stale_roles_without_exams(non_exam_visual: bool) -> tuple[str, ...]:
    return ("exam_reader",) if non_exam_visual else ("exam_reader", "difficult_scan")


def _applicable_roles(
    *,
    has_courses: bool,
    has_td_tp: bool,
    has_exams: bool,
    needs_visual: bool,
) -> list[str]:
    roles: list[str] = []
    if has_courses:
        roles.append("course_reader")
    if has_td_tp:
        roles.append("td_tp_reader")
    if has_exams:
        roles.append("exam_reader")
    if needs_visual:
        roles.append("difficult_scan")
    roles.append("reviewer")
    roles.append("final_checker")
    return roles


def _normalize_tier(value: Any, allowed: dict[str, int]) -> str | None:
    if not isinstance(value, str):
        return None
    norm = value.strip().casefold()
    return norm if norm in allowed else None


def _normalize_context_window(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _build_model_catalog(capabilities: dict[str, Any]) -> list[dict[str, Any]]:
    main = capabilities.get("main_agent") or {}
    main_provider = main.get("provider")
    catalog: list[dict[str, Any]] = []
    for raw in capabilities.get("providers") or []:
        if not isinstance(raw, dict):
            continue
        provider = str(raw.get("provider", ""))
        efforts = [str(e) for e in (raw.get("supported_efforts") or [])]
        model_id = str(raw.get("model_id", ""))
        display_name = str(raw.get("display_name") or model_id)
        cost_tier = _normalize_tier(raw.get("cost_tier"), _COST_TIER_ORDER)
        reasoning_tier = _normalize_tier(normalize_effort_label(str(raw.get("reasoning_tier"))), _REASONING_TIER_ORDER)
        if reasoning_tier is None:
            reasoning_tier = cost_tier
        vision = raw.get("vision") if isinstance(raw.get("vision"), bool) else None
        context_window = _normalize_context_window(raw.get("context_window"))
        extraction_reliability = _normalize_tier(raw.get("extraction_reliability"), _EXTRACTION_TIER_ORDER)
        catalog.append({
            "provider": provider,
            "model_id": model_id,
            "display_name": display_name,
            "supported_efforts": efforts,
            "reasoning_tier": reasoning_tier,
            "vision": vision,
            "context_window": context_window,
            "extraction_reliability": extraction_reliability,
            "cost_tier": cost_tier,
            "price": raw.get("price"),
            "available": bool(raw.get("available", True)),
            "requires_sharing_consent": bool(main_provider and provider != main_provider),
            "new_spending_required": bool(raw.get("new_spending_required")),
            "supports_cancellation": raw.get("supports_cancellation"),
        })
    return catalog


def normalize_effort_label(value: str) -> str:
    cleaned = value.strip().casefold()
    return _EFFORT_ALIASES.get(cleaned, cleaned)


def reasoning_rank(value: Any) -> int:
    return _REASONING_TIER_ORDER.get(normalize_effort_label(str(value)), -1)


def effort_rank(value: Any) -> int:
    return _EFFORT_LADDER_RANK.get(normalize_effort_label(str(value)), -1)


def efforts_equal(first: Any, second: Any) -> bool:
    if first is None and second is None:
        return True
    if first is None or second is None:
        return False
    return normalize_effort_label(str(first)) == normalize_effort_label(str(second))


def match_supported_effort(supported_efforts: list[str], requested_effort: str) -> str | None:
    norm_req = normalize_effort_label(str(requested_effort))
    return next((s for s in supported_efforts if normalize_effort_label(s) == norm_req), None)


def requires_new_spending(pair: dict[str, Any], provider_entry: dict[str, Any] | None = None) -> bool:
    return bool(pair.get("new_spending_required") or (provider_entry and provider_entry.get("new_spending_required")))


def _normalize_effort_label(value: str) -> str:
    return normalize_effort_label(value)


def _match_effort(entry: dict[str, Any] | None, requested: str) -> tuple[str | None, str | None]:
    """Match requested effort by normalized label or deterministic ladder fallback."""
    if entry is None:
        return (None, None)
    efforts = [str(e) for e in (entry.get("supported_efforts") or []) if str(e).strip()]
    display = entry.get("display_name") or entry.get("model_id") or "model"
    if not efforts:
        return (
            None,
            f"Model '{display}' does not report supported efforts; using provider default for requested '{requested}' effort.",
        )

    target_norm = _normalize_effort_label(requested)
    for raw in efforts:
        if _normalize_effort_label(raw) == target_norm:
            return (raw, None)

    target_rank = _EFFORT_LADDER_RANK.get(target_norm)
    ranked: list[tuple[int, int, str]] = []
    for idx, raw in enumerate(efforts):
        rank = _EFFORT_LADDER_RANK.get(_normalize_effort_label(raw))
        if rank is not None:
            ranked.append((rank, idx, raw))

    if target_rank is None or not ranked:
        return (
            None,
            f"Model '{display}' supported efforts {efforts} do not match '{requested}'; using provider default.",
        )

    chosen: str | None = None
    same_rank = [item for item in ranked if item[0] == target_rank]
    if same_rank:
        chosen = same_rank[0][2]
    elif target_rank >= _EFFORT_LADDER_RANK["high"]:
        higher = [item for item in ranked if item[0] > target_rank]
        if higher:
            chosen = min(higher, key=lambda item: (item[0] - target_rank, item[1]))[2]
        else:
            lower = [item for item in ranked if item[0] < target_rank]
            if lower:
                chosen = min(lower, key=lambda item: (target_rank - item[0], item[1]))[2]
    else:
        chosen = min(
            ranked,
            key=lambda item: (abs(item[0] - target_rank), 0 if item[0] > target_rank else 1, item[1]),
        )[2]

    if chosen is None:
        return (
            None,
            f"Model '{display}' supported efforts {efforts} do not match '{requested}'; using provider default.",
        )
    return (
        chosen,
        f"Requested effort '{requested}' is not listed for '{display}'; selected '{chosen}'.",
    )


def _tier_rank(
    entry: dict[str, Any],
    field: str = "cost_tier",
    order: dict[str, int] = _COST_TIER_ORDER,
) -> tuple[int, int]:
    tier = entry.get(field)
    if isinstance(tier, str) and tier in order:
        val = order[tier]
        return (0, val if field == "cost_tier" else -val)
    return (1, 0)


def _context_rank(entry: dict[str, Any]) -> tuple[int, int]:
    ctx = entry.get("context_window")
    if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
        return (0, -ctx)
    return (1, 0)


def _format_role_pair(entry: dict[str, Any] | None, effort: str | None) -> dict[str, Any] | None:
    if entry is None:
        return None
    return {
        "provider": entry["provider"],
        "model_id": entry["model_id"],
        "display_name": entry["display_name"],
        "effort": effort,
        "requires_sharing_consent": entry["requires_sharing_consent"],
    }


def _select_candidate(
    pool: list[dict[str, Any]],
    *,
    role: str = "course_reader",
    require_vision: bool = False,
    prefer_vision: bool = False,
    prefer_different_from: str | None = None,
    same_provider_first: bool = True,
) -> dict[str, Any] | None:
    candidates = [e for e in pool if e["available"]]
    if require_vision:
        candidates = [e for e in candidates if e.get("vision") is True]
    if not candidates:
        return None

    def sort_key(item: tuple[int, dict[str, Any]]) -> tuple[Any, ...]:
        idx, entry = item
        consent_penalty = 1 if (same_provider_first and entry["requires_sharing_consent"]) else 0
        vision_penalty = 0 if (not prefer_vision or entry.get("vision") is True) else 1
        same_model_penalty = 1 if (prefer_different_from and entry["model_id"] == prefer_different_from) else 0
        reasoning_key = _tier_rank(entry, "reasoning_tier", _REASONING_TIER_ORDER)
        extraction_key = _tier_rank(entry, "extraction_reliability", _EXTRACTION_TIER_ORDER)
        context_key = _context_rank(entry)
        cost_key = _tier_rank(entry, "cost_tier", _COST_TIER_ORDER)

        if role in {"exam_reader", "difficult_scan"}:
            return (consent_penalty, vision_penalty, reasoning_key, extraction_key, context_key, cost_key, idx)
        if role == "reviewer":
            return (
                consent_penalty,
                vision_penalty,
                reasoning_key,
                same_model_penalty,
                context_key,
                extraction_key,
                cost_key,
                idx,
            )
        return (consent_penalty, vision_penalty, extraction_key, context_key, cost_key, reasoning_key, idx)

    return min(enumerate(candidates), key=sort_key)[1]


def _suggest_roles(
    catalog: list[dict[str, Any]],
    applicable_roles: list[str],
) -> tuple[dict[str, dict[str, Any] | None], list[str], list[str]]:
    """Suggest an independent supported model name and effort for each applicable role."""
    suggestions: dict[str, dict[str, Any] | None] = {}
    extra_limits: list[str] = []
    disclosures: list[str] = []

    def add_disclosure(message: str) -> None:
        if message not in disclosures:
            disclosures.append(message)

    def assign(role: str, choice: dict[str, Any] | None) -> None:
        target = ROLE_TARGET_EFFORTS[role]
        effort, effort_note = _match_effort(choice, target)
        pair = _format_role_pair(choice, effort)
        if pair is not None and effort_note:
            pair["effort_disclosure"] = effort_note
        suggestions[role] = pair
        if effort_note:
            add_disclosure(effort_note)

    course_choice = _select_candidate(catalog, role="course_reader")
    if "course_reader" in applicable_roles:
        assign("course_reader", course_choice)

    td_tp_choice = _select_candidate(catalog, role="td_tp_reader")
    if "td_tp_reader" in applicable_roles:
        assign("td_tp_reader", td_tp_choice)

    exam_choice: dict[str, Any] | None = None
    if "exam_reader" in applicable_roles:
        exam_choice = _select_candidate(catalog, role="exam_reader")
        assign("exam_reader", exam_choice)

    if "difficult_scan" in applicable_roles:
        scan_choice = _select_candidate(catalog, role="difficult_scan", require_vision=True)
        assign("difficult_scan", scan_choice)
        if scan_choice is None:
            extra_limits.append("no_vision_model_available")
            add_disclosure(
                "No vision-capable model is available for Difficult scan reader; "
                "affected scanned, handwritten, or diagram-heavy sources will be surfaced as evidence gaps."
            )

    ref_model = (exam_choice or course_choice or td_tp_choice)
    if "reviewer" in applicable_roles:
        reviewer_choice = _select_candidate(
            catalog,
            role="reviewer",
            prefer_different_from=ref_model["model_id"] if ref_model else None,
        )
        assign("reviewer", reviewer_choice)

    if "final_checker" in applicable_roles:
        checker_choice = _select_candidate(catalog, role="final_checker", prefer_vision=True)
        assign("final_checker", checker_choice)
        if checker_choice is None or checker_choice.get("vision") is not True:
            extra_limits.append("final_checker_manual_preview_required")
            fc_pair = suggestions.get("final_checker")
            if fc_pair is not None:
                fc_pair["manual_preview_check_required"] = True
                effort_desc = (
                    f"{fc_pair['effort']} effort" if fc_pair.get("effort") else "provider default effort"
                )
                has_cross_provider_vision = any(
                    e["available"] and e.get("vision") is True and e.get("requires_sharing_consent")
                    for e in catalog
                )
                if has_cross_provider_vision:
                    add_disclosure(
                        "No same-provider vision-capable model was selected for Final checker "
                        "(a vision model exists on another provider requiring sharing consent); "
                        f"assigned the best same-provider non-vision candidate at {effort_desc} "
                        "— manual preview check is required."
                    )
                else:
                    add_disclosure(
                        "No vision-capable model is available for Final checker; "
                        f"assigned the best non-vision candidate at {effort_desc} "
                        "— manual preview check is required."
                    )
            else:
                add_disclosure(
                    "No vision-capable model is available for Final checker; "
                    "manual preview check is required."
                )

    return (suggestions, extra_limits, disclosures)


def _planner_matches_main_agent(pair: dict[str, Any], main_agent: dict[str, Any] | None) -> bool:
    if not isinstance(main_agent, dict):
        return False
    main_prov = str(main_agent.get("provider") or "").strip()
    main_model = str(main_agent.get("model_id") or "").strip()
    main_effort = main_agent.get("effort") if "effort" in main_agent else main_agent.get("requested_effort")
    if not main_prov or not main_model:
        return False
    if str(pair.get("provider") or "").strip() != main_prov:
        return False
    if str(pair.get("model_id") or "").strip() != main_model:
        return False
    return efforts_equal(pair.get("effort"), main_effort)


def _default_planner_suggestion(capabilities: dict[str, Any]) -> dict[str, Any] | None:
    """Mirror the main orchestrator's exact model and thinking effort without downgrading."""
    main = capabilities.get("main_agent") if isinstance(capabilities.get("main_agent"), dict) else {}
    provider = str(main.get("provider") or "").strip()
    model_id = str(main.get("model_id") or "").strip()
    if not provider or not model_id:
        return None
    display_name = str(main.get("display_name") or model_id)
    effort = main.get("effort") if "effort" in main else main.get("requested_effort")
    return {
        "provider": provider,
        "model_id": model_id,
        "display_name": display_name,
        "effort": effort,
        "requires_sharing_consent": False,
        "matches_main_agent": True,
        "overridden": False,
    }


def _format_pair_display(pair: dict[str, Any] | None) -> str:
    if not isinstance(pair, dict):
        return "none available"
    name = pair.get("display_name") or pair.get("model_id") or "unknown"
    effort = pair.get("effort")
    effort_text = str(effort) if effort else "provider default"
    return f"{name} {effort_text}"


def _build_role_assignment_table(
    *,
    applicable_roles: list[str],
    suggested_roles: dict[str, dict[str, Any] | None],
    settled_roles: dict[str, Any],
    read_only_roles: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build ordered rows for the compact intake role-assignment table."""
    main_row = next((r for r in read_only_roles if r.get("role") == "main_agent"), None)
    planner_ro = next((r for r in read_only_roles if r.get("role") == "fresh_planner"), None)
    planner_defaults_to_main = bool(settled_roles and not isinstance(settled_roles.get(PLANNER_ROLE), dict))
    rows: list[dict[str, Any]] = []

    if main_row is not None:
        main_effort = main_row.get("requested_effort") or main_row.get("observed_effort")
        rows.append({
            "role": "main_agent",
            "label": "Main orchestrator",
            "target_effort": str(main_effort) if main_effort else "unreported",
            "suggested_model": main_row.get("display_name") or main_row.get("model_id"),
            "suggested_effort": main_row.get("observed_effort") or main_row.get("requested_effort"),
            "provider": main_row.get("provider"),
            "read_only": True,
            "status": "read_only",
            "description": "Current session orchestrator (read-only).",
        })

    def append_role_row(role: str) -> None:
        settled = settled_roles.get(role) if isinstance(settled_roles.get(role), dict) else None
        sugg = suggested_roles.get(role)
        is_planner = role == PLANNER_ROLE
        if is_planner:
            main_eff = (
                (main_row.get("requested_effort") or main_row.get("observed_effort"))
                if main_row is not None
                else None
            )
            target_effort = str(main_eff) if main_eff else "unreported"
        else:
            target_effort = ROLE_TARGET_EFFORTS[role]

        source: dict[str, Any] | None = None
        status = "missing"
        if settled is not None:
            source = settled
            status = "overridden" if (is_planner and settled.get("overridden")) else "settled"
        elif isinstance(sugg, dict):
            source = sugg
            status = "default" if (is_planner and planner_defaults_to_main) else "suggested"
        elif is_planner and planner_ro is not None:
            source = planner_ro
            status = "default" if planner_defaults_to_main else "suggested"

        eff: Any = None
        if source is not None:
            eff = (
                source.get("effort")
                if "effort" in source
                else (source.get("requested_effort") or source.get("observed_effort"))
            )
        rows.append({
            "role": role,
            "label": ROLE_LABELS[role],
            "target_effort": target_effort,
            "suggested_model": (source.get("display_name") or source.get("model_id")) if source else None,
            "suggested_effort": eff,
            "provider": source.get("provider") if source else None,
            "read_only": False,
            "status": status,
            "description": ROLE_DESCRIPTIONS[role],
        })

    planner_present = (
        isinstance(settled_roles.get(PLANNER_ROLE), dict)
        or isinstance(suggested_roles.get(PLANNER_ROLE), dict)
        or planner_ro is not None
    )
    for role in ROLES:
        if role == "reviewer" and planner_present:
            append_role_row(PLANNER_ROLE)
        if role in applicable_roles:
            append_role_row(role)
    return rows


def _format_table_model_cell(row: dict[str, Any]) -> str:
    model = row.get("suggested_model")
    if not model:
        return "none available"
    effort = row.get("suggested_effort")
    effort_text = str(effort) if effort else "provider default"
    status = row.get("status")
    if status == "read_only":
        return f"{model} ({effort_text}, read-only)"
    if status == "settled":
        return f"{model} ({effort_text}, settled)"
    if status == "overridden":
        return f"{model} ({effort_text}, overridden)"
    if status == "default":
        return f"{model} ({effort_text}, matches main)"
    return f"{model} ({effort_text})"


def _build_read_only_roles(capabilities: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    main = capabilities.get("main_agent") or {}
    provider = str(main.get("provider") or "unknown")
    model_id = str(main.get("model_id") or "unknown")
    display_name = str(main.get("display_name") or model_id)
    req_effort = main.get("effort")
    obs_effort = main.get("observed_effort")
    inheritance = str(capabilities.get("session_inheritance") or "unavailable")
    limitations: list[str] = []

    main_row = {
        "role": "main_agent",
        "label": "Main agent",
        "read_only": True,
        "provider": provider,
        "model_id": model_id,
        "display_name": display_name,
        "requested_effort": req_effort,
        "observed_effort": obs_effort,
        "status_label": "current session, read-only",
    }

    if inheritance == "guaranteed_with_effort":
        planner_row = {
            "role": "fresh_planner",
            "label": "Fresh planner",
            "read_only": True,
            "provider": provider,
            "model_id": model_id,
            "display_name": display_name,
            "requested_effort": req_effort,
            "observed_effort": obs_effort,
            "inheritance_mode": inheritance,
            "status_label": "inherited",
            "disclosed_limitation": None,
            "manual_route_offered": False,
        }
    elif inheritance == "guaranteed_effort_unreported":
        planner_row = {
            "role": "fresh_planner",
            "label": "Fresh planner",
            "read_only": True,
            "provider": provider,
            "model_id": model_id,
            "display_name": display_name,
            "requested_effort": req_effort,
            "observed_effort": None,
            "inheritance_mode": inheritance,
            "status_label": "inherited, effort unreported",
            "disclosed_limitation": "Host guarantees session inheritance but does not report effort.",
            "manual_route_offered": False,
        }
    else:
        limitation = (
            "Host cannot guarantee that a fresh planner matches the main agent's "
            "provider, model, and effort; guided manual workflow is available."
        )
        limitations.append("session_inheritance_unavailable")
        planner_row = {
            "role": "fresh_planner",
            "label": "Fresh planner",
            "read_only": True,
            "provider": provider,
            "model_id": model_id,
            "display_name": display_name,
            "requested_effort": req_effort,
            "observed_effort": None,
            "inheritance_mode": "unavailable",
            "status_label": "unavailable",
            "disclosed_limitation": limitation,
            "manual_route_offered": True,
        }
    return ([main_row, planner_row], limitations)


def _choice_options(items: list[tuple[str, str, Any]], *, default_value: Any = None) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    for idx, (letter, label, value) in enumerate(items):
        code = letter or _LETTERS[idx]
        options.append({
            "code": code,
            "label": label,
            "value": value,
            "is_default": default_value is not None and value == default_value,
        })
    return options


def _format_default_display(q: dict[str, Any]) -> str:
    if q.get("default") is None:
        return "required" if q.get("required") else "none"
    for opt in q.get("options") or []:
        if opt.get("value") == q.get("default"):
            return f"{opt['code']} {opt['label']}"
    return str(q["default"])


def _make_question(
    *,
    key: str,
    section: str,
    prompt: str,
    kind: str,
    options: list[dict[str, Any]] | None = None,
    default: Any = None,
    required: bool = False,
    consent_sensitive: bool = False,
    role: str | None = None,
    description: str | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    q: dict[str, Any] = {
        "key": key,
        "section": section,
        "prompt": prompt,
        "kind": kind,
        "options": options or [],
        "default": default,
        "required": required,
        "consent_sensitive": consent_sensitive,
    }
    if role is not None:
        q["role"] = role
    if description is not None:
        q["description"] = description
    if meta:
        q["meta"] = dict(meta)
    return q


def _host_limitations(capabilities: dict[str, Any], base_limits: list[str]) -> list[str]:
    limits = list(base_limits)
    cap = capabilities.get("concurrency_cap", 5)
    if cap == 0:
        limits.append("zero_delegation_slots")
    elif cap < 5:
        limits.append("host_cap_below_5")
    if capabilities.get("delivery_mode") == "group_only":
        limits.append("group_only_delivery")
    if capabilities.get("cancellation_mode") in {"fail", "unsupported"}:
        limits.append("no_cancellation")
    if capabilities.get("callbacks_enabled") is False:
        limits.append("no_callbacks")
    if capabilities.get("strict_spending_cap_enforced") is False:
        limits.append("strict_spending_cap_unenforced")
    return limits


def _ambiguous_sources(inventory: dict[str, Any] | None) -> list[dict[str, Any]]:
    files = (inventory or {}).get("files") if isinstance(inventory, dict) else None
    if not isinstance(files, dict):
        return []
    result: list[dict[str, Any]] = []
    for locator in sorted(files):
        entry = files[locator]
        if isinstance(entry, dict) and (entry.get("role_ambiguous") is True or entry.get("role") == "ambiguous"):
            result.append(entry)
    return result


def _additional_providers(catalog: list[dict[str, Any]]) -> list[str]:
    providers: list[str] = []
    for entry in catalog:
        if entry["requires_sharing_consent"]:
            prov = entry["provider"]
            if prov not in providers:
                providers.append(prov)
    return providers


def build_intake_form(
    profile: dict[str, Any] | None,
    inventory: dict[str, Any] | None,
    capabilities: dict[str, Any],
    conflicts: list[dict[str, str]] | None = None,
    *,
    root: str | Path | None = None,
    saved_state: dict[str, Any] | None = None,
    persist: bool = False,
) -> dict[str, Any]:
    """Build the single numbered intake form with stable key-to-number map."""
    prof = dict(profile or {})
    state = saved_state
    if state is None and root is not None:
        state = _load_json(
            subject_state.resolve_subject_root(root) / subject_state.STATE_DIR_NAME / "state.json"
        )

    inferred_name, name_source, name_conflict_candidates = infer_module_name(
        root, prof, inventory, saved_state=state
    )
    has_courses, has_td_tp, has_exams, needs_visual, non_exam_visual = _inventory_role_status(inventory, prof)
    applicable_roles = _applicable_roles(
        has_courses=has_courses,
        has_td_tp=has_td_tp,
        has_exams=has_exams,
        needs_visual=needs_visual,
    )
    promised_future_exams = bool(prof.get("promised_future_exams", False))
    catalog = _build_model_catalog(capabilities)
    suggested_roles, sugg_limits, sugg_disclosures = _suggest_roles(catalog, applicable_roles)
    planner_suggestion = _default_planner_suggestion(capabilities)
    suggested_roles[PLANNER_ROLE] = planner_suggestion
    read_only_roles, base_limits = _build_read_only_roles(capabilities)
    limitations = _host_limitations(capabilities, [*base_limits, *sugg_limits])

    host_cap = int(capabilities.get("concurrency_cap", 5))
    effective_cap = min(5, max(0, host_cap))
    grants = prof.get("grants") if isinstance(prof.get("grants"), dict) else {}

    questions: list[dict[str, Any]] = []
    suppressed: list[dict[str, str]] = []

    def record_suppressed(key: str, reason: str) -> None:
        suppressed.append({"key": key, "reason": reason})

    reused_keys: list[str] = []
    disclosures: list[str] = list(sugg_disclosures)
    legacy_lang = markdown_lint.resolve_legacy_language(
        prof.get("output_language"),
        prof.get("language_mix_instructions"),
    )
    if legacy_lang["disclosure"]:
        disclosures.append(str(legacy_lang["disclosure"]))
    settled_roles = prof.get("role_selections")
    if not isinstance(settled_roles, dict):
        settled_roles = prof.get("roles") if isinstance(prof.get("roles"), dict) else {}

    def is_settled(key: str) -> bool:
        if key == "output_language":
            return bool(legacy_lang["resolved"])
        if key in prof and prof[key] is not None:
            if isinstance(prof[key], str) and not prof[key].strip():
                return False
            return True
        return False

    def record_reused(key: str) -> None:
        reused_keys.append(key)
        record_suppressed(key, "already_settled")

    # Clarifications (always surfaced together in the same numbered form).
    if conflicts:
        questions.append(_make_question(
            key="destination_conflict",
            section="Clarifications",
            prompt="Existing unrelated plan or deliverable found at destination. How should we proceed?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Use a separate module directory", "separate_dir"),
                ("B", "Preserve existing files and stop", "abort"),
                ("C", "Explicitly adopt this directory after review", "confirm_existing"),
            ]),
            default=None,
            required=True,
            consent_sensitive=True,
            meta={"conflicts": list(conflicts)},
        ))

    if name_conflict_candidates:
        opts = [
            (_LETTERS[idx], cand, cand)
            for idx, cand in enumerate(name_conflict_candidates[:len(_LETTERS)])
        ]
        questions.append(_make_question(
            key="module_name",
            section="Clarifications",
            prompt="Conflicting module names found. Which module name should we use?",
            kind="single_choice",
            options=_choice_options(opts),
            default=None,
            required=True,
            meta={"conflict_candidates": list(name_conflict_candidates)},
        ))
    elif name_source == "profile" and inferred_name is not None:
        record_reused("module_name")
    elif inferred_name is not None:
        questions.append(_make_question(
            key="module_name",
            section="Clarifications",
            prompt=f"Module name (inferred from {name_source}: {inferred_name})?",
            kind="text",
            default=inferred_name,
            required=False,
        ))
    else:
        questions.append(_make_question(
            key="module_name",
            section="Clarifications",
            prompt="What is the module name?",
            kind="text",
            default=None,
            required=True,
        ))

    for src in _ambiguous_sources(inventory):
        sid = str(src.get("source_id") or src.get("locator"))
        loc = str(src.get("locator") or sid)
        questions.append(_make_question(
            key=f"source_role:{sid}",
            section="Clarifications",
            prompt=f"What source role is '{loc}' ({sid})?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Course", "course"),
                ("B", "TD / tutorial", "td"),
                ("C", "TP / practical", "tp"),
                ("D", "Past exam", "exam"),
                ("E", "Correction / key", "correction"),
                ("F", "Exclude", "exclude"),
            ]),
            default=None,
            required=True,
            meta={"source_id": sid, "locator": loc},
        ))

    if capabilities.get("session_inheritance") == "unavailable":
        questions.append(_make_question(
            key="session_inheritance_route",
            section="Clarifications",
            prompt="Host cannot guarantee a matching fresh planner. Choose how to proceed?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Switch to guided manual workflow", "manual_workflow"),
                ("B", "Stop here without switching", "abort"),
            ]),
            default=None,
            required=True,
        ))

    if effective_cap == 0:
        questions.append(_make_question(
            key="delegation_unavailable_route",
            section="Clarifications",
            prompt="Host supports 0 delegated workers. Switch to guided manual workflow?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Switch to guided manual workflow", "manual_workflow"),
                ("B", "Stop here without switching", "abort"),
            ]),
            default=None,
            required=True,
        ))

    # Agent roles: compact role-assignment table + single numbered accept/override question.
    pending_roles: list[str] = []
    for role in ROLES:
        if role not in applicable_roles:
            if role == "exam_reader":
                reason = "no_previous_exams"
            elif role == "difficult_scan":
                reason = "no_visual_escalation"
            elif role == "course_reader":
                reason = "no_course_materials"
            else:
                reason = "no_td_tp_materials"
            record_suppressed(f"role_{role}", reason)
            continue
        if isinstance(settled_roles.get(role), dict):
            record_reused(f"role_{role}")
            continue
        pending_roles.append(role)

    if isinstance(settled_roles.get(PLANNER_ROLE), dict):
        record_reused(f"role_{PLANNER_ROLE}")
    elif settled_roles:
        record_suppressed(f"role_{PLANNER_ROLE}", "defaults_to_main_agent")
    elif planner_suggestion is not None:
        pending_roles.append(PLANNER_ROLE)

    role_assignment_table = _build_role_assignment_table(
        applicable_roles=applicable_roles,
        suggested_roles=suggested_roles,
        settled_roles=settled_roles,
        read_only_roles=read_only_roles,
    )
    if pending_roles:
        any_missing_suggestion = any(suggested_roles.get(role) is None for role in pending_roles)
        editable_roles = [r["role"] for r in role_assignment_table if not r.get("read_only")]
        questions.append(_make_question(
            key="role_assignments",
            section="Agent roles",
            prompt=(
                "Accept all suggested role assignments or override roles on one line "
                "(e.g. `exam_reader: ModelX high, reviewer: ModelY high`)."
            ),
            kind="role_assignments",
            options=_choice_options([
                ("A", "Accept all suggested roles", "accept_suggested"),
            ], default_value=None if any_missing_suggestion else "accept_suggested"),
            default=None if any_missing_suggestion else "accept_suggested",
            required=any_missing_suggestion,
            meta={
                "pending_roles": pending_roles,
                "editable_roles": editable_roles,
            },
        ))

    if effective_cap >= 1:
        if is_settled("max_workers"):
            record_reused("max_workers")
        else:
            questions.append(_make_question(
                key="max_workers",
                section="Agent roles",
                prompt=f"How many delegated workers may run at once? (1-{effective_cap})",
                kind="integer",
                default=effective_cap,
                meta={"min": 1, "max": effective_cap},
            ))
    else:
        record_suppressed("max_workers", "zero_delegation_slots")

    if is_settled("fallbacks"):
        record_reused("fallbacks")
    else:
        questions.append(_make_question(
            key="fallbacks",
            section="Agent roles",
            prompt="Which fallbacks are allowed for each role? List ordered pairs by role name.",
            kind="fallbacks",
            default={},
        ))
    if is_settled("retry_limit"):
        record_reused("retry_limit")
    else:
        questions.append(_make_question(
            key="retry_limit",
            section="Agent roles",
            prompt="How many replacement attempts per failed batch?",
            kind="integer",
            default=2,
            meta={"min": 0, "max": 5},
        ))
    if is_settled("final_check_policy"):
        record_reused("final_check_policy")
    else:
        questions.append(_make_question(
            key="final_check_policy",
            section="Agent roles",
            prompt="How should the final check run?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Automatic", "automatic"),
                ("B", "Always", "always"),
                ("C", "Scripts only", "scripts_only"),
            ], default_value="automatic"),
            default="automatic",
        ))

    for prov in _additional_providers(catalog):
        if prov in grants and grants[prov] in {True, False, "granted", "denied"}:
            record_reused(f"provider_grant:{prov}")
            continue
        questions.append(_make_question(
            key=f"provider_grant:{prov}",
            section="Agent roles",
            prompt=f"May provider '{prov}' receive the listed material for assigned roles?",
            kind="consent",
            options=_choice_options([("A", "No", False), ("B", "Yes", True)], default_value=False),
            default=False,
            consent_sensitive=True,
            meta={"provider": prov},
        ))

    if is_settled("spending_limit"):
        record_reused("spending_limit")
    else:
        questions.append(_make_question(
            key="spending_limit",
            section="Agent roles",
            prompt="What spending limit applies?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Existing authorized access only", "existing_only"),
                ("B", "Allow approved new paid access", "new_paid_approved"),
            ], default_value="existing_only"),
            default="existing_only",
            consent_sensitive=True,
        ))

    # Study preferences and exam guidance.
    if is_settled("execution"):
        record_reused("execution")
    else:
        questions.append(_make_question(
            key="execution",
            section="Study preferences and exam guidance",
            prompt="Execution mode?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Autonomous", "autonomous"),
                ("B", "Interactive (approve each stage)", "interactive"),
            ]),
            default=None,
            required=True,
        ))
    if is_settled("output_language"):
        record_reused("output_language")
    else:
        questions.append(_make_question(
            key="output_language",
            section="Study preferences and exam guidance",
            prompt="Output language?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Arabic", "arabic"),
                ("B", "English", "english"),
                ("C", "French", "french"),
            ]),
            default=None,
            required=True,
        ))
    if is_settled("professor_messages"):
        record_reused("professor_messages")
    else:
        questions.append(_make_question(
            key="professor_messages",
            section="Study preferences and exam guidance",
            prompt="Optional professor messages, announcements, or exam hints?",
            kind="text",
            default="none",
        ))
    if is_settled("scope_topics"):
        record_reused("scope_topics")
    else:
        questions.append(_make_question(
            key="scope_topics",
            section="Study preferences and exam guidance",
            prompt="Exam scope or chapters included?",
            kind="text",
            default="confirmed_syllabus",
        ))
    if is_settled("exclusions"):
        record_reused("exclusions")
    else:
        questions.append(_make_question(
            key="exclusions",
            section="Study preferences and exam guidance",
            prompt="Excluded topics or chapters?",
            kind="text",
            default="none",
        ))
    if is_settled("exam_format"):
        record_reused("exam_format")
    else:
        questions.append(_make_question(
            key="exam_format",
            section="Study preferences and exam guidance",
            prompt="Upcoming exam format?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Written", "written"),
                ("B", "Practical", "practical"),
                ("C", "Oral", "oral"),
                ("D", "Mixed", "mixed"),
                ("E", "Unknown", "unknown"),
            ], default_value="unknown"),
            default="unknown",
        ))
    if has_exams:
        if is_settled("instructor_continuity"):
            record_reused("instructor_continuity")
        else:
            questions.append(_make_question(
                key="instructor_continuity",
                section="Study preferences and exam guidance",
                prompt="Which past exams share your current instructor or syllabus?",
                kind="text",
                default="unknown",
            ))
    else:
        record_suppressed("instructor_continuity", "no_previous_exams")

    ordered: list[dict[str, Any]] = []
    for num, q in enumerate(questions, start=1):
        item = dict(q)
        item["number"] = num
        ordered.append(item)

    key_to_number = {q["key"]: q["number"] for q in ordered}
    number_to_key = {str(q["number"]): q["key"] for q in ordered}
    defaults_summary = [
        {"key": q["key"], "number": q["number"], "default_display": _format_default_display(q)}
        for q in ordered
        if not q.get("required") and q.get("default") is not None
    ]

    conditional_exam_settings: list[str] = []
    if not has_exams and promised_future_exams:
        conditional_exam_settings = (
            ["role_exam_reader", "instructor_continuity"]
            if non_exam_visual
            else ["role_exam_reader", "role_difficult_scan", "instructor_continuity"]
        )

    form: dict[str, Any] = {
        "schema_version": subject_state.SCHEMA_VERSION,
        "inferred_module_name": inferred_name,
        "module_name_source": name_source,
        "name_conflict_candidates": name_conflict_candidates,
        "has_courses": has_courses,
        "has_td_tp": has_td_tp,
        "has_exams": has_exams,
        "needs_visual_escalation": needs_visual,
        "non_exam_visual_escalation": non_exam_visual,
        "promised_future_exams": promised_future_exams,
        "conditional_exam_settings": conditional_exam_settings,
        "applicable_roles": applicable_roles,
        "suggested_roles": suggested_roles,
        "role_assignment_table": role_assignment_table,
        "read_only_roles": read_only_roles,
        "model_catalog": catalog,
        "questions": ordered,
        "key_to_number": key_to_number,
        "number_to_key": number_to_key,
        "suppressed_keys": suppressed,
        "reused_keys": reused_keys,
        "follow_up_required": bool(ordered),
        "defaults_summary": defaults_summary,
        "limitations": limitations,
        "disclosures": disclosures,
    }

    if persist and root is not None:
        save_intake_map(root, form)
    return form


def render_intake_form(form: dict[str, Any]) -> str:
    """Render the single numbered intake form with compact role-assignment table."""
    lines: list[str] = []
    if form.get("inferred_module_name"):
        lines.append(
            f"**Module** — {form['inferred_module_name']} (inferred from {form.get('module_name_source') or 'metadata'})"
        )
    for role in form.get("read_only_roles") or []:
        if role["role"] != "main_agent" and role.get("disclosed_limitation"):
            lines.append(f"Limitation ({role['label']}): {role['disclosed_limitation']}")

    available_models = [entry for entry in (form.get("model_catalog") or []) if entry.get("available")]
    if available_models:
        lines.append("")
        lines.append("| Model | Supported efforts |")
        lines.append("| --- | --- |")
        for entry in available_models:
            efforts = ", ".join(entry["supported_efforts"]) if entry.get("supported_efforts") else "provider default"
            lines.append(f"| {entry['display_name']} | {efforts} |")

    role_table = form.get("role_assignment_table") or []
    role_table_rendered = False

    def append_role_table() -> None:
        nonlocal role_table_rendered
        if role_table_rendered or not role_table:
            return
        lines.append("| Role | Target effort | Suggested model | Provider |")
        lines.append("| --- | --- | --- | --- |")
        for row in role_table:
            prov = row.get("provider") or "—"
            lines.append(
                f"| {row['label']} | {row['target_effort']} | {_format_table_model_cell(row)} | {prov} |"
            )
        role_table_rendered = True

    current_section: str | None = None
    for q in form.get("questions") or []:
        sec = q.get("section")
        if sec and sec != current_section:
            lines.append("")
            lines.append(f"**{sec}**")
            current_section = sec
            if sec == "Agent roles":
                append_role_table()
        opts = q.get("options") or []
        if opts:
            opt_parts = []
            for opt in opts:
                suffix = " (default)" if opt.get("is_default") else ""
                opt_parts.append(f"{opt['code']} {opt['label']}{suffix}")
            lines.append(f"**{q['number']}. {q['prompt']}** " + " · ".join(opt_parts))
        else:
            default_note = ""
            if q.get("default") is not None:
                default_note = f" Suggested: {q['default']}." if q.get("kind") == "model_effort" else f" Default: {q['default']}."
            elif q.get("required"):
                default_note = " (required)"
            lines.append(f"**{q['number']}. {q['prompt']}**{default_note}")

    if not role_table_rendered and role_table:
        lines.append("")
        lines.append("**Agent roles**")
        append_role_table()

    if form.get("promised_future_exams"):
        lines.append("")
        lines.append("Future exam upload noted; exam-reader questions are deferred until papers arrive.")
    for disc in form.get("disclosures") or []:
        lines.append("")
        lines.append(f"Note: {disc}")

    return "\n".join(lines) + "\n"


_ACCEPT_PHRASE_RE = re.compile(
    r"\b(?:"
    r"rest\s+(?:are\s+)?defaults?|defaults?\s+for\s+(?:the\s+)?rest|remaining\s+defaults?|"
    r"accept\s+(?:all|defaults?|suggestions?|suggested(?:\s+roles?)?)|"
    r"(?:use|keep)\s+suggestions?|suggestions?\s+ok"
    r")\b",
    re.I,
)
_ACCEPT_EXCEPT_RE = re.compile(
    r"\baccept\s+(?:defaults?|suggestions?|suggested(?:\s+roles?)?)\s+except\s+",
    re.I,
)
_NO_EXAMS_RE = re.compile(
    r"\b(?:no\s+(?:previous|past)\s+(?:exams?|papers?)|no\s+exams?(?:\s+yet)?|without\s+(?:previous\s+|past\s+)?exams?)\b",
    re.I,
)
_PROMISED_EXAM_RE = re.compile(
    r"\b(?:will\s+upload|promise[sd]?|plan\s+to\s+upload|upload\s+later|exams?\s+later|papers?\s+later|later\s+(?:past\s+)?(?:papers?|exams?))\b",
    re.I,
)
_NUMBERED_CLAUSE_RE = re.compile(r"^(\d+)\s*[.):]?\s+(.+)$")
_ROLE_ACCEPT_RE = re.compile(
    r"^(?:a|all|ok|yes|defaults?|keep|accept_suggested|"
    r"(?:accept|keep)(?:\s+(?:all|suggested|suggestions?|defaults?|roles?|assignments?))*)$",
    re.I,
)
_ROLE_ACCEPT_EXCEPT_RE = re.compile(
    r"^(?:accept|keep)\s+(?:all|defaults?|suggestions?|suggested(?:\s+roles?)?|all\s+suggested(?:\s+roles?)?)\s+except\s+",
    re.I,
)
_NUMBERED_ROLE_ACCEPT_EXCEPT_RE = re.compile(
    r"^\d+\s*[.):]?\s+(?:accept|keep)\s+(?:all|defaults?|suggestions?|suggested(?:\s+roles?)?|all\s+suggested(?:\s+roles?)?)\s+except\s+",
    re.I,
)
_READ_ONLY_ROLE_ALIASES: frozenset[str] = frozenset({
    "main_agent",
    "main agent",
    "main_orchestrator",
    "main orchestrator",
    "orchestrator",
})
_ROLE_NAME_ALIASES: dict[str, str] = {
    "course_reader": "course_reader",
    "course reader": "course_reader",
    "course": "course_reader",
    "td_tp_reader": "td_tp_reader",
    "td/tp reader": "td_tp_reader",
    "td tp reader": "td_tp_reader",
    "tdtp_reader": "td_tp_reader",
    "tdtp reader": "td_tp_reader",
    "td/tp": "td_tp_reader",
    "tdtp": "td_tp_reader",
    "td reader": "td_tp_reader",
    "tp reader": "td_tp_reader",
    "exam_reader": "exam_reader",
    "exam reader": "exam_reader",
    "difficult_scan": "difficult_scan",
    "difficult scan": "difficult_scan",
    "difficult_scan_reader": "difficult_scan",
    "difficult scan reader": "difficult_scan",
    "scan reader": "difficult_scan",
    "scan": "difficult_scan",
    "planner": "planner",
    "fresh_planner": "planner",
    "fresh planner": "planner",
    "reviewer": "reviewer",
    "independent_reviewer": "reviewer",
    "independent reviewer": "reviewer",
    "final_checker": "final_checker",
    "final checker": "final_checker",
    "checker": "final_checker",
}
_ROLE_NAME_PATTERN = (
    r"course[_\s]+reader|td[/_\s]?tp[_\s]+reader|td[/_\s]?tp|td[_\s]+reader|tp[_\s]+reader|"
    r"exam[_\s]+reader|difficult[_\s]+scan(?:[_\s]+reader)?|scan[_\s]+reader|fresh[_\s]+planner|planner|"
    r"independent[_\s]+reviewer|reviewer|final[_\s]+checker|checker|"
    r"(?:course|scan)(?=\s*[:=])"
)
_ROLE_OVERRIDE_RE = re.compile(
    rf"^(?:override\s+)?({_ROLE_NAME_PATTERN})(?:\s*[:=]\s*|\s+)(?:to\s+)?(.+)$",
    re.I,
)


def _norm_role_token(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip().casefold())


def _resolve_role_alias(raw: str) -> str | None:
    return _ROLE_NAME_ALIASES.get(_norm_role_token(raw))


def _match_role_override(text: str, catalog: list[dict[str, Any]]) -> tuple[str, Any] | None:
    m_role = _ROLE_OVERRIDE_RE.match(text)
    if not m_role:
        return None
    role_name = _resolve_role_alias(m_role.group(1))
    if role_name is None:
        return None
    return (role_name, _parse_model_effort(m_role.group(2), catalog))


_CLAUSE_PREFIX_RE = (
    r"(?:"
    r"\d+\s*(?:[.):]|\s)|"
    r"rest\s+(?:are\s+)?defaults?|defaults?\s+for\s+(?:the\s+)?rest|remaining\s+defaults?|"
    r"accept\s+(?:all|defaults?|suggestions?|suggested(?:\s+roles?)?)|(?:use|keep)\s+suggestions?|suggestions?\s+ok|"
    r"no\s+(?:previous|past)\s+(?:exams?|papers?)|no\s+exams?|without\s+(?:previous\s+|past\s+)?exams?|"
    r"will\s+upload|promise[sd]?|plan\s+to\s+upload|"
    r"module(?:\s+name)?|subject|execution|output\s+language|language|mix(?:ing)?|"
    r"professor(?:\s+messages?)?|instructor(?:\s+messages?)?|announcements?|hints?|"
    r"scope(?:\s+topics?)?|topics?|exclusions?|exclud(?:e|ed)|exam\s+format|format|continuity|"
    r"mastered(?:\s+topics?)?|(?:i\s+)?already\s+(?:know|mastered|understand|learned|covered)|"
    r"override\s+|"
    rf"{_ROLE_NAME_PATTERN}|"
    r"fallbacks?|retries|retry\s+limit|workers?|max[_\s]workers|final\s+check(?:\s+policy)?|spending(?:\s+limit)?\b"
    r")"
)
_COMMA_SPLIT_RE = re.compile(rf",\s*(?={_CLAUSE_PREFIX_RE})", re.I)


def _lookup_catalog_matches(token: str, catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    norm = token.strip().casefold()
    exact_full = [e for e in catalog if f"{e['provider']}/{e['model_id']}".casefold() == norm]
    if exact_full:
        return exact_full
    exact_id = [e for e in catalog if e["model_id"].casefold() == norm]
    if exact_id:
        return exact_id
    return [e for e in catalog if e["display_name"].casefold() == norm]


def _entry_to_selection(entry: dict[str, Any], effort: str | None) -> dict[str, Any]:
    return {
        "provider": entry["provider"],
        "model_id": entry["model_id"],
        "display_name": entry["display_name"],
        "effort": effort,
        "requires_sharing_consent": entry["requires_sharing_consent"],
    }


def _parse_model_effort(raw: str, catalog: list[dict[str, Any]]) -> Any:
    text = raw.strip()
    low = text.casefold()
    if low in {"none", "skip"}:
        return None
    if low.startswith("reuse "):
        target = low[6:].strip()
        return {"reuse_from": _ROLE_NAME_ALIASES.get(target, target)}
    if low.startswith("reuse_"):
        target = low[6:].strip()
        return {"reuse_from": _ROLE_NAME_ALIASES.get(target, target)}

    # Match catalog display names (longest first) with optional trailing effort token.
    ordered_catalog = sorted(catalog, key=lambda e: len(e.get("display_name") or ""), reverse=True)
    for entry in ordered_catalog:
        dname = str(entry.get("display_name") or "")
        if not dname:
            continue
        pat = re.compile(rf"^{re.escape(dname)}(?:\s+([A-Za-z0-9_-]+))?$", re.I)
        match = pat.match(text)
        if match:
            effort = match.group(1).lower() if match.group(1) else None
            matches = [e for e in catalog if e["display_name"].casefold() == dname.casefold()]
            if len(matches) > 1:
                return {
                    "display_name": dname,
                    "effort": effort,
                    "ambiguous_matches": [
                        {"provider": m["provider"], "model_id": m["model_id"]} for m in matches
                    ],
                }
            return _entry_to_selection(matches[0], effort)

    # Match provider/model_id or single model_id token (never M1/M2 codes).
    match = re.match(r"^([A-Za-z0-9._-]+/[A-Za-z0-9._-]+|[A-Za-z0-9._-]+)(?:\s+([A-Za-z0-9_-]+))?$", text)
    if not match:
        return {"model_id": text, "effort": None}
    model_tok = match.group(1)
    effort = match.group(2).lower() if match.group(2) else None
    matches = _lookup_catalog_matches(model_tok, catalog)
    if len(matches) == 1:
        return _entry_to_selection(matches[0], effort)
    if len(matches) > 1:
        return {
            "model_id": model_tok,
            "effort": effort,
            "ambiguous_matches": [
                {"provider": m["provider"], "model_id": m["model_id"]} for m in matches
            ],
        }
    if "/" in model_tok:
        prov, mod = model_tok.split("/", 1)
        return {"provider": prov, "model_id": mod, "effort": effort}
    return {"model_id": model_tok, "effort": effort}


def _parse_language(raw: str) -> str | None:
    text = raw.strip()
    low = text.casefold()
    if low in {"a", "arabic", "ar", "العربية", "عربي"}:
        return "arabic"
    if low in {"b", "english", "en", "الإنجليزية"}:
        return "english"
    if low in {"c", "french", "fr", "français", "francais", "الفرنسية"}:
        return "french"
    return None


def _parse_option_value(q: dict[str, Any], raw: str) -> Any:
    text = raw.strip()
    low = text.casefold()
    for opt in q.get("options") or []:
        if opt["code"].casefold() == low:
            return opt["value"]
        if str(opt["label"]).casefold() == low:
            return opt["value"]
        if isinstance(opt["value"], str) and opt["value"].casefold() == low:
            return opt["value"]
    return text


def _parse_fallbacks(raw: str, catalog: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    text = raw.strip()
    if text.casefold() in {"none", "{}", "no", "default"}:
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    for segment in re.split(r";", text):
        seg = segment.strip()
        if not seg or ":" not in seg:
            continue
        role_raw, pairs_raw = seg.split(":", 1)
        role_key = _ROLE_NAME_ALIASES.get(role_raw.strip().casefold(), role_raw.strip().casefold())
        pairs: list[dict[str, Any]] = []
        for item in pairs_raw.split(","):
            parsed = _parse_model_effort(item, catalog)
            if isinstance(parsed, dict):
                pairs.append(parsed)
        if pairs:
            result[role_key] = pairs
    return result


def _parse_value_for_question(q: dict[str, Any], raw: str, catalog: list[dict[str, Any]]) -> Any:
    key = q.get("key")
    kind = q.get("kind")
    if key == "output_language":
        return _parse_language(raw)
    if kind in {"single_choice", "consent"}:
        return _parse_option_value(q, raw)
    if kind == "integer":
        match = re.search(r"-?\d+", raw)
        return int(match.group(0)) if match else raw.strip()
    if kind == "model_effort":
        return _parse_model_effort(raw, catalog)
    if kind == "fallbacks":
        return _parse_fallbacks(raw, catalog)
    return raw.strip()


def _split_reply_clauses(reply_text: str) -> tuple[list[str], bool]:
    text = reply_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    apply_defaults = False
    clauses: list[str] = []
    for chunk in re.split(r"[\n;]+", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        if not _NUMBERED_ROLE_ACCEPT_EXCEPT_RE.match(chunk) and _ACCEPT_EXCEPT_RE.search(chunk):
            apply_defaults = True
            chunk = _ACCEPT_EXCEPT_RE.sub("", chunk).strip()
        for piece in _COMMA_SPLIT_RE.split(chunk):
            part = piece.strip()
            if not part:
                continue
            if _ACCEPT_PHRASE_RE.fullmatch(part):
                apply_defaults = True
                continue
            clauses.append(part)
    return (clauses, apply_defaults)


def _normalize_mastered_topics(raw: Any) -> list[str]:
    if raw is None:
        return []
    items: list[str] = []
    if isinstance(raw, str):
        items = [part.strip() for part in re.split(r"[,;\n]+", raw)]
    elif isinstance(raw, (list, tuple, set)):
        for entry in raw:
            if isinstance(entry, str):
                items.extend(part.strip() for part in re.split(r"[,;\n]+", entry))
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = " ".join(item.split()).strip().rstrip(".")
        if not cleaned or cleaned.casefold() in {"none", "n/a", "no", "null"}:
            continue
        norm = cleaned.casefold()
        if norm not in seen:
            seen.add(norm)
            result.append(cleaned)
    return result


def _parse_role_assignment_reply(
    raw: str,
    catalog: list[dict[str, Any]],
    *,
    question_number: int | None = None,
) -> tuple[bool, list[tuple[str, Any]], list[dict[str, Any]]]:
    """Parse a single numbered role_assignments reply into accept-flag, overrides, and errors."""
    text = raw.strip()
    if not text:
        return (False, [], [])
    accept_roles = False
    if _ROLE_ACCEPT_EXCEPT_RE.match(text):
        accept_roles = True
        text = _ROLE_ACCEPT_EXCEPT_RE.sub("", text).strip()
    overrides: list[tuple[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for part in re.split(r"[,;]+", text):
        item = part.strip()
        if not item:
            continue
        cleaned = item.rstrip(".")
        if _ROLE_ACCEPT_RE.fullmatch(cleaned):
            accept_roles = True
            continue
        matched = _match_role_override(item, catalog)
        if matched is not None:
            overrides.append(matched)
            accept_roles = True
            continue
        if ":" in item or "=" in item:
            role_raw = re.split(r"[:=]", item, maxsplit=1)[0].strip()
            if _norm_role_token(role_raw) in _READ_ONLY_ROLE_ALIASES:
                errors.append({
                    "key": "role_main_agent",
                    "number": question_number,
                    "values": [item],
                    "detail": "Role 'main_agent' is read-only and cannot be overridden.",
                })
                continue
            errors.append({
                "key": "role_assignments",
                "number": question_number,
                "values": [item],
                "detail": f"Unknown role in override: '{role_raw}'",
            })
            continue
        errors.append({
            "key": "role_assignments",
            "number": question_number,
            "values": [item],
            "detail": f"Unrecognized role assignment clause: '{item}'",
        })
    return (accept_roles, overrides, errors)


def _match_natural_language(clause: str, catalog: list[dict[str, Any]]) -> list[tuple[str, Any]]:
    pairs: list[tuple[str, Any]] = []

    matched = _match_role_override(clause, catalog)
    if matched is not None:
        role_name, parsed_val = matched
        pairs.append((f"role_{role_name}", parsed_val))
        return pairs

    m_lang = re.match(r"^(?:output\s+)?language\s*[:=]?\s*(.+)$", clause, re.I)
    if m_lang:
        lang_code = _parse_language(m_lang.group(1))
        if lang_code is not None:
            pairs.append(("output_language", lang_code))
        return pairs

    m_cont = re.match(r"^(?:instructor\s+)?continuity\s*[:=]?\s*(.+)$", clause, re.I)
    if m_cont:
        pairs.append(("instructor_continuity", m_cont.group(1).strip()))
        return pairs

    m_prof = re.match(r"^(?:professor(?:\s+messages?)?|instructor(?:\s+messages?)?|announcements?|hints?)\s*[:=]?\s*(.+)$", clause, re.I)
    if m_prof:
        pairs.append(("professor_messages", m_prof.group(1).strip()))
        return pairs

    m_excl = re.match(r"^(?:exclusions?|exclud(?:e|ed))\s*[:=]?\s*(.+)$", clause, re.I)
    if m_excl:
        pairs.append(("exclusions", m_excl.group(1).strip()))
        return pairs

    m_mastered = re.match(
        r"^(?:mastered(?:\s+topics?)?\s*[:=]?\s*|(?:i\s+)?already\s+(?:know|mastered|understand|learned|covered)\s+)(.+)$",
        clause,
        re.I,
    )
    if m_mastered:
        parsed_mastered = _normalize_mastered_topics(m_mastered.group(1))
        if parsed_mastered:
            pairs.append(("mastered_topics", parsed_mastered))
        return pairs

    m_fmt = re.match(r"^(?:exam\s+)?format\s*[:=]?\s*(.+)$", clause, re.I)
    if m_fmt:
        val = m_fmt.group(1).strip().casefold()
        mapping = {"a": "written", "b": "practical", "c": "oral", "d": "mixed", "e": "unknown"}
        pairs.append(("exam_format", mapping.get(val, val)))
        return pairs

    m_mod = re.match(r"^(?:module(?:\s+name)?|subject)\s*[:=]?\s*(.+)$", clause, re.I)
    if m_mod:
        pairs.append(("module_name", m_mod.group(1).strip()))
        return pairs

    m_scope = re.match(r"^(?:scope(?:\s+topics?)?|topics?)\s*[:=]?\s*(.+)$", clause, re.I)
    if m_scope:
        pairs.append(("scope_topics", m_scope.group(1).strip()))
        return pairs

    m_exec = re.match(r"^execution\s*[:=]?\s*(.+)$", clause, re.I)
    if m_exec:
        val = m_exec.group(1).strip().casefold()
        if val in {"a", "autonomous"}:
            pairs.append(("execution", "autonomous"))
        elif val in {"b", "interactive", "approve each stage", "approve"}:
            pairs.append(("execution", "interactive"))
        else:
            pairs.append(("execution", m_exec.group(1).strip()))
        return pairs

    m_fc = re.match(r"^final\s+check(?:\s+policy)?\s*[:=]?\s*(.+)$", clause, re.I)
    if m_fc:
        val = m_fc.group(1).strip().casefold()
        mapping = {"a": "automatic", "b": "always", "c": "scripts_only", "scripts only": "scripts_only"}
        pairs.append(("final_check_policy", mapping.get(val, val)))
        return pairs

    m_spend = re.match(r"^spending(?:\s+limit)?\s*[:=]?\s*(.+)$", clause, re.I)
    if m_spend:
        val = m_spend.group(1).strip().casefold()
        mapping = {
            "a": "existing_only",
            "existing only": "existing_only",
            "existing authorized access only": "existing_only",
            "b": "new_paid_approved",
            "allow approved new paid access": "new_paid_approved",
        }
        pairs.append(("spending_limit", mapping.get(val, val)))
        return pairs

    m_workers = re.match(r"^(?:max[_\s]workers|workers?)\s*[:=]?\s*(\d+)$", clause, re.I)
    if m_workers:
        pairs.append(("max_workers", int(m_workers.group(1))))
        return pairs

    m_retry = re.match(r"^(?:retry[_\s]limit|retries)\s*[:=]?\s*(\d+)$", clause, re.I)
    if m_retry:
        pairs.append(("retry_limit", int(m_retry.group(1))))
        return pairs

    return pairs


def parse_intake_reply(
    form: dict[str, Any],
    reply_text: str,
    profile: dict[str, Any] | None = None,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse one-message replies supporting bulk acceptance, named overrides, and resume."""
    prof = dict(profile or {})
    catalog = list(form.get("model_catalog") or [])
    if not catalog and isinstance(capabilities, dict):
        catalog = _build_model_catalog(capabilities)
    questions = list(form.get("questions") or [])
    q_by_key = {q["key"]: q for q in questions}
    num_to_key = {str(k): v for k, v in (form.get("number_to_key") or {}).items()}
    key_to_num = dict(form.get("key_to_number") or {})

    clauses, apply_defaults = _split_reply_clauses(reply_text or "")
    has_exams: bool = bool(form.get("has_exams", False))
    if prof.get("has_exams") is False or prof.get("no_previous_exams") is True:
        has_exams = False
    promised_future_exams = bool(prof.get("promised_future_exams", False))
    promised_future_uploads: list[str] = list(prof.get("promised_future_uploads") or [])

    explicit_values: dict[str, list[Any]] = {}
    accept_role_defaults = False
    role_override_errors: list[dict[str, Any]] = []

    def record_explicit(key: str, value: Any) -> None:
        explicit_values.setdefault(key, []).append(value)

    for clause in clauses:
        if _NO_EXAMS_RE.search(clause):
            has_exams = False
            if not _PROMISED_EXAM_RE.search(clause):
                continue
        if _PROMISED_EXAM_RE.search(clause):
            promised_future_exams = True
            if clause not in promised_future_uploads:
                promised_future_uploads.append(clause)
            continue

        num_match = _NUMBERED_CLAUSE_RE.match(clause)
        if num_match and num_match.group(1) in num_to_key:
            key = num_to_key[num_match.group(1)]
            q = q_by_key[key]
            if key == "role_assignments":
                accept_roles, overrides, errors = _parse_role_assignment_reply(
                    num_match.group(2), catalog, question_number=q.get("number")
                )
                if accept_roles:
                    accept_role_defaults = True
                for role_name, parsed_val in overrides:
                    record_explicit(f"role_{role_name}", parsed_val)
                role_override_errors.extend(errors)
                continue
            val = _parse_value_for_question(q, num_match.group(2), catalog)
            if key == "output_language":
                if val is not None:
                    record_explicit("output_language", val)
            else:
                record_explicit(key, val)
            continue

        for nl_key, nl_val in _match_natural_language(clause, catalog):
            record_explicit(nl_key, nl_val)

    # Detect explicit conflicts without silently picking a winner.
    answers: dict[str, Any] = {}
    explicit_keys: list[str] = []
    conflicts: list[dict[str, Any]] = list(role_override_errors)
    conflict_keys: set[str] = {err["key"] for err in role_override_errors}

    for key, vals in explicit_values.items():
        if key == "mastered_topics":
            merged_mastered = _normalize_mastered_topics(
                list(_normalize_mastered_topics(prof.get("mastered_topics")))
                + [item for val in vals for item in _normalize_mastered_topics(val)]
            )
            answers[key] = merged_mastered
            explicit_keys.append(key)
            continue
        unique_vals: list[Any] = []
        for val in vals:
            if val not in unique_vals:
                unique_vals.append(val)
        if len(unique_vals) > 1:
            conflict_keys.add(key)
            conflicts.append({
                "key": key,
                "number": key_to_num.get(key),
                "values": unique_vals,
                "detail": f"Conflicting values supplied for '{key}': {unique_vals!r}",
            })
        else:
            answers[key] = unique_vals[0]
            explicit_keys.append(key)

    # Reuse settled profile values for keys not explicitly overridden or conflicted.
    reused_keys: list[str] = []
    disclosures: list[str] = []
    legacy_lang = markdown_lint.resolve_legacy_language(
        prof.get("output_language"),
        prof.get("language_mix_instructions"),
    )
    if legacy_lang["disclosure"]:
        disclosures.append(str(legacy_lang["disclosure"]))
    skip_profile_keys = {
        "strategy",
        "language_mix_instructions",
        "grants",
        "promised_future_uploads",
        "promised_future_exams",
        "has_exams",
        "no_previous_exams",
        "role_selections",
        "roles",
    }
    if legacy_lang["migrated_from_custom"]:
        skip_profile_keys.add("output_language")
    for key, val in prof.items():
        if key in skip_profile_keys or key in answers or key in conflict_keys:
            continue
        answers[key] = copy.deepcopy(val)
        reused_keys.append(key)
    if (
        legacy_lang["migrated_from_custom"]
        and legacy_lang["resolved"]
        and "output_language" not in answers
        and "output_language" not in conflict_keys
    ):
        answers["output_language"] = legacy_lang["language"]
        if "output_language" not in reused_keys:
            reused_keys.append("output_language")

    # Apply defaults for non-required, non-conflicted unanswered questions when bulk accepted.
    defaulted_keys: list[str] = []
    if apply_defaults:
        for q in questions:
            key = q["key"]
            if key in answers or key in conflict_keys or q.get("required") or key.startswith("role_"):
                continue
            if q.get("default") is not None:
                answers[key] = copy.deepcopy(q["default"])
                defaulted_keys.append(key)

    # Ensure inferred module name is available when not conflicting.
    if "module_name" not in answers and "module_name" not in conflict_keys:
        if form.get("inferred_module_name") and not form.get("name_conflict_candidates") and apply_defaults:
            answers["module_name"] = form["inferred_module_name"]
            if "module_name" not in defaulted_keys:
                defaulted_keys.append("module_name")

    # Assemble role_selections: settled roles -> suggested roles (on bulk accept) -> explicit overrides.
    role_selections: dict[str, Any] = {}
    settled_roles = prof.get("role_selections")
    if not isinstance(settled_roles, dict):
        settled_roles = prof.get("roles") if isinstance(prof.get("roles"), dict) else {}
    for rname, rcfg in settled_roles.items():
        if (rname in ROLES or rname == PLANNER_ROLE) and isinstance(rcfg, dict):
            role_selections[rname] = copy.deepcopy(rcfg)
            if f"role_{rname}" not in reused_keys:
                reused_keys.append(f"role_{rname}")

    suggested_roles = form.get("suggested_roles") or {}
    if apply_defaults or accept_role_defaults:
        for rname, rcfg in suggested_roles.items():
            if rname not in role_selections and isinstance(rcfg, dict):
                role_selections[rname] = copy.deepcopy(rcfg)
                if f"role_{rname}" not in defaulted_keys:
                    defaulted_keys.append(f"role_{rname}")

    ignored_stale_roles: list[str] = []
    for rname in (*ROLES, PLANNER_ROLE):
        rkey = f"role_{rname}"
        if rkey in explicit_keys:
            val = answers[rkey]
            if val is not None:
                selected_copy = copy.deepcopy(val)
                if rname == PLANNER_ROLE and isinstance(selected_copy, dict):
                    selected_copy["overridden"] = True
                role_selections[rname] = selected_copy
            elif rname == PLANNER_ROLE and isinstance(suggested_roles.get(PLANNER_ROLE), dict):
                role_selections[rname] = copy.deepcopy(suggested_roles[PLANNER_ROLE])
            else:
                role_selections.pop(rname, None)

    non_exam_visual = bool(form.get("non_exam_visual_escalation", False))
    if not has_exams:
        stale_roles = _stale_roles_without_exams(non_exam_visual)
        for stale in stale_roles:
            if stale in role_selections:
                role_selections.pop(stale, None)
                ignored_stale_roles.append(stale)

    # Resolve reuse_from references cleanly.
    for rname, rcfg in list(role_selections.items()):
        if isinstance(rcfg, dict) and rcfg.get("reuse_from"):
            target_role = rcfg["reuse_from"]
            if target_role in role_selections and isinstance(role_selections[target_role], dict):
                resolved_copy = copy.deepcopy(role_selections[target_role])
                resolved_copy["reuse_from"] = target_role
                if rname == PLANNER_ROLE:
                    resolved_copy["overridden"] = True
                role_selections[rname] = resolved_copy

    if isinstance(role_selections.get(PLANNER_ROLE), dict):
        main_for_match: dict[str, Any] | None = None
        if isinstance(capabilities, dict) and isinstance(capabilities.get("main_agent"), dict):
            main_for_match = capabilities["main_agent"]
        else:
            main_for_match = next(
                (r for r in (form.get("read_only_roles") or []) if r.get("role") == "main_agent"),
                None,
            )
        p_entry = role_selections[PLANNER_ROLE]
        matches_main = _planner_matches_main_agent(p_entry, main_for_match)
        p_entry["matches_main_agent"] = matches_main
        p_entry["overridden"] = bool(p_entry.get("overridden", False)) and not matches_main

    # Track unresolved required questions.
    unresolved_required: list[dict[str, Any]] = []
    for q in questions:
        key = q["key"]
        if not q.get("required") or key in conflict_keys:
            continue
        if key == "role_assignments":
            pending = (q.get("meta") or {}).get("pending_roles") or []
            missing_roles = [
                rname for rname in pending
                if (has_exams or rname not in _stale_roles_without_exams(non_exam_visual))
                and rname not in role_selections
            ]
            if not missing_roles:
                continue
            unresolved_required.append({
                "key": key,
                "number": q["number"],
                "prompt": q["prompt"],
                "missing_roles": missing_roles,
            })
            continue
        if key.startswith("role_"):
            rname = key.split("role_", 1)[1]
            if not has_exams and rname in _stale_roles_without_exams(non_exam_visual):
                continue
            if rname in role_selections:
                continue
        elif key in answers:
            continue
        unresolved_required.append({
            "key": key,
            "number": q["number"],
            "prompt": q["prompt"],
        })

    follow_ups_needed = [item["key"] for item in unresolved_required]

    # Build per-provider grant status: "granted" | "denied" | "default_denied".
    grants: dict[str, str] = {}
    prof_grants = prof.get("grants") if isinstance(prof.get("grants"), dict) else {}
    for prov, status in prof_grants.items():
        if status is True or status == "granted":
            grants[str(prov)] = "granted"
        elif status is False or status == "denied":
            grants[str(prov)] = "denied"
        elif status == "default_denied":
            grants[str(prov)] = "default_denied"
    for q in questions:
        key = q["key"]
        if not key.startswith("provider_grant:"):
            continue
        prov = key.split(":", 1)[1]
        if key in explicit_keys:
            grants[prov] = "granted" if answers[key] is True else "denied"
        elif prov not in grants:
            grants[prov] = "default_denied"
    for entry in catalog:
        if entry.get("requires_sharing_consent") and entry["provider"] not in grants:
            grants[entry["provider"]] = "default_denied"

    consent = {
        "new_spending": (
            answers.get("spending_limit") == "new_paid_approved"
            and ("spending_limit" in explicit_keys or prof.get("new_spending_consented") is True)
        ),
        "destructive_actions": bool(prof.get("destructive_actions_consented", False)),
    }

    return {
        "answers": answers,
        "explicit_keys": explicit_keys,
        "defaulted_keys": defaulted_keys,
        "reused_keys": reused_keys,
        "unresolved_required": unresolved_required,
        "conflicts": conflicts,
        "follow_ups_needed": follow_ups_needed,
        "has_exams": has_exams,
        "promised_future_exams": promised_future_exams,
        "promised_future_uploads": promised_future_uploads,
        "role_selections": role_selections,
        "ignored_stale_roles": ignored_stale_roles,
        "fallbacks": copy.deepcopy(answers.get("fallbacks") or {}),
        "grants": grants,
        "consent": consent,
        "disclosures": disclosures,
    }


def normalize_grant_status(raw: Any) -> str:
    if raw is True or raw == "granted":
        return "granted"
    if raw is False or raw == "denied":
        return "denied"
    return "default_denied"


def _normalize_grant_status(raw: Any) -> str:
    return normalize_grant_status(raw)


def _compatible_alternatives(
    catalog: list[dict[str, Any]],
    *,
    main_provider: str | None,
    grants: dict[str, str],
    require_vision: bool = False,
) -> list[dict[str, Any]]:
    alts: list[dict[str, Any]] = []
    for entry in catalog:
        if not entry["available"]:
            continue
        if require_vision and entry.get("vision") is not True:
            continue
        prov = entry["provider"]
        if main_provider and prov != main_provider and grants.get(prov) != "granted":
            continue
        alts.append({
            "provider": prov,
            "model_id": entry["model_id"],
            "display_name": entry["display_name"],
            "supported_efforts": list(entry["supported_efforts"]),
        })
    return alts


def _check_pair(
    role: str,
    pair: dict[str, Any],
    catalog_by_key: dict[tuple[str, str], dict[str, Any]],
    catalog: list[dict[str, Any]],
    *,
    main_provider: str | None,
    grants: dict[str, str],
    is_fallback: bool = False,
    new_spending_consented: bool | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    blockers: list[dict[str, Any]] = []
    clarifications: list[dict[str, Any]] = []

    if pair.get("ambiguous_matches"):
        blockers.append({
            "code": "ambiguous_model_name",
            "role": role,
            "provider": None,
            "model_id": pair.get("model_id") or pair.get("display_name"),
            "effort": pair.get("effort"),
            "is_fallback": is_fallback,
            "detail": (
                f"Model name '{pair.get('display_name') or pair.get('model_id')}' for role '{role}' "
                "matches multiple providers; specify provider/model_id."
            ),
            "alternatives": list(pair["ambiguous_matches"]),
        })
        return (blockers, clarifications, None)

    provider = str(pair.get("provider") or "")
    model_id = str(pair.get("model_id") or "")
    effort = pair.get("effort")
    entry = catalog_by_key.get((provider, model_id))

    if entry is None or not entry["available"]:
        reason = "not in runtime catalog" if entry is None else "unavailable"
        blockers.append({
            "code": "unavailable_model",
            "role": role,
            "provider": provider,
            "model_id": model_id,
            "effort": effort,
            "is_fallback": is_fallback,
            "detail": f"Model '{provider}/{model_id}' for role '{role}' is {reason}.",
            "alternatives": _compatible_alternatives(
                catalog,
                main_provider=main_provider,
                grants=grants,
                require_vision=(role == "difficult_scan"),
            ),
        })
        return (blockers, clarifications, None)

    supported = list(entry["supported_efforts"])
    resolved_effort = effort
    if effort is None and supported:
        blockers.append({
            "code": "missing_effort",
            "role": role,
            "provider": provider,
            "model_id": model_id,
            "effort": None,
            "is_fallback": is_fallback,
            "detail": (
                f"Role '{role}' using '{entry['display_name']}' requires a supported effort "
                f"(supported: {supported})."
            ),
            "alternatives": list(supported),
        })
    elif effort is not None and supported:
        norm_effort = _normalize_effort_label(str(effort))
        matched_label = next(
            (s for s in supported if _normalize_effort_label(s) == norm_effort),
            None,
        )
        if matched_label is None:
            blockers.append({
                "code": "unsupported_effort",
                "role": role,
                "provider": provider,
                "model_id": model_id,
                "effort": effort,
                "is_fallback": is_fallback,
                "detail": (
                    f"Effort '{effort}' is not supported by '{entry['display_name']}' "
                    f"for role '{role}' (supported: {supported})."
                ),
                "alternatives": list(supported),
            })
        else:
            resolved_effort = matched_label

    if role == "difficult_scan" and entry.get("vision") is False:
        blockers.append({
            "code": "missing_vision_support",
            "role": role,
            "provider": provider,
            "model_id": model_id,
            "effort": resolved_effort,
            "is_fallback": is_fallback,
            "detail": (
                f"Model '{entry['display_name']}' lacks visual support for difficult_scan; "
                "pick a visually capable model or leave unreadable pages flagged."
            ),
            "alternatives": _compatible_alternatives(
                catalog, main_provider=main_provider, grants=grants, require_vision=True
            ),
        })

    if main_provider and provider != main_provider:
        grant_state = grants.get(provider, "default_denied")
        if grant_state == "denied":
            blockers.append({
                "code": "explicit_sharing_denial",
                "role": role,
                "provider": provider,
                "model_id": model_id,
                "effort": effort,
                "is_fallback": is_fallback,
                "standing_denial": True,
                "detail": (
                    f"Explicit denial stands for sharing material with provider '{provider}' "
                    f"(role '{role}'). Choose an authorized replacement instead."
                ),
                "alternatives": _compatible_alternatives(
                    catalog,
                    main_provider=main_provider,
                    grants=grants,
                    require_vision=(role == "difficult_scan"),
                ),
            })
        elif grant_state != "granted":
            blockers.append({
                "code": "missing_sharing_grant",
                "role": role,
                "provider": provider,
                "model_id": model_id,
                "effort": effort,
                "is_fallback": is_fallback,
                "detail": (
                    f"Cross-provider transfer to '{provider}' for role '{role}' requires "
                    "an explicit sharing grant."
                ),
                "alternatives": _compatible_alternatives(
                    catalog,
                    main_provider=main_provider,
                    grants=grants,
                    require_vision=(role == "difficult_scan"),
                ),
            })
            clarifications.append({
                "key": f"cross_provider_clarification:{role}:{provider}",
                "role": role,
                "provider": provider,
                "prompt": (
                    f"Role '{role}' uses provider '{provider}', which has no explicit sharing grant. "
                    f"A Keep denied and pick an authorized model · B Grant sharing to '{provider}' for '{role}'."
                ),
                "options": [
                    {"code": "A", "label": "Keep denied and pick replacement", "value": "deny"},
                    {"code": "B", "label": f"Grant sharing to {provider}", "value": "grant"},
                ],
            })

    if new_spending_consented is False and requires_new_spending(pair, entry):
        blockers.append({
            "code": "missing_spending_consent",
            "role": role,
            "provider": provider,
            "model_id": model_id,
            "effort": effort,
            "is_fallback": is_fallback,
            "detail": f"New spending for role '{role}' requires explicit student approval.",
            "alternatives": ["existing_authorized_access_only"],
        })

    resolved_info = {
        "requested": {
            "provider": provider,
            "model_id": model_id,
            "effort": effort,
        },
        "resolved": {
            "provider": provider,
            "model_id": model_id,
            "display_name": entry["display_name"],
            "effort": resolved_effort,
            "vision": entry.get("vision"),
            "reasoning_tier": entry.get("reasoning_tier"),
            "new_spending_required": requires_new_spending(pair, entry),
        },
        "observed": {
            "provider": None,
            "model_id": None,
            "effort": None,
        },
    }
    return (blockers, clarifications, resolved_info)


def _validate_planner_role(
    raw_planner_input: Any,
    roles_input: dict[str, Any],
    capabilities: dict[str, Any],
    main_obj: dict[str, Any],
    planner_row: dict[str, Any],
    catalog_by_key: dict[tuple[str, str], dict[str, Any]],
    catalog: list[dict[str, Any]],
    *,
    resolved_main_provider: str | None,
    norm_grants: dict[str, str],
    consent_map: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Validate an explicit planner override or synthesize the default main-agent match."""
    if isinstance(raw_planner_input, dict):
        is_explicit_override = raw_planner_input.get("overridden") is True
        matches_main = _planner_matches_main_agent(raw_planner_input, main_obj)
        if is_explicit_override or not matches_main:
            if not is_explicit_override:
                return (
                    [{
                        "code": "unapproved_planner_mismatch",
                        "role": PLANNER_ROLE,
                        "provider": raw_planner_input.get("provider"),
                        "model_id": raw_planner_input.get("model_id"),
                        "effort": raw_planner_input.get("effort"),
                        "detail": (
                            f"Fresh planner must match main agent "
                            f"{main_obj.get('provider')}/{main_obj.get('model_id')} "
                            f"(effort: {main_obj.get('effort')!r}) unless explicitly overridden in intake."
                        ),
                        "alternatives": [],
                    }],
                    [],
                    None,
                )

            planner_pair = copy.deepcopy(raw_planner_input)
            if planner_pair.get("reuse_from"):
                target = planner_pair["reuse_from"]
                if target in roles_input and isinstance(roles_input[target], dict):
                    planner_pair = copy.deepcopy(roles_input[target])
                    planner_pair["overridden"] = True

            p_blockers, p_clars, p_info = _check_pair(
                PLANNER_ROLE,
                planner_pair,
                catalog_by_key,
                catalog,
                main_provider=resolved_main_provider,
                grants=norm_grants,
                is_fallback=False,
                new_spending_consented=(consent_map.get("new_spending") is True),
            )
            p_entry = catalog_by_key.get(
                (str(planner_pair.get("provider") or ""), str(planner_pair.get("model_id") or ""))
            )
            planner_needs_spending = requires_new_spending(planner_pair, p_entry)
            if p_info is not None:
                p_info["overridden"] = True
                p_info["matches_main_agent"] = _planner_matches_main_agent(p_info["resolved"], main_obj)
                if planner_needs_spending:
                    p_info["resolved"]["new_spending_required"] = True
                if not p_blockers:
                    planner_row["provider"] = p_info["resolved"]["provider"]
                    planner_row["model_id"] = p_info["resolved"]["model_id"]
                    planner_row["display_name"] = p_info["resolved"]["display_name"]
                    planner_row["requested_effort"] = p_info["resolved"]["effort"]
                    planner_row["observed_effort"] = None
                    planner_row["inheritance_mode"] = "explicit_override"
                    planner_row["status_label"] = "overridden"
                    planner_row["disclosed_limitation"] = None
                    planner_row["manual_route_offered"] = False
                    planner_row["overridden"] = True
            return (p_blockers, p_clars, p_info)

    default_planner = _default_planner_suggestion(capabilities)
    if default_planner is None:
        return ([], [], None)
    obs_eff = (
        main_obj.get("observed_effort")
        if planner_row["inheritance_mode"] == "guaranteed_with_effort"
        else None
    )
    return (
        [],
        [],
        {
            "requested": {
                "provider": default_planner["provider"],
                "model_id": default_planner["model_id"],
                "effort": default_planner["effort"],
            },
            "resolved": {
                "provider": default_planner["provider"],
                "model_id": default_planner["model_id"],
                "display_name": default_planner["display_name"],
                "effort": default_planner["effort"],
                "vision": None,
            },
            "observed": {
                "provider": default_planner["provider"],
                "model_id": default_planner["model_id"],
                "effort": obs_eff,
            },
            "overridden": False,
            "matches_main_agent": True,
        },
    )


def validate_model_and_consent(
    selections: dict[str, Any],
    capabilities: dict[str, Any],
    grants: dict[str, Any] | None = None,
    *,
    main_provider: str | None = None,
    consent: dict[str, Any] | None = None,
    has_courses: bool = True,
    has_td_tp: bool = True,
    has_exams: bool = True,
    needs_visual_escalation: bool | None = None,
    role_fallbacks: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Validate per-role model assignments, inheritance, fallbacks, and consent without presets."""
    catalog = _build_model_catalog(capabilities)
    catalog_by_key = {(e["provider"], e["model_id"]): e for e in catalog}
    read_only_roles, base_limits = _build_read_only_roles(capabilities)
    disclosed_limitations = _host_limitations(capabilities, base_limits)
    resolved_main_provider = main_provider or (capabilities.get("main_agent") or {}).get("provider")
    norm_grants = {str(k): _normalize_grant_status(v) for k, v in (grants or {}).items()}

    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    clarifications: list[dict[str, Any]] = []
    seen_clarifications: set[tuple[str, str]] = set()
    resolved_roles: dict[str, Any] = {}
    ignored_stale_roles: list[str] = []
    offer_manual_workflow = False

    def add_clarification(item: dict[str, Any]) -> None:
        dedup_key = (item.get("role", ""), item.get("provider", ""))
        if dedup_key not in seen_clarifications:
            seen_clarifications.add(dedup_key)
            clarifications.append(item)

    roles_input = dict(selections.get("roles") or {})
    main_obj = capabilities.get("main_agent") if isinstance(capabilities.get("main_agent"), dict) else {}
    raw_planner_input = roles_input.get(PLANNER_ROLE)
    planner_explicit_override = isinstance(raw_planner_input, dict) and raw_planner_input.get("overridden") is True

    planner_row = next(r for r in read_only_roles if r["role"] == "fresh_planner")
    if planner_row["inheritance_mode"] == "unavailable" and not planner_explicit_override:
        offer_manual_workflow = True
        blockers.append({
            "code": "session_inheritance_unavailable",
            "role": "fresh_planner",
            "provider": planner_row["provider"],
            "model_id": planner_row["model_id"],
            "effort": planner_row["requested_effort"],
            "detail": planner_row["disclosed_limitation"],
            "alternatives": ["guided_manual_workflow"],
        })

    host_cap = int(capabilities.get("concurrency_cap", 5))
    if host_cap == 0:
        offer_manual_workflow = True
        blockers.append({
            "code": "no_delegation",
            "role": "runtime",
            "provider": resolved_main_provider,
            "model_id": None,
            "effort": None,
            "detail": "Host supports 0 concurrent delegated children; offer guided manual workflow.",
            "alternatives": ["guided_manual_workflow"],
        })

    consent_map = consent or {}
    if selections.get("new_spending_required") and consent_map.get("new_spending") is not True:
        blockers.append({
            "code": "missing_spending_consent",
            "role": "consent",
            "provider": None,
            "model_id": None,
            "effort": None,
            "detail": "New spending requires explicit student approval.",
            "alternatives": ["existing_authorized_access_only"],
        })
    if selections.get("destructive_action_requested") and consent_map.get("destructive_actions") is not True:
        blockers.append({
            "code": "missing_destructive_consent",
            "role": "consent",
            "provider": None,
            "model_id": None,
            "effort": None,
            "detail": "Destructive actions require explicit student approval.",
            "alternatives": ["abort_destructive_action"],
        })

    needs_visual = has_exams if needs_visual_escalation is None else bool(needs_visual_escalation)
    active_roles = _applicable_roles(
        has_courses=has_courses,
        has_td_tp=has_td_tp,
        has_exams=has_exams,
        needs_visual=needs_visual,
    )
    for stale in ROLES:
        if stale not in active_roles and stale in roles_input and roles_input[stale] is not None:
            ignored_stale_roles.append(stale)

    for role in active_roles:
        raw_pair = roles_input.get(role)
        if isinstance(raw_pair, dict) and raw_pair.get("reuse_from"):
            target = raw_pair["reuse_from"]
            if target in roles_input and isinstance(roles_input[target], dict):
                raw_pair = copy.deepcopy(roles_input[target])
        if raw_pair is None:
            blockers.append({
                "code": "missing_role",
                "role": role,
                "provider": None,
                "model_id": None,
                "effort": None,
                "detail": f"Role '{role}' requires a supported model and effort assignment.",
                "alternatives": _compatible_alternatives(
                    catalog,
                    main_provider=resolved_main_provider,
                    grants=norm_grants,
                    require_vision=(role == "difficult_scan"),
                ),
            })
            continue
        r_blockers, r_clars, r_info = _check_pair(
            role,
            raw_pair,
            catalog_by_key,
            catalog,
            main_provider=resolved_main_provider,
            grants=norm_grants,
            is_fallback=False,
            new_spending_consented=(consent_map.get("new_spending") is True),
        )
        blockers.extend(r_blockers)
        for item in r_clars:
            add_clarification(item)
        if r_info is not None:
            resolved_roles[role] = r_info

    p_blockers, p_clars, p_info = _validate_planner_role(
        raw_planner_input,
        roles_input,
        capabilities,
        main_obj,
        planner_row,
        catalog_by_key,
        catalog,
        resolved_main_provider=resolved_main_provider,
        norm_grants=norm_grants,
        consent_map=consent_map,
    )
    blockers.extend(p_blockers)
    for item in p_clars:
        add_clarification(item)
    if p_info is not None:
        resolved_roles[PLANNER_ROLE] = p_info

    fb_map = role_fallbacks if role_fallbacks is not None else (selections.get("fallbacks") or {})
    for role, entries in fb_map.items():
        if role not in active_roles:
            continue
        for fb in entries or []:
            if not isinstance(fb, dict):
                continue
            declared_scope = fb.get("from_role") or fb.get("scope_role") or fb.get("source_role")
            if declared_scope is not None and declared_scope != role:
                blockers.append({
                    "code": "cross_role_fallback",
                    "role": role,
                    "provider": fb.get("provider"),
                    "model_id": fb.get("model_id"),
                    "effort": fb.get("effort"),
                    "detail": (
                        f"Fallback scoped to '{declared_scope}' cannot replace role '{role}'."
                    ),
                    "alternatives": _compatible_alternatives(
                        catalog,
                        main_provider=resolved_main_provider,
                        grants=norm_grants,
                        require_vision=(role == "difficult_scan"),
                    ),
                })
                continue
            fb_blockers, fb_clars, _ = _check_pair(
                role,
                fb,
                catalog_by_key,
                catalog,
                main_provider=resolved_main_provider,
                grants=norm_grants,
                is_fallback=True,
                new_spending_consented=(consent_map.get("new_spending") is True),
            )
            blockers.extend(fb_blockers)
            for item in fb_clars:
                add_clarification(item)

    requested_workers = selections.get("max_workers")
    effective_cap = min(5, max(0, host_cap))
    effective_workers = effective_cap
    if isinstance(requested_workers, int) and not isinstance(requested_workers, bool):
        if requested_workers > effective_cap and effective_cap > 0:
            warnings.append({
                "code": "workers_clamped_to_cap",
                "detail": f"Requested {requested_workers} workers exceeds effective cap {effective_cap}; clamped.",
            })
        effective_workers = max(0, min(requested_workers, effective_cap))

    sel_legacy_lang = markdown_lint.resolve_legacy_language(
        selections.get("output_language"),
        selections.get("language_mix_instructions"),
    )
    eff_output_lang = sel_legacy_lang["language"] if sel_legacy_lang["resolved"] else selections.get("output_language")
    effective_settings = {
        "module_name": selections.get("module_name") or selections.get("subject"),
        "execution": selections.get("execution"),
        "output_language": eff_output_lang,
        "professor_messages": selections.get("professor_messages", "none"),
        "scope_topics": selections.get("scope_topics", "confirmed_syllabus"),
        "exclusions": selections.get("exclusions", "none"),
        "exam_format": selections.get("exam_format", "unknown"),
        "final_check_policy": selections.get("final_check_policy", "automatic"),
        "max_workers": effective_workers,
        "retry_limit": selections.get("retry_limit", 2),
        "spending_limit": selections.get("spending_limit", "existing_only"),
    }

    if has_exams:
        effective_settings["instructor_continuity"] = selections.get("instructor_continuity", "unknown")
    if "mastered_topics" in selections:
        effective_settings["mastered_topics"] = _normalize_mastered_topics(selections.get("mastered_topics"))

    return {
        "ok": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "clarifications": clarifications,
        "resolved_roles": resolved_roles,
        "read_only_roles": read_only_roles,
        "ignored_stale_roles": ignored_stale_roles,
        "offer_manual_workflow": offer_manual_workflow,
        "disclosed_limitations": disclosed_limitations,
        "effective_settings": effective_settings,
    }


def select_compatible_fallback(
    role: str,
    failed_provider: str,
    failed_model_id: str,
    candidates: list[dict[str, Any]],
    capabilities: dict[str, Any],
    grants: dict[str, Any] | None = None,
    *,
    main_provider: str | None = None,
) -> dict[str, Any]:
    """Pick the first approved, available, role-scoped fallback or pause the role."""
    catalog = _build_model_catalog(capabilities)
    catalog_by_key = {(e["provider"], e["model_id"]): e for e in catalog}
    resolved_main_provider = main_provider or (capabilities.get("main_agent") or {}).get("provider")
    norm_grants = {str(k): _normalize_grant_status(v) for k, v in (grants or {}).items()}

    rejected: list[dict[str, Any]] = []
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        declared_scope = cand.get("from_role") or cand.get("scope_role") or cand.get("source_role")
        if declared_scope is not None and declared_scope != role:
            rejected.append({"candidate": cand, "reason": "cross_role_fallback"})
            continue
        if cand.get("provider") == failed_provider and cand.get("model_id") == failed_model_id:
            rejected.append({"candidate": cand, "reason": "same_failed_model"})
            continue
        c_blockers, _, c_info = _check_pair(
            role,
            cand,
            catalog_by_key,
            catalog,
            main_provider=resolved_main_provider,
            grants=norm_grants,
            is_fallback=True,
            # Mid-run fallback selection does not receive student consent state.
            new_spending_consented=None,
        )
        if not c_blockers and c_info is not None:
            return {
                "status": "fallback_selected",
                "role": role,
                "selected": c_info["resolved"],
                "rejected": rejected,
            }
        rejected.append({"candidate": cand, "reason": c_blockers[0]["code"]})

    return {
        "status": "paused_role",
        "role": role,
        "selected": None,
        "rejected": rejected,
        "recovery": (
            f"No approved compatible fallback remains for role '{role}' after "
            f"{failed_provider}/{failed_model_id} became unavailable. "
            "Continue independent work and supply an approved alternative to resume."
        ),
    }


class GateBlockedError(RuntimeError):
    """Raised when a gated stage runs without required approval."""

    def __init__(self, stage: str, reason: str) -> None:
        self.stage = stage
        self.reason = reason
        super().__init__(f"Gate '{stage}' blocked: {reason}")


def _validate_stage(stage: str) -> int:
    if stage not in APPROVAL_STAGES:
        raise ValueError(f"Unknown approval stage {stage!r}; expected one of {APPROVAL_STAGES}")
    return APPROVAL_STAGES.index(stage)


def _load_or_init_manifest(root: str | Path, *, owner_role: str = "parent") -> tuple[subject_state.StateManifest, dict[str, Any]]:
    manifest = subject_state.StateManifest(root, owner_role=owner_role)
    if manifest.exists():
        return (manifest, manifest.load())
    return (manifest, manifest.init(phase="intake", status="active"))


def init_approval_gates(
    root: str | Path,
    *,
    execution: str,
    revision: int = 1,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Initialize persisted interactive or autonomous approval gates in state.json."""
    if execution not in {"autonomous", "interactive"}:
        raise ValueError(f"execution must be 'autonomous' or 'interactive' (got {execution!r})")
    manifest, state = _load_or_init_manifest(root, owner_role=owner_role)

    approvals: dict[str, dict[str, Any]] = {}
    if execution == "interactive":
        for idx, stage in enumerate(APPROVAL_STAGES):
            approvals[stage] = {
                "revision": revision,
                "status": "pending" if idx == 0 else "not_started",
                "note": "",
            }
        current_gate: str | None = APPROVAL_STAGES[0]
    else:
        for stage in APPROVAL_STAGES:
            approvals[stage] = {
                "revision": revision,
                "status": "skipped_autonomous",
                "note": "",
            }
        current_gate = None

    state["execution"] = execution
    state_dir = manifest.root / subject_state.STATE_DIR_NAME
    track3_keys = (
        "requires_five_audits",
        "requires_prerequisite_graph",
        "requires_selection_rationale",
        "prerequisite_graph_rel",
        "selection_rationale_rel",
    )
    has_track3_artifact = any(
        (manifest.root / rel).is_file()
        for rel in (
            ".exam-prep/planning/prerequisite-graph.json",
            ".exam-prep/planning/selection-rationale.json",
        )
    )
    has_track3_marker = any(bool(state.get(k)) for k in track3_keys)
    has_legacy_artifact = False
    for rel in ("planning/study-plan.json", "planning/reviewer-bundle.json", "planning/decisions.json"):
        p = state_dir / rel
        if not p.is_file():
            continue
        doc = _load_json(p)
        if doc is None:
            # Corrupt/unreadable planning JSON fails closed to Track 3 strictness.
            has_track3_marker = True
            continue
        if any(bool(doc.get(k)) for k in track3_keys) or (rel == "planning/decisions.json" and "audits" in doc):
            has_track3_marker = True
        elif rel in {"planning/study-plan.json", "planning/decisions.json"}:
            has_legacy_artifact = True
    if not (has_legacy_artifact and not has_track3_artifact and not has_track3_marker):
        state["requires_five_audits"] = True
        state["requires_prerequisite_graph"] = True
        state["requires_selection_rationale"] = True
    state["approvals"] = approvals
    state["gate_revision"] = revision
    state["current_gate"] = current_gate
    state["phase"] = current_gate or state.get("phase") or "intake"
    return manifest.save(state)


def get_gate_status(root: str | Path) -> dict[str, Any]:
    """Return persisted approval gate status from state.json."""
    manifest = subject_state.StateManifest(root, owner_role="parent")
    state = manifest.load()
    return {
        "execution": state.get("execution", "interactive"),
        "gate_revision": state.get("gate_revision", 1),
        "current_gate": state.get("current_gate"),
        "approvals": copy.deepcopy(state.get("approvals") or {}),
    }


def set_gate_pending(
    root: str | Path,
    stage: str,
    *,
    revision: int,
    note: str = "",
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Persist pending status for stage before waiting for student approval."""
    _validate_stage(stage)
    manifest = subject_state.StateManifest(root, owner_role=owner_role)
    manifest.set_approval(stage, revision=revision, status="pending", note=note)
    return manifest.update(current_gate=stage, gate_revision=revision, phase=stage)


def approve_gate(
    root: str | Path,
    stage: str,
    *,
    revision: int,
    note: str = "",
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Approve stage at revision and advance current_gate to the next stage."""
    idx = _validate_stage(stage)
    manifest = subject_state.StateManifest(root, owner_role=owner_role)
    state = manifest.load()
    approvals = dict(state.get("approvals") or {})
    approvals[stage] = {"revision": revision, "status": "approved", "note": note}
    next_gate: str | None = None
    if state.get("execution", "interactive") == "interactive":
        if idx + 1 < len(APPROVAL_STAGES):
            next_gate = APPROVAL_STAGES[idx + 1]
            if approvals.get(next_gate, {}).get("status") != "approved":
                approvals[next_gate] = {"revision": revision, "status": "pending", "note": ""}
    state["approvals"] = approvals
    state["current_gate"] = next_gate
    state["gate_revision"] = revision
    state["phase"] = next_gate or "complete"
    return manifest.save(state)


def reject_gate(
    root: str | Path,
    stage: str,
    *,
    revision: int,
    note: str = "",
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Reject stage, invalidating only that stage and downstream stages."""
    idx = _validate_stage(stage)
    manifest = subject_state.StateManifest(root, owner_role=owner_role)
    state = manifest.load()
    approvals = dict(state.get("approvals") or {})
    approvals[stage] = {"revision": revision, "status": "rejected", "note": note}
    for downstream in APPROVAL_STAGES[idx + 1:]:
        approvals[downstream] = {"revision": revision, "status": "invalidated", "note": ""}
    state["approvals"] = approvals
    state["current_gate"] = stage
    state["gate_revision"] = revision
    state["phase"] = stage
    return manifest.save(state)


def assert_gate_approved(
    root: str | Path,
    stage: str,
    *,
    revision: int | None = None,
) -> None:
    """Raise GateBlockedError unless stage is cleared for the requested revision."""
    _validate_stage(stage)
    status = get_gate_status(root)
    if status["execution"] == "autonomous":
        return
    entry = (status["approvals"] or {}).get(stage)
    if not isinstance(entry, dict) or entry.get("status") != "approved":
        cur = entry.get("status") if isinstance(entry, dict) else "missing"
        raise GateBlockedError(stage, f"stage status is '{cur}', expected 'approved'")
    if revision is not None and entry.get("revision") != revision:
        raise GateBlockedError(
            stage,
            f"approved revision is {entry.get('revision')}, expected {revision}",
        )


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _load_optional_json_file(path_str: str | None) -> dict[str, Any] | None:
    if not path_str:
        return None
    data = json.loads(Path(path_str).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path_str}")
    return data


def _emit(payload: dict[str, Any], *, as_json: bool, text: str | None = None) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    elif text is not None:
        print(text, end="" if text.endswith("\n") else "\n")
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(
        description="Build/parse the single numbered intake form and manage approval gates."
    )
    parser.add_argument("--root", default=None, help="Explicit subject root directory.")
    parser.add_argument("--profile", default=None, help="Path to profile JSON file.")
    parser.add_argument("--inventory", default=None, help="Path to inventory JSON file (defaults to .exam-prep/inventory.json).")
    parser.add_argument("--saved-state", default=None, help="Path to saved state.json (defaults to .exam-prep/state.json).")
    parser.add_argument("--capabilities", default=None, help="Path to runtime capabilities JSON file.")
    parser.add_argument("--reply", default=None, help="Reply text to parse against persisted or built intake form.")
    parser.add_argument("--validate", action="store_true", help="Validate parsed role assignments and consent.")
    parser.add_argument("--init-gates", choices=["interactive", "autonomous"], default=None, help="Initialize approval gates.")
    parser.add_argument("--approve-gate", choices=list(APPROVAL_STAGES), default=None, help="Approve an interactive gate stage.")
    parser.add_argument("--reject-gate", choices=list(APPROVAL_STAGES), default=None, help="Reject a gate stage and invalidate downstream.")
    parser.add_argument("--gate-status", action="store_true", help="Print persisted gate status.")
    parser.add_argument("--gate-revision", type=int, default=1, help="Revision number for gate actions.")
    parser.add_argument("--gate-note", default="", help="Optional note for gate actions.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(argv)

    try:
        root = subject_state.resolve_subject_root(args.root)
    except subject_state.UnsafeRootError as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    if args.init_gates:
        state = init_approval_gates(root, execution=args.init_gates, revision=args.gate_revision)
        _emit(state, as_json=args.as_json)
        return 0
    if args.approve_gate:
        state = approve_gate(root, args.approve_gate, revision=args.gate_revision, note=args.gate_note)
        _emit(state, as_json=args.as_json)
        return 0
    if args.reject_gate:
        state = reject_gate(root, args.reject_gate, revision=args.gate_revision, note=args.gate_note)
        _emit(state, as_json=args.as_json)
        return 0
    if args.gate_status:
        status = get_gate_status(root)
        _emit(status, as_json=args.as_json)
        return 0

    profile = _load_optional_json_file(args.profile)
    if profile is None:
        profile = _load_json(root / subject_state.STATE_DIR_NAME / "student-profile.json") or {}
    inventory = _load_optional_json_file(args.inventory)
    if inventory is None:
        inventory = _load_json(root / subject_state.STATE_DIR_NAME / "inventory.json")
    saved_state = _load_optional_json_file(args.saved_state)
    if saved_state is None:
        saved_state = _load_json(root / subject_state.STATE_DIR_NAME / "state.json")
    capabilities = _load_optional_json_file(args.capabilities) or {"providers": [], "main_agent": {}}

    if args.reply is not None:
        form = load_intake_map(root)
        if form is None:
            form = build_intake_form(
                profile, inventory, capabilities, root=root, saved_state=saved_state, persist=True
            )
        parsed = parse_intake_reply(form, args.reply, profile, capabilities)
        if args.validate:
            eff_has_exams = bool(parsed["has_exams"])
            eff_needs_visual = (
                form.get("needs_visual_escalation")
                if eff_has_exams
                else form.get("non_exam_visual_escalation", False)
            )
            validation = validate_model_and_consent(
                {**parsed["answers"], "roles": parsed["role_selections"]},
                capabilities,
                parsed["grants"],
                consent=parsed["consent"],
                has_courses=form.get("has_courses", True),
                has_td_tp=form.get("has_td_tp", True),
                has_exams=eff_has_exams,
                needs_visual_escalation=eff_needs_visual,
                role_fallbacks=parsed["fallbacks"],
            )
            parsed["validation"] = validation
        _emit(parsed, as_json=args.as_json)
        return 0

    expected_name = (
        profile.get("module_name") or profile.get("subject")
        if isinstance(profile.get("module_name") or profile.get("subject"), str)
        else None
    )
    conflicts = subject_state.detect_destination_conflict(root, expected_subject_name=expected_name)
    form = build_intake_form(
        profile,
        inventory,
        capabilities,
        conflicts=conflicts or None,
        root=root,
        saved_state=saved_state,
        persist=True,
    )
    _emit(form, as_json=args.as_json, text=render_intake_form(form))
    return 0


if __name__ == "__main__":
    sys.exit(main())
