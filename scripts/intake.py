"""Numbered Quick/Advanced intake, model-setup routing, and approval gates."""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

try:
    from scripts import subject_state
except ImportError:
    import subject_state

INTAKE_MAP_FILENAME = "intake-map.json"
PRESETS: tuple[str, ...] = ("economy", "balanced", "max_quality", "manual")
ROLES: tuple[str, ...] = (
    "exam_reader",
    "difficult_scan",
    "solution_specialist",
    "reviewer",
    "final_checker",
)
APPROVAL_STAGES: tuple[str, ...] = (
    "intake",
    "course_map",
    "evidence_synthesis",
    "draft",
    "adjudicated_plan",
    "checklists",
)
_COST_TIER_ORDER: dict[str, int] = {"low": 0, "medium": 1, "high": 2}
_EXAM_ROLES = frozenset({"exam", "correction"})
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


def _inventory_exam_status(inventory: dict[str, Any] | None, profile: dict[str, Any]) -> tuple[bool, bool]:
    """Return (has_exams, needs_visual_escalation)."""
    if profile.get("has_exams") is False or profile.get("no_previous_exams") is True:
        return (False, False)
    files = (inventory or {}).get("files") if isinstance(inventory, dict) else None
    if not isinstance(files, dict):
        return (bool(profile.get("has_exams", False)), bool(profile.get("needs_visual_escalation", False)))
    exam_entries = [
        entry
        for entry in files.values()
        if isinstance(entry, dict) and entry.get("role") in _EXAM_ROLES
    ]
    if not exam_entries:
        return (False, False)
    needs_visual = False
    for entry in exam_entries:
        if entry.get("needs_visual_escalation") is True:
            needs_visual = True
            break
        if entry.get("needs_visual_escalation") is False:
            continue
        if entry.get("file_type") == "image":
            needs_visual = True
            break
    return (True, needs_visual)


def _build_model_catalog(capabilities: dict[str, Any]) -> list[dict[str, Any]]:
    main = capabilities.get("main_agent") or {}
    main_provider = main.get("provider")
    catalog: list[dict[str, Any]] = []
    for idx, raw in enumerate(capabilities.get("providers") or [], start=1):
        if not isinstance(raw, dict):
            continue
        provider = str(raw.get("provider", ""))
        efforts = list(raw.get("supported_efforts") or [])
        catalog.append({
            "code": f"M{idx}",
            "provider": provider,
            "model_id": str(raw.get("model_id", "")),
            "display_name": str(raw.get("display_name") or raw.get("model_id") or ""),
            "supported_efforts": efforts,
            "vision": raw.get("vision"),
            "cost_tier": raw.get("cost_tier"),
            "price": raw.get("price"),
            "available": bool(raw.get("available", True)),
            "requires_sharing_consent": bool(main_provider and provider != main_provider),
            "supports_cancellation": raw.get("supports_cancellation"),
        })
    return catalog


def _pick_effort(entry: dict[str, Any] | None, preference: str) -> str | None:
    if entry is None:
        return None
    efforts = entry.get("supported_efforts") or []
    if not efforts:
        return None
    if preference == "low":
        return str(efforts[0])
    if preference == "high":
        return str(efforts[-1])
    return str(efforts[len(efforts) // 2])


def _tier_rank(entry: dict[str, Any], *, high_first: bool = False) -> tuple[int, int]:
    tier = entry.get("cost_tier")
    if isinstance(tier, str) and tier in _COST_TIER_ORDER:
        val = _COST_TIER_ORDER[tier]
        return (0, -val if high_first else val)
    return (1, 0)


def _format_role_pair(entry: dict[str, Any] | None, effort: str | None) -> dict[str, Any] | None:
    if entry is None:
        return None
    return {
        "code": entry["code"],
        "provider": entry["provider"],
        "model_id": entry["model_id"],
        "display_name": entry["display_name"],
        "effort": effort,
        "requires_sharing_consent": entry["requires_sharing_consent"],
    }


def _select_candidate(
    pool: list[dict[str, Any]],
    *,
    high_first: bool = False,
    require_vision: bool = False,
    prefer_different_from: str | None = None,
    same_provider_first: bool = True,
) -> dict[str, Any] | None:
    candidates = [e for e in pool if e["available"]]
    if require_vision:
        candidates = [e for e in candidates if e.get("vision") is True]
    if not candidates:
        return None

    def sort_key(item: tuple[int, dict[str, Any]]) -> tuple[int, int, int, int, int]:
        idx, entry = item
        consent_penalty = 1 if (same_provider_first and entry["requires_sharing_consent"]) else 0
        same_model_penalty = 1 if (prefer_different_from and entry["model_id"] == prefer_different_from) else 0
        tier_unknown, tier_val = _tier_rank(entry, high_first=high_first)
        return (consent_penalty, same_model_penalty, tier_unknown, tier_val, idx)

    return min(enumerate(candidates), key=sort_key)[1]


def _build_presets(catalog: list[dict[str, Any]], *, has_exams: bool, needs_visual: bool) -> dict[str, dict[str, Any]]:
    # Economy: lowest known cost_tier, minimal effort, same provider first.
    econ_reader = _select_candidate(catalog, high_first=False) if has_exams else None
    econ_scan = _select_candidate(catalog, high_first=False, require_vision=True) if (has_exams and needs_visual) else None
    econ_solver = _select_candidate(catalog, high_first=False)
    econ_reviewer = _select_candidate(
        catalog,
        high_first=False,
        prefer_different_from=econ_solver["model_id"] if econ_solver else None,
    )

    # Balanced: fast reader, vision-capable scan, stronger solver, distinct capable reviewer.
    bal_reader = _select_candidate(catalog, high_first=False) if has_exams else None
    bal_scan = _select_candidate(catalog, high_first=False, require_vision=True) if (has_exams and needs_visual) else None
    bal_solver = _select_candidate(catalog, high_first=True)
    bal_reviewer = _select_candidate(
        catalog,
        high_first=True,
        prefer_different_from=bal_solver["model_id"] if bal_solver else None,
    )

    # Maximum quality: highest known tier/capability and effort within available catalog.
    max_reader = _select_candidate(catalog, high_first=True) if has_exams else None
    max_scan = _select_candidate(catalog, high_first=True, require_vision=True) if (has_exams and needs_visual) else None
    max_solver = _select_candidate(catalog, high_first=True)
    max_reviewer = _select_candidate(
        catalog,
        high_first=True,
        prefer_different_from=max_solver["model_id"] if max_solver else None,
    )

    return {
        "economy": {
            "label": "Economy",
            "final_check_policy": "automatic",
            "roles": {
                "exam_reader": _format_role_pair(econ_reader, _pick_effort(econ_reader, "low")),
                "difficult_scan": _format_role_pair(econ_scan, _pick_effort(econ_scan, "medium")),
                "solution_specialist": _format_role_pair(econ_solver, _pick_effort(econ_solver, "low")),
                "reviewer": _format_role_pair(econ_reviewer, _pick_effort(econ_reviewer, "medium")),
                "final_checker": _format_role_pair(econ_reviewer, _pick_effort(econ_reviewer, "medium")),
            },
        },
        "balanced": {
            "label": "Balanced",
            "final_check_policy": "automatic",
            "roles": {
                "exam_reader": _format_role_pair(bal_reader, _pick_effort(bal_reader, "low")),
                "difficult_scan": _format_role_pair(bal_scan, _pick_effort(bal_scan, "medium")),
                "solution_specialist": _format_role_pair(bal_solver, _pick_effort(bal_solver, "medium")),
                "reviewer": _format_role_pair(bal_reviewer, _pick_effort(bal_reviewer, "medium")),
                "final_checker": _format_role_pair(bal_reviewer, _pick_effort(bal_reviewer, "medium")),
            },
        },
        "max_quality": {
            "label": "Maximum quality",
            "final_check_policy": "always",
            "roles": {
                "exam_reader": _format_role_pair(max_reader, _pick_effort(max_reader, "high")),
                "difficult_scan": _format_role_pair(max_scan, _pick_effort(max_scan, "high")),
                "solution_specialist": _format_role_pair(max_solver, _pick_effort(max_solver, "high")),
                "reviewer": _format_role_pair(max_reviewer, _pick_effort(max_reviewer, "high")),
                "final_checker": _format_role_pair(max_reviewer, _pick_effort(max_reviewer, "high")),
            },
        },
        "manual": {
            "label": "Manual",
            "final_check_policy": "automatic",
            "roles": {role: None for role in ROLES},
        },
    }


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
    view: str = "advanced",
    covers_net_gross: bool = False,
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
        "view": view,
    }
    if role is not None:
        q["role"] = role
    if covers_net_gross:
        q["covers_net_gross"] = True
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


def _additional_providers(catalog: list[dict[str, Any]], *, only_used_by: set[str] | None = None) -> list[str]:
    providers: list[str] = []
    for entry in catalog:
        if entry["requires_sharing_consent"]:
            prov = entry["provider"]
            if only_used_by is not None and prov not in only_used_by:
                continue
            if prov not in providers:
                providers.append(prov)
    return providers


def _preset_providers_used(preset: dict[str, Any]) -> set[str]:
    used: set[str] = set()
    for role_cfg in (preset.get("roles") or {}).values():
        if isinstance(role_cfg, dict) and role_cfg.get("provider"):
            used.add(str(role_cfg["provider"]))
    return used


def _build_question_pool(
    mode: str,
    profile: dict[str, Any],
    inventory: dict[str, Any] | None,
    capabilities: dict[str, Any],
    catalog: list[dict[str, Any]],
    presets: dict[str, dict[str, Any]],
    conflicts: list[dict[str, str]] | None,
    *,
    has_exams: bool,
    needs_visual: bool,
    prior_covers_net_gross: bool,
    ambiguous_net_gross: bool,
    force_include_net_gross: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    suppressed: list[dict[str, str]] = []
    questions: list[dict[str, Any]] = []
    host_cap = int(capabilities.get("concurrency_cap", 5))
    effective_cap = min(5, max(0, host_cap))
    grants = profile.get("grants") if isinstance(profile.get("grants"), dict) else {}

    def record_suppressed(key: str, reason: str) -> None:
        suppressed.append({"key": key, "reason": reason})

    # Always-visible clarifications (never hidden behind collapsed sections).
    if conflicts:
        questions.append(_make_question(
            key="destination_conflict",
            section="Clarifications",
            prompt=(
                "Existing unrelated plan or deliverable found at destination. "
                "How should we proceed?"
            ),
            kind="single_choice",
            options=_choice_options([
                ("A", "Use a separate subject directory", "separate_dir"),
                ("B", "Preserve existing files and stop", "abort"),
                ("C", "Explicitly adopt this directory after review", "confirm_existing"),
            ]),
            default=None,
            required=True,
            consent_sensitive=True,
            view="clarification",
            meta={"conflicts": list(conflicts)},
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
            view="clarification",
            meta={"source_id": sid, "locator": loc},
        ))

    if capabilities.get("session_inheritance") == "unavailable":
        questions.append(_make_question(
            key="session_inheritance_route",
            section="Clarifications",
            prompt=(
                "Host cannot guarantee a matching fresh planner. Choose how to proceed?"
            ),
            kind="single_choice",
            options=_choice_options([
                ("A", "Switch to guided manual workflow", "manual_workflow"),
                ("B", "Stop here without switching", "abort"),
            ]),
            default=None,
            required=True,
            view="clarification",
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
            view="clarification",
        ))

    # Helper builders for Quick vs Advanced shared keys.
    model_setup_q = _make_question(
        key="model_setup",
        section="Models and runtime",
        prompt="Model setup?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Economy", "economy"),
            ("B", "Balanced", "balanced"),
            ("C", "Maximum quality", "max_quality"),
            ("D", "Manual", "manual"),
        ], default_value="balanced"),
        default="balanced",
        required=False,
        view="quick",
    )
    availability_q = _make_question(
        key="availability_windows",
        section="Exam and materials",
        prompt=(
            "Available study windows before the exam? Include breaks or say \"net\"."
            if mode == "quick"
            else "Which study windows are available on each day?"
        ),
        kind="windows",
        default=None,
        required=True,
        view="quick",
        covers_net_gross=(mode == "quick" or prior_covers_net_gross),
    )
    scope_q = _make_question(
        key="scope_topics",
        section="Exam and materials",
        prompt="Which topics are included or excluded?",
        kind="text",
        default="confirmed_syllabus",
        required=False,
        view="quick",
    )
    level_q = _make_question(
        key="current_level",
        section="Student and outputs",
        prompt="Current level?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Zero", "zero"),
            ("B", "Beginner", "beginner"),
            ("C", "Intermediate", "intermediate"),
            ("D", "Advanced", "advanced"),
            ("E", "Unknown", "unknown"),
        ], default_value="unknown"),
        default="unknown",
        required=False,
        view="quick",
    )
    strategy_q = _make_question(
        key="strategy",
        section="Student and outputs",
        prompt="Study strategy?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Strict 80/20", "A"),
            ("B", "Excellence", "B"),
        ]),
        default=None,
        required=True,
        view="quick",
    )
    execution_q = _make_question(
        key="execution",
        section="Student and outputs",
        prompt="Execution?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Autonomous", "autonomous"),
            ("B", "Approve each stage", "interactive"),
        ]),
        default=None,
        required=True,
        view="quick",
    )
    diagnostic_q = _make_question(
        key="diagnostic",
        section="Student and outputs",
        prompt="Diagnostic?",
        kind="single_choice",
        options=_choice_options([
            ("A", "No", "none"),
            ("B", "Live after course mapping", "live"),
            ("C", "Self-scored first task", "self_scored"),
        ], default_value="none"),
        default="none",
        required=False,
        consent_sensitive=True,
        view="quick",
    )

    if mode == "quick":
        if not profile.get("subject"):
            questions.append(_make_question(
                key="subject",
                section="Exam and materials",
                prompt="What subject are you preparing for?",
                kind="text",
                default=None,
                required=True,
                view="quick",
            ))
        questions.append(model_setup_q)
        used_provs = _preset_providers_used(presets.get("balanced") or {})
        for prov in _additional_providers(catalog, only_used_by=used_provs):
            if prov not in grants:
                questions.append(_make_question(
                    key=f"provider_grant:{prov}",
                    section="Models and runtime",
                    prompt=f"May provider '{prov}' receive the listed material for the proposed role?",
                    kind="consent",
                    options=_choice_options([("A", "No", False), ("B", "Yes", True)], default_value=False),
                    default=False,
                    consent_sensitive=True,
                    view="clarification",
                    meta={"provider": prov},
                ))
        questions.extend([availability_q, scope_q, level_q, strategy_q, execution_q, diagnostic_q])
        if not has_exams:
            record_suppressed("role_exam_reader", "no_previous_exams")
            record_suppressed("role_difficult_scan", "no_previous_exams")
        elif not needs_visual:
            record_suppressed("role_difficult_scan", "no_visual_escalation")
        return (questions, suppressed)

    # Advanced mode full canonical ordering.
    questions.append(model_setup_q)

    if has_exams:
        questions.append(_make_question(
            key="role_exam_reader",
            section="Models and runtime",
            prompt="Which model and effort should read past assessments?",
            kind="model_effort",
            default=(presets["balanced"]["roles"]["exam_reader"] or {}).get("code"),
            role="exam_reader",
        ))
        if needs_visual:
            questions.append(_make_question(
                key="role_difficult_scan",
                section="Models and runtime",
                prompt="Which model and effort should handle difficult exam scans?",
                kind="model_effort",
                default=(presets["balanced"]["roles"]["difficult_scan"] or {}).get("code"),
                role="difficult_scan",
            ))
        else:
            record_suppressed("role_difficult_scan", "no_visual_escalation")
    else:
        record_suppressed("role_exam_reader", "no_previous_exams")
        record_suppressed("role_difficult_scan", "no_previous_exams")

    questions.append(_make_question(
        key="role_solution_specialist",
        section="Models and runtime",
        prompt="Which model and effort should solve or audit questions?",
        kind="model_effort",
        default=(presets["balanced"]["roles"]["solution_specialist"] or {}).get("code"),
        role="solution_specialist",
    ))
    questions.append(_make_question(
        key="role_reviewer",
        section="Models and runtime",
        prompt="Which model and effort should independently review the draft?",
        kind="model_effort",
        default=(presets["balanced"]["roles"]["reviewer"] or {}).get("code"),
        role="reviewer",
    ))
    questions.append(_make_question(
        key="final_check_policy",
        section="Models and runtime",
        prompt="How should the final check run?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Automatic", "automatic"),
            ("B", "Always", "always"),
            ("C", "Scripts only", "scripts_only"),
        ], default_value="automatic"),
        default="automatic",
    ))
    questions.append(_make_question(
        key="role_final_checker",
        section="Models and runtime",
        prompt="Which model and effort should run the extra check?",
        kind="model_effort",
        default="reuse_reviewer",
        role="final_checker",
    ))
    if effective_cap >= 1:
        questions.append(_make_question(
            key="max_workers",
            section="Models and runtime",
            prompt=f"How many delegated workers may run at once? (1-{effective_cap})",
            kind="integer",
            default=effective_cap,
            meta={"min": 1, "max": effective_cap},
        ))
    else:
        record_suppressed("max_workers", "zero_delegation_slots")
    questions.append(_make_question(
        key="fallbacks",
        section="Models and runtime",
        prompt="Which fallbacks are allowed for each role? List ordered pairs by role.",
        kind="fallbacks",
        default={},
    ))
    questions.append(_make_question(
        key="retry_limit",
        section="Models and runtime",
        prompt="How many replacement attempts per failed batch?",
        kind="integer",
        default=2,
        meta={"min": 0, "max": 5},
    ))
    for prov in _additional_providers(catalog):
        questions.append(_make_question(
            key=f"provider_grant:{prov}",
            section="Models and runtime",
            prompt=f"May provider '{prov}' receive the listed material for the listed role?",
            kind="consent",
            options=_choice_options([("A", "No", False), ("B", "Yes", True)], default_value=False),
            default=False,
            consent_sensitive=True,
            meta={"provider": prov},
        ))
    questions.append(_make_question(
        key="runtime_limit",
        section="Models and runtime",
        prompt="What limit applies to the AI run's elapsed time?",
        kind="text",
        default="host_limits",
    ))
    questions.append(_make_question(
        key="spending_limit",
        section="Models and runtime",
        prompt="What spending limit applies?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Existing authorized access only", "existing_only"),
            ("B", "Allow approved new paid access", "new_paid_approved"),
        ], default_value="existing_only"),
        default="existing_only",
        consent_sensitive=True,
    ))

    # Exam and materials
    if not profile.get("subject"):
        questions.append(_make_question(
            key="subject",
            section="Exam and materials",
            prompt="What subject are you preparing for?",
            kind="text",
            default=None,
            required=True,
        ))
    else:
        record_suppressed("subject", "already_settled")
    questions.append(_make_question(
        key="exam_date",
        section="Exam and materials",
        prompt="When is the exam, including time zone if relevant?",
        kind="text",
        default="unknown",
    ))
    questions.append(availability_q)
    include_net_gross = force_include_net_gross or not prior_covers_net_gross or ambiguous_net_gross
    if include_net_gross:
        questions.append(_make_question(
            key="availability_net_gross",
            section="Exam and materials",
            prompt="Does availability already exclude breaks and interruptions?",
            kind="single_choice",
            options=_choice_options([
                ("A", "Net", "net"),
                ("B", "Gross", "gross"),
            ]),
            default=None,
            required=True,
        ))
    else:
        record_suppressed("availability_net_gross", "combined_in_quick")

    questions.append(_make_question(
        key="target_mark",
        section="Exam and materials",
        prompt="What mark are you aiming for, on what scale?",
        kind="text",
        default="none",
    ))
    questions.append(_make_question(
        key="exam_format",
        section="Exam and materials",
        prompt="What is the exam format?",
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
    questions.append(_make_question(
        key="exam_duration",
        section="Exam and materials",
        prompt="How long is the exam?",
        kind="text",
        default="unknown",
    ))
    questions.append(_make_question(
        key="exam_difficulty",
        section="Exam and materials",
        prompt="How difficult do you expect it to be?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Standard", "standard"),
            ("B", "Difficult", "difficult"),
            ("C", "Extremely difficult", "extremely_difficult"),
            ("D", "Unknown", "unknown"),
        ], default_value="unknown"),
        default="unknown",
    ))
    questions.append(scope_q)
    questions.append(_make_question(
        key="materials_allowed",
        section="Exam and materials",
        prompt="Which materials can we use?",
        kind="multi_choice",
        options=_choice_options([
            ("A", "Courses", "courses"),
            ("B", "TDs", "tds"),
            ("C", "TPs", "tps"),
            ("D", "Past papers", "past_papers"),
            ("E", "Corrections", "corrections"),
            ("F", "Other", "other"),
        ]),
        default="confirmed_roles",
    ))
    if has_exams:
        questions.append(_make_question(
            key="instructor_continuity",
            section="Exam and materials",
            prompt="Which papers share your current instructor or syllabus?",
            kind="text",
            default="unknown",
        ))
    else:
        record_suppressed("instructor_continuity", "no_previous_exams")
    questions.append(_make_question(
        key="instructor_announcements",
        section="Exam and materials",
        prompt="What has the instructor announced or emphasized?",
        kind="text",
        default="none",
    ))
    questions.append(_make_question(
        key="language_terms",
        section="Exam and materials",
        prompt="Which language and technical terminology do you prefer?",
        kind="text",
        default="conversation_language",
    ))

    # Student and outputs
    questions.append(level_q)
    questions.append(_make_question(
        key="topic_mastery",
        section="Student and outputs",
        prompt="Which topics are mastered, shaky or untouched?",
        kind="text",
        default="no_additional_evidence",
    ))
    if has_exams:
        questions.append(_make_question(
            key="seen_exposure",
            section="Student and outputs",
            prompt="Which papers or questions have you already seen?",
            kind="text",
            default="unknown",
        ))
    else:
        record_suppressed("seen_exposure", "no_previous_exams")
    questions.append(diagnostic_q)
    questions.append(strategy_q)
    questions.append(execution_q)
    questions.append(_make_question(
        key="solution_depth",
        section="Student and outputs",
        prompt="How deeply should solutions be checked or developed?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Economy", "economy"),
            ("B", "Balanced", "balanced"),
            ("C", "Maximum", "max"),
        ], default_value="balanced"),
        default="balanced",
    ))
    questions.append(_make_question(
        key="answer_visibility",
        section="Student and outputs",
        prompt="How much answer material should I give you?",
        kind="single_choice",
        options=_choice_options([
            ("A", "None", "none"),
            ("B", "Hints", "hints"),
            ("C", "Hints and final answers", "hints_and_answers"),
            ("D", "Fully worked", "full"),
        ], default_value="hints"),
        default="hints",
    ))
    questions.append(_make_question(
        key="pattern_report",
        section="Student and outputs",
        prompt="Would you like a separate pattern report?",
        kind="single_choice",
        options=_choice_options([
            ("A", "No", False),
            ("B", "Yes", True),
        ], default_value=False),
        default=False,
    ))
    questions.append(_make_question(
        key="phone_layout",
        section="Student and outputs",
        prompt="Which phone layout do you prefer?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Detailed", "detailed"),
            ("B", "Compact", "compact"),
        ], default_value="detailed"),
        default="detailed",
    ))
    questions.append(_make_question(
        key="render_retention",
        section="Student and outputs",
        prompt="What should happen to disposable renders after validation?",
        kind="single_choice",
        options=_choice_options([
            ("A", "Remove", "remove"),
            ("B", "Keep locally for debugging", "keep"),
        ], default_value="remove"),
        default="remove",
    ))
    return (questions, suppressed)


def build_intake_form(
    mode: str,
    profile: dict[str, Any] | None,
    inventory: dict[str, Any] | None,
    capabilities: dict[str, Any],
    conflicts: list[dict[str, str]] | None = None,
    *,
    prior_form: dict[str, Any] | None = None,
    root: str | Path | None = None,
    persist: bool = False,
    ambiguous_net_gross: bool = False,
) -> dict[str, Any]:
    """Build Quick or Advanced numbered intake form with stable key-to-number map."""
    norm_mode = mode.strip().lower()
    if norm_mode not in {"quick", "advanced"}:
        raise ValueError(f"Intake mode must be 'quick' or 'advanced' (got {mode!r})")

    prof = dict(profile or {})
    has_exams, needs_visual = _inventory_exam_status(inventory, prof)
    promised_future_exams = bool(prof.get("promised_future_exams", False))
    catalog = _build_model_catalog(capabilities)
    presets = _build_presets(catalog, has_exams=has_exams, needs_visual=needs_visual)
    read_only_roles, base_limits = _build_read_only_roles(capabilities)
    limitations = _host_limitations(capabilities, base_limits)

    prior_questions: list[dict[str, Any]] = []
    if prior_form and isinstance(prior_form.get("questions"), list):
        prior_questions = [dict(q) for q in prior_form["questions"] if isinstance(q, dict)]
    prior_covers_net_gross = any(
        q.get("key") == "availability_windows" and q.get("covers_net_gross")
        for q in prior_questions
    )

    pool, suppressed = _build_question_pool(
        norm_mode,
        prof,
        inventory,
        capabilities,
        catalog,
        presets,
        conflicts,
        has_exams=has_exams,
        needs_visual=needs_visual,
        prior_covers_net_gross=prior_covers_net_gross,
        ambiguous_net_gross=ambiguous_net_gross,
        force_include_net_gross=False,
    )
    pool_by_key = {q["key"]: q for q in pool}

    ordered: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    next_number = 1

    # Preserve prior numbers verbatim when expanding Quick -> Advanced.
    if prior_questions:
        prior_sorted = sorted(prior_questions, key=lambda item: int(item["number"]))
        for pq in prior_sorted:
            key = str(pq["key"])
            if key in seen_keys:
                continue
            num = int(pq["number"])
            merged = dict(pq)
            merged["number"] = num
            ordered.append(merged)
            seen_keys.add(key)
            next_number = max(next_number, num + 1)

    # Append new questions without renumbering earlier items.
    deferred_followup: list[dict[str, Any]] = []
    for q in pool:
        key = q["key"]
        if key in seen_keys:
            continue
        if key == "availability_net_gross" and prior_covers_net_gross and ambiguous_net_gross:
            deferred_followup.append(q)
            continue
        item = dict(q)
        item["number"] = next_number
        ordered.append(item)
        seen_keys.add(key)
        next_number += 1

    for q in deferred_followup:
        key = q["key"]
        if key in seen_keys:
            continue
        item = dict(q)
        item["number"] = next_number
        ordered.append(item)
        seen_keys.add(key)
        next_number += 1

    # Ensure if a prior Quick question was suppressed on later check we keep key_to_number accurate.
    key_to_number = {q["key"]: q["number"] for q in ordered}
    number_to_key = {str(q["number"]): q["key"] for q in ordered}
    defaults_summary = [
        {"key": q["key"], "number": q["number"], "default_display": _format_default_display(q)}
        for q in ordered
        if not q.get("required") and q.get("default") is not None
    ]

    conditional_exam_settings: list[str] = []
    if not has_exams and promised_future_exams:
        conditional_exam_settings = ["role_exam_reader", "role_difficult_scan", "instructor_continuity", "seen_exposure"]

    form: dict[str, Any] = {
        "schema_version": subject_state.SCHEMA_VERSION,
        "mode": norm_mode,
        "has_exams": has_exams,
        "needs_visual_escalation": needs_visual,
        "promised_future_exams": promised_future_exams,
        "conditional_exam_settings": conditional_exam_settings,
        "read_only_roles": read_only_roles,
        "model_catalog": catalog,
        "presets": presets,
        "questions": ordered,
        "key_to_number": key_to_number,
        "number_to_key": number_to_key,
        "suppressed_keys": suppressed,
        "defaults_summary": defaults_summary,
        "limitations": limitations,
        "pool_keys": list(pool_by_key.keys()),
    }

    if persist and root is not None:
        save_intake_map(root, form)
    return form


def render_intake_form(form: dict[str, Any]) -> str:
    """Render numbered intake form as clean Markdown with unnumbered section labels."""
    lines: list[str] = []
    for role in form.get("read_only_roles") or []:
        if role["role"] == "main_agent":
            effort = role.get("observed_effort") or "unreported"
            lines.append(
                f"**{role['label']}** — {role['display_name']} (effort: {effort}, {role['status_label']})"
            )
        else:
            lines.append(
                f"**{role['label']}** — {role['display_name']} ({role['status_label']})"
            )
            if role.get("disclosed_limitation"):
                lines.append(f"  Limitation: {role['disclosed_limitation']}")

    if form.get("model_catalog"):
        lines.append("")
        codes = []
        for entry in form["model_catalog"]:
            efforts = "/".join(entry["supported_efforts"]) if entry["supported_efforts"] else "provider default"
            status = "available" if entry["available"] else "unavailable"
            vision = "vision" if entry["vision"] is True else ("no-vision" if entry["vision"] is False else "vision unknown")
            codes.append(f"{entry['code']}={entry['display_name']} ({entry['provider']}, {efforts}, {vision}, {status})")
        lines.append("Models: " + " · ".join(codes))

    current_section: str | None = None
    for q in form.get("questions") or []:
        sec = q.get("section")
        if sec and sec != current_section:
            lines.append("")
            lines.append(f"**{sec}**")
            current_section = sec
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
                default_note = f" Default: {q['default']}."
            elif q.get("required"):
                default_note = " (required)"
            lines.append(f"**{q['number']}. {q['prompt']}**{default_note}")

    if form.get("promised_future_exams"):
        lines.append("")
        lines.append("Future exam upload noted; exam-reader questions are deferred until papers arrive.")

    return "\n".join(lines) + "\n"


_DEFAULTS_PHRASE_RE = re.compile(
    r"\b(?:rest\s+(?:are\s+)?defaults?|defaults?\s+for\s+(?:the\s+)?rest|remaining\s+defaults?|accept\s+defaults?)\b",
    re.I,
)
_ACCEPT_EXCEPT_RE = re.compile(r"\baccept\s+defaults?\s+except\s+", re.I)
_NO_EXAMS_RE = re.compile(
    r"\b(?:no\s+(?:previous|past)\s+(?:exams?|papers?)|no\s+exams?(?:\s+yet)?|without\s+(?:previous\s+|past\s+)?exams?)\b",
    re.I,
)
_PROMISED_EXAM_RE = re.compile(
    r"\b(?:will\s+upload|promise[sd]?|plan\s+to\s+upload|upload\s+later|exams?\s+later|papers?\s+later|later\s+(?:past\s+)?(?:papers?|exams?))\b",
    re.I,
)
_NET_CUE_RE = re.compile(r"\b(?:net|exclud(?:e|es|ing)\s+breaks?)\b", re.I)
_GROSS_CUE_RE = re.compile(r"\b(?:gross|includ(?:e|es|ing)\s+breaks?)\b", re.I)
_NUMBERED_CLAUSE_RE = re.compile(r"^(\d+)\s*[.):]?\s+(.+)$")
_MODEL_TOKEN_RE = re.compile(r"^(M\d+|[A-Za-z0-9._-]+/[A-Za-z0-9._-]+|[A-Za-z0-9._-]+)(?:\s+([A-Za-z0-9_-]+))?$", re.I)
_ROLE_NAME_ALIASES: dict[str, str] = {
    "exam_reader": "exam_reader",
    "exam reader": "exam_reader",
    "reader": "exam_reader",
    "readers": "exam_reader",
    "difficult_scan": "difficult_scan",
    "difficult scan": "difficult_scan",
    "scan": "difficult_scan",
    "scan specialist": "difficult_scan",
    "solution_specialist": "solution_specialist",
    "solution specialist": "solution_specialist",
    "solution": "solution_specialist",
    "solver": "solution_specialist",
    "reviewer": "reviewer",
    "final_checker": "final_checker",
    "final checker": "final_checker",
    "checker": "final_checker",
}
_CLAUSE_PREFIX_RE = (
    r"(?:"
    r"\d+\s*(?:[.):]|\s)|"
    r"rest\s+(?:are\s+)?defaults?|defaults?\s+for\s+(?:the\s+)?rest|remaining\s+defaults?|accept\s+defaults?|"
    r"no\s+(?:previous|past)\s+(?:exams?|papers?)|no\s+exams?|without\s+(?:previous\s+|past\s+)?exams?|"
    r"will\s+upload|promise[sd]?|plan\s+to\s+upload|"
    r"exam\s+date|deadline|windows?|availability|strategy|execution|level|current\s+level|"
    r"diagnostic|solution\s+depth|answer(?:s|\s+visibility)|pattern\s+report|phone\s+layout|"
    r"render\s+retention|subject|scope|topics|"
    r"override\s+|exam[_\s]reader|difficult[_\s]scan|solution[_\s]specialist|solver|reviewer|final[_\s]checker|checker|"
    r"fallbacks?|retries|retry\s+limit|workers?|max[_\s]workers|spending"
    r")"
)
_COMMA_SPLIT_RE = re.compile(rf",\s*(?={_CLAUSE_PREFIX_RE})", re.I)


def _lookup_catalog_entry(token: str, catalog: list[dict[str, Any]]) -> dict[str, Any] | None:
    norm = token.strip().lower()
    for entry in catalog:
        if entry["code"].lower() == norm:
            return entry
        if entry["model_id"].lower() == norm:
            return entry
        if f"{entry['provider']}/{entry['model_id']}".lower() == norm:
            return entry
    return None


def _parse_model_effort(raw: str, catalog: list[dict[str, Any]]) -> Any:
    text = raw.strip()
    low = text.lower()
    if low in {"none", "skip"}:
        return None
    if low.startswith("reuse "):
        target = low[6:].strip()
        return {"reuse_from": _ROLE_NAME_ALIASES.get(target, target)}
    if low == "reuse_reviewer":
        return {"reuse_from": "reviewer"}
    match = _MODEL_TOKEN_RE.match(text)
    if not match:
        return text
    model_tok, effort_tok = match.group(1), match.group(2)
    entry = _lookup_catalog_entry(model_tok, catalog)
    effort = effort_tok.lower() if effort_tok else None
    if entry is not None:
        return {
            "code": entry["code"],
            "provider": entry["provider"],
            "model_id": entry["model_id"],
            "display_name": entry["display_name"],
            "effort": effort,
            "requires_sharing_consent": entry["requires_sharing_consent"],
        }
    if "/" in model_tok:
        prov, mod = model_tok.split("/", 1)
        return {"provider": prov, "model_id": mod, "effort": effort}
    return {"model_id": model_tok, "effort": effort}


def _parse_option_value(q: dict[str, Any], raw: str) -> Any:
    text = raw.strip()
    low = text.lower()
    for opt in q.get("options") or []:
        if opt["code"].lower() == low:
            return opt["value"]
        if str(opt["label"]).lower() == low:
            return opt["value"]
        if isinstance(opt["value"], str) and opt["value"].lower() == low:
            return opt["value"]
    return text


def _parse_multi_choice(q: dict[str, Any], raw: str) -> list[Any]:
    tokens = [t for t in re.split(r"[\s,+]+", raw.strip()) if t]
    values: list[Any] = []
    for tok in tokens:
        val = _parse_option_value(q, tok)
        if val not in values:
            values.append(val)
    return values


def _parse_fallbacks(raw: str, catalog: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    text = raw.strip()
    if text.lower() in {"none", "{}", "no", "default"}:
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    for segment in re.split(r";", text):
        seg = segment.strip()
        if not seg or ":" not in seg:
            continue
        role_raw, pairs_raw = seg.split(":", 1)
        role_key = _ROLE_NAME_ALIASES.get(role_raw.strip().lower(), role_raw.strip().lower())
        pairs: list[dict[str, Any]] = []
        for item in pairs_raw.split(","):
            parsed = _parse_model_effort(item, catalog)
            if isinstance(parsed, dict):
                pairs.append(parsed)
        if pairs:
            result[role_key] = pairs
    return result


def _parse_value_for_question(q: dict[str, Any], raw: str, catalog: list[dict[str, Any]]) -> Any:
    kind = q.get("kind")
    if kind in {"single_choice", "consent"}:
        return _parse_option_value(q, raw)
    if kind == "multi_choice":
        return _parse_multi_choice(q, raw)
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
    if _ACCEPT_EXCEPT_RE.search(text):
        apply_defaults = True
        text = _ACCEPT_EXCEPT_RE.sub("", text)

    clauses: list[str] = []
    for chunk in re.split(r"[\n;]+", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        for piece in _COMMA_SPLIT_RE.split(chunk):
            part = piece.strip()
            if not part:
                continue
            if _DEFAULTS_PHRASE_RE.fullmatch(part):
                apply_defaults = True
                continue
            clauses.append(part)
    return (clauses, apply_defaults)


def _match_natural_language(clause: str, catalog: list[dict[str, Any]]) -> list[tuple[str, Any]]:
    pairs: list[tuple[str, Any]] = []
    low = clause.lower().strip()

    # Role override: "[override] <role> [to] <model_spec>"
    m_role = re.match(
        r"^(?:override\s+)?(exam[_\s]reader|difficult[_\s]scan|solution[_\s]specialist|solver|reviewer|final[_\s]checker|checker)\s+(?:to\s+)?(.+)$",
        clause,
        re.I,
    )
    if m_role:
        role_name = _ROLE_NAME_ALIASES[m_role.group(1).lower()]
        pairs.append((f"role_{role_name}", _parse_model_effort(m_role.group(2), catalog)))
        return pairs

    nl_patterns: list[tuple[str, str]] = [
        (r"^(?:exam\s+date|deadline)\s*[:=]?\s*(.+)$", "exam_date"),
        (r"^(?:study\s+)?(?:windows?|availability)\s*[:=]?\s*(.+)$", "availability_windows"),
        (r"^subject\s*[:=]?\s*(.+)$", "subject"),
        (r"^(?:scope|topics?)\s*[:=]?\s*(.+)$", "scope_topics"),
    ]
    for pattern, key in nl_patterns:
        match = re.match(pattern, clause, re.I)
        if match:
            pairs.append((key, match.group(1).strip()))
            return pairs

    m_strat = re.match(r"^strategy\s*[:=]?\s*(.+)$", clause, re.I)
    if m_strat:
        val = m_strat.group(1).strip().lower()
        if val in {"a", "strict 80/20", "80/20", "triage"}:
            pairs.append(("strategy", "A"))
        elif val in {"b", "excellence"}:
            pairs.append(("strategy", "B"))
        else:
            pairs.append(("strategy", m_strat.group(1).strip()))
        return pairs

    m_exec = re.match(r"^execution\s*[:=]?\s*(.+)$", clause, re.I)
    if m_exec:
        val = m_exec.group(1).strip().lower()
        if val in {"a", "autonomous"}:
            pairs.append(("execution", "autonomous"))
        elif val in {"b", "interactive", "approve each stage", "approve"}:
            pairs.append(("execution", "interactive"))
        else:
            pairs.append(("execution", m_exec.group(1).strip()))
        return pairs

    m_level = re.match(r"^(?:current\s+)?level\s*[:=]?\s*(.+)$", clause, re.I)
    if m_level:
        val = m_level.group(1).strip().lower()
        mapping = {"a": "zero", "b": "beginner", "c": "intermediate", "d": "advanced", "e": "unknown"}
        pairs.append(("current_level", mapping.get(val, val)))
        return pairs

    m_diag = re.match(r"^diagnostic\s*[:=]?\s*(.+)$", clause, re.I)
    if m_diag:
        val = m_diag.group(1).strip().lower()
        if val in {"a", "no", "none"}:
            pairs.append(("diagnostic", "none"))
        elif val in {"b", "live", "live after course mapping"}:
            pairs.append(("diagnostic", "live"))
        elif val in {"c", "self_scored", "self-scored", "self scored", "self-scored first task"}:
            pairs.append(("diagnostic", "self_scored"))
        else:
            pairs.append(("diagnostic", val))
        return pairs

    m_depth = re.match(r"^solution\s+depth\s*[:=]?\s*(.+)$", clause, re.I)
    if m_depth:
        val = m_depth.group(1).strip().lower()
        mapping = {"a": "economy", "b": "balanced", "c": "max", "maximum": "max"}
        pairs.append(("solution_depth", mapping.get(val, val)))
        return pairs

    m_vis = re.match(r"^answer(?:\s+visibility|s)?\s*[:=]?\s*(.+)$", clause, re.I)
    if m_vis:
        val = m_vis.group(1).strip().lower()
        mapping = {
            "a": "none",
            "none": "none",
            "b": "hints",
            "hints": "hints",
            "c": "hints_and_answers",
            "hints_answers": "hints_and_answers",
            "hints and final answers": "hints_and_answers",
            "d": "full",
            "full": "full",
            "fully worked": "full",
        }
        pairs.append(("answer_visibility", mapping.get(val, val)))
        return pairs

    m_pat = re.match(r"^pattern\s+report\s*[:=]?\s*(.+)$", clause, re.I)
    if m_pat:
        val = m_pat.group(1).strip().lower()
        if val in {"a", "no", "false"}:
            pairs.append(("pattern_report", False))
        elif val in {"b", "yes", "true"}:
            pairs.append(("pattern_report", True))
        return pairs

    m_layout = re.match(r"^phone\s+layout\s*[:=]?\s*(.+)$", clause, re.I)
    if m_layout:
        val = m_layout.group(1).strip().lower()
        mapping = {"a": "detailed", "b": "compact"}
        pairs.append(("phone_layout", mapping.get(val, val)))
        return pairs

    m_workers = re.match(r"^(?:max[_\s]workers|workers?)\s*[:=]?\s*(\d+)$", low)
    if m_workers:
        pairs.append(("max_workers", int(m_workers.group(1))))
        return pairs

    m_retry = re.match(r"^(?:retry[_\s]limit|retries)\s*[:=]?\s*(\d+)$", low)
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
    """Parse numbered, natural-language, partial, and 'rest defaults' replies."""
    prof = dict(profile or {})
    catalog = list(form.get("model_catalog") or [])
    if not catalog and isinstance(capabilities, dict):
        catalog = _build_model_catalog(capabilities)
    questions = list(form.get("questions") or [])
    q_by_key = {q["key"]: q for q in questions}
    num_to_key = {str(k): v for k, v in (form.get("number_to_key") or {}).items()}
    key_to_num = dict(form.get("key_to_number") or {})

    clauses, apply_defaults = _split_reply_clauses(reply_text or "")
    has_exams: bool | None = form.get("has_exams")
    if prof.get("has_exams") is False or prof.get("no_previous_exams") is True:
        has_exams = False
    promised_future_exams = bool(prof.get("promised_future_exams", False))
    promised_future_uploads: list[str] = list(prof.get("promised_future_uploads") or [])

    explicit_values: dict[str, list[Any]] = {}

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
            if _NO_EXAMS_RE.search(clause):
                continue
            continue

        num_match = _NUMBERED_CLAUSE_RE.match(clause)
        if num_match and num_match.group(1) in num_to_key:
            key = num_to_key[num_match.group(1)]
            q = q_by_key[key]
            val = _parse_value_for_question(q, num_match.group(2), catalog)
            record_explicit(key, val)
            continue

        for nl_key, nl_val in _match_natural_language(clause, catalog):
            record_explicit(nl_key, nl_val)

    # Detect explicit conflicts without silently picking a winner.
    answers: dict[str, Any] = {}
    explicit_keys: list[str] = []
    conflicts: list[dict[str, Any]] = []
    conflict_keys: set[str] = set()

    for key, vals in explicit_values.items():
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

    # Derive net/gross from combined availability_windows reply when supplied.
    net_gross_ambiguous = False
    follow_ups_needed: list[str] = []
    if "availability_windows" in answers and "availability_net_gross" not in answers and "availability_net_gross" not in conflict_keys:
        win_text = str(answers["availability_windows"])
        has_net = bool(_NET_CUE_RE.search(win_text))
        has_gross = bool(_GROSS_CUE_RE.search(win_text))
        if has_net and has_gross:
            net_gross_ambiguous = True
            follow_ups_needed.append("availability_net_gross")
        elif has_net:
            answers["availability_net_gross"] = "net"
        elif has_gross:
            answers["availability_net_gross"] = "gross"
        else:
            prof_ng = prof.get("availability_net_gross")
            if prof_ng in {"net", "gross"}:
                answers["availability_net_gross"] = prof_ng
            else:
                net_gross_ambiguous = True
                follow_ups_needed.append("availability_net_gross")

    # Reuse settled profile values for keys not explicitly overridden or conflicted.
    reused_keys: list[str] = []
    skip_profile_keys = {"grants", "promised_future_uploads", "promised_future_exams", "has_exams", "no_previous_exams"}
    for key, val in prof.items():
        if key in skip_profile_keys or key in answers or key in conflict_keys:
            continue
        answers[key] = copy.deepcopy(val)
        reused_keys.append(key)

    # Apply defaults for non-required, non-conflicted unanswered questions.
    defaulted_keys: list[str] = []
    if apply_defaults:
        for q in questions:
            key = q["key"]
            if key in answers or key in conflict_keys or q.get("required"):
                continue
            if q.get("default") is not None:
                answers[key] = copy.deepcopy(q["default"])
                defaulted_keys.append(key)

    # Track unresolved required questions.
    unresolved_required: list[dict[str, Any]] = []
    for q in questions:
        if q.get("required") and q["key"] not in answers and q["key"] not in conflict_keys:
            unresolved_required.append({
                "key": q["key"],
                "number": q["number"],
                "prompt": q["prompt"],
            })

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

    # Also ensure every additional catalog provider has an explicit default_denied status if absent.
    for entry in catalog:
        if entry.get("requires_sharing_consent") and entry["provider"] not in grants:
            grants[entry["provider"]] = "default_denied"

    # Assemble role_selections starting from preset, overlaying explicit per-role overrides.
    selected_preset = answers.get("model_setup")
    presets = form.get("presets") or {}
    role_selections: dict[str, Any] = {}
    if isinstance(selected_preset, str) and selected_preset in presets and selected_preset != "manual":
        for rname, rcfg in (presets[selected_preset].get("roles") or {}).items():
            if rcfg is not None:
                role_selections[rname] = copy.deepcopy(rcfg)

    ignored_stale_roles: list[str] = []
    for rname in ROLES:
        rkey = f"role_{rname}"
        if rkey in explicit_keys:
            val = answers[rkey]
            if val is not None:
                role_selections[rname] = copy.deepcopy(val)
            else:
                role_selections.pop(rname, None)

    if has_exams is False:
        for stale in ("exam_reader", "difficult_scan"):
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
                role_selections[rname] = resolved_copy

    consent = {
        "diagnostic": (
            answers.get("diagnostic") in {"live", "self_scored"}
            and ("diagnostic" in explicit_keys or prof.get("diagnostic_consented") is True)
        ),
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
        "net_gross_ambiguous": net_gross_ambiguous,
        "has_exams": has_exams,
        "promised_future_exams": promised_future_exams,
        "promised_future_uploads": promised_future_uploads,
        "role_selections": role_selections,
        "ignored_stale_roles": ignored_stale_roles,
        "fallbacks": copy.deepcopy(answers.get("fallbacks") or {}),
        "grants": grants,
        "consent": consent,
    }


def _normalize_grant_status(raw: Any) -> str:
    if raw is True or raw == "granted":
        return "granted"
    if raw is False or raw == "denied":
        return "denied"
    return "default_denied"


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
            "code": entry["code"],
            "provider": prov,
            "model_id": entry["model_id"],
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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    blockers: list[dict[str, Any]] = []
    clarifications: list[dict[str, Any]] = []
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
    if effort is not None and supported and effort not in supported:
        blockers.append({
            "code": "unsupported_effort",
            "role": role,
            "provider": provider,
            "model_id": model_id,
            "effort": effort,
            "is_fallback": is_fallback,
            "detail": (
                f"Effort '{effort}' is not supported by '{provider}/{model_id}' "
                f"for role '{role}' (supported: {supported})."
            ),
            "alternatives": [*supported, "provider_default"],
        })

    if role == "difficult_scan" and entry.get("vision") is False:
        blockers.append({
            "code": "missing_vision_support",
            "role": role,
            "provider": provider,
            "model_id": model_id,
            "effort": effort,
            "is_fallback": is_fallback,
            "detail": (
                f"Model '{provider}/{model_id}' lacks visual support for difficult_scan; "
                "pick a visually capable pair or leave unreadable pages flagged."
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

    resolved_info = {
        "requested": {
            "provider": provider,
            "model_id": model_id,
            "effort": effort,
        },
        "resolved": {
            "code": entry["code"],
            "provider": provider,
            "model_id": model_id,
            "display_name": entry["display_name"],
            "effort": effort,
            "vision": entry.get("vision"),
        },
        "observed": {
            "provider": None,
            "model_id": None,
            "effort": None,
        },
    }
    return (blockers, clarifications, resolved_info)


def validate_model_and_consent(
    selections: dict[str, Any],
    capabilities: dict[str, Any],
    grants: dict[str, Any] | None = None,
    *,
    main_provider: str | None = None,
    consent: dict[str, Any] | None = None,
    has_exams: bool = True,
    role_fallbacks: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Validate model routing, inheritance, fallbacks, and consent before dispatch."""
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

    # Check session inheritance for fresh planner.
    planner_row = next(r for r in read_only_roles if r["role"] == "fresh_planner")
    if planner_row["inheritance_mode"] == "unavailable":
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

    # Check delegation slot cap.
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

    # Non-inferred consent boundaries.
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
    if (
        consent is not None
        and "diagnostic" in consent_map
        and consent_map.get("diagnostic") is not True
        and selections.get("diagnostic") in {"live", "self_scored"}
    ):
        blockers.append({
            "code": "missing_diagnostic_consent",
            "role": "consent",
            "provider": None,
            "model_id": None,
            "effort": None,
            "detail": "Diagnostic requires explicit student consent.",
            "alternatives": ["none"],
        })

    roles_input = dict(selections.get("roles") or {})
    raw_preset = selections.get("preset") or selections.get("model_setup")
    if isinstance(raw_preset, str):
        preset_norm = raw_preset.strip().lower().replace("-", "_").replace(" ", "_")
        preset: Any = "max_quality" if preset_norm == "maximum_quality" else preset_norm
    else:
        preset = raw_preset
    if has_exams:
        active_roles: list[str] = list(ROLES)
        if selections.get("needs_visual_escalation") is False:
            active_roles.remove("difficult_scan")
    else:
        active_roles = ["solution_specialist", "reviewer", "final_checker"]
        for stale in ("exam_reader", "difficult_scan"):
            if stale in roles_input and roles_input[stale] is not None:
                ignored_stale_roles.append(stale)

    for role in active_roles:
        raw_pair = roles_input.get(role)
        if isinstance(raw_pair, dict) and raw_pair.get("reuse_from"):
            target = raw_pair["reuse_from"]
            if target in roles_input and isinstance(roles_input[target], dict):
                raw_pair = copy.deepcopy(roles_input[target])
        if raw_pair is None:
            if preset == "manual":
                blockers.append({
                    "code": "missing_manual_role",
                    "role": role,
                    "provider": None,
                    "model_id": None,
                    "effort": None,
                    "detail": f"Manual setup requires a valid pair or explicit reuse for role '{role}'.",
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
        )
        blockers.extend(r_blockers)
        for item in r_clars:
            add_clarification(item)
        if r_info is not None:
            resolved_roles[role] = r_info

    # Validate role-scoped fallbacks (reject cross-role fallbacks and unauthorized providers).
    fb_map = role_fallbacks if role_fallbacks is not None else (selections.get("fallbacks") or {})
    for role, entries in fb_map.items():
        if not has_exams and role in {"exam_reader", "difficult_scan"}:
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

    effective_settings = {
        "preset": preset,
        "strategy": selections.get("strategy"),
        "execution": selections.get("execution"),
        "solution_depth": selections.get("solution_depth", "balanced"),
        "answer_visibility": selections.get("answer_visibility", "hints"),
        "diagnostic": selections.get("diagnostic", "none"),
        "final_check_policy": selections.get("final_check_policy", "automatic"),
        "max_workers": effective_workers,
        "retry_limit": selections.get("retry_limit", 2),
        "spending_limit": selections.get("spending_limit", "existing_only"),
        "render_retention": selections.get("render_retention", "remove"),
    }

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
    """Raised when a gated stage runs without required approval or pending diagnostic."""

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
    diagnostic: str = "none",
    has_curriculum: bool = True,
    revision: int = 1,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Initialize persisted approval gates and diagnostic pause state in state.json."""
    if execution not in {"autonomous", "interactive"}:
        raise ValueError(f"execution must be 'autonomous' or 'interactive' (got {execution!r})")
    if diagnostic not in {"none", "live", "self_scored"}:
        raise ValueError(f"diagnostic must be 'none', 'live', or 'self_scored' (got {diagnostic!r})")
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

    if diagnostic == "live":
        diagnostic_status = "pending_after_course_map" if has_curriculum else "unavailable"
    elif diagnostic == "self_scored":
        diagnostic_status = "self_scored_embedded"
    else:
        diagnostic_status = "declined"

    state["execution"] = execution
    state["approvals"] = approvals
    state["gate_revision"] = revision
    state["current_gate"] = current_gate
    state["diagnostic_mode"] = diagnostic
    state["diagnostic_status"] = diagnostic_status
    state["diagnostic_pause_stage"] = "after_course_map" if diagnostic_status == "pending_after_course_map" else None
    state["phase"] = current_gate or state.get("phase") or "intake"
    return manifest.save(state)


def get_gate_status(root: str | Path) -> dict[str, Any]:
    """Return persisted gate and diagnostic status from state.json."""
    manifest = subject_state.StateManifest(root, owner_role="parent")
    state = manifest.load()
    return {
        "execution": state.get("execution", "interactive"),
        "gate_revision": state.get("gate_revision", 1),
        "current_gate": state.get("current_gate"),
        "approvals": copy.deepcopy(state.get("approvals") or {}),
        "diagnostic_mode": state.get("diagnostic_mode", "none"),
        "diagnostic_status": state.get("diagnostic_status", "declined"),
        "diagnostic_pause_stage": state.get("diagnostic_pause_stage"),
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
        prev_note = ""
        approvals[downstream] = {"revision": revision, "status": "invalidated", "note": prev_note}
    state["approvals"] = approvals
    state["current_gate"] = stage
    state["gate_revision"] = revision
    state["phase"] = stage
    return manifest.save(state)


def complete_live_diagnostic(
    root: str | Path,
    *,
    summary: str = "",
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Mark an opted-in live diagnostic complete so autonomous runs resume."""
    manifest = subject_state.StateManifest(root, owner_role=owner_role)
    return manifest.update(
        diagnostic_status="completed",
        diagnostic_summary=summary,
        diagnostic_pause_stage=None,
    )


def assert_gate_approved(
    root: str | Path,
    stage: str,
    *,
    revision: int | None = None,
) -> None:
    """Raise GateBlockedError unless stage is cleared for the requested revision."""
    idx = _validate_stage(stage)
    status = get_gate_status(root)
    if (
        idx >= _validate_stage("evidence_synthesis")
        and status["diagnostic_status"] == "pending_after_course_map"
    ):
        raise GateBlockedError(
            stage,
            "opted-in live diagnostic must complete after course_map before proceeding",
        )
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
        description="Build/parse numbered Quick/Advanced intake forms and manage approval gates."
    )
    parser.add_argument("--root", default=None, help="Explicit subject root directory.")
    parser.add_argument("--mode", choices=["quick", "advanced"], default="quick", help="Intake view mode.")
    parser.add_argument("--expand", action="store_true", help="Expand existing persisted intake-map.json without renumbering.")
    parser.add_argument("--ambiguous-net-gross", action="store_true", help="Append one net/gross follow-up when expanding.")
    parser.add_argument("--profile", default=None, help="Path to profile JSON file.")
    parser.add_argument("--inventory", default=None, help="Path to inventory JSON file (defaults to .exam-prep/inventory.json).")
    parser.add_argument("--capabilities", default=None, help="Path to runtime capabilities JSON file.")
    parser.add_argument("--reply", default=None, help="Reply text to parse against persisted or built intake form.")
    parser.add_argument("--init-gates", choices=["interactive", "autonomous"], default=None, help="Initialize approval gates.")
    parser.add_argument("--diagnostic", choices=["none", "live", "self_scored"], default="none", help="Diagnostic mode when initializing gates.")
    parser.add_argument("--no-curriculum", action="store_true", help="Mark curriculum unavailable when initializing gates.")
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
        state = init_approval_gates(
            root,
            execution=args.init_gates,
            diagnostic=args.diagnostic,
            has_curriculum=not args.no_curriculum,
            revision=args.gate_revision,
        )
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
    capabilities = _load_optional_json_file(args.capabilities) or {"providers": [], "main_agent": {}}

    if args.reply is not None:
        form = load_intake_map(root)
        if form is None:
            form = build_intake_form(args.mode, profile, inventory, capabilities, root=root, persist=True)
        parsed = parse_intake_reply(form, args.reply, profile, capabilities)
        _emit(parsed, as_json=args.as_json)
        return 0

    prior_form = load_intake_map(root) if args.expand else None
    conflicts = subject_state.detect_destination_conflict(
        root, expected_subject_name=profile.get("subject") if isinstance(profile.get("subject"), str) else None
    )
    form = build_intake_form(
        args.mode,
        profile,
        inventory,
        capabilities,
        conflicts=conflicts or None,
        prior_form=prior_form,
        root=root,
        persist=True,
        ambiguous_net_gross=args.ambiguous_net_gross,
    )
    _emit(form, as_json=args.as_json, text=render_intake_form(form))
    return 0


if __name__ == "__main__":
    sys.exit(main())
