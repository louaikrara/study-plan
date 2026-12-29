"""Incremental replanning, artifact retirement, handoff, renders, and run reporting (D15, D16)."""
from __future__ import annotations

import argparse
import copy
import errno
import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from scripts import curriculum, evidence, review_flow, subject_state
except ImportError:
    import curriculum
    import evidence
    import review_flow
    import subject_state

UPDATES_SCHEMA_VERSION = "1.2.0"
UPDATE_PLAN_REL = ".exam-prep/update-plan.json"
HANDOFF_REL = ".exam-prep/HANDOFF.md"
RUN_REPORT_REL = ".exam-prep/run-report.json"
RUN_SUMMARY_REL = ".exam-prep/run-summary.md"
RENDERS_DIR_REL = ".exam-prep/renders"
RENDERS_MANIFEST_REL = ".exam-prep/renders/manifest.json"
ARCHIVE_DIR_REL = ".exam-prep/archive"

MATERIAL_CHANGE_KINDS: frozenset[str] = frozenset({
    "scope", "priority_order", "held_set", "answer_content", "core_membership",
    "instructional_method", "core_task_duration", "deadline_reduction_dropping_core",
    "generate_solutions", "edit_solutions", "source_added", "source_changed",
    "source_removed", "first_past_paper", "exam_guidance", "mastered_topics",
    "evidence_reaudit",
})
LIGHTWEIGHT_CHANGE_KINDS: frozenset[str] = frozenset({
    "checkbox_sync", "rename", "window_move", "layout_refresh", "disable_solutions",
    "progress_only", "formatting_only",
})
_MATERIAL_REASONS: dict[str, str] = {
    "scope": "scope change reopens affected approvals",
    "priority_order": "priority order change requires a fresh draft",
    "held_set": "held set change affects mock exposure",
    "answer_content": "answer content change requires re-verification",
    "core_membership": "core membership change alters the schedule core",
    "instructional_method": "instructional method change alters tasks",
    "core_task_duration": "core task duration change alters feasibility",
    "deadline_reduction_dropping_core": "deadline reduction drops a core task",
    "generate_solutions": "generating solutions is material",
    "edit_solutions": "editing solutions is material",
    "source_added": "added source refreshes dependent evidence and priorities",
    "source_changed": "changed source refreshes dependent evidence",
    "source_removed": "removed source retires stale claims",
    "first_past_paper": "first past paper transitions evidence regime and priorities",
    "exam_guidance": "exam guidance change alters priorities or scope",
    "mastered_topics": "newly declared mastered topic rebuilds affected plan sections",
    "evidence_reaudit": "evidence slice schema or verification state changed; dependent re-audit required",
}
_ESCALATION_EFFECTS: tuple[tuple[str, str], ...] = (
    ("coverage_changed", "lightweight change alters coverage; escalated to material"),
    ("exposure_changed", "lightweight change alters exposure; escalated to material"),
    ("feasibility_changed", "lightweight change alters feasibility; escalated to material"),
    ("academic_claim_changed", "lightweight change alters an academic claim; escalated to material"),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_kind(raw: Any) -> str | None:
    if isinstance(raw, dict):
        raw = raw.get("kind") or raw.get("change") or raw.get("type")
    if not isinstance(raw, str):
        return None
    kind = raw.strip().casefold().replace(" ", "_").replace("-", "_")
    aliases = {
        "solutions_generated": "generate_solutions",
        "solution_edit": "edit_solutions",
        "renamed": "rename",
        "source_rename": "rename",
        "retire_solutions": "disable_solutions",
        "answer_disable": "disable_solutions",
        "deadline_reduction": "deadline_reduction_dropping_core",
        "guidance": "exam_guidance",
        "mastered_topic": "mastered_topics",
        "mastered": "mastered_topics",
    }
    return aliases.get(kind, kind)


def classify_update(changes: Any = None, *, effects: dict[str, Any] | None = None) -> dict[str, Any]:
    """Classify a change set as material, lightweight, or no_change (D15)."""
    kinds: list[str] = []
    for raw in changes or []:
        kind = _norm_kind(raw)
        if kind:
            kinds.append(kind)
    material = [k for k in kinds if k in MATERIAL_CHANGE_KINDS]
    lightweight = [k for k in kinds if k in LIGHTWEIGHT_CHANGE_KINDS]
    unknown = [k for k in kinds if k not in MATERIAL_CHANGE_KINDS and k not in LIGHTWEIGHT_CHANGE_KINDS]
    reasons: list[str] = [f"{k}: {_MATERIAL_REASONS.get(k, 'material change')}" for k in material]
    reasons += [f"{k}: lightweight change runs deterministic checks only" for k in lightweight]
    for k in unknown:
        # Unknown change kinds are treated conservatively as material.
        material.append(k)
        reasons.append(f"{k}: unknown change kind treated conservatively as material")

    eff = effects or {}
    escalated = False
    for key, reason in _ESCALATION_EFFECTS:
        if bool(eff.get(key)):
            escalated = True
            reasons.append(reason)
    # A deadline reduction that drops nothing is a plain feasible move.
    if eff.get("deadline_reduction_drops_core") is False and "deadline_reduction_dropping_core" in material:
        material.remove("deadline_reduction_dropping_core")
        lightweight.append("window_move")
        reasons.append("deadline reduction without core loss: feasible window move")

    if material or escalated:
        classification = "material"
    elif lightweight:
        classification = "lightweight"
    else:
        classification = "no_change"

    is_material = classification == "material"
    return {
        "schema_version": UPDATES_SCHEMA_VERSION,
        "classification": classification,
        "change_kinds": kinds,
        "material_kinds": material,
        "lightweight_kinds": lightweight,
        "reasons": reasons,
        "requires_new_draft": is_material,
        "requires_independent_reviewer": is_material,
        "requires_final_check_policy": is_material,
        "affected_approvals": ["adjudicated_plan", "checklists"] if is_material else [],
        "recorded_at": _utc_now(),
    }


def _files_of(inventory_doc: Any) -> dict[str, Any]:
    if isinstance(inventory_doc, dict) and isinstance(inventory_doc.get("files"), dict):
        return {str(k): v for k, v in inventory_doc["files"].items() if isinstance(v, dict)}
    return {}


def _delta_of(previous: dict[str, Any], current: dict[str, Any], delta: dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(delta, dict):
        renamed = delta.get("renamed") or []
        return {
            "added": sorted(str(x) for x in (delta.get("added") or [])),
            "removed": sorted(str(x) for x in (delta.get("removed") or [])),
            "changed": sorted(str(x) for x in (delta.get("changed") or [])),
            "renamed": [dict(x) for x in renamed if isinstance(x, dict)],
        }
    if isinstance(current.get("delta"), dict):
        return _delta_of(previous, current, current["delta"])
    prev_files, curr_files = _files_of(previous), _files_of(current)
    return {
        "added": sorted(curr_files.keys() - prev_files.keys()),
        "removed": sorted(prev_files.keys() - curr_files.keys()),
        "changed": sorted(k for k in curr_files.keys() & prev_files.keys()
                           if curr_files[k].get("sha256") != prev_files[k].get("sha256")),
        "renamed": [],
    }


def _mastered_topic_set(doc: Any) -> set[str]:
    if not isinstance(doc, dict):
        return set()
    raw = doc.get("mastered_topics")
    if isinstance(raw, str):
        return {part.strip().casefold() for part in re.split(r"[,;\n]+", raw) if part.strip() and part.strip().casefold() not in {"none", "n/a", "no"}}
    if isinstance(raw, (list, tuple, set)):
        return {str(item).strip().casefold() for item in raw if isinstance(item, str) and item.strip()}
    return set()


def _str_id_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(x).strip() for x in value if isinstance(x, str) and x.strip()]
    return []


def _slice_locator(entry: dict[str, Any]) -> str:
    return str(entry.get("locator") or entry.get("source_locator") or "").strip()


def _slice_content_hash(entry: dict[str, Any]) -> str:
    return str(entry.get("content_hash") or entry.get("sha256") or "").strip()


def _slice_id_for(entry: dict[str, Any]) -> str:
    raw = str(entry.get("slice_id") or entry.get("id") or "").strip()
    if raw:
        return raw
    loc = _slice_locator(entry)
    pr = entry.get("page_range")
    if isinstance(pr, (list, tuple)) and len(pr) == 2:
        return f"{loc}#p{pr[0]}-{pr[1]}"
    return loc


def _slice_alt_key(entry: dict[str, Any], *, locator_override: str | None = None) -> tuple[str, tuple[Any, ...]] | None:
    loc = locator_override if locator_override is not None else _slice_locator(entry)
    if not loc:
        return None
    pr = entry.get("page_range")
    norm_pr = tuple(pr) if isinstance(pr, (list, tuple)) else ()
    return (loc, norm_pr)


def _slice_is_verified(entry: dict[str, Any]) -> bool:
    if entry.get("verified") is True:
        return True
    status = str(entry.get("verification_status") or entry.get("status") or "").strip().casefold()
    return status in {"verified", "reused_verified", "accepted_verified", "passed"}


def _collect_ids(entry: dict[str, Any], kind: str) -> set[str]:
    return {
        identifier
        for key in (f"{kind}_ids", f"{kind}s", f"{kind}_id")
        for identifier in _str_id_list(entry.get(key))
    }


def _schema_digest_text(value: str | None) -> str:
    return value.strip() if isinstance(value, str) else ""


def _slice_reuse_status(
    prev: dict[str, Any] | None,
    curr_hash: str,
    curr_schema: str,
) -> tuple[str, str]:
    if prev is None:
        return ("needs_extraction", "new_slice")
    if not _slice_is_verified(prev):
        return ("needs_extraction", "not_verified")
    prev_hash = _slice_content_hash(prev)
    if not curr_hash or not prev_hash:
        return ("needs_extraction", "missing_content_hash")
    if curr_hash != prev_hash:
        return ("needs_extraction", "content_hash_changed")
    prev_schema = str(prev.get("schema_digest") or "").strip()
    if not curr_schema or not prev_schema:
        return ("needs_extraction", "missing_schema_digest")
    if curr_schema != prev_schema:
        return ("needs_extraction", "schema_digest_changed")
    return ("reused_verified", "matching_content_hash_and_schema_digest")


def _finalize_reaudit_fields(
    affected_topics: set[str],
    affected_tasks: set[str],
    affected_locators: set[str],
    *,
    force_reaudit: bool = False,
    study_plan: dict[str, Any] | None = None,
    prerequisite_graph: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prop_topics, prop_tasks = _propagate_dependents(
        affected_topics,
        affected_tasks,
        affected_locators,
        study_plan=study_plan,
        prerequisite_graph=prerequisite_graph,
    )
    reaudit_required = bool(force_reaudit or affected_locators or prop_topics or prop_tasks)
    return {
        "affected_topics": prop_topics,
        "affected_tasks": prop_tasks,
        "reaudit_required": reaudit_required,
        "audits_to_reaudit": list(review_flow.REVIEW_AUDITS) if reaudit_required else [],
    }


def _collect_plan_tasks_for_deps(study_plan: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(study_plan, dict):
        return []
    groups: list[dict[str, Any]] = [study_plan]
    for key in ("core_topics", "optional_topics"):
        groups.extend(g for g in (study_plan.get(key) or ()) if isinstance(g, dict))
    tasks: list[dict[str, Any]] = []
    seen: set[int] = set()
    for group in groups:
        for key in ("tasks", "optional_tasks"):
            for task in (group.get(key) or ()):
                if isinstance(task, dict) and id(task) not in seen:
                    seen.add(id(task))
                    tasks.append(task)
    return tasks


def _source_locators(task: dict[str, Any]) -> set[str]:
    locs = set(_str_id_list(task.get("source_locators")))
    direct = _slice_locator(task)
    if direct:
        locs.add(direct)
    for ref in (task.get("refs") or ()):
        if isinstance(ref, dict):
            file_loc = str(ref.get("file") or ref.get("locator") or ref.get("source_locator") or "").strip()
            if file_loc:
                locs.add(file_loc)
    return locs


def _task_dependencies(task: dict[str, Any]) -> set[str]:
    deps: set[str] = set()
    for key in ("needs", "dependencies", "depends_on", "prerequisite_task_ids"):
        deps.update(_str_id_list(task.get(key)))
    return deps


def _propagate_dependents(
    affected_topics: set[str],
    affected_tasks: set[str],
    affected_locators: set[str],
    *,
    study_plan: dict[str, Any] | None = None,
    prerequisite_graph: dict[str, Any] | None = None,
) -> tuple[list[str], list[str]]:
    topics = set(affected_topics)
    tasks = set(affected_tasks)
    plan_tasks = _collect_plan_tasks_for_deps(study_plan)
    nodes = prerequisite_graph.get("nodes") if isinstance(prerequisite_graph, dict) else None
    affected_node_ids: set[str] = (
        set(topics)
        | set(tasks)
        | {f"topic:{t}" for t in topics}
        | {f"task:{t}" for t in tasks}
    )

    changed = True
    while changed:
        changed = False
        for task in plan_tasks:
            tid = str(task.get("id") or "").strip()
            if not tid:
                continue
            t_topics = _collect_ids(task, "topic")
            if tid in tasks and t_topics <= topics:
                continue
            if (
                tid in tasks
                or (_source_locators(task) & affected_locators)
                or (t_topics & topics)
                or (_task_dependencies(task) & tasks)
            ):
                tasks.add(tid)
                topics.update(t_topics)
                affected_node_ids.update({tid, f"task:{tid}", *t_topics, *(f"topic:{t}" for t in t_topics)})
                changed = True
        if isinstance(nodes, dict):
            for node_id, node in nodes.items():
                if not isinstance(node, dict):
                    continue
                prereqs = set(_str_id_list(node.get("prerequisites")))
                if not (prereqs & affected_node_ids or node_id in affected_node_ids
                        or _source_locators(node) & affected_locators):
                    continue
                nid = str(node_id)
                n_topics = _collect_ids(node, "topic")
                n_tasks = _collect_ids(node, "task")
                if not n_topics and nid.startswith("topic:"):
                    n_topics.add(nid[6:])
                if not n_tasks and nid.startswith("task:"):
                    n_tasks.add(nid[5:])
                new_nodes = {nid}
                raw_node_id = str(node.get("id") or "").strip()
                if raw_node_id:
                    new_nodes.add(raw_node_id)
                new_nodes.update(n_topics)
                new_nodes.update(f"topic:{t}" for t in n_topics)
                new_nodes.update(n_tasks)
                new_nodes.update(f"task:{t}" for t in n_tasks)
                if not (new_nodes <= affected_node_ids and n_topics <= topics and n_tasks <= tasks):
                    affected_node_ids.update(new_nodes)
                    topics.update(n_topics)
                    tasks.update(n_tasks)
                    changed = True
    return (sorted(topics), sorted(tasks))


def plan_incremental_evidence_reuse(
    previous_slices: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    current_slices: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    *,
    current_schema_digest: str | None = None,
    renamed_map: dict[str, str] | None = None,
    study_plan: dict[str, Any] | None = None,
    prerequisite_graph: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Mark unchanged verified slices as reused_verified and force re-audit of affected dependents."""
    eff_schema_digest = _schema_digest_text(current_schema_digest)
    reverse_renames = {
        str(new).strip(): str(old).strip()
        for old, new in (renamed_map or {}).items()
        if str(old).strip() and str(new).strip()
    }

    prev_list = [copy.deepcopy(s) for s in (previous_slices or ()) if isinstance(s, dict)]
    curr_list = [copy.deepcopy(s) for s in (current_slices or ()) if isinstance(s, dict)]

    prev_by_id: dict[str, int] = {}
    prev_by_alt: dict[tuple[str, tuple[Any, ...]], int] = {}
    for idx, p in enumerate(prev_list):
        pid = _slice_id_for(p)
        if pid:
            prev_by_id[pid] = idx
        alt = _slice_alt_key(p)
        if alt is not None:
            prev_by_alt[alt] = idx

    matched_prev_indices: set[int] = set()
    classified: list[dict[str, Any]] = []
    reused: list[dict[str, Any]] = []
    to_extract: list[dict[str, Any]] = []
    affected_topics: set[str] = set()
    affected_tasks: set[str] = set()
    affected_locators: set[str] = set()

    for curr in curr_list:
        cid = _slice_id_for(curr)
        cloc = _slice_locator(curr)
        prev_idx = prev_by_id.get(cid) if cid in prev_by_id else None
        if prev_idx is None:
            lookup_loc = reverse_renames.get(cloc, cloc)
            alt = _slice_alt_key(curr, locator_override=lookup_loc)
            if alt is not None and alt in prev_by_alt:
                prev_idx = prev_by_alt[alt]
        prev = prev_list[prev_idx] if prev_idx is not None else None
        if prev_idx is not None:
            matched_prev_indices.add(prev_idx)

        curr_hash = _slice_content_hash(curr)
        # Explicit current_schema_digest takes precedence so a stale schema_digest on curr cannot mask drift.
        curr_schema = eff_schema_digest or str(curr.get("schema_digest") or "").strip()
        status, reason = _slice_reuse_status(prev, curr_hash, curr_schema)

        record = copy.deepcopy(curr)
        record["slice_id"] = cid
        record["locator"] = cloc
        record["content_hash"] = curr_hash or None
        record["schema_digest"] = curr_schema or None
        record["status"] = status
        record["reason"] = reason
        record["needs_reextraction"] = status != "reused_verified"
        if status == "reused_verified" and prev is not None:
            record["verified"] = True
            record["reused_from_slice_id"] = _slice_id_for(prev)
            reused.append(record)
        else:
            record["verified"] = False
            record.pop("verification_status", None)
            record.pop("reused_from_slice_id", None)
            to_extract.append(record)
            affected_topics.update(_collect_ids(curr, "topic"))
            affected_tasks.update(_collect_ids(curr, "task"))
            if prev is not None:
                affected_topics.update(_collect_ids(prev, "topic"))
                affected_tasks.update(_collect_ids(prev, "task"))
                ploc = _slice_locator(prev)
                if ploc:
                    affected_locators.add(ploc)
            if cloc:
                affected_locators.add(cloc)
        classified.append(record)

    retired: list[dict[str, Any]] = []
    for idx, prev in enumerate(prev_list):
        if idx in matched_prev_indices:
            continue
        rec = copy.deepcopy(prev)
        rec["slice_id"] = _slice_id_for(prev)
        rec["status"] = "retired"
        rec["reason"] = "removed_slice"
        retired.append(rec)
        affected_topics.update(_collect_ids(prev, "topic"))
        affected_tasks.update(_collect_ids(prev, "task"))
        ploc = _slice_locator(prev)
        if ploc:
            affected_locators.add(ploc)

    return {
        "evidence_slices": classified,
        "reused_verified_slices": reused,
        "slices_to_extract": to_extract,
        "retired_slices": retired,
        **_finalize_reaudit_fields(
            affected_topics,
            affected_tasks,
            affected_locators,
            force_reaudit=bool(to_extract or retired),
            study_plan=study_plan,
            prerequisite_graph=prerequisite_graph,
        ),
    }


def build_update_plan(
    previous_inventory: dict[str, Any] | None = None,
    current_inventory: dict[str, Any] | None = None,
    *,
    delta: dict[str, Any] | None = None,
    changes: list[Any] | None = None,
    completed_task_ids: Any = None,
    effects: dict[str, Any] | None = None,
    previous_profile: dict[str, Any] | None = None,
    current_profile: dict[str, Any] | None = None,
    previous_slices: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    current_slices: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    current_schema_digest: str | None = None,
    study_plan: dict[str, Any] | None = None,
    prerequisite_graph: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the smallest-refresh plan from an inventory delta plus explicit changes (D15, E02)."""
    previous = previous_inventory or {}
    current = current_inventory or {}
    prev_files, curr_files = _files_of(previous), _files_of(current)
    eff_delta = _delta_of(previous, current, delta)

    renamed_locators = {str(r.get("to")) for r in eff_delta["renamed"] if r.get("to")}
    added = [loc for loc in eff_delta["added"] if loc not in renamed_locators]
    changed = list(eff_delta["changed"])
    removed = list(eff_delta["removed"])

    prev_regime = curriculum.classify_evidence_regime(previous) if prev_files or previous else None
    curr_regime = curriculum.classify_evidence_regime(current) if curr_files or current else None
    transition: dict[str, Any] | None = None
    derived_kinds: list[str] = []
    if prev_regime and curr_regime and prev_regime.get("is_no_exam") and not curr_regime.get("is_no_exam"):
        transition = {
            "from_regime": prev_regime.get("regime"),
            "to_regime": curr_regime.get("regime"),
            "preserves_course_map": True,
            "preserves_completed_tasks": True,
        }
        derived_kinds.append("first_past_paper")
    if added:
        derived_kinds.append("source_added")
    if changed:
        derived_kinds.append("source_changed")
    if removed:
        derived_kinds.append("source_removed")
    if eff_delta["renamed"]:
        derived_kinds.append("rename")
    if previous_profile is not None or current_profile is not None:
        if _mastered_topic_set(current_profile) - _mastered_topic_set(previous_profile):
            derived_kinds.append("mastered_topics")

    slice_reuse: dict[str, Any] | None = None
    if previous_slices is not None or current_slices is not None:
        renamed_map = review_flow.relink_mapping(eff_delta["renamed"])
        slice_reuse = plan_incremental_evidence_reuse(
            previous_slices,
            current_slices,
            current_schema_digest=current_schema_digest,
            renamed_map=renamed_map,
            study_plan=study_plan,
            prerequisite_graph=prerequisite_graph,
        )
        if slice_reuse["reaudit_required"] and not any(
            k in MATERIAL_CHANGE_KINDS for k in list(changes or []) + derived_kinds
        ):
            has_source_delta = bool(slice_reuse["retired_slices"]) or any(
                s.get("reason") in {"content_hash_changed", "new_slice"}
                for s in slice_reuse["slices_to_extract"]
            )
            derived_kinds.append("source_changed" if has_source_delta else "evidence_reaudit")

    classification = classify_update(list(changes or []) + derived_kinds, effects=effects)
    is_material = classification["classification"] == "material"

    sources_to_extract: list[dict[str, Any]] = []
    for loc in sorted(set(added) | set(changed)):
        entry = curr_files.get(loc, {})
        sources_to_extract.append({
            "locator": loc,
            "source_id": entry.get("source_id"),
            "role": entry.get("role"),
            "sha256": entry.get("sha256"),
            "spans": copy.deepcopy(entry.get("spans") or []),
        })

    relinks = []
    for item in eff_delta["renamed"]:
        relinks.append({
            "from": item.get("from"),
            "to": item.get("to"),
            "source_id": item.get("source_id") or (curr_files.get(str(item.get("to")), {}) or {}).get("source_id"),
        })

    plan: dict[str, Any] = {
        "schema_version": UPDATES_SCHEMA_VERSION,
        "classification": classification["classification"],
        "change_kinds": classification["change_kinds"],
        "reasons": classification["reasons"],
        "delta": eff_delta,
        "sources_to_extract": sources_to_extract,
        "retire_claims_for": removed,
        "retired_source_ids": [
            prev_files[loc].get("source_id") for loc in removed
            if isinstance(prev_files.get(loc), dict) and prev_files[loc].get("source_id")
        ],
        "relinks": relinks,
        "evidence_transition": transition,
        "completed_tasks_preserved": sorted(str(x) for x in (completed_task_ids or ()) if isinstance(x, str)),
        "requires_new_draft": classification["requires_new_draft"],
        "requires_independent_reviewer": classification["requires_independent_reviewer"],
        "requires_final_check_policy": classification["requires_final_check_policy"],
        "required_roles": (
            ["fresh_matching_planner", "independent_reviewer"] if is_material else []
        ),
        "affected_approvals": classification["affected_approvals"],
        "previous_regime": prev_regime.get("regime") if prev_regime else None,
        "current_regime": curr_regime.get("regime") if curr_regime else None,
        "recorded_at": _utc_now(),
    }
    if slice_reuse is not None:
        plan.update(slice_reuse)
    return plan


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _relink_tasks(root: Path, relinks: list[dict[str, Any]]) -> list[str]:
    if not relinks:
        return []
    tasks_path = root / subject_state.STATE_DIR_NAME / "tasks.json"
    doc = _read_json(tasks_path)
    if not isinstance(doc, dict) or not isinstance(doc.get("tasks"), list):
        return []
    mapping = review_flow.relink_mapping(relinks)
    relinked: list[str] = []
    for task in doc["tasks"]:
        if not isinstance(task, dict):
            continue
        touched = False
        for key in ("refs", "answer_refs"):
            refs = task.get(key)
            if not isinstance(refs, list):
                continue
            for ref in refs:
                if isinstance(ref, dict) and str(ref.get("file")) in mapping:
                    ref["file"] = mapping[str(ref.get("file"))]
                    touched = True
        if touched and isinstance(task.get("id"), str):
            relinked.append(task["id"])
    if relinked:
        subject_state.atomic_write_json(tasks_path, doc)
    return relinked


def _relink_module_state(root: Path, relinks: list[dict[str, Any]]) -> list[str]:
    """Repair renamed source locators across planning, course-map, and synthesis JSON files."""
    if not relinks:
        return []
    mapping = review_flow.relink_mapping(relinks)
    if not mapping:
        return []
    state_dir = root / subject_state.STATE_DIR_NAME
    candidates: list[Path] = [
        state_dir / "planning" / "study-plan.json",
        state_dir / "planning" / "prerequisite-graph.json",
        state_dir / "planning" / "selection-rationale.json",
        state_dir / "course-map.json",
    ]
    syn_dir = state_dir / "synthesis"
    if syn_dir.is_dir():
        candidates.extend(sorted(syn_dir.glob("*.json")))

    relinked_files: list[str] = []
    for path in candidates:
        if not path.is_file():
            continue
        doc = _read_json(path)
        if not isinstance(doc, dict):
            continue
        if review_flow.replace_locators_in_obj(doc, mapping):
            subject_state.atomic_write_json(path, doc)
            relinked_files.append(path.relative_to(root).as_posix())
    return relinked_files


def refresh_affected_evidence(
    reconciled: dict[str, Any],
    *,
    removed_locators: list[str] | tuple[str, ...] | set[str] = (),
    changed_locators: list[str] | tuple[str, ...] | set[str] = (),
    renamed_map: dict[str, str] | None = None,
    current_schema_digest: str | None = None,
    study_plan: dict[str, Any] | None = None,
    prerequisite_graph: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep unchanged analyzed evidence, retire removed/changed source claims, and relink renames."""
    out = copy.deepcopy(reconciled)
    stale = {str(x).strip() for x in list(removed_locators) + list(changed_locators) if str(x).strip()}
    renames = {str(k).strip(): str(v).strip() for k, v in (renamed_map or {}).items() if str(k).strip() and str(v).strip()}

    dropped_assessments: set[str] = set()
    kept_assessments: list[dict[str, Any]] = []
    for assess in out.get("assessments") or ():
        if not isinstance(assess, dict):
            continue
        locs = set()
        if isinstance(assess.get("source_locator"), str) and assess["source_locator"].strip():
            locs.add(assess["source_locator"].strip())
        for s in assess.get("statement_sources") or ():
            if isinstance(s, str) and s.strip():
                locs.add(s.strip())
        if locs & stale:
            aid = str(assess.get("canonical_assessment_id") or "").strip()
            if aid:
                dropped_assessments.add(aid)
            continue
        if renames:
            review_flow.replace_locators_in_obj(assess, renames)
        kept_assessments.append(assess)
    out["assessments"] = kept_assessments

    for q_key in ("question_bank", "questions"):
        if not isinstance(out.get(q_key), list):
            continue
        kept_qs: list[dict[str, Any]] = []
        for q in out[q_key]:
            if not isinstance(q, dict):
                continue
            qloc = str(q.get("source_locator") or "").strip()
            qaid = str(q.get("canonical_assessment_id") or "").strip()
            if (qloc and qloc in stale) or (qaid and qaid in dropped_assessments):
                continue
            if renames:
                review_flow.replace_locators_in_obj(q, renames)
            kept_qs.append(q)
        out[q_key] = kept_qs

    if isinstance(out.get("unreadable_sources"), list):
        kept_unreadable: list[str] = []
        for item in out["unreadable_sources"]:
            s = str(item).strip()
            if not s or s in stale:
                continue
            kept_unreadable.append(renames.get(s, s))
        out["unreadable_sources"] = kept_unreadable

    if isinstance(out.get("evidence_slices"), list):
        kept_slices: list[dict[str, Any]] = []
        affected_topics: set[str] = set()
        affected_tasks: set[str] = set()
        affected_locs: set[str] = set()
        schema_target = _schema_digest_text(current_schema_digest)
        for sl in out["evidence_slices"]:
            if not isinstance(sl, dict):
                continue
            sl_loc = _slice_locator(sl)
            sl_schema = schema_target or str(sl.get("schema_digest") or "").strip()
            status, _reason = (
                ("needs_extraction", "stale_locator")
                if sl_loc in stale
                else _slice_reuse_status(sl, _slice_content_hash(sl), sl_schema)
            )
            if status != "reused_verified":
                affected_topics.update(_collect_ids(sl, "topic"))
                affected_tasks.update(_collect_ids(sl, "task"))
                if sl_loc:
                    affected_locs.add(renames.get(sl_loc, sl_loc))
                continue
            if renames and sl_loc in renames:
                review_flow.replace_locators_in_obj(sl, renames)
            sl["status"] = "reused_verified"
            sl["needs_reextraction"] = False
            kept_slices.append(sl)
        out["evidence_slices"] = kept_slices
        out.update(
            _finalize_reaudit_fields(
                affected_topics,
                affected_tasks,
                affected_locs,
                study_plan=study_plan,
                prerequisite_graph=prerequisite_graph,
            )
        )

    return out


def _republish_relinked_module_outputs(root: Path, *, owner_role: str = "parent") -> list[str]:
    """Republish existing module-named outputs after a lightweight relink so links stay valid."""
    state_dir = root / subject_state.STATE_DIR_NAME
    if not (state_dir / "planning/study-plan.json").is_file():
        return []
    try:
        from scripts import checklist
    except ImportError:
        import checklist

    inputs = checklist.load_module_inputs(state_dir, None)
    names = subject_state.module_output_names(inputs["module_name"], include_report=True)
    if not any((root / names[key]).is_file() for key in ("plan", "mobile")):
        return []
    pub = checklist.publish_module_outputs(root, **inputs, owner_role=owner_role)
    return list(pub.get("published_files") or ())


def apply_update_plan(
    root: str | Path,
    plan: dict[str, Any],
    *,
    final_check_policy: str = "automatic",
    owner_role: str = "parent",
    write: bool = True,
) -> dict[str, Any]:
    """Apply the deterministic parts of a plan: relink, reopen affected approvals, route final check."""
    canonical = subject_state.resolve_subject_root(root)
    changing = write and (plan.get("relinks") or plan.get("classification") == "material")
    with subject_state.preserve_update(canonical) if changing else nullcontext():
        return _apply_update(canonical, plan, final_check_policy, owner_role, write)


def _apply_update(canonical: Path, plan: dict, final_check_policy: str, owner_role: str, write: bool) -> dict:
    state_dir = canonical / subject_state.STATE_DIR_NAME
    course_map_path = state_dir / "course-map.json"
    course_map_before = subject_state.sha256_file(course_map_path) if course_map_path.is_file() else None

    result = copy.deepcopy(plan)
    relinks = plan.get("relinks") or []
    is_lightweight_relink = bool(write and relinks and plan.get("classification") == "lightweight")
    relink_context = review_flow.capture_relink_context(canonical) if is_lightweight_relink else None
    result["relinked_tasks"] = _relink_tasks(canonical, relinks) if write else []
    result["relinked_module_files"] = _relink_module_state(canonical, relinks) if write else []
    if is_lightweight_relink and result["relinked_module_files"] and relink_context is not None:
        # Guard: rebind digests only when live artifacts match exact locator relinks.
        review_flow.refresh_digests_after_relink(
            canonical, context=relink_context, relinks=relinks, owner_role=owner_role
        )
    result["republished_module_files"] = []
    if write and result["relinked_module_files"] and plan.get("classification") == "lightweight":
        result["republished_module_files"] = _republish_relinked_module_outputs(canonical, owner_role=owner_role)
    route: dict[str, Any] | None = None
    reopened: list[str] = []
    new_revision: int | None = None
    if plan.get("classification") == "material":
        manifest = subject_state.StateManifest(canonical, owner_role=owner_role)
        state = manifest.load() if manifest.exists() else {}
        current_rev = state.get("gate_revision") or state.get("output_revision") or 0
        profile = _read_json(state_dir / "student-profile.json") or {}
        policy = profile.get("final_check_policy") or state.get("final_check_policy") or final_check_policy
        route = review_flow.decide_final_check_route(
            policy, revision=current_rev + 1, is_material_revision=True, draft_review_completed=True,
        )
        result["required_roles"] = list(plan.get("required_roles") or ["fresh_matching_planner", "independent_reviewer"])
        if route.get("run_final_checker") and "final_checker" not in result["required_roles"]:
            result["required_roles"].append("final_checker")
        result["final_check_route"] = route
        if write and manifest.exists():
            new_revision = route["revision"]
            review_flow.invalidate_approvals_for_revision(
                canonical, new_revision=new_revision, invalidate_from="adjudicated_plan",
                reason="; ".join(plan.get("reasons") or [])[:500], owner_role=owner_role,
            )
            reopened = list(plan.get("affected_approvals") or ["adjudicated_plan", "checklists"])
    else:
        result["required_roles"] = []
        result["final_check_route"] = {
            "route": "deterministic_only", "run_final_checker": False,
            "reason": "lightweight/no-change update runs deterministic and affected semantic checks without a new draft",
        }

    result["approvals_reopened"] = reopened
    result["new_revision"] = new_revision
    result["course_map_preserved"] = (
        (subject_state.sha256_file(course_map_path) == course_map_before)
        if course_map_before is not None else None
    )
    result["status"] = (
        "validated_no_new_agent_work" if plan.get("classification") == "no_change"
        else "material_replanning_required" if plan.get("classification") == "material"
        else "lightweight_refresh_applied"
    )
    if plan.get("classification") == "no_change" and (state_dir / "planning" / "study-plan.json").is_file():
        try:
            from scripts import checklist
        except ImportError:
            import checklist
        try:
            checklist.verify_module_outputs(canonical)
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
            result.update(ok=False, status="validation_failed", failure=str(exc))
    result["applied_at"] = _utc_now()

    if write:
        state_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_json(state_dir / "update-plan.json", result)
    return result


def dispatch_required_roles(
    host: Any,
    plan: dict[str, Any],
    role_models: dict[str, dict[str, Any]],
    *,
    attempt_prefix: str = "update",
) -> list[dict[str, Any]]:
    """Spawn the plan's required fresh roles on a host (E16); lightweight plans spawn none."""
    dispatches: list[dict[str, Any]] = []
    for index, role in enumerate(plan.get("required_roles") or []):
        cfg = role_models.get(role) or {}
        attempt_id = f"{attempt_prefix}-{index + 1}-{role}"
        record = host.spawn(
            attempt_id, role=role,
            provider=str(cfg.get("provider")), model_id=str(cfg.get("model_id")),
            effort=cfg.get("effort"), idempotency_key=f"{attempt_prefix}-{role}-{index + 1}",
        )
        dispatches.append(record)
    return dispatches


def retire_owned_artifact(
    root: str | Path,
    *,
    artifact_id: str | None = None,
    locator: str | None = None,
    reason: str = "",
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Archive a manifest-owned artifact privately, remove the student-facing copy, retire it (D15).

    Files not owned by the registry are never deleted.
    """
    canonical = subject_state.resolve_subject_root(root)
    registry = subject_state.ArtifactRegistry(canonical, owner_role=owner_role)
    entry = registry.get(artifact_id) if artifact_id else None
    if entry is None and locator:
        for cand in registry.list_artifacts():
            if cand.get("locator") == locator:
                entry = cand
                break
    if entry is None:
        return {"ok": False, "code": "not_owned_never_deleted",
                "failure": "No registered artifact owns this file; student-owned files are never deleted."}
    loc = str(entry["locator"])
    if locator and subject_state.normalize_rel_posix(locator) != loc:
        return {"ok": False, "code": "not_owned_never_deleted", "failure": "Locator does not match the registered artifact."}
    if entry.get("status") not in subject_state.ACTIVE_ARTIFACT_STATUSES:
        return {"ok": False, "code": "already_retired", "failure": f"Artifact {entry.get('id')!r} is {entry.get('status')}."}

    target = canonical / loc
    if _has_symlink_component(canonical, loc):
        return {
            "ok": False,
            "code": "unsafe_symlink",
            "failure": f"Refusing to retire symlinked target {loc!r}; link, target, and registry left untouched.",
        }
    try:
        target.resolve(strict=False).relative_to(canonical)
    except ValueError:
        return {
            "ok": False,
            "code": "unsafe_locator",
            "failure": f"Refusing to retire target outside subject root: {loc!r}.",
        }
    archived_locator: str | None = None
    if target.is_file():
        archive_dir = canonical / ARCHIVE_DIR_REL
        archive_dir.mkdir(parents=True, exist_ok=True)
        try:
            archive_dir.chmod(0o700)
        except OSError:
            pass
        archived_name = f"rev{entry.get('revision', 1)}-{Path(loc).name}"
        archived = archive_dir / archived_name
        if archived.exists():
            archived_name = f"rev{entry.get('revision', 1)}-{uuid.uuid4().hex[:8]}-{Path(loc).name}"
            archived = archive_dir / archived_name
        shutil.copy2(target, archived)
        try:
            archived.chmod(0o600)
        except OSError:
            pass
        archived_locator = f"{ARCHIVE_DIR_REL}/{archived_name}"
        target.unlink()
    registry.retire(str(entry["id"]), reason=reason)
    return {
        "ok": True, "artifact_id": entry["id"], "locator": loc,
        "archived_locator": archived_locator, "status": "retired", "reason": reason,
    }


def disable_solutions(root: str | Path, *, owner_role: str = "parent") -> dict[str, Any]:
    """Retire STUDY_SOLUTIONS.md and its answer_refs via the lightweight path (D22)."""
    canonical = subject_state.resolve_subject_root(root)
    result: dict[str, Any] = {
        "ok": True, "classification": "lightweight", "required_roles": [],
        "reasons": ["disable_solutions: retiring STUDY_SOLUTIONS.md and its answer_refs is lightweight"],
        "stripped_answer_refs": [], "archived_locator": None, "removed_locator": None,
    }
    solutions_path = canonical / "STUDY_SOLUTIONS.md"
    if solutions_path.is_file() or solutions_path.is_symlink():
        retired = retire_owned_artifact(
            canonical, locator="STUDY_SOLUTIONS.md",
            reason="answers disabled by student", owner_role=owner_role,
        )
        if not retired["ok"]:
            return {"ok": False, "code": retired.get("code", "not_owned_never_deleted"),
                    "failure": retired.get("failure", ""), "classification": "lightweight",
                    "required_roles": [], "stripped_answer_refs": [], "archived_locator": None,
                    "removed_locator": None}
        result["archived_locator"] = retired["archived_locator"]
        result["removed_locator"] = retired["locator"]
        result["artifact_id"] = retired["artifact_id"]

    tasks_path = canonical / subject_state.STATE_DIR_NAME / "tasks.json"
    doc = _read_json(tasks_path)
    if isinstance(doc, dict) and isinstance(doc.get("tasks"), list):
        stripped: list[str] = []
        for task in doc["tasks"]:
            if not isinstance(task, dict) or not isinstance(task.get("answer_refs"), list):
                continue
            kept = [r for r in task["answer_refs"]
                    if not (isinstance(r, dict) and str(r.get("file")) == "STUDY_SOLUTIONS.md")]
            if len(kept) != len(task["answer_refs"]):
                task["answer_refs"] = kept
                if isinstance(task.get("id"), str):
                    stripped.append(task["id"])
        if stripped:
            subject_state.atomic_write_json(tasks_path, doc)
        result["stripped_answer_refs"] = stripped
    profile_path = canonical / subject_state.STATE_DIR_NAME / "student-profile.json"
    profile = _read_json(profile_path)
    if isinstance(profile, dict) and profile.get("answer_visibility") != "none":
        profile["answer_visibility"] = "none"
        subject_state.atomic_write_json(profile_path, profile)
        result["profile_updated"] = True
    plan = classify_update(["disable_solutions"])
    result["classification"] = plan["classification"]
    result["reasons"] = plan["reasons"]
    result["recorded_at"] = _utc_now()
    return result


_FORBIDDEN_HANDOFF_KEY_PARTS: tuple[str, ...] = (
    "token", "password", "secret", "credential", "api_key", "apikey",
    "private_reasoning", "reasoning", "transcript", "raw_report", "worker_report",
)
_SECRET_VALUE_RE = re.compile(
    r"(?i)\b(api[_-]?token|password|passwd|secret|credential)\b\s*[:=]\s*\S+"
    r"|\bsk-[A-Za-z0-9_-]{8,}\b|\bgh[pousr]_[A-Za-z0-9]{8,}\b"
)
HANDOFF_LIST_CAP = 20


def _scrub_value(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, val in value.items():
            norm = str(key).strip().casefold().replace("-", "_").replace(" ", "_")
            if any(part in norm for part in _FORBIDDEN_HANDOFF_KEY_PARTS):
                continue
            out[str(key)] = _scrub_value(val)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrub_value(v) for v in value]
    if isinstance(value, str):
        cleaned = _SECRET_VALUE_RE.sub("[redacted]", value)
        return cleaned[:300]
    return value


def _handoff_list(value: Any) -> list[str]:
    items: list[str] = []
    for item in value or []:
        cleaned = _scrub_value(item)
        if isinstance(cleaned, dict):
            label = cleaned.get("id") or cleaned.get("topic_id") or cleaned.get("label") or cleaned.get("title")
            items.append(str(label) if label else json.dumps(cleaned, ensure_ascii=False)[:300])
        elif cleaned is not None:
            items.append(str(cleaned)[:300])
    return items


def _remaining_minutes(root_path: Path, profile: dict[str, Any], tasks_doc: Any) -> int | None:
    days = profile.get("days")
    if not isinstance(days, dict) or not days:
        return None
    capacity = 0
    for day, minutes in days.items():
        if str(day) == "extra":
            continue
        if isinstance(minutes, int) and not isinstance(minutes, bool):
            capacity += minutes
    if capacity <= 0:
        return None
    completed = {str(x) for x in (profile.get("completed") or ()) if isinstance(x, str)}
    spent = 0
    if isinstance(tasks_doc, dict):
        for task in tasks_doc.get("tasks") or ():
            if isinstance(task, dict) and str(task.get("id")) in completed and isinstance(task.get("min"), int):
                spent += int(task["min"])
    return max(0, capacity - spent)


def build_handoff(root: str | Path, **fields: Any) -> dict[str, Any]:
    """Write a compact, spoiler-safe HANDOFF.md from whitelisted durable fields (D15)."""
    canonical = subject_state.resolve_subject_root(root)
    state_dir = canonical / subject_state.STATE_DIR_NAME
    profile = _read_json(state_dir / "student-profile.json") or {}
    if not isinstance(profile, dict):
        profile = {}
    state = _read_json(state_dir / "state.json") or {}
    if not isinstance(state, dict):
        state = {}
    tasks_doc = _read_json(state_dir / "tasks.json")
    update_plan = _read_json(state_dir / "update-plan.json") or {}

    module_plan = (state_dir / "planning" / "study-plan.json").is_file()
    subject = fields.get("subject") or profile.get("module_name") or profile.get("subject") or state.get("subject_name") or "unavailable"
    remaining = fields.get("remaining_minutes")
    if not module_plan and remaining is None:
        remaining = _remaining_minutes(canonical, profile, tasks_doc)
    remaining_text = f"{remaining} min" if isinstance(remaining, int) else "unavailable"

    approved: dict[str, Any] = {}
    keys = ["execution", "output_language", "final_check_policy", "max_workers", "retry_limit"]
    if not module_plan:
        keys.extend(["solution_depth", "answer_visibility", "render_retention"])
    for key in keys:
        if key in profile:
            approved[key] = profile[key]
    approvals = state.get("approvals") if isinstance(state.get("approvals"), dict) else {}
    for stage, entry in approvals.items():
        if isinstance(entry, dict):
            approved[f"gate:{stage}"] = f"{entry.get('status')}@rev{entry.get('revision')}"
    if isinstance(fields.get("approved_settings"), dict):
        approved.update(_scrub_value(fields["approved_settings"]))

    completed_ids = fields.get("completed_ids") or profile.get("completed") or []
    if module_plan and not fields.get("completed_ids"):
        saved = _read_json(state_dir / "progress.json") or {}
        completed_ids = list(dict.fromkeys([*completed_ids, *(saved.get("exported_checked") or [])]))
    gaps = _handoff_list(fields.get("gaps") or fields.get("unresolved_gaps"))
    priorities = _handoff_list(fields.get("priorities"))
    if not priorities:
        pri_doc = _read_json(state_dir / "synthesis" / "topic-priorities.json")
        raw_pri = pri_doc.get("priorities") if isinstance(pri_doc, dict) else None
        if isinstance(raw_pri, list):
            priorities = _handoff_list(raw_pri)
    active_jobs = _handoff_list(fields.get("active_jobs"))
    if not active_jobs and isinstance(state.get("attempt_ids"), list):
        active_jobs = _handoff_list(state["attempt_ids"])
    pending_decisions = _handoff_list(fields.get("pending_decisions"))
    if not pending_decisions:
        for stage, entry in approvals.items():
            if isinstance(entry, dict) and entry.get("status") in {"pending", "invalidated"}:
                pending_decisions.append(f"gate:{stage} is {entry.get('status')}")
    weaknesses = _handoff_list(
        fields.get("weaknesses") or profile.get("weak_topics") or profile.get("weaknesses")
    )
    held_ids = [str(x) for x in (profile.get("held") or ()) if isinstance(x, str)]
    exposure = fields.get("exposure_state") or (
        f"held by canonical ID only: {', '.join(held_ids[:HANDOFF_LIST_CAP])}" if held_ids
        else "no held items recorded"
    )
    changes = _handoff_list(fields.get("changes"))
    if not changes and isinstance(update_plan, dict) and update_plan.get("classification"):
        changes = [f"last update classified {update_plan['classification']}"]
    lookups = _handoff_list(fields.get("lookup_references") or fields.get("evidence_paths"))
    if not lookups:
        for rel in ("state.json", "student-profile.json", "inventory.json",
                    "planning/study-plan.json" if module_plan else "tasks.json",
                    "course-map.json", "update-plan.json", "run-report.json"):
            if (state_dir / rel).is_file():
                lookups.append(f".exam-prep/{rel}")

    sections: list[tuple[str, Any]] = [
        ("Subject", str(subject)),
        ("Remaining time", remaining_text),
        ("Approved settings", approved if approved else "unavailable"),
        ("Completed tasks", _handoff_list(completed_ids)),
        ("Next action", str(fields.get("next_action") or "unavailable")),
        ("Unresolved gaps", gaps),
        ("Active jobs", active_jobs),
        ("Pending decisions", pending_decisions),
        ("Priorities", priorities),
        ("Verified correction issues", _handoff_list(fields.get("correction_issues"))),
        ("Student weaknesses", weaknesses),
        ("Exposure state", str(_scrub_value(exposure))),
        ("Important changes", changes),
        ("Lookup references", lookups),
    ]

    if module_plan:
        sections = [(name, value) for name, value in sections if name not in {"Remaining time", "Exposure state"}]

    lines = ["# Handoff", ""]
    for title, value in sections:
        lines.append(f"## {title}")
        if isinstance(value, dict):
            lines.append(", ".join(f"{k}={v}" for k, v in value.items()) or "unavailable")
        elif isinstance(value, list):
            if not value:
                lines.append("none recorded")
            else:
                for item in value[:HANDOFF_LIST_CAP]:
                    lines.append(f"- {item}")
                if len(value) > HANDOFF_LIST_CAP:
                    lines.append(f"- …and {len(value) - HANDOFF_LIST_CAP} more")
        else:
            lines.append(str(value))
        lines.append("")
    text = "\n".join(lines).rstrip() + "\n"

    write = bool(fields.get("write", True))
    path_rel = HANDOFF_REL
    if write:
        state_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_text(state_dir / "HANDOFF.md", text, mode=0o600)
    return {"ok": True, "path": path_rel, "text": text,
            "fields": {title: value for title, value in sections}}


def _renders_dir(root: Path) -> Path:
    renders = root / RENDERS_DIR_REL
    renders.mkdir(parents=True, exist_ok=True)
    try:
        renders.chmod(0o700)
    except OSError:
        pass
    return renders


def _load_renders_manifest(root: Path) -> dict[str, Any]:
    doc = _read_json(root / RENDERS_MANIFEST_REL)
    if isinstance(doc, dict) and isinstance(doc.get("renders"), dict):
        return doc
    return {"schema_version": UPDATES_SCHEMA_VERSION, "renders": {}}


def _find_symlink_component(base: Path, rel_posix: str) -> str | None:
    """Return the first symlink path component from base through rel_posix, if any."""
    cur = base
    seen: list[str] = []
    for part in Path(rel_posix).parts:
        cur = cur / part
        seen.append(part)
        if cur.is_symlink():
            return "/".join(seen)
    return None


def _has_symlink_component(base: Path, rel_posix: str) -> bool:
    """Return True if any path component from base through rel_posix is a symlink."""
    return _find_symlink_component(base, rel_posix) is not None


def _parse_safe_render_locator(locator: Any) -> tuple[str, ...] | None:
    """Validate a render-relative POSIX locator strictly inside RENDERS_DIR_REL without resolving."""
    if not isinstance(locator, str) or not locator or locator.strip() != locator or "\x00" in locator:
        return None
    if "\\" in locator or locator.startswith("/") or re.match(r"^[A-Za-z]:", locator):
        return None
    parts = locator.split("/")
    renders_parts = RENDERS_DIR_REL.split("/")
    if len(parts) <= len(renders_parts) or parts[:len(renders_parts)] != renders_parts:
        return None
    if any(p in {"", ".", ".."} for p in parts):
        return None
    if parts[-1] == "manifest.json":
        return None
    return tuple(parts)


def _remove_prior_render_file(canonical: Path, old_locator: str, *, keep: Path) -> bool:
    """Remove a superseded manifest-owned render file if it lives safely inside renders."""
    parts = _parse_safe_render_locator(old_locator)
    if parts is None:
        return False
    if _find_symlink_component(canonical, old_locator) is not None:
        return False
    renders_root = canonical / RENDERS_DIR_REL
    old_target = canonical.joinpath(*parts)
    if old_target == keep:
        return False
    if not old_target.is_file():
        return False
    old_target.unlink()
    if old_target.parent != renders_root:
        try:
            old_target.parent.rmdir()
        except OSError:
            pass
    return True


def render_locator_for(render_id: str, filename: str) -> str:
    """Return the canonical POSIX locator for a disposable render entry."""
    return f"{RENDERS_DIR_REL}/{render_id}/{filename}"


def list_active_disposable_renders(root: str | Path) -> dict[str, dict[str, Any]]:
    """Return active disposable render manifest entries whose files exist safely on disk."""
    canonical = subject_state.resolve_subject_root(root)
    if _find_symlink_component(canonical, RENDERS_MANIFEST_REL) is not None:
        return {}
    manifest = _load_renders_manifest(canonical)
    active: dict[str, dict[str, Any]] = {}
    for render_id, entry in manifest["renders"].items():
        if not isinstance(entry, dict) or entry.get("status") != "disposable":
            continue
        locator = entry.get("locator")
        parts = _parse_safe_render_locator(locator)
        if parts is None or _find_symlink_component(canonical, locator) is not None:
            continue
        if canonical.joinpath(*parts).is_file():
            active[render_id] = dict(entry)
    return active


def register_disposable_render(
    root: str | Path,
    *,
    render_id: str,
    filename: str,
    content: bytes | str,
) -> dict[str, Any]:
    """Register a temporary render in the disposable manifest, separate from durable evidence (D16)."""
    canonical = subject_state.resolve_subject_root(root)
    if not isinstance(render_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", render_id or ""):
        raise ValueError(f"Invalid render_id: {render_id!r}")
    if (
        not isinstance(filename, str)
        or not filename
        or "/" in filename
        or "\\" in filename
        or re.match(r"^[A-Za-z]:", filename)
    ):
        raise ValueError(f"Invalid render filename: {filename!r}")
    locator = f"{RENDERS_DIR_REL}/{render_id}/{filename}"
    if _parse_safe_render_locator(locator) is None:
        raise ValueError(f"Invalid render filename: {filename!r}")
    data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
    symlink_part = _find_symlink_component(canonical, RENDERS_MANIFEST_REL) or _find_symlink_component(canonical, locator)
    if symlink_part is not None:
        return {
            "ok": False,
            "code": "unsafe_symlink",
            "failure": f"Refusing to write disposable render through symlinked path {symlink_part!r}; link, target, and manifest left untouched.",
        }
    manifest = _load_renders_manifest(canonical)
    old_entry = manifest["renders"].get(render_id)
    old_locator = old_entry.get("locator") if isinstance(old_entry, dict) else None
    render_dir = _renders_dir(canonical) / render_id
    render_dir.mkdir(parents=True, exist_ok=True)
    target = render_dir / filename
    flags = (
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(target, flags, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return {
                "ok": False,
                "code": "unsafe_symlink",
                "failure": f"Refusing to write disposable render through symlinked path {locator!r}; link, target, and manifest left untouched.",
            }
        raise
    with os.fdopen(fd, "wb") as handle:
        if hasattr(os, "fchmod"):
            try:
                os.fchmod(handle.fileno(), 0o600)
            except OSError:
                pass
        handle.write(data)
    manifest["renders"][render_id] = {
        "locator": locator,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "status": "disposable",
        "created_at": _utc_now(),
    }
    subject_state.atomic_write_json(canonical / RENDERS_MANIFEST_REL, manifest)
    other_locators = {
        e.get("locator") for rid, e in manifest["renders"].items()
        if rid != render_id and isinstance(e, dict)
    }
    if isinstance(old_locator, str) and old_locator != locator and old_locator not in other_locators:
        _remove_prior_render_file(canonical, old_locator, keep=target)
    return {"ok": True, "render_id": render_id, "locator": locator,
            "sha256": manifest["renders"][render_id]["sha256"]}


def cleanup_disposable_renders(
    root: str | Path,
    *,
    retention: str = "remove",
    validated: bool = False,
) -> dict[str, Any]:
    """Remove only manifest-owned disposable renders after validation (D16, E04)."""
    canonical = subject_state.resolve_subject_root(root)
    norm_retention = str(retention).strip().casefold()
    if norm_retention not in {"remove", "keep"}:
        raise ValueError(f"render retention must be 'remove' or 'keep' (got {retention!r})")
    symlink_part = _find_symlink_component(canonical, RENDERS_MANIFEST_REL)
    if symlink_part is not None:
        return {
            "ok": False, "code": "unsafe_symlink", "removed": [],
            "already_cleaned": [], "retained": [], "skipped": [],
            "retained_for_debugging": False,
            "failure": f"Refusing to clean disposable renders through symlinked path {symlink_part!r}; link, targets, and manifest left untouched.",
        }
    manifest = _load_renders_manifest(canonical)
    renders_root = canonical / RENDERS_DIR_REL

    active_ids = [
        rid for rid in sorted(manifest["renders"].keys())
        if not (isinstance(manifest["renders"][rid], dict) and manifest["renders"][rid].get("status") == "cleaned")
    ]
    cleaned_ids = [rid for rid in sorted(manifest["renders"].keys()) if rid not in active_ids]

    if norm_retention == "keep":
        return {"ok": True, "removed": [], "already_cleaned": cleaned_ids,
                "retained": active_ids, "skipped": [], "retained_for_debugging": True}

    if not validated:
        return {"ok": False, "code": "validation_required", "removed": [],
                "already_cleaned": cleaned_ids, "retained": active_ids, "skipped": [],
                "retained_for_debugging": False,
                "failure": "Disposable renders are removed only after successful validation."}

    removed: list[str] = []
    already_cleaned: list[str] = []
    skipped: list[dict[str, Any]] = []
    for render_id in sorted(manifest["renders"].keys()):
        entry = manifest["renders"][render_id]
        if not isinstance(entry, dict):
            skipped.append({"render_id": render_id, "reason": "invalid_manifest_entry"})
            continue
        loc = entry.get("locator")
        parts = _parse_safe_render_locator(loc)
        if parts is None or _find_symlink_component(canonical, loc) is not None:
            skipped.append({"render_id": render_id, "reason": "unsafe_locator"})
            continue
        target = canonical.joinpath(*parts)
        try:
            target.relative_to(renders_root)
        except ValueError:
            skipped.append({"render_id": render_id, "reason": "unsafe_locator"})
            continue
        if target.is_file():
            target.unlink()
            removed.append(render_id)
            entry["status"] = "cleaned"
            entry["cleaned_at"] = _utc_now()
        elif target.exists():
            skipped.append({"render_id": render_id, "reason": "not_a_file"})
        else:
            if entry.get("status") != "cleaned":
                entry["status"] = "cleaned"
                entry["cleaned_at"] = _utc_now()
            already_cleaned.append(render_id)
        # Best-effort removal of the now-empty per-render directory.
        if target.parent != renders_root:
            try:
                target.parent.rmdir()
            except OSError:
                pass
    subject_state.atomic_write_json(canonical / RENDERS_MANIFEST_REL, manifest)
    cleaned_set = set(removed) | set(already_cleaned)
    retained = [rid for rid in sorted(manifest["renders"]) if rid not in cleaned_set]
    return {"ok": True, "removed": removed, "already_cleaned": already_cleaned,
            "retained": retained, "skipped": skipped, "retained_for_debugging": False}


def _attempt_duration(attempt: Any) -> float | None:
    if not isinstance(attempt, dict):
        return None
    for key in ("duration_s", "duration_seconds", "elapsed_s", "measured_elapsed"):
        val = attempt.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            return float(val)
    started, finished = attempt.get("started_at"), attempt.get("finished_at")
    if isinstance(started, (int, float)) and isinstance(finished, (int, float)) and finished >= started:
        return float(finished) - float(started)
    return None


_NON_REPORTED_USAGE_SOURCES: frozenset[str] = frozenset({
    "estimated",
    "inferred",
    "synthetic",
    "mock",
    "approx",
    "approximate",
})


def _sanitize_usage_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("estimated") is True or raw.get("inferred") is True:
        return None
    source = str(raw.get("source") or "").strip().casefold()
    if source in _NON_REPORTED_USAGE_SOURCES:
        return None
    # Subscription percentages, quota resets, and estimated/approx values are never usage evidence (D16).
    cleaned = {
        k: v
        for k, v in raw.items()
        if not str(k).casefold().startswith(("subscription", "quota", "estimated", "inferred", "approx"))
    }
    return cleaned if cleaned else None


def _is_valid_usage_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _usage_field(entries: list[dict[str, Any]], key: str, unit: str, *, total_attempts: int = 0) -> dict[str, Any]:
    values = [
        e[key]
        for e in entries
        if _is_valid_usage_number(e.get(key))
    ]
    reported_count = len(values)
    denom = max(total_attempts, len(entries), reported_count)
    missing_count = max(0, denom - reported_count)
    if not values:
        return {
            "value": None,
            "unit": unit,
            "status": "unavailable",
            "source": None,
            "reported_count": 0,
            "missing_count": missing_count,
        }
    return {
        "value": _clean_number(sum(values)),
        "unit": unit,
        "status": "provider_reported",
        "source": "provider",
        "reported_count": reported_count,
        "missing_count": missing_count,
    }


def _clean_number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(float(value), 6)


def _extract_gap_messages(raw_gaps: Any) -> list[str]:
    out: list[str] = []
    if not isinstance(raw_gaps, (list, tuple)):
        return out
    for g in raw_gaps:
        if isinstance(g, dict):
            msg = g.get("message") or g.get("disclosure")
            if msg:
                out.append(str(msg))
        elif g is not None and str(g).strip():
            out.append(str(g))
    return out


def build_run_report(
    *,
    wall_seconds: float | None = None,
    attempts: list[dict[str, Any]] | None = None,
    active_processing_seconds: float | None = None,
    user_wait_seconds: float | None = None,
    queue_delay_seconds: float | None = None,
    peak_concurrency: int | None = None,
    retries: int = 0,
    slice_retries: int | None = None,
    skipped_duplicates: int | None = None,
    cache_hits: int | None = None,
    escalations: list[dict[str, Any]] | int | None = None,
    rejected_escalations: list[dict[str, Any]] | None = None,
    gaps: list[Any] | None = None,
    cache_reuse: dict[str, Any] | None = None,
    role_models: list[dict[str, Any]] | None = None,
    provider_usage: list[dict[str, Any]] | None = None,
    queue_report: dict[str, Any] | None = None,
    stage_durations: dict[str, Any] | None = None,
    solution_audits: list[Any] | None = None,
    review_decisions: list[Any] | None = None,
    validation_status: str | dict[str, Any] | None = None,
    execution_constraints: list[Any] | dict[str, Any] | None = None,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """Build an honest run report: wall vs summed worker time, provider counters only (D16)."""
    qr = queue_report if isinstance(queue_report, dict) else {}

    eff_attempts: list[dict[str, Any]] = (
        list(attempts)
        if attempts is not None
        else [a for a in (qr.get("attempts") or []) if isinstance(a, dict)]
    )
    eff_peak = peak_concurrency if peak_concurrency is not None else qr.get("peak_concurrency")
    if skipped_duplicates is not None:
        eff_skipped_duplicates = int(skipped_duplicates)
    elif isinstance(qr.get("duplicate_count"), int) and not isinstance(qr.get("duplicate_count"), bool):
        eff_skipped_duplicates = int(qr["duplicate_count"])
    elif isinstance(qr.get("skipped_duplicates"), list):
        eff_skipped_duplicates = len(qr["skipped_duplicates"])
    else:
        eff_skipped_duplicates = 0

    if slice_retries is not None:
        eff_slice_retries = int(slice_retries)
    elif isinstance(qr.get("slice_retries"), int) and not isinstance(qr.get("slice_retries"), bool):
        eff_slice_retries = int(qr["slice_retries"])
    else:
        eff_slice_retries = 0

    if cache_hits is not None:
        eff_cache_hits: int | None = int(cache_hits)
    elif isinstance(qr.get("cache_hits"), int) and not isinstance(qr.get("cache_hits"), bool):
        eff_cache_hits = int(qr["cache_hits"])
    elif isinstance(cache_reuse, dict) and isinstance(cache_reuse.get("cache_hits"), int) and not isinstance(cache_reuse.get("cache_hits"), bool):
        eff_cache_hits = int(cache_reuse["cache_hits"])
    else:
        eff_cache_hits = None

    if isinstance(escalations, list):
        eff_escalations = _scrub_value(list(escalations))
        eff_escalation_count = len(eff_escalations)
    elif isinstance(escalations, int) and not isinstance(escalations, bool):
        eff_escalations = []
        eff_escalation_count = max(0, int(escalations))
    elif isinstance(qr.get("escalations"), list):
        eff_escalations = _scrub_value(list(qr["escalations"]))
        raw_ec = qr.get("escalation_count")
        eff_escalation_count = (
            int(raw_ec) if isinstance(raw_ec, int) and not isinstance(raw_ec, bool) else len(eff_escalations)
        )
    elif isinstance(qr.get("escalation_count"), int) and not isinstance(qr.get("escalation_count"), bool):
        eff_escalations = []
        eff_escalation_count = max(0, int(qr["escalation_count"]))
    else:
        eff_escalations = []
        eff_escalation_count = 0

    if isinstance(rejected_escalations, list):
        eff_rejected_escalations = _scrub_value(list(rejected_escalations))
        eff_rejected_escalation_count = len(eff_rejected_escalations)
    elif isinstance(qr.get("rejected_escalations"), list):
        eff_rejected_escalations = _scrub_value(list(qr["rejected_escalations"]))
        raw_rc = qr.get("rejected_escalation_count")
        eff_rejected_escalation_count = (
            int(raw_rc) if isinstance(raw_rc, int) and not isinstance(raw_rc, bool) else len(eff_rejected_escalations)
        )
    elif isinstance(qr.get("rejected_escalation_count"), int) and not isinstance(qr.get("rejected_escalation_count"), bool):
        eff_rejected_escalations = []
        eff_rejected_escalation_count = max(0, int(qr["rejected_escalation_count"]))
    else:
        eff_rejected_escalations = []
        eff_rejected_escalation_count = 0

    merged_gaps = _handoff_list(gaps)
    for msg in _extract_gap_messages(qr.get("evidence_gaps")):
        if msg not in merged_gaps:
            merged_gaps.append(msg)
    for rej in eff_rejected_escalations:
        if isinstance(rej, dict) and rej.get("disclosure"):
            msg = str(rej["disclosure"])
            if msg not in merged_gaps:
                merged_gaps.append(msg)

    durations = [d for d in (_attempt_duration(a) for a in eff_attempts) if d is not None]
    summed_worker = _clean_number(sum(durations)) if durations else None
    active = (
        _clean_number(float(active_processing_seconds)) if active_processing_seconds is not None
        else summed_worker
    )

    if provider_usage:
        raw_entries = list(provider_usage)
    else:
        raw_entries = []
        for att in eff_attempts:
            if not isinstance(att, dict):
                continue
            cand = att.get("usage") if isinstance(att.get("usage"), dict) else att.get("provider_usage")
            if isinstance(cand, dict):
                raw_entries.append(cand)
    entries = [cleaned for raw in raw_entries if (cleaned := _sanitize_usage_entry(raw)) is not None]
    total_attempts = len(eff_attempts)
    cost_units = {
        str(e.get("cost_unit"))
        for e in entries
        if _is_valid_usage_number(e.get("cost")) and e.get("cost_unit")
    }
    cost_field = _usage_field(
        entries,
        "cost",
        next(iter(cost_units)) if len(cost_units) == 1 else "unavailable",
        total_attempts=total_attempts,
    )
    if len(cost_units) > 1:
        cost_field = {
            "value": None,
            "unit": "unavailable",
            "status": "unavailable",
            "source": None,
            "reported_count": 0,
            "missing_count": max(total_attempts, len(entries)),
        }
    usage = {
        "input_tokens": _usage_field(entries, "input_tokens", "tokens", total_attempts=total_attempts),
        "output_tokens": _usage_field(entries, "output_tokens", "tokens", total_attempts=total_attempts),
        "cached_tokens": _usage_field(entries, "cached_tokens", "tokens", total_attempts=total_attempts),
        "cost": cost_field,
        "note": (
            "Provider-reported counters only, with units; missing fields are unavailable "
            "and never inferred from subscription percentages, quotas, or estimates."
        ),
    }

    roles: list[dict[str, Any]] = []
    for raw in role_models or []:
        if not isinstance(raw, dict):
            continue
        requested = raw.get("requested") if isinstance(raw.get("requested"), dict) else {}
        effective = raw.get("effective") if isinstance(raw.get("effective"), dict) else {}
        roles.append({
            "role": raw.get("role"),
            "requested": {k: requested.get(k) for k in ("provider", "model_id", "effort")},
            "effective": {k: effective.get(k) for k in ("provider", "model_id", "effort")},
            "effective_effort_status": "reported" if effective.get("effort") else "unavailable",
            "effective_model_status": "reported" if effective.get("model_id") else "unavailable",
        })

    clean_stage_durations: dict[str, Any] | None = None
    if isinstance(stage_durations, dict):
        clean_stage_durations = {
            str(k): (
                _clean_number(float(v))
                if isinstance(v, (int, float)) and not isinstance(v, bool)
                else _scrub_value(v)
            )
            for k, v in stage_durations.items()
        }
    clean_solution_audits = (
        _scrub_value(list(solution_audits))
        if isinstance(solution_audits, (list, tuple))
        else []
    )
    clean_review_decisions = (
        _scrub_value(list(review_decisions))
        if isinstance(review_decisions, (list, tuple))
        else []
    )
    clean_validation_status = (
        _scrub_value(validation_status)
        if isinstance(validation_status, (dict, str))
        else None
    )
    if isinstance(execution_constraints, dict):
        clean_constraints: list[Any] | dict[str, Any] = _scrub_value(execution_constraints)
    elif isinstance(execution_constraints, (list, tuple)):
        clean_constraints = _scrub_value(list(execution_constraints))
    else:
        clean_constraints = []

    if isinstance(clean_validation_status, dict):
        validation_label = str(
            clean_validation_status.get("overall")
            or clean_validation_status.get("status")
            or "recorded"
        )
    elif isinstance(clean_validation_status, str) and clean_validation_status.strip():
        validation_label = clean_validation_status.strip()
    else:
        validation_label = "unavailable"
    constraints_count = len(clean_constraints) if isinstance(clean_constraints, (list, dict)) else 0
    constraints_label = f"{constraints_count} recorded" if constraints_count else "none reported"

    def _fmt(value: Any, suffix: str = "s") -> str:
        return f"{value}{suffix}" if isinstance(value, (int, float)) else "unavailable"

    summary_lines = [
        "# Run summary",
        "",
        f"- Wall time: {_fmt(_clean_number(float(wall_seconds)) if wall_seconds is not None else None)}",
        f"- Summed worker time: {_fmt(summed_worker)}",
        f"- Active processing: {_fmt(active)}",
        f"- User wait: {_fmt(_clean_number(float(user_wait_seconds)) if user_wait_seconds is not None else None)}",
        f"- Queue delay: {_fmt(_clean_number(float(queue_delay_seconds)) if queue_delay_seconds is not None else None)}",
        f"- Peak concurrency: {eff_peak if eff_peak is not None else 'unavailable'}",
        f"- Cache hits: {eff_cache_hits if eff_cache_hits is not None else 'unavailable'}",
        f"- Retries: {retries}",
        f"- Slice retries: {eff_slice_retries}",
        f"- Escalations: {eff_escalation_count}",
        f"- Rejected escalations: {eff_rejected_escalation_count}",
        f"- Skipped duplicates: {eff_skipped_duplicates}",
        f"- Validation status: {validation_label}",
        f"- Execution constraints: {constraints_label}",
        f"- Input tokens: {usage['input_tokens']['value'] if usage['input_tokens']['value'] is not None else 'unavailable'} ({usage['input_tokens']['unit']})",
        f"- Output tokens: {usage['output_tokens']['value'] if usage['output_tokens']['value'] is not None else 'unavailable'} ({usage['output_tokens']['unit']})",
        f"- Cached tokens: {usage['cached_tokens']['value'] if usage['cached_tokens']['value'] is not None else 'unavailable'} ({usage['cached_tokens']['unit']})",
        f"- Cost: {usage['cost']['value'] if usage['cost']['value'] is not None else 'unavailable'} ({usage['cost']['unit']})",
        "",
        usage["note"],
        "",
    ]
    summary_text = "\n".join(summary_lines)

    report: dict[str, Any] = {
        "schema_version": UPDATES_SCHEMA_VERSION,
        "wall_time_s": _clean_number(float(wall_seconds)) if wall_seconds is not None else None,
        "summed_worker_time_s": summed_worker,
        "active_processing_s": active,
        "user_wait_s": _clean_number(float(user_wait_seconds)) if user_wait_seconds is not None else None,
        "queue_delay_s": _clean_number(float(queue_delay_seconds)) if queue_delay_seconds is not None else None,
        "peak_concurrency": eff_peak,
        "cache_hits": eff_cache_hits,
        "retries": retries,
        "slice_retries": eff_slice_retries,
        "escalation_count": eff_escalation_count,
        "escalations": eff_escalations,
        "rejected_escalation_count": eff_rejected_escalation_count,
        "rejected_escalations": eff_rejected_escalations,
        "skipped_duplicates": eff_skipped_duplicates,
        "gaps": merged_gaps,
        "cache_reuse": _scrub_value(cache_reuse) if isinstance(cache_reuse, dict) else cache_reuse,
        "stage_durations": clean_stage_durations,
        "solution_audits": clean_solution_audits,
        "review_decisions": clean_review_decisions,
        "validation_status": clean_validation_status,
        "execution_constraints": clean_constraints,
        "attempts": copy.deepcopy(eff_attempts),
        "roles": roles,
        "usage": usage,
        "summary_text": summary_text,
        "recorded_at": _utc_now(),
    }

    if root is not None:
        canonical = subject_state.resolve_subject_root(root)
        state_dir = canonical / subject_state.STATE_DIR_NAME
        state_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_json(state_dir / "run-report.json", report)
        subject_state.atomic_write_text(state_dir / "run-summary.md", summary_text)
    return report


def evidence_schema_digest() -> str:
    """Fingerprint the versioned Stage 1 contract used by evidence extraction."""
    return review_flow.semantic_sha256({
        "version": evidence.EVIDENCE_SCHEMA_VERSION,
        "records": evidence.STAGE1_RECORD_TYPES,
        "dispositions": sorted(evidence.VALID_SPAN_DISPOSITIONS),
        "scope": sorted(evidence.VALID_SCOPE_VALUES),
        "exposure": sorted(evidence.VALID_EXPOSURE_STATES),
        "confidence": sorted(evidence.VALID_CONFIDENCE_LABELS),
        "audit": sorted(evidence.VALID_AUDIT_STATUSES),
        "relationships": sorted(evidence.DOCUMENT_RELATIONSHIP_KINDS),
        "similarity": sorted(evidence.QUESTION_SIMILARITY_KINDS),
    })


def _derive_current_slices(
    prev_slices: list[dict[str, Any]],
    previous: dict[str, Any],
    current: dict[str, Any],
    renames: dict[str, str],
) -> list[dict[str, Any]]:
    prev_files = _files_of(previous)
    curr_files = _files_of(current)
    covered_locs: set[str] = set()
    curr_slices = []
    for ps in prev_slices:
        old_loc = _slice_locator(ps)
        new_loc = renames.get(old_loc, old_loc)
        if new_loc not in curr_files:
            continue
        covered_locs.add(new_loc)
        cs = copy.deepcopy(ps)
        cs["locator"] = new_loc
        old_file_hash = str((prev_files.get(old_loc) or {}).get("sha256") or "").strip()
        new_file_hash = str((curr_files.get(new_loc) or {}).get("sha256") or "").strip()
        # Preserve slice-scoped content_hash when the underlying file's bytes are unchanged.
        if not (old_file_hash and new_file_hash and old_file_hash == new_file_hash):
            cs["content_hash"] = new_file_hash or None
        curr_slices.append(cs)
    for loc in sorted(curr_files.keys() - covered_locs):
        entry = curr_files[loc]
        curr_slices.append({
            "slice_id": f"{entry.get('source_id') or loc}#full",
            "locator": loc,
            "content_hash": entry.get("sha256"),
            "schema_digest": "",
        })
    return curr_slices


def rescan_and_plan(
    root: str | Path,
    *,
    final_check_policy: str = "automatic",
    current_schema_digest: str | None = None,
) -> dict[str, Any]:
    """Rescan sources, build the smallest-refresh plan against the prior inventory, and apply it."""
    try:
        from scripts import inventory as inventory_mod  # local to avoid cycle at import time
    except ImportError:
        import inventory as inventory_mod

    canonical = subject_state.resolve_subject_root(root)
    state_dir = canonical / subject_state.STATE_DIR_NAME
    previous = _read_json(state_dir / "inventory.json") or {}
    profile = _read_json(state_dir / "student-profile.json") or {}
    plan_doc = _read_json(state_dir / "planning" / "study-plan.json") or {}
    prereq_doc = _read_json(state_dir / "planning" / "prerequisite-graph.json")
    reconciled_doc = _read_json(state_dir / "evidence" / "reconciled.json")
    completed = [str(x) for x in (profile.get("completed") or ()) if isinstance(x, str)]
    current = inventory_mod.scan_inventory(canonical, write=False)
    changes: list[str] = []
    if _mastered_topic_set(profile) - _mastered_topic_set(plan_doc):
        changes.append("mastered_topics")
    prev_slices: list[dict[str, Any]] | None = None
    curr_slices: list[dict[str, Any]] | None = None
    if isinstance(reconciled_doc, dict) and isinstance(reconciled_doc.get("evidence_slices"), list):
        prev_slices = [s for s in reconciled_doc["evidence_slices"] if isinstance(s, dict)]
        renames = review_flow.relink_mapping((current.get("delta") or {}).get("renamed") or [])
        curr_slices = _derive_current_slices(prev_slices, previous, current, renames)
    plan = build_update_plan(
        previous,
        current,
        changes=changes,
        completed_task_ids=completed,
        previous_slices=prev_slices,
        current_slices=curr_slices,
        current_schema_digest=current_schema_digest or evidence_schema_digest(),
        study_plan=plan_doc if isinstance(plan_doc, dict) and plan_doc else None,
        prerequisite_graph=prereq_doc if isinstance(prereq_doc, dict) else None,
    )
    with subject_state.preserve_update(canonical) if plan["classification"] != "no_change" else nullcontext():
        result = apply_update_plan(canonical, plan, final_check_policy=final_check_policy)
        if prev_slices is not None and result.get("ok", True):
            refreshed = refresh_affected_evidence(
                {k: v for k, v in reconciled_doc.items() if k != "evidence_slices"},
                removed_locators=plan["delta"]["removed"],
                changed_locators=plan["delta"]["changed"],
                renamed_map=renames,
            )
            # Retain pending slices with their new hashes so retries cannot reuse stale verification.
            for key in ("evidence_slices", "affected_topics", "affected_tasks", "reaudit_required", "audits_to_reaudit"):
                refreshed[key] = plan[key]
            subject_state.atomic_write_json(canonical / evidence.RECONCILED_REL, refreshed)
        inventory_mod.save_inventory(canonical, current)
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("classify")
    p.add_argument("--change", action="append", default=[])
    p = sub.add_parser("plan")
    p.add_argument("--root", default=None)
    p.add_argument("--final-check-policy", default="automatic")
    p = sub.add_parser("handoff")
    p.add_argument("--root", default=None)
    p.add_argument("--next-action", default=None)
    p = sub.add_parser("register-render")
    p.add_argument("--root", default=None)
    p.add_argument("--id", required=True)
    p.add_argument("--file", required=True)
    p = sub.add_parser("cleanup-renders")
    p.add_argument("--root", default=None)
    p.add_argument("--retention", choices=["remove", "keep"], default="remove")
    p.add_argument("--validated", action="store_true")
    p = sub.add_parser("report")
    p.add_argument("--root", default=None)
    p.add_argument("--input", required=True, help="JSON file with build_run_report fields.")
    p = sub.add_parser("disable-solutions")
    p.add_argument("--root", default=None)
    p = sub.add_parser("retire")
    p.add_argument("--root", default=None)
    p.add_argument("--artifact-id", default=None)
    p.add_argument("--locator", default=None)
    p.add_argument("--reason", default="")
    args = parser.parse_args(argv)
    if args.command == "classify":
        print(json.dumps({"ok": True, **classify_update(args.change)}, ensure_ascii=False))
        return 0
    if args.command == "plan":
        try:
            result = rescan_and_plan(args.root or Path.cwd(), final_check_policy=args.final_check_policy)
        except (OSError, KeyError, ValueError, TypeError, review_flow.GateBlockedError) as exc:
            print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, **result}, ensure_ascii=False))
        return 0 if result.get("ok", True) else 1
    if args.command == "handoff":
        try:
            result = build_handoff(args.root or Path.cwd(), next_action=args.next_action)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "path": result["path"], "text": result["text"]}, ensure_ascii=False))
        return 0
    if args.command == "register-render":
        try:
            content = Path(args.file).read_bytes()
            result = register_disposable_render(
                args.root or Path.cwd(), render_id=args.id,
                filename=Path(args.file).name, content=content,
            )
        except (OSError, KeyError, ValueError, TypeError) as exc:
            print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("ok") else 1
    if args.command == "cleanup-renders":
        try:
            result = cleanup_disposable_renders(
                args.root or Path.cwd(), retention=args.retention, validated=args.validated,
            )
        except (OSError, KeyError, ValueError, TypeError) as exc:
            print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("ok") else 1
    if args.command == "report":
        try:
            payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("report input must be a JSON object")
            result = build_run_report(root=args.root or Path.cwd(), **payload)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "summary_text": result["summary_text"]}, ensure_ascii=False))
        return 0
    if args.command in {"disable-solutions", "retire"}:
        try:
            if args.command == "disable-solutions":
                result = disable_solutions(args.root or Path.cwd())
            else:
                result = retire_owned_artifact(
                    args.root or Path.cwd(), artifact_id=args.artifact_id,
                    locator=args.locator, reason=args.reason,
                )
        except (OSError, KeyError, ValueError, TypeError) as exc:
            print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result.get("ok") else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
