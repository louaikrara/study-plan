"""No-exam curriculum-first analysis, evidence fallback regimes, and invariants."""
from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

try:
    from scripts import checkpoints, queue_manager, subject_state
except ImportError:
    import checkpoints
    import queue_manager
    import subject_state

EVIDENCE_REGIMES: tuple[str, ...] = (
    "course_td_tp",
    "course_td",
    "course_tp",
    "course_only",
    "td_or_tp_only",
    "exams_only",
    "corrections_only",
    "single_paper",
    "papers_unusable_or_excluded",
    "conflicting_editions",
    "no_usable_sources",
)

COURSE_MAP_FILENAME = "course-map.json"
CURRICULUM_PRIORITIES_FILENAME = "curriculum-priorities.json"
UNAVAILABLE = "unavailable"
MAX_GLOBAL_WORKERS = 5
DEFAULT_MAX_RETRIES = 2
NO_EXAM_FORBIDDEN_ROLES: frozenset[str] = queue_manager.EXAM_ONLY_WORKER_ROLES
_EXAM_SOURCE_ROLES: frozenset[str] = queue_manager.EXAM_SOURCE_ROLES
RETIRED_WORKER_ROLES: frozenset[str] = frozenset({"solution_specialist"})
TP_REQUIRED_FIELDS: tuple[str, ...] = (
    "equipment",
    "setup",
    "procedure",
    "expected_artifact",
    "success_criteria",
    "failure_modes",
    "substitutes",
    "cleanup_min",
)


def _curriculum_mix(courses: int, tds: int, tps: int) -> str | None:
    if courses > 0 and tds > 0 and tps > 0:
        return "course_td_tp"
    if courses > 0 and tds > 0:
        return "course_td"
    if courses > 0 and tps > 0:
        return "course_tp"
    if courses > 0:
        return "course_only"
    if tds > 0 or tps > 0:
        return "td_or_tp_only"
    return None


def _entry_key_set(source_id: str, locator: str) -> set[str]:
    return {source_id, locator}


def _lookup_override(mapping: Any, source_id: str, locator: str) -> Any:
    if not isinstance(mapping, dict):
        return None
    if source_id in mapping:
        return mapping[source_id]
    if locator in mapping:
        return mapping[locator]
    return None


def classify_evidence_regime(
    inventory: dict[str, Any] | None,
    declarations: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify the available study evidence into one of the D03 regimes."""
    decl = declarations if isinstance(declarations, dict) else {}
    files = inventory.get("files", {}) if isinstance(inventory, dict) else {}
    if not isinstance(files, dict):
        files = {}

    excluded_ids = {str(x) for x in (decl.get("excluded_sources") or ())}
    irrelevant_ids = {str(x) for x in (decl.get("irrelevant_sources") or ())}
    excluded_reasons = decl.get("excluded_reasons") if isinstance(decl.get("excluded_reasons"), dict) else {}
    role_overrides = decl.get("role_overrides") if isinstance(decl.get("role_overrides"), dict) else {}
    edition_overrides = decl.get("course_editions") if isinstance(decl.get("course_editions"), dict) else {}
    sitting_groups = decl.get("sitting_groups") if isinstance(decl.get("sitting_groups"), dict) else {}
    declared_no_exams = bool(decl.get("no_previous_exams") or decl.get("has_exams") is False)

    courses: list[dict[str, Any]] = []
    tds: list[dict[str, Any]] = []
    tps: list[dict[str, Any]] = []
    usable_exams: list[dict[str, Any]] = []
    usable_corrections: list[dict[str, Any]] = []
    other_sources: list[dict[str, Any]] = []
    duplicate_sources: list[dict[str, Any]] = []
    unusable_papers: list[dict[str, Any]] = []
    unusable_sources: list[dict[str, Any]] = []

    by_locator: dict[str, dict[str, Any]] = {}
    for locator, raw in sorted(files.items()):
        if not isinstance(locator, str) or not isinstance(raw, dict):
            continue
        source_id = str(raw.get("source_id") or locator)
        role_override = _lookup_override(role_overrides, source_id, locator)
        role = str(role_override or raw.get("role") or "ambiguous")
        edition = _lookup_override(edition_overrides, source_id, locator) or raw.get("edition")
        info = {
            "source_id": source_id,
            "locator": locator,
            "role": role,
            "status": str(raw.get("status") or "indexed"),
            "duplicate_of": raw.get("duplicate_of"),
            "scan_of": raw.get("scan_of"),
            "sitting_id": _lookup_override(sitting_groups, source_id, locator) or raw.get("sitting_id"),
            "edition": str(edition) if edition is not None and str(edition).strip() else None,
            "year": raw.get("year"),
            "marks": raw.get("marks"),
            "raw": raw,
        }
        by_locator[locator] = info

    for locator in sorted(by_locator):
        info = by_locator[locator]
        source_id = info["source_id"]
        role = info["role"]
        status = info["status"]
        keys = _entry_key_set(source_id, locator)
        is_paper = role in {"exam", "correction"}

        # Explicit exclusion or irrelevance
        reason_override = _lookup_override(excluded_reasons, source_id, locator)
        if keys & excluded_ids or info["raw"].get("excluded") is True or status == "excluded":
            record = {
                "source_id": source_id,
                "locator": locator,
                "role": role,
                "category": "excluded",
                "reason": str(reason_override or info["raw"].get("exclusion_reason") or "excluded by syllabus or student declaration"),
            }
            (unusable_papers if is_paper else unusable_sources).append(record)
            continue
        if keys & irrelevant_ids or info["raw"].get("irrelevant") is True:
            record = {
                "source_id": source_id,
                "locator": locator,
                "role": role,
                "category": "irrelevant",
                "reason": str(reason_override or info["raw"].get("exclusion_reason") or "marked irrelevant to current assessment"),
            }
            (unusable_papers if is_paper else unusable_sources).append(record)
            continue

        # Readability / lock checks
        if status in {"unreadable", "locked", "needs inspection"} or info["raw"].get("readable") is False:
            category = "locked" if status == "locked" else "unreadable"
            reason = str(
                reason_override
                or info["raw"].get("unreadable_reason")
                or (f"locked document ({status})" if category == "locked" else f"unreadable source ({status})")
            )
            record = {
                "source_id": source_id,
                "locator": locator,
                "role": role,
                "category": category,
                "reason": reason,
            }
            (unusable_papers if is_paper else unusable_sources).append(record)
            continue

        if info["duplicate_of"]:
            duplicate_sources.append({
                "source_id": source_id,
                "locator": locator,
                "role": role,
                "duplicate_of": info["duplicate_of"],
            })
            continue

        if role == "course":
            courses.append(info)
        elif role == "td":
            tds.append(info)
        elif role == "tp":
            tps.append(info)
        elif role == "exam":
            if declared_no_exams:
                unusable_papers.append({
                    "source_id": source_id,
                    "locator": locator,
                    "role": role,
                    "category": "excluded",
                    "reason": "declared no previous exams",
                })
            else:
                usable_exams.append(info)
        elif role == "correction":
            if declared_no_exams:
                unusable_papers.append({
                    "source_id": source_id,
                    "locator": locator,
                    "role": role,
                    "category": "excluded",
                    "reason": "declared no previous exams",
                })
            else:
                usable_corrections.append(info)
        else:
            other_sources.append(info)

    # Group usable exams (plus byte-duplicates and rescans) into distinct eligible sittings
    sittings_map: dict[str, dict[str, Any]] = {}
    locator_to_sitting: dict[str, str] = {}
    for idx, exam in enumerate(usable_exams, start=1):
        sid = exam["sitting_id"]
        if not sid and exam["scan_of"] and str(exam["scan_of"]) in locator_to_sitting:
            sid = locator_to_sitting[str(exam["scan_of"])]
        if not sid:
            sid = f"SIT-{idx:03d}"
        sid = str(sid)
        locator_to_sitting[exam["locator"]] = sid
        locator_to_sitting[exam["source_id"]] = sid
        if sid not in sittings_map:
            sittings_map[sid] = {
                "sitting_id": sid,
                "canonical_source_id": exam["source_id"],
                "canonical_locator": exam["locator"],
                "member_source_ids": [exam["source_id"]],
                "member_locators": [exam["locator"]],
                "date": exam["year"],
                "marks": exam["marks"],
            }
        else:
            entry = sittings_map[sid]
            entry["member_source_ids"].append(exam["source_id"])
            entry["member_locators"].append(exam["locator"])
            if entry["date"] is None and exam["year"] is not None:
                entry["date"] = exam["year"]
            if entry["marks"] is None and exam["marks"] is not None:
                entry["marks"] = exam["marks"]

    for dup in duplicate_sources:
        target = dup.get("duplicate_of")
        if target in locator_to_sitting:
            entry = sittings_map[locator_to_sitting[target]]
            if dup["source_id"] not in entry["member_source_ids"]:
                entry["member_source_ids"].append(dup["source_id"])
            if dup["locator"] not in entry["member_locators"]:
                entry["member_locators"].append(dup["locator"])

    eligible_sittings = list(sittings_map.values())
    curriculum_mix = _curriculum_mix(len(courses), len(tds), len(tps))
    curriculum_sources = courses + tds + tps
    distinct_editions = sorted({item["edition"] for item in curriculum_sources if item["edition"]})
    has_edition_conflict = bool(
        decl.get("conflicting_editions")
        or decl.get("instructor_change")
        or len(distinct_editions) >= 2
    )

    confirmed_edition = decl.get("confirmed_edition")
    edition_summary: dict[str, Any] = {}
    if has_edition_conflict:
        current_sources: list[str] = []
        legacy_sources: list[str] = []
        transferable_legacy: list[str] = []
        for item in curriculum_sources:
            if confirmed_edition and item["edition"] == str(confirmed_edition):
                current_sources.append(item["source_id"])
            elif item["edition"] is not None:
                legacy_sources.append(item["source_id"])
                if item["raw"].get("transferable_techniques"):
                    transferable_legacy.append(item["source_id"])
            else:
                legacy_sources.append(item["source_id"])
        edition_summary = {
            "confirmed_edition": str(confirmed_edition) if confirmed_edition else None,
            "editions_found": distinct_editions,
            "current_sources": current_sources,
            "legacy_sources": legacy_sources,
            "transferable_legacy_sources": transferable_legacy,
        }

    warnings: list[str] = []
    theory_gaps: list[str] = []
    required_actions: list[str] = []
    label_rules: dict[str, Any] = {
        "original_questions_label": None,
        "inferred_prompts": False,
        "count_correction_as_assessment": False,
        "original_question_known": True,
        "distinguish_written_from_practical": False,
        "claim_full_syllabus": True,
        "no_fabricated_evidence": True,
    }
    scope_status = "confirmed_curriculum"
    generic_schedule_allowed = False
    missing_inputs: list[str] = []

    has_any_usable = bool(curriculum_sources or eligible_sittings or usable_corrections)
    if has_edition_conflict:
        regime = "conflicting_editions"
        is_no_exam = not (eligible_sittings or usable_corrections)
        exam_queue_enabled = not is_no_exam
        allow_recurrence_claim = len(eligible_sittings) >= 2
        absence_kind = "present" if not is_no_exam else ("confirmed_absence" if declared_no_exams else "none_supplied")
        warnings.append("Conflicting course editions or instructor change detected; prefer confirmed current syllabus and separate legacy evidence.")
        required_actions.append("Prefer the current confirmed syllabus and keep legacy evidence separate, including transferable techniques.")
    elif not has_any_usable and not unusable_papers:
        regime = "no_usable_sources"
        is_no_exam = True
        exam_queue_enabled = False
        allow_recurrence_claim = False
        absence_kind = "confirmed_absence" if declared_no_exams else "none_supplied"
        scope_status = "missing_sources"
        label_rules["claim_full_syllabus"] = False
        theory_gaps.append("No usable course, TD, TP, or assessment sources are available.")
        has_subject = bool(decl.get("subject"))
        has_time = bool(decl.get("study_minutes") or decl.get("windows") or decl.get("has_time_budget"))
        has_goals = bool(decl.get("goals") or decl.get("target"))
        if not has_subject:
            missing_inputs.append("subject")
        if not has_time:
            missing_inputs.append("study_time")
        if not has_goals:
            missing_inputs.append("goals")
        generic_schedule_allowed = has_subject and has_time and has_goals
        warnings.append("No usable sources found; do not fabricate evidence, completed coverage, or unnecessary worker calls.")
        required_actions.append(
            "Offer a provisional generic schedule labeled without source evidence."
            if generic_schedule_allowed
            else "Save a precise missing-input status until usable sources or goals/time are supplied."
        )
    elif unusable_papers and not eligible_sittings and not usable_corrections:
        regime = "papers_unusable_or_excluded"
        is_no_exam = True
        exam_queue_enabled = False
        allow_recurrence_claim = False
        absence_kind = "unavailable_evidence"
        warnings.append("Past papers exist but are unreadable, irrelevant, or excluded; unavailable evidence differs from confirmed absence.")
        required_actions.append("Record exact reasons for unusable papers and proceed on the curriculum fallback route without pointless retries.")
        if curriculum_mix == "td_or_tp_only":
            theory_gaps.append("Missing course lectures; only TD/TP sources remain for curriculum fallback.")
            label_rules["claim_full_syllabus"] = False
        elif curriculum_mix is None:
            theory_gaps.append("No usable curriculum or assessment sources remain after excluding/failing papers.")
            label_rules["claim_full_syllabus"] = False
    elif len(eligible_sittings) == 1:
        regime = "single_paper"
        is_no_exam = False
        exam_queue_enabled = True
        allow_recurrence_claim = False
        absence_kind = "present"
        warnings.append("Single observation only — do not describe this paper as recurring.")
        required_actions.append("Report one observation with date and marks; avoid hiding the only teaching example.")
        if curriculum_mix is None:
            scope_status = "authorized_scope" if decl.get("authorized_scope") else "provisional_evidence_map"
            theory_gaps.append("No course files supplied; syllabus scope cannot be confirmed from one paper alone.")
    elif len(eligible_sittings) == 0 and usable_corrections:
        regime = "corrections_only"
        is_no_exam = False
        exam_queue_enabled = True
        allow_recurrence_claim = False
        absence_kind = "present"
        label_rules["inferred_prompts"] = True
        label_rules["count_correction_as_assessment"] = False
        label_rules["original_question_known"] = False
        warnings.append("Corrections only — label inferred prompts and missing statements; do not count a correction as an additional assessment.")
        required_actions.append("Label inferred prompts and missing original statements without inventing assessments.")
        if curriculum_mix is None:
            scope_status = "provisional_evidence_map"
            theory_gaps.append("No course files or original exam statements supplied.")
    elif eligible_sittings and curriculum_mix is None:
        regime = "exams_only"
        is_no_exam = False
        exam_queue_enabled = True
        allow_recurrence_claim = len(eligible_sittings) >= 2
        absence_kind = "present"
        scope_status = "authorized_scope" if decl.get("authorized_scope") else "provisional_evidence_map"
        theory_gaps.append("No course files supplied; distinguish recurring exam questions from confirmed current course requirements.")
        warnings.append("Exams only — no course theory supplied; flag provisional scope and missing course prerequisites.")
        required_actions.append("Use authorized scope or a provisional evidence map and separate recurrence from confirmed syllabus requirements.")
    elif eligible_sittings and curriculum_mix is not None:
        regime = "mixed"
        is_no_exam = False
        exam_queue_enabled = True
        allow_recurrence_claim = len(eligible_sittings) >= 2
        absence_kind = "present"
        required_actions.append("Combine curriculum mapping with reconciled exam evidence.")
    else:
        assert curriculum_mix is not None
        regime = curriculum_mix
        is_no_exam = True
        exam_queue_enabled = False
        allow_recurrence_claim = False
        absence_kind = "confirmed_absence" if declared_no_exams else "none_supplied"
        if regime == "course_td_tp":
            required_actions.append("Skip the exam queue entirely; derive tasks from objectives, TD/TP demands, worked examples, assessment format, and student gaps.")
        elif regime == "course_td":
            label_rules["original_questions_label"] = "generated"
            required_actions.append("Map definitions to TD exercises and variants; build original timed practice labeled as generated.")
        elif regime == "course_tp":
            label_rules["distinguish_written_from_practical"] = True
            required_actions.append("Practise procedure, explanation, and error diagnosis including setup and teardown; distinguish written from practical transfer.")
        elif regime == "course_only":
            label_rules["original_questions_label"] = "generated"
            required_actions.append("Derive recall, application, and transfer questions from named objectives; label original questions and answers as generated.")
        elif regime == "td_or_tp_only":
            label_rules["claim_full_syllabus"] = False
            label_rules["distinguish_written_from_practical"] = len(tps) > 0
            theory_gaps.append("Missing course lectures/theory; prerequisites are inferred provisionally from TD/TP instructions.")
            warnings.append("TD/TP only — missing theory and prerequisites; never claim full syllabus coverage.")
            required_actions.append("Infer provisional objectives from instructions, flag missing theory/prerequisites, and never claim full syllabus coverage.")

    return {
        "regime": regime,
        "is_no_exam": is_no_exam,
        "absence_kind": absence_kind,
        "curriculum_fallback": curriculum_mix,
        "scope_status": scope_status,
        "exam_queue_enabled": exam_queue_enabled,
        "exam_reader_dispatches_allowed": None if exam_queue_enabled else 0,
        "allow_recurrence_claim": allow_recurrence_claim,
        "preserve_only_teaching_example": is_no_exam or regime == "single_paper",
        "no_exam_requests_allowed": False if (declared_no_exams or is_no_exam) else True,
        "generic_schedule_allowed": generic_schedule_allowed,
        "missing_inputs": missing_inputs,
        "counts": {
            "courses": len(courses),
            "tds": len(tds),
            "tps": len(tps),
            "exams": len(usable_exams),
            "corrections": len(usable_corrections),
            "eligible_sittings": len(eligible_sittings),
            "duplicate_files": len(duplicate_sources),
            "unusable_papers": len(unusable_papers),
            "unusable_sources": len(unusable_sources),
            "other": len(other_sources),
        },
        "eligible_sittings": eligible_sittings,
        "duplicate_sources": duplicate_sources,
        "unusable_papers": unusable_papers,
        "unusable_sources": unusable_sources,
        "theory_gaps": theory_gaps,
        "warnings": warnings,
        "label_rules": label_rules,
        "edition_summary": edition_summary,
        "required_actions": required_actions,
    }


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
_TOPIC_ID_RE = re.compile(r"\b(TOP\d+)\b")
_MINUTES_RE = re.compile(r"(\d+)\s*min(?:ute)?s?\b", re.I)
_LO_ID_RE = re.compile(r"^(LO\d+)\s*[:\-]\s*(.+)$", re.I)

_META_SECTION_WORDS = (
    "learning outcome",
    "terminology",
    "glossary",
    "out of scope",
    "excluded",
    "uncertainty",
    "announcement",
    "rubric",
)


def _load_inventory_source_ids(root: Path) -> dict[str, str]:
    inv_path = root / subject_state.STATE_DIR_NAME / "inventory.json"
    if not inv_path.is_file():
        return {}
    try:
        data = json.loads(inv_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return {}
    return {
        rel: str(entry["source_id"])
        for rel, entry in files.items()
        if isinstance(rel, str) and isinstance(entry, dict) and entry.get("source_id")
    }


def _parse_markdown_sections(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    raw_headings: list[tuple[int, int, str]] = []
    in_fence = False
    fence_marker = ""
    for idx, line in enumerate(lines, start=1):
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker[0] * len(marker)
            elif marker[0] == fence_marker[0] and len(marker) >= len(fence_marker):
                in_fence = False
                fence_marker = ""
            continue
        if in_fence:
            continue
        hm = _HEADING_RE.match(line)
        if hm:
            raw_headings.append((idx, len(hm.group(1)), hm.group(2).strip()))

    sections: list[dict[str, Any]] = []
    for pos, (start_line, level, label) in enumerate(raw_headings):
        if level < 2:
            continue
        end_line = raw_headings[pos + 1][0] - 1 if pos + 1 < len(raw_headings) else len(lines)
        body_lines = lines[start_line:end_line]
        sections.append({
            "label": label,
            "level": level,
            "start": start_line,
            "end": end_line,
            "lines": body_lines,
            "span": {"kind": "section", "start": start_line, "end": end_line, "label": label},
        })
    return sections


def _extract_bullets(lines: list[str]) -> list[str]:
    items: list[str] = []
    for line in lines:
        bm = _BULLET_RE.match(line)
        if bm:
            items.append(bm.group(1).strip())
        elif line.strip():
            items.append(line.strip())
    return items


def _resolve_item_locator(item: Any, root: Path) -> tuple[str, Path | None, dict[str, Any] | None]:
    if isinstance(item, dict):
        raw_loc = item.get("locator")
        if raw_loc is not None:
            norm = subject_state.normalize_rel_posix(str(raw_loc))
            file_path = root / norm
            return (norm, file_path if file_path.is_file() else None, item)
        return ("", None, item)
    raw_str = str(item)
    candidate = Path(raw_str)
    if candidate.is_absolute():
        rel = candidate.resolve(strict=False).relative_to(root).as_posix()
        norm = subject_state.normalize_rel_posix(rel)
    else:
        norm = subject_state.normalize_rel_posix(raw_str)
    file_path = root / norm
    if not file_path.is_file():
        raise FileNotFoundError(f"Curriculum source file not found: {norm}")
    return (norm, file_path, None)


def _validate_prerequisites(topics: list[dict[str, Any]]) -> dict[str, Any]:
    topic_ids = {t["topic_id"] for t in topics}
    missing: list[dict[str, str]] = []
    graph: dict[str, list[str]] = {}
    for topic in topics:
        tid = topic["topic_id"]
        prereqs = [str(p) for p in topic.get("prerequisites", [])]
        graph[tid] = prereqs
        for prereq in prereqs:
            if prereq not in topic_ids:
                missing.append({"topic_id": tid, "missing_prerequisite": prereq})
    if missing:
        detail = ", ".join(f"{m['topic_id']} -> {m['missing_prerequisite']}" for m in missing)
        raise ValueError(f"Missing prerequisite topic reference(s): {detail}")

    visiting: set[str] = set()
    visited: set[str] = set()
    cycles: list[list[str]] = []

    def dfs(node: str, stack: list[str]) -> None:
        visiting.add(node)
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt in visiting:
                start = stack.index(nxt)
                cycles.append(stack[start:] + [nxt])
            elif nxt not in visited:
                dfs(nxt, stack)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for tid in sorted(graph):
        if tid not in visited:
            dfs(tid, [])
    if cycles:
        cycle_text = "; ".join(" -> ".join(c) for c in cycles)
        raise ValueError(f"Cyclic prerequisite relationship(s) detected: {cycle_text}")
    return {"valid": True, "cycles": [], "missing": []}


def _parse_minutes(text: str) -> int | None:
    match = _MINUTES_RE.search(text)
    return int(match.group(1)) if match else None


def _build_tp_record(
    *,
    tp_id: str,
    title: str,
    source_id: str,
    locator: str,
    span: dict[str, Any],
    raw: dict[str, Any],
    equipment_available: bool | None,
    study_minutes: int | None,
) -> dict[str, Any]:
    uncertainty = list(raw.get("uncertainty") or [])
    equipment = list(raw.get("equipment") or [])
    if not equipment:
        uncertainty.append(f"{tp_id}: equipment/environment not specified")
    setup = list(raw.get("setup") or [])
    procedure = list(raw.get("procedure") or [])
    expected_artifact = raw.get("expected_artifact") or ""
    if not expected_artifact:
        uncertainty.append(f"{tp_id}: expected artifact not specified")
    success_criteria = list(raw.get("success_criteria") or [])
    if not success_criteria:
        uncertainty.append(f"{tp_id}: observable success criteria not specified")
    failure_modes = list(raw.get("failure_modes") or [])
    raw_subs = list(raw.get("substitutes") or [])
    substitutes: list[dict[str, Any]] = []
    for sub in raw_subs:
        if isinstance(sub, dict):
            substitutes.append(dict(sub))
        else:
            sub_text = str(sub)
            kind = "paper_trace" if "paper" in sub_text.lower() and "trace" in sub_text.lower() else "alternative"
            label = "paper-trace substitute" if kind == "paper_trace" else sub_text
            substitutes.append({
                "kind": kind,
                "label": label,
                "description": sub_text,
                "limitations": "Does not verify runtime execution, tool setup, or hands-on debugging competence."
                if kind == "paper_trace"
                else "Substitute differs from the primary practical environment.",
            })

    cleanup_min = raw.get("cleanup_min")
    if cleanup_min is None:
        uncertainty.append(f"{tp_id}: cleanup time not specified")
    preparation_min = raw.get("preparation_min")

    effective_equip = raw.get("equipment_available") if raw.get("equipment_available") is not None else equipment_available
    active_substitute: dict[str, Any] | None = None
    untested_practical_steps: list[str] = []
    hands_on_verified: bool | None = None

    if effective_equip is False:
        hands_on_verified = False
        chosen = next((s for s in substitutes if s.get("kind") == "paper_trace"), None)
        if chosen is not None:
            active_substitute = {
                **chosen,
                "label": "paper-trace substitute",
                "active": True,
            }
        else:
            active_substitute = {
                "kind": "paper_trace",
                "label": "paper-trace substitute",
                "description": "Manual paper trace of procedure steps without live equipment.",
                "limitations": "Paper-trace substitute cannot verify live environment execution, errors, or tool usage.",
                "active": True,
            }
        if procedure:
            untested_practical_steps = [
                f"Untested practical step (equipment unavailable): {step}" for step in procedure
            ]
        else:
            untested_practical_steps = [
                "Untested practical step (equipment unavailable): hands-on execution not performed"
            ]
        uncertainty.append(
            f"{tp_id}: equipment unavailable; labeled paper-trace substitute and recorded untested practical step(s)"
        )

    overhead_min = int(preparation_min or 0) + int(cleanup_min or 0)
    window_feasible: bool | None = None
    budget_warning: str | None = None
    if study_minutes is not None:
        if study_minutes <= overhead_min or study_minutes < overhead_min + 10:
            window_feasible = False
            budget_warning = (
                f"Study window ({study_minutes} min) is too short for {tp_id} "
                f"(prep {int(preparation_min or 0)} min + cleanup {int(cleanup_min or 0)} min + execution)."
            )
        else:
            window_feasible = True

    return {
        "tp_id": tp_id,
        "title": title,
        "source_id": source_id,
        "locator": locator,
        "span": span,
        "topic_ids": list(raw.get("topic_ids") or []),
        "deliverables": list(raw.get("deliverables") or []),
        "equipment": equipment,
        "equipment_available": effective_equip,
        "preparation_min": preparation_min,
        "setup": setup,
        "procedure": procedure,
        "expected_artifact": expected_artifact,
        "success_criteria": success_criteria,
        "failure_modes": failure_modes,
        "substitutes": substitutes,
        "active_substitute": active_substitute,
        "untested_practical_steps": untested_practical_steps,
        "hands_on_verified": hands_on_verified,
        "cleanup_min": cleanup_min,
        "window_feasible": window_feasible,
        "budget_warning": budget_warning,
        "answered": bool(raw.get("answered", False)),
        "uncertainty": uncertainty,
    }


def _parse_course_markdown(
    text: str,
    *,
    source_id: str,
    locator: str,
    next_topic_num: int,
) -> dict[str, Any]:
    sections = _parse_markdown_sections(text)
    learning_outcomes: list[dict[str, Any]] = []
    terminology: list[dict[str, Any]] = []
    topics: list[dict[str, Any]] = []
    worked_examples: list[dict[str, Any]] = []
    unsolved_examples: list[dict[str, Any]] = []
    required_methods: list[str] = []
    exclusions: list[dict[str, Any]] = []
    announcements: list[dict[str, Any]] = []
    uncertainty: list[str] = []
    rubrics: list[dict[str, Any]] = []

    topic_num = next_topic_num
    ex_worked_num = 1
    ex_unsolved_num = 1
    for sec in sections:
        label = sec["label"]
        label_lc = label.lower()
        bullets = _extract_bullets(sec["lines"])
        span = sec["span"]

        if "learning outcome" in label_lc:
            for item in bullets:
                lm = _LO_ID_RE.match(item)
                lo_id = lm.group(1).upper() if lm else f"LO{len(learning_outcomes) + 1}"
                lo_text = lm.group(2).strip() if lm else item
                learning_outcomes.append({
                    "id": lo_id,
                    "text": lo_text,
                    "source_id": source_id,
                    "locator": locator,
                    "span": span,
                })
        elif "terminology" in label_lc or "glossary" in label_lc:
            for item in bullets:
                if ":" in item:
                    term, definition = item.split(":", 1)
                    terminology.append({
                        "term": term.strip(),
                        "definition": definition.strip(),
                        "source_id": source_id,
                        "locator": locator,
                        "span": span,
                        "convention_note": "instructor terminology",
                    })
        elif "out of scope" in label_lc or "excluded" in label_lc:
            for item in bullets:
                cleaned = re.sub(r"^excluded\s*:\s*", "", item, flags=re.I).strip()
                exclusions.append({
                    "target": cleaned,
                    "reason": "excluded in course source",
                    "source": {"source_id": source_id, "locator": locator, "span": span},
                })
        elif "uncertainty" in label_lc:
            uncertainty.extend(bullets)
        elif "announcement" in label_lc:
            for item in bullets:
                announcements.append({
                    "text": item,
                    "topic_ids": sorted(set(_TOPIC_ID_RE.findall(item))),
                    "emphasis": "high",
                    "source": {"source_id": source_id, "locator": locator, "span": span},
                })
        elif "rubric" in label_lc:
            for item in bullets:
                rubrics.append({
                    "text": item,
                    "source_id": source_id,
                    "locator": locator,
                    "span": span,
                    "supplied": True,
                })
        elif not any(w in label_lc for w in _META_SECTION_WORDS):
            tid = f"TOP{topic_num:02d}"
            topic_num += 1
            emphasized = "emphasized" in label_lc
            clean_title = re.sub(r"\s*\(emphasized\)\s*", "", label, flags=re.I).strip()
            prereqs: list[str] = []
            topic_methods: list[str] = []
            topic_worked: list[dict[str, Any]] = []
            topic_unsolved: list[dict[str, Any]] = []
            emphasis_reasons: list[str] = ["marked emphasized in course heading"] if emphasized else []

            for item in bullets:
                low = item.lower()
                if low.startswith("prerequisites:") or low.startswith("prerequisite:"):
                    val = item.split(":", 1)[1].strip()
                    if val.lower() not in {"none", "n/a", "none."}:
                        prereqs.extend(sorted(set(_TOPIC_ID_RE.findall(val))))
                elif low.startswith("required method:"):
                    method = item.split(":", 1)[1].strip().rstrip(".")
                    if method:
                        topic_methods.append(method)
                        if method not in required_methods:
                            required_methods.append(method)
                elif low.startswith("worked example:"):
                    ex = {
                        "id": f"{source_id}-W{ex_worked_num:02d}",
                        "title": item.split(":", 1)[1].strip(),
                        "kind": "worked",
                        "topic_id": tid,
                        "source_id": source_id,
                        "locator": locator,
                        "span": span,
                    }
                    ex_worked_num += 1
                    topic_worked.append(ex)
                    worked_examples.append(ex)
                elif low.startswith("unsolved example:"):
                    ex = {
                        "id": f"{source_id}-U{ex_unsolved_num:02d}",
                        "title": item.split(":", 1)[1].strip(),
                        "kind": "unsolved",
                        "topic_id": tid,
                        "source_id": source_id,
                        "locator": locator,
                        "span": span,
                    }
                    ex_unsolved_num += 1
                    topic_unsolved.append(ex)
                    unsolved_examples.append(ex)

            topics.append({
                "topic_id": tid,
                "title": clean_title,
                "source_id": source_id,
                "locator": locator,
                "span": span,
                "prerequisites": prereqs,
                "terminology": [],
                "worked_examples": topic_worked,
                "unsolved_examples": topic_unsolved,
                "required_methods": topic_methods,
                "emphasized": emphasized,
                "emphasis_reasons": emphasis_reasons,
                "td_links": [],
                "tp_links": [],
                "excluded": False,
                "exclusion_reason": None,
                "uncertainty": [],
                "edition": None,
            })

    return {
        "learning_outcomes": learning_outcomes,
        "terminology": terminology,
        "topics": topics,
        "worked_examples": worked_examples,
        "unsolved_examples": unsolved_examples,
        "required_methods": required_methods,
        "exclusions": exclusions,
        "announcements": announcements,
        "uncertainty": uncertainty,
        "rubrics": rubrics,
        "next_topic_num": topic_num,
    }


def _parse_td_markdown(
    text: str,
    *,
    source_id: str,
    locator: str,
    next_td_num: int,
) -> dict[str, Any]:
    sections = _parse_markdown_sections(text)
    exercises: list[dict[str, Any]] = []
    rubrics: list[dict[str, Any]] = []
    td_num = next_td_num
    for sec in sections:
        label = sec["label"]
        label_lc = label.lower()
        bullets = _extract_bullets(sec["lines"])
        span = sec["span"]
        if "rubric" in label_lc:
            for item in bullets:
                rubrics.append({
                    "text": item,
                    "source_id": source_id,
                    "locator": locator,
                    "span": span,
                    "supplied": True,
                })
            continue
        topic_ids: list[str] = []
        methods: list[str] = []
        worked = False
        prompt_parts: list[str] = []
        for item in bullets:
            low = item.lower()
            if low.startswith("topic:") or low.startswith("topics:"):
                topic_ids.extend(_TOPIC_ID_RE.findall(item))
            elif low.startswith("method:") or low.startswith("methods:"):
                method = item.split(":", 1)[1].strip().rstrip(".")
                if method:
                    methods.append(method)
            elif low.startswith("worked:"):
                worked = "yes" in low or "true" in low
            else:
                prompt_parts.append(item)
        ex_id = f"TD{td_num:02d}"
        td_num += 1
        exercises.append({
            "exercise_id": ex_id,
            "title": label,
            "prompt": " ".join(prompt_parts),
            "source_id": source_id,
            "locator": locator,
            "span": span,
            "topic_ids": list(dict.fromkeys(topic_ids)),
            "methods": methods,
            "worked": worked,
            "answered": worked,
            "excluded": False,
            "uncertainty": [],
        })
    return {"exercises": exercises, "rubrics": rubrics, "next_td_num": td_num}


def _parse_tp_markdown(
    text: str,
    *,
    source_id: str,
    locator: str,
    tp_id: str,
    equipment_available: bool | None,
    study_minutes: int | None,
) -> dict[str, Any]:
    sections = _parse_markdown_sections(text)
    title_match = re.search(r"^#\s+(.+)$", text, re.M)
    title = title_match.group(1).strip() if title_match else locator
    raw: dict[str, Any] = {
        "topic_ids": [],
        "deliverables": [],
        "equipment": [],
        "setup": [],
        "procedure": [],
        "expected_artifact": "",
        "success_criteria": [],
        "failure_modes": [],
        "substitutes": [],
        "cleanup_min": None,
        "preparation_min": None,
        "uncertainty": [],
    }
    first_span: dict[str, Any] = {"kind": "line", "start": 1, "end": max(1, len(text.splitlines()))}
    for sec in sections:
        label_lc = sec["label"].lower()
        bullets = _extract_bullets(sec["lines"])
        if "overview" in label_lc:
            first_span = sec["span"]
            for item in bullets:
                low = item.lower()
                if low.startswith("topic:") or low.startswith("topics:"):
                    raw["topic_ids"].extend(_TOPIC_ID_RE.findall(item))
                elif low.startswith("deliverable:") or low.startswith("deliverables:"):
                    raw["deliverables"].append(item.split(":", 1)[1].strip().rstrip("."))
                elif low.startswith("preparation time:") or low.startswith("prep time:"):
                    raw["preparation_min"] = _parse_minutes(item)
        elif "equipment" in label_lc or "environment" in label_lc:
            raw["equipment"].extend(bullets)
        elif "setup" in label_lc:
            raw["setup"].extend(bullets)
        elif "procedure" in label_lc or "steps" in label_lc:
            raw["procedure"].extend(bullets)
        elif "expected artifact" in label_lc or "artifact" in label_lc:
            raw["expected_artifact"] = " ".join(bullets)
        elif "success criteria" in label_lc:
            raw["success_criteria"].extend(bullets)
        elif "failure mode" in label_lc:
            raw["failure_modes"].extend(bullets)
        elif "substitute" in label_lc or "alternative" in label_lc:
            raw["substitutes"].extend(bullets)
        elif "cleanup" in label_lc or "teardown" in label_lc:
            for item in bullets:
                mins = _parse_minutes(item)
                if mins is not None and raw["cleanup_min"] is None:
                    raw["cleanup_min"] = mins
    raw["topic_ids"] = list(dict.fromkeys(raw["topic_ids"]))
    return _build_tp_record(
        tp_id=tp_id,
        title=title,
        source_id=source_id,
        locator=locator,
        span=first_span,
        raw=raw,
        equipment_available=equipment_available,
        study_minutes=study_minutes,
    )


def build_course_map(
    root: str | Path,
    courses: list[Any] | tuple[Any, ...] | None = None,
    tds: list[Any] | tuple[Any, ...] | None = None,
    tps: list[Any] | tuple[Any, ...] | None = None,
    exclusions: list[Any] | tuple[Any, ...] | None = None,
    announcements: list[Any] | tuple[Any, ...] | None = None,
    *,
    write: bool = False,
    declarations: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a page/section-addressed course map without executing untrusted source text."""
    canonical_root = subject_state.resolve_subject_root(root)
    decl = declarations if isinstance(declarations, dict) else {}
    inv_ids = _load_inventory_source_ids(canonical_root)
    equipment_available = decl.get("equipment_available")
    study_minutes = decl.get("study_minutes")
    if study_minutes is not None:
        study_minutes = int(study_minutes)

    course_sources: list[dict[str, Any]] = []
    td_sources: list[dict[str, Any]] = []
    tp_sources: list[dict[str, Any]] = []

    learning_outcomes: list[dict[str, Any]] = []
    terminology: list[dict[str, Any]] = []
    topics: list[dict[str, Any]] = []
    worked_examples: list[dict[str, Any]] = []
    unsolved_examples: list[dict[str, Any]] = []
    required_methods: list[str] = []
    td_records: list[dict[str, Any]] = []
    tp_records: list[dict[str, Any]] = []
    exclusion_records: list[dict[str, Any]] = []
    announcement_records: list[dict[str, Any]] = []
    rubrics: list[dict[str, Any]] = []
    uncertainty: list[str] = []
    theory_gaps: list[str] = []

    next_topic_num = 1
    next_td_num = 1
    next_tp_num = 1

    # Courses
    for idx, item in enumerate(courses or (), start=1):
        norm_loc, file_path, structured = _resolve_item_locator(item, canonical_root)
        sid = str((structured or {}).get("source_id") or inv_ids.get(norm_loc) or f"C{idx:03d}")
        edition = (structured or {}).get("edition")
        if structured is not None:
            course_sources.append({
                "source_id": sid,
                "locator": norm_loc,
                "edition": edition,
                "read_status": "structured",
            })
            for raw_topic in structured.get("topics") or ():
                tid = str(raw_topic.get("topic_id") or f"TOP{next_topic_num:02d}")
                next_topic_num += 1
                topics.append({
                    "topic_id": tid,
                    "title": str(raw_topic.get("title") or tid),
                    "source_id": sid,
                    "locator": norm_loc,
                    "span": dict(raw_topic.get("span") or {"kind": "section", "start": 1, "end": 1}),
                    "prerequisites": list(raw_topic.get("prerequisites") or []),
                    "terminology": list(raw_topic.get("terminology") or []),
                    "worked_examples": list(raw_topic.get("worked_examples") or []),
                    "unsolved_examples": list(raw_topic.get("unsolved_examples") or []),
                    "required_methods": list(raw_topic.get("required_methods") or []),
                    "emphasized": bool(raw_topic.get("emphasized", False)),
                    "emphasis_reasons": list(raw_topic.get("emphasis_reasons") or []),
                    "td_links": list(raw_topic.get("td_links") or []),
                    "tp_links": list(raw_topic.get("tp_links") or []),
                    "excluded": bool(raw_topic.get("excluded", False)),
                    "exclusion_reason": raw_topic.get("exclusion_reason"),
                    "uncertainty": list(raw_topic.get("uncertainty") or []),
                    "edition": raw_topic.get("edition") or edition,
                })
                for m in raw_topic.get("required_methods") or ():
                    if m not in required_methods:
                        required_methods.append(m)
            learning_outcomes.extend(list(structured.get("learning_outcomes") or []))
            terminology.extend(list(structured.get("terminology") or []))
            worked_examples.extend(list(structured.get("worked_examples") or []))
            unsolved_examples.extend(list(structured.get("unsolved_examples") or []))
            rubrics.extend(list(structured.get("rubrics") or []))
            uncertainty.extend(list(structured.get("uncertainty") or []))
        else:
            assert file_path is not None
            text = file_path.read_text(encoding="utf-8")
            parsed = _parse_course_markdown(text, source_id=sid, locator=norm_loc, next_topic_num=next_topic_num)
            next_topic_num = parsed["next_topic_num"]
            course_sources.append({
                "source_id": sid,
                "locator": norm_loc,
                "edition": edition,
                "read_status": "parsed",
            })
            learning_outcomes.extend(parsed["learning_outcomes"])
            terminology.extend(parsed["terminology"])
            topics.extend(parsed["topics"])
            worked_examples.extend(parsed["worked_examples"])
            unsolved_examples.extend(parsed["unsolved_examples"])
            for m in parsed["required_methods"]:
                if m not in required_methods:
                    required_methods.append(m)
            exclusion_records.extend(parsed["exclusions"])
            announcement_records.extend(parsed["announcements"])
            uncertainty.extend(parsed["uncertainty"])
            rubrics.extend(parsed["rubrics"])

    # TDs
    for idx, item in enumerate(tds or (), start=1):
        norm_loc, file_path, structured = _resolve_item_locator(item, canonical_root)
        sid = str((structured or {}).get("source_id") or inv_ids.get(norm_loc) or f"D{idx:03d}")
        if structured is not None:
            td_sources.append({"source_id": sid, "locator": norm_loc, "read_status": "structured"})
            for ex in structured.get("exercises") or ():
                ex_id = str(ex.get("exercise_id") or f"TD{next_td_num:02d}")
                next_td_num += 1
                td_records.append({
                    "exercise_id": ex_id,
                    "title": str(ex.get("title") or ex_id),
                    "prompt": str(ex.get("prompt") or ""),
                    "source_id": sid,
                    "locator": norm_loc,
                    "span": dict(ex.get("span") or {"kind": "section", "start": 1, "end": 1}),
                    "topic_ids": list(ex.get("topic_ids") or []),
                    "methods": list(ex.get("methods") or []),
                    "worked": bool(ex.get("worked", False)),
                    "answered": bool(ex.get("answered", ex.get("worked", False))),
                    "excluded": bool(ex.get("excluded", False)),
                    "uncertainty": list(ex.get("uncertainty") or []),
                })
            rubrics.extend(list(structured.get("rubrics") or []))
            uncertainty.extend(list(structured.get("uncertainty") or []))
        else:
            assert file_path is not None
            text = file_path.read_text(encoding="utf-8")
            parsed = _parse_td_markdown(text, source_id=sid, locator=norm_loc, next_td_num=next_td_num)
            next_td_num = parsed["next_td_num"]
            td_sources.append({"source_id": sid, "locator": norm_loc, "read_status": "parsed"})
            td_records.extend(parsed["exercises"])
            rubrics.extend(parsed["rubrics"])

    # TPs
    for idx, item in enumerate(tps or (), start=1):
        norm_loc, file_path, structured = _resolve_item_locator(item, canonical_root)
        sid = str((structured or {}).get("source_id") or inv_ids.get(norm_loc) or f"P{idx:03d}")
        tp_id = f"TP{next_tp_num:02d}"
        next_tp_num += 1
        if structured is not None:
            tp_sources.append({"source_id": sid, "locator": norm_loc, "read_status": "structured"})
            tp_records.append(_build_tp_record(
                tp_id=str(structured.get("tp_id") or tp_id),
                title=str(structured.get("title") or norm_loc or tp_id),
                source_id=sid,
                locator=norm_loc,
                span=dict(structured.get("span") or {"kind": "section", "start": 1, "end": 1}),
                raw=structured,
                equipment_available=equipment_available,
                study_minutes=study_minutes,
            ))
        else:
            assert file_path is not None
            text = file_path.read_text(encoding="utf-8")
            tp_sources.append({"source_id": sid, "locator": norm_loc, "read_status": "parsed"})
            tp_records.append(_parse_tp_markdown(
                text,
                source_id=sid,
                locator=norm_loc,
                tp_id=tp_id,
                equipment_available=equipment_available,
                study_minutes=study_minutes,
            ))

    # Track TD method repetitions and cross-links
    method_counts: dict[str, int] = {}
    for ex in td_records:
        for method in ex.get("methods") or ():
            key = method.lower()
            method_counts[key] = method_counts.get(key, 0) + 1
    for ex in td_records:
        ex["is_repetition"] = any(method_counts.get(m.lower(), 0) >= 2 for m in ex.get("methods") or ())

    # Record explicit exclusions and announcements
    for excl in exclusions or ():
        if isinstance(excl, dict):
            exclusion_records.append({
                "target": str(excl.get("target") or ""),
                "reason": str(excl.get("reason") or "explicit exclusion"),
                "source": excl.get("source") or {"kind": "declaration"},
            })
        else:
            exclusion_records.append({
                "target": str(excl),
                "reason": "explicit exclusion",
                "source": {"kind": "declaration"},
            })

    for ann in announcements or ():
        if isinstance(ann, dict):
            announcement_records.append({
                "text": str(ann.get("text") or ""),
                "topic_ids": list(ann.get("topic_ids") or []),
                "emphasis": str(ann.get("emphasis") or "normal"),
                "source": ann.get("source") or {"kind": "declaration"},
            })
        else:
            announcement_records.append({
                "text": str(ann),
                "topic_ids": sorted(set(_TOPIC_ID_RE.findall(str(ann)))),
                "emphasis": "high",
                "source": {"kind": "declaration"},
            })

    # Flag missing theory when only TD/TP sources exist
    if not course_sources and (td_sources or tp_sources):
        theory_gaps.append(
            "No course lecture files supplied; theory and prerequisites are inferred provisionally from TD/TP instructions."
        )
        uncertainty.append(
            "Provisional objectives only: full syllabus coverage cannot be claimed without course materials."
        )

    # Validate genuine prerequisites before returning
    prereq_validation = _validate_prerequisites(topics)

    # Apply exclusions to topics
    topics_by_id = {t["topic_id"]: t for t in topics}
    for excl in exclusion_records:
        target_lc = excl["target"].lower()
        for topic in topics:
            if target_lc and (target_lc == topic["topic_id"].lower() or target_lc in topic["title"].lower()):
                topic["excluded"] = True
                topic["exclusion_reason"] = excl["reason"]

    # Build TD/TP links
    td_tp_links: list[dict[str, Any]] = []
    for ex in td_records:
        for tid in ex["topic_ids"]:
            if tid in topics_by_id:
                link = {
                    "td_id": ex["exercise_id"],
                    "source_id": ex["source_id"],
                    "locator": ex["locator"],
                    "span": ex["span"],
                    "topic_id": tid,
                    "methods": ex["methods"],
                    "is_repetition": ex["is_repetition"],
                    "kind": "td_link",
                }
                topics_by_id[tid]["td_links"].append(link)
                td_tp_links.append(link)
    for tp in tp_records:
        for tid in tp["topic_ids"]:
            if tid in topics_by_id:
                link = {
                    "tp_id": tp["tp_id"],
                    "source_id": tp["source_id"],
                    "locator": tp["locator"],
                    "span": tp["span"],
                    "topic_id": tid,
                    "deliverables": tp["deliverables"],
                    "kind": "tp_link",
                }
                topics_by_id[tid]["tp_links"].append(link)
                td_tp_links.append(link)
        for u in tp.get("uncertainty") or ():
            if u not in uncertainty:
                uncertainty.append(u)

    # Map learning outcomes to topics by keyword overlap when unassigned
    for lo in learning_outcomes:
        if lo.get("topic_id"):
            continue
        lo_lc = lo.get("text", "").lower()
        for topic in topics:
            title_words = [w for w in re.findall(r"[a-z]{4,}", topic["title"].lower())]
            if title_words and any(w in lo_lc for w in title_words):
                lo["topic_id"] = topic["topic_id"]
                break

    # Attach topic-level announcements emphasis
    for ann in announcement_records:
        for tid in ann.get("topic_ids") or ():
            if tid in topics_by_id:
                topics_by_id[tid]["emphasized"] = True
                topics_by_id[tid]["emphasis_reasons"].append(f"instructor announcement: {ann['text']}")

    # Aggregate unsolved TD exercises into unsolved_examples index
    for ex in td_records:
        if not ex.get("worked"):
            unsolved_examples.append({
                "id": ex["exercise_id"],
                "title": ex["title"],
                "kind": "unsolved",
                "topic_id": ex["topic_ids"][0] if ex["topic_ids"] else None,
                "source_id": ex["source_id"],
                "locator": ex["locator"],
                "span": ex["span"],
            })

    course_map: dict[str, Any] = {
        "schema_version": subject_state.SCHEMA_VERSION,
        "root": canonical_root.as_posix(),
        "sources": {
            "courses": course_sources,
            "tds": td_sources,
            "tps": tp_sources,
        },
        "learning_outcomes": learning_outcomes,
        "topics": topics,
        "terminology": terminology,
        "worked_examples": worked_examples,
        "unsolved_examples": unsolved_examples,
        "required_methods": required_methods,
        "tds": td_records,
        "tps": tp_records,
        "td_tp_links": td_tp_links,
        "exclusions": exclusion_records,
        "announcements": announcement_records,
        "rubrics": rubrics,
        "theory_gaps": theory_gaps,
        "uncertainty": uncertainty,
        "untrusted_content_executed": False,
        "prerequisite_validation": prereq_validation,
    }
    if write:
        state_dir = subject_state.ensure_state_dir(canonical_root)
        subject_state.atomic_write_json(state_dir / COURSE_MAP_FILENAME, course_map)
    return course_map


_HISTORICAL_MEASURE_KEYS: tuple[str, ...] = (
    "exam_frequency",
    "mark_distribution",
    "grade_distribution",
    "historical_rubric",
    "exam_years",
    "instructor_history",
)


def _unavailable_historical_measures() -> dict[str, str]:
    return {key: UNAVAILABLE for key in _HISTORICAL_MEASURE_KEYS}


def _topological_topic_order(topics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {t["topic_id"]: t for t in topics}
    ordered: list[dict[str, Any]] = []
    visited: set[str] = set()

    def visit(tid: str) -> None:
        if tid in visited or tid not in by_id:
            return
        visited.add(tid)
        for prereq in by_id[tid].get("prerequisites") or ():
            visit(str(prereq))
        ordered.append(by_id[tid])

    for topic in topics:
        visit(topic["topic_id"])
    return ordered


def derive_curriculum_priorities(
    course_map: dict[str, Any],
    regime: dict[str, Any] | str,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rank skills strictly from curriculum evidence with historical measures unavailable."""
    prof = profile if isinstance(profile, dict) else {}
    if isinstance(regime, dict):
        regime_name = str(regime.get("regime") or "")
        is_no_exam = bool(regime.get("is_no_exam", True))
    else:
        regime_name = str(regime)
        is_no_exam = regime_name in {
            "course_td_tp",
            "course_td",
            "course_tp",
            "course_only",
            "td_or_tp_only",
            "papers_unusable_or_excluded",
            "no_usable_sources",
        }
    allowed_regimes = set(EVIDENCE_REGIMES) | {"mixed"}
    if regime_name not in allowed_regimes:
        raise ValueError(f"Unknown evidence regime: {regime_name!r}")

    topics = list(course_map.get("topics") or ())
    learning_outcomes = list(course_map.get("learning_outcomes") or ())
    announcements = list(course_map.get("announcements") or ())
    rubrics = list(course_map.get("rubrics") or ())
    tps = list(course_map.get("tps") or ())
    exam_format = str(prof.get("exam_format") or "unknown").lower()
    mastered = {str(x) for x in (prof.get("mastered_topics") or ())}
    weak = {str(x) for x in (prof.get("weak_topics") or ())}

    evidence_used_set: set[str] = set()
    priorities: list[dict[str, Any]] = []
    excluded_or_omitted: list[dict[str, Any]] = []

    dependent_counts: dict[str, int] = {}
    for topic in topics:
        if topic.get("excluded"):
            continue
        for prereq in topic.get("prerequisites") or ():
            pid = str(prereq)
            dependent_counts[pid] = dependent_counts.get(pid, 0) + 1

    for topic in topics:
        tid = str(topic["topic_id"])
        if topic.get("excluded"):
            excluded_or_omitted.append({
                "topic_id": tid,
                "title": topic.get("title", tid),
                "disposition": "excluded",
                "reason": topic.get("exclusion_reason") or "excluded by syllabus",
            })
            continue

        lo_matches = [lo for lo in learning_outcomes if lo.get("topic_id") == tid]
        td_links = list(topic.get("td_links") or ())
        tp_links = list(topic.get("tp_links") or ())
        methods = list(topic.get("required_methods") or ())
        topic_anns = [ann for ann in announcements if tid in (ann.get("topic_ids") or ())]
        emphasized = bool(topic.get("emphasized"))
        td_rep_count = sum(1 for link in td_links if link.get("is_repetition")) or len(td_links)
        tp_deliv_count = sum(len(link.get("deliverables") or ()) or 1 for link in tp_links)
        has_supplied_rubric = bool(rubrics) and bool(td_links or tp_links)
        prereq_leverage = dependent_counts.get(tid, 0)
        is_weak = tid in weak
        is_mastered = tid in mastered

        evidence_links: list[dict[str, Any]] = [
            {
                "evidence_type": "course_section",
                "source_id": topic.get("source_id"),
                "locator": topic.get("locator"),
                "span": topic.get("span"),
            }
        ]
        reasons: list[str] = []
        signal_count = 0

        if lo_matches:
            evidence_used_set.add("learning_outcomes")
            signal_count += 2
            reasons.append(f"{len(lo_matches)} documented learning outcome(s)")
            for lo in lo_matches:
                evidence_links.append({
                    "evidence_type": "learning_outcome",
                    "id": lo.get("id"),
                    "source_id": lo.get("source_id"),
                    "locator": lo.get("locator"),
                    "span": lo.get("span"),
                })
        if emphasized:
            evidence_used_set.add("emphasized_sections")
            signal_count += 2
            reasons.append("emphasized course section")
        if td_links:
            evidence_used_set.add("td_repetitions")
            signal_count += 2 if td_rep_count >= 2 else 1
            reasons.append(f"{len(td_links)} TD exercise link(s) (curriculum evidence only)")
            for link in td_links:
                evidence_links.append({
                    "evidence_type": "td_exercise",
                    "id": link.get("td_id"),
                    "source_id": link.get("source_id"),
                    "locator": link.get("locator"),
                    "span": link.get("span"),
                })
        if tp_links:
            evidence_used_set.add("tp_deliverables")
            signal_count += 2
            bridge_note = " (learning bridge for written format)" if exam_format == "written" else ""
            reasons.append(f"{tp_deliv_count} TP deliverable(s){bridge_note}")
            for link in tp_links:
                evidence_links.append({
                    "evidence_type": "tp_deliverable",
                    "id": link.get("tp_id"),
                    "source_id": link.get("source_id"),
                    "locator": link.get("locator"),
                    "span": link.get("span"),
                })
        if methods:
            evidence_used_set.add("required_procedures")
            signal_count += 1
            reasons.append(f"required method(s): {', '.join(methods)}")
        if has_supplied_rubric:
            evidence_used_set.add("supplied_rubrics")
            signal_count += 1
            reasons.append("supported by supplied rubric note")
            for rub in rubrics:
                evidence_links.append({
                    "evidence_type": "supplied_rubric",
                    "source_id": rub.get("source_id"),
                    "locator": rub.get("locator"),
                    "span": rub.get("span"),
                })
        if topic_anns:
            evidence_used_set.add("announcements")
            signal_count += 2
            reasons.append("explicit instructor announcement")
        if prereq_leverage > 0:
            signal_count += 1
            reasons.append(f"prerequisite for {prereq_leverage} downstream topic(s)")
        if is_weak:
            evidence_used_set.add("student_gaps")
            signal_count += 2
            reasons.append("flagged as weak topic in student profile")
        if is_mastered:
            signal_count = max(0, signal_count - 2)
            reasons.append("reported as mastered in student profile")

        if is_mastered and signal_count <= 2:
            tier = "optional"
        elif signal_count >= 7 or (emphasized and (td_links or tp_links) and (is_weak or topic_anns)):
            tier = "core"
        elif signal_count >= 4 or emphasized or td_links or tp_links:
            tier = "high"
        else:
            tier = "supporting"

        priorities.append({
            "topic_id": tid,
            "title": topic.get("title", tid),
            "tier": tier,
            "signal_count": signal_count,
            "prerequisites": list(topic.get("prerequisites") or ()),
            "required_methods": methods,
            "tier_reason": "; ".join(reasons) if reasons else "mapped course topic without extra emphasis signals",
            "curriculum_evidence": {
                "learning_outcomes": len(lo_matches),
                "emphasized_section": emphasized,
                "td_repetitions": len(td_links),
                "td_repetition_scope": "curriculum_only",
                "tp_deliverables": tp_deliv_count,
                "supplied_rubric": has_supplied_rubric,
                "announcements": len(topic_anns),
                "prerequisite_leverage": prereq_leverage,
                "student_gap": is_weak,
                "mastered": is_mastered,
            },
            "historical_measures": _unavailable_historical_measures(),
            "evidence_links": evidence_links,
            "confidence": "medium" if (lo_matches or td_links or tp_links) else "low",
            "uncertainty": list(topic.get("uncertainty") or ()),
        })

    tier_order = {"core": 0, "high": 1, "supporting": 2, "optional": 3}
    priorities.sort(
        key=lambda item: (
            tier_order.get(item["tier"], 9),
            -item["signal_count"],
            -item["curriculum_evidence"]["prerequisite_leverage"],
            item["topic_id"],
        )
    )
    for rank, item in enumerate(priorities, start=1):
        item["rank"] = rank

    # Practical gates from TPs
    practical_gates: list[dict[str, Any]] = []
    for tp in tps:
        practical_gates.append({
            "tp_id": tp["tp_id"],
            "title": tp.get("title", tp["tp_id"]),
            "topic_ids": list(tp.get("topic_ids") or ()),
            "equipment": list(tp.get("equipment") or ()),
            "equipment_available": tp.get("equipment_available"),
            "preparation_min": tp.get("preparation_min"),
            "setup": list(tp.get("setup") or ()),
            "procedure": list(tp.get("procedure") or ()),
            "expected_artifact": tp.get("expected_artifact", ""),
            "success_criteria": list(tp.get("success_criteria") or ()),
            "failure_modes": list(tp.get("failure_modes") or ()),
            "active_substitute": tp.get("active_substitute"),
            "untested_practical_steps": list(tp.get("untested_practical_steps") or ()),
            "hands_on_verified": tp.get("hands_on_verified"),
            "cleanup_min": tp.get("cleanup_min"),
            "learning_bridge_only": exam_format == "written",
            "window_feasible": tp.get("window_feasible"),
            "budget_warning": tp.get("budget_warning"),
        })

    # Executable prerequisite-respecting practice sequence
    in_scope_topics = [t for t in topics if not t.get("excluded")]
    ordered_topics = _topological_topic_order(in_scope_topics)
    recommended_sequence: list[dict[str, Any]] = []
    seq_idx = 1
    for topic in ordered_topics:
        tid = topic["topic_id"]
        if topic.get("worked_examples"):
            recommended_sequence.append({
                "step": seq_idx,
                "kind": "learn",
                "topic_id": tid,
                "action": f"Study worked example(s) for {topic['title']}.",
                "prerequisites": list(topic.get("prerequisites") or ()),
                "origin": "course_source",
                "synthetic": False,
            })
            seq_idx += 1
        else:
            recommended_sequence.append({
                "step": seq_idx,
                "kind": "learn",
                "topic_id": tid,
                "action": f"Review concept and required method(s) for {topic['title']}.",
                "prerequisites": list(topic.get("prerequisites") or ()),
                "origin": "course_source",
                "synthetic": False,
            })
            seq_idx += 1
        if topic.get("td_links"):
            recommended_sequence.append({
                "step": seq_idx,
                "kind": "practice",
                "topic_id": tid,
                "action": f"Complete guided TD practice for {topic['title']}.",
                "prerequisites": list(topic.get("prerequisites") or ()),
                "origin": "td_source",
                "synthetic": False,
            })
            seq_idx += 1
        if topic.get("tp_links"):
            for link in topic["tp_links"]:
                tp_obj = next((p for p in tps if p["tp_id"] == link.get("tp_id")), None)
                sub_note = " using labeled paper-trace substitute (untested practical step)" if (tp_obj and tp_obj.get("equipment_available") is False) else ""
                recommended_sequence.append({
                    "step": seq_idx,
                    "kind": "practical",
                    "topic_id": tid,
                    "tp_id": link.get("tp_id"),
                    "action": f"Execute {link.get('tp_id')} procedure, mismatch/error test, and explanation{sub_note}.",
                    "prerequisites": list(topic.get("prerequisites") or ()),
                    "origin": "tp_source",
                    "synthetic": False,
                })
                seq_idx += 1

    if ordered_topics:
        recommended_sequence.append({
            "step": seq_idx,
            "kind": "practice",
            "topic_ids": [t["topic_id"] for t in ordered_topics],
            "action": "Attempt an original timed variation synthesizing the mapped objectives.",
            "prerequisites": [t["topic_id"] for t in ordered_topics],
            "origin": "generated",
            "synthetic": True,
        })

    evidence_used = sorted(evidence_used_set)
    if evidence_used:
        evidence_disclosure = (
            f"Priorities were derived strictly from curriculum evidence ({', '.join(evidence_used)}). "
            "Historical exam measures (frequency, marks, grades, rubrics, years, instructors) are unavailable "
            "rather than zero-valued evidence of low priority."
        )
    else:
        evidence_disclosure = (
            "No usable curriculum or exam evidence signals were available; "
            "historical exam measures are unavailable rather than zero-valued evidence of low priority."
        )

    return {
        "schema_version": subject_state.SCHEMA_VERSION,
        "regime": regime_name,
        "is_no_exam": is_no_exam,
        "evidence_used": evidence_used,
        "evidence_disclosure": evidence_disclosure,
        "historical_measures": _unavailable_historical_measures(),
        "priorities": priorities,
        "excluded_or_omitted": excluded_or_omitted,
        "practical_gates": practical_gates,
        "recommended_sequence": recommended_sequence,
        "theory_gaps": list(course_map.get("theory_gaps") or ()),
        "uncertainty": list(course_map.get("uncertainty") or ()),
    }


class NoExamInvariantError(ValueError):
    """Raised when one or more no-exam invariants are violated."""

    def __init__(self, violations: list[dict[str, str]]) -> None:
        self.violations = violations
        summary = "; ".join(f"{v['code']} ({v['location']}): {v['message']}" for v in violations)
        super().__init__(f"No-exam invariant violation(s): {summary}")


_FORBIDDEN_TASK_TYPES = frozenset({
    "exam_read",
    "exam_scan",
    "past_paper_read",
    "exam_reader",
})
_HISTORICAL_SYNTH_KEYS = frozenset({
    "exam_frequency",
    "frequency",
    "mark_distribution",
    "grade_distribution",
    "historical_rubric",
    "exam_years",
    "past_years",
    "instructor_history",
    "past_instructor",
    "past_marks",
    "occurrence_rate",
})

_PLAN_DIV_ZERO_PATTERNS = (
    re.compile(r"\bZeroDivisionError\b"),
    re.compile(r"\b0\s*/\s*0\b"),
    re.compile(r"\b(?:NaN|Infinity|-Infinity)\b"),
)
_PLAN_PAST_PAPER_REQUEST_PATTERNS = (
    re.compile(
        r"\b(?:please|could\s+you|can\s+you|kindly|next[,\s]+)\s*"
        r"(?:upload|send|provide|supply|share|add)\s+"
        r"(?:your\s+|any\s+|some\s+|the\s+|me\s+)?(?:past|previous)\s+"
        r"(?:exams?|papers?|finals?|assessments?)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:upload|send|provide|supply)\s+(?:your\s+|any\s+|the\s+)?(?:past|previous)\s+"
        r"(?:exams?|papers?|finals?|assessments?)\s+(?:later|when|to\s+improve|to\s+refine|next)\b",
        re.I,
    ),
)
_PLAN_ABSENT_READER_PATTERNS = (
    re.compile(
        r"\b(?:waiting\s+on|depends?\s+on|fallback\s+from|requires?|assigned\s+to|retry(?:ing)?)\s+"
        r"(?:an?\s+|the\s+)?(?:exam_reader|exam\s+reader)\b",
        re.I,
    ),
)
_PLAN_FREQ_PATTERNS = (
    re.compile(r"\b\d+\s*(?:of|/)\s*\d+\s+(?:readable\s+|past\s+)?(?:exams?|finals?|resits?|papers?|sittings?)\b", re.I),
    re.compile(r"\b\d+(?:\.\d+)?%\s+of\s+(?:past\s+)?(?:exams?|finals?|resits?|papers?)\b", re.I),
    re.compile(r"\bappears?\s+(?:every\s+year|frequently\s+on\s+(?:past\s+)?exams?|in\s+\d+(?:\.\d+)?%\s+of\s+exams?)\b", re.I),
    re.compile(r"\brecurring\s+(?:exam\s+question|on\s+(?:past\s+)?(?:exams?|finals?|papers?))\b", re.I),
)
_PLAN_YEAR_PATTERN = re.compile(
    r"\b(?:(?:19|20)\d{2}\s+(?:exam|final|resit|midterm|past\s+paper)|"
    r"(?:exam|final|resit|midterm|past\s+paper)\s+(?:from|in)\s+(?:19|20)\d{2})\b",
    re.I,
)
_PLAN_GRADE_DIST_PATTERN = re.compile(
    r"\bgrade\s+distribution\s*[:=]\s*([^\n]+)",
    re.I,
)
_PLAN_HIST_RUBRIC_PATTERN = re.compile(
    r"\bhistorical\s+rubric\s*[:=]\s*([^\n]+)",
    re.I,
)
_PLAN_PAST_INSTRUCTOR_PATTERN = re.compile(
    r"\bpast\s+instructor\s*[:=]\s*([^\n]+)",
    re.I,
)
_NEGATION_RE = re.compile(r"\b(?:no|zero|never|without|unavailable|not)\b", re.I)


def _iter_records(container: Any, keys: tuple[str, ...]) -> list[tuple[str, dict[str, Any]]]:
    records: list[tuple[str, dict[str, Any]]] = []
    if isinstance(container, list):
        for idx, item in enumerate(container):
            if isinstance(item, dict):
                records.append((f"[{idx}]", item))
    elif isinstance(container, dict):
        for key in keys:
            val = container.get(key)
            if isinstance(val, list):
                for idx, item in enumerate(val):
                    if isinstance(item, dict):
                        records.append((f"{key}[{idx}]", item))
            elif isinstance(val, dict):
                for sub_k, sub_v in val.items():
                    if isinstance(sub_v, dict):
                        records.append((f"{key}.{sub_k}", sub_v))
    return records


def _check_historical_value(
    key: str,
    value: Any,
    location: str,
    violations: list[dict[str, str]],
) -> None:
    if value == UNAVAILABLE:
        return
    if isinstance(value, bool):
        violations.append({
            "code": "invented_historical_data",
            "location": location,
            "message": f"Historical field {key!r} must be 'unavailable', not {value!r}",
        })
        return
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            violations.append({
                "code": "division_by_zero",
                "location": location,
                "message": f"Non-finite value {value!r} in {key!r}",
            })
        elif value == 0:
            violations.append({
                "code": "zero_historical_measure",
                "location": location,
                "message": f"Historical measure {key!r} is zero-valued ({value!r}); must be 'unavailable'",
            })
        else:
            violations.append({
                "code": "invented_historical_data",
                "location": location,
                "message": f"Invented historical measure {key!r}={value!r} in no-exam run",
            })
        return
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lower() == UNAVAILABLE:
            return
        if stripped in {"0", "0.0", "0%"}:
            violations.append({
                "code": "zero_historical_measure",
                "location": location,
                "message": f"Historical measure {key!r} is zero-valued ({value!r}); must be 'unavailable'",
            })
            return
        if re.search(r"\b(?:ZeroDivisionError|NaN|Infinity|0\s*/\s*0)\b", stripped):
            violations.append({
                "code": "division_by_zero",
                "location": location,
                "message": f"Division-by-zero artifact in {key!r}: {value!r}",
            })
            return
        violations.append({
            "code": "invented_historical_data",
            "location": location,
            "message": f"Invented historical field {key!r}={value!r}; must be 'unavailable'",
        })
        return
    if value is None:
        violations.append({
            "code": "invented_historical_data",
            "location": location,
            "message": f"Historical field {key!r} is None; must be 'unavailable'",
        })
        return
    violations.append({
        "code": "invented_historical_data",
        "location": location,
        "message": f"Invented historical field {key!r}={value!r}; must be 'unavailable'",
    })


def _walk_synthesis(obj: Any, path: str, violations: list[dict[str, str]]) -> None:
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            violations.append({
                "code": "division_by_zero",
                "location": path,
                "message": f"Non-finite numeric value {obj!r} detected",
            })
        return
    if isinstance(obj, str):
        if re.search(r"\b(?:ZeroDivisionError|0\s*/\s*0)\b", obj):
            violations.append({
                "code": "division_by_zero",
                "location": path,
                "message": f"Division-by-zero artifact detected: {obj!r}",
            })
        return
    if isinstance(obj, list):
        for idx, item in enumerate(obj):
            _walk_synthesis(item, f"{path}[{idx}]", violations)
        return
    if isinstance(obj, dict):
        for key, value in obj.items():
            sub_path = f"{path}.{key}"
            if key == "historical_measures" and isinstance(value, dict):
                for h_key, h_val in value.items():
                    _check_historical_value(h_key, h_val, f"{sub_path}.{h_key}", violations)
                continue
            if key in _HISTORICAL_SYNTH_KEYS:
                _check_historical_value(key, value, sub_path, violations)
                continue
            if key in {"dispatched_roles", "referenced_roles"} and isinstance(value, list):
                for role in value:
                    role_str = str(role)
                    if role_str in RETIRED_WORKER_ROLES:
                        violations.append({
                            "code": "retired_worker_role",
                            "location": sub_path,
                            "message": f"Retired worker role {role!r} is forbidden",
                        })
                    elif role_str in NO_EXAM_FORBIDDEN_ROLES:
                        violations.append({
                            "code": "exam_reader_dispatch",
                            "location": sub_path,
                            "message": f"Forbidden role {role!r} present in no-exam synthesis",
                        })
                continue
            _walk_synthesis(value, sub_path, violations)


def _check_value_not_unavailable(raw_val: str) -> bool:
    cleaned = raw_val.strip().rstrip(".").lower()
    return cleaned not in {"unavailable", "none", "unknown", "n/a", "not available"}


def _record_targets_exam_source(rec: dict[str, Any]) -> bool:
    source_role = str(rec.get("source_role") or rec.get("role_source") or "").strip().casefold()
    if source_role in _EXAM_SOURCE_ROLES:
        return True
    items = rec.get("items")
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict) and str(it.get("role") or "").strip().casefold() in _EXAM_SOURCE_ROLES:
                return True
    return False


def validate_no_exam_invariants(
    state: dict[str, Any] | None = None,
    queue_state: dict[str, Any] | None = None,
    timers: Any = None,
    synthesis: dict[str, Any] | None = None,
    plan_text: str = "",
    *,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Enforce D03 no-exam invariants mechanically and semantically."""
    violations: list[dict[str, str]] = []

    # 1. Zero exam-reader dispatches, zero retired roles & zero absent exam-reader references in state/queue
    state_records = _iter_records(state, ("dispatches", "attempts", "active"))
    for loc, rec in state_records:
        role = str(rec.get("role") or rec.get("worker_role") or "")
        kind = str(rec.get("kind") or rec.get("task_type") or rec.get("content_type") or "")
        if role in RETIRED_WORKER_ROLES:
            violations.append({
                "code": "retired_worker_role",
                "location": f"state.{loc}",
                "message": f"Retired worker role {role!r} cannot be dispatched",
            })
        elif role in NO_EXAM_FORBIDDEN_ROLES or kind in _FORBIDDEN_TASK_TYPES or (
            role == "difficult_scan" and _record_targets_exam_source(rec)
        ):
            violations.append({
                "code": "exam_reader_dispatch",
                "location": f"state.{loc}",
                "message": f"Exam reader dispatch forbidden in no-exam run (role={role!r}, kind={kind!r})",
            })
        dep_role = str(rec.get("depends_on_role") or rec.get("fallback_from") or rec.get("reference_role") or "")
        if dep_role in NO_EXAM_FORBIDDEN_ROLES:
            violations.append({
                "code": "absent_exam_reader_reference",
                "location": f"state.{loc}",
                "message": f"Reference to absent exam reader role {dep_role!r}",
            })
    if isinstance(state, dict):
        for att_id in state.get("attempt_ids") or ():
            att_s = str(att_id).lower()
            if "exam_reader" in att_s:
                violations.append({
                    "code": "exam_reader_dispatch",
                    "location": "state.attempt_ids",
                    "message": f"Exam reader attempt ID forbidden in no-exam run: {att_id!r}",
                })

    queue_records = _iter_records(queue_state, ("batches", "attempts", "dispatches", "queue", "history", "active"))
    for loc, rec in queue_records:
        role = str(rec.get("role") or rec.get("worker_role") or "")
        kind = str(rec.get("kind") or rec.get("task_type") or rec.get("content_type") or "")
        if role in RETIRED_WORKER_ROLES:
            violations.append({
                "code": "retired_worker_role",
                "location": f"queue.{loc}",
                "message": f"Retired worker role {role!r} cannot be queued or dispatched",
            })
        elif role in NO_EXAM_FORBIDDEN_ROLES or kind in _FORBIDDEN_TASK_TYPES or (
            role == "difficult_scan" and _record_targets_exam_source(rec)
        ):
            violations.append({
                "code": "exam_reader_dispatch",
                "location": f"queue.{loc}",
                "message": f"Exam reader batch/attempt forbidden in no-exam run (role={role!r}, kind={kind!r})",
            })
        for ref_key in ("depends_on_role", "fallback_from", "reference_role"):
            val = str(rec.get(ref_key) or "")
            if val in NO_EXAM_FORBIDDEN_ROLES:
                violations.append({
                    "code": "absent_exam_reader_reference",
                    "location": f"queue.{loc}.{ref_key}",
                    "message": f"Batch references absent exam reader role {val!r}",
                })
        for ref_role in rec.get("references_roles") or ():
            if str(ref_role) in NO_EXAM_FORBIDDEN_ROLES:
                violations.append({
                    "code": "absent_exam_reader_reference",
                    "location": f"queue.{loc}.references_roles",
                    "message": f"Batch references absent exam reader role {ref_role!r}",
                })

    if isinstance(queue_state, dict):
        eff_cap = queue_state.get("effective_cap")
        peak = queue_state.get("peak_concurrency")
        if eff_cap is not None and peak is not None:
            cap_limit = min(MAX_GLOBAL_WORKERS, int(eff_cap))
            if int(peak) > cap_limit:
                violations.append({
                    "code": "worker_cap_exceeded",
                    "location": "queue.peak_concurrency",
                    "message": f"Peak concurrency {peak} exceeds effective cap {cap_limit}",
                })
        retry_limit = queue_state.get("retry_limit")
        if retry_limit is not None:
            for loc, rec in queue_records:
                retries = rec.get("retries")
                if retries is not None and int(retries) > int(retry_limit):
                    violations.append({
                        "code": "retry_limit_exceeded",
                        "location": f"queue.{loc}.retries",
                        "message": f"Batch retries {retries} exceed configured limit {retry_limit}",
                    })

    # 2. Zero exam-reader timers
    timer_records = _iter_records(timers, ("timers", "active")) if isinstance(timers, dict) else _iter_records(timers, ())
    if isinstance(timers, dict) and not timer_records:
        for t_id, t_val in timers.items():
            if isinstance(t_val, dict):
                timer_records.append((str(t_id), t_val))
    for loc, rec in timer_records:
        role = str(rec.get("role") or rec.get("worker_role") or "")
        kind = str(rec.get("kind") or rec.get("batch_type") or "")
        label = str(rec.get("timer_id") or rec.get("label") or loc).lower()
        if role in RETIRED_WORKER_ROLES or "solution_specialist" in label:
            violations.append({
                "code": "retired_worker_role",
                "location": f"timers.{loc}",
                "message": f"Retired worker role timer forbidden (role={role!r}, timer={label!r})",
            })
        elif (
            role in NO_EXAM_FORBIDDEN_ROLES
            or kind in _FORBIDDEN_TASK_TYPES
            or "exam_reader" in label
            or "exam_read" in label
            or (role == "difficult_scan" and _record_targets_exam_source(rec))
        ):
            violations.append({
                "code": "exam_reader_timer",
                "location": f"timers.{loc}",
                "message": f"Exam reader timer forbidden in no-exam run (role={role!r}, timer={label!r})",
            })

    # 3. Synthesis checks (unavailable historical measures, no invented stats, no div-by-zero)
    if synthesis is not None:
        _walk_synthesis(synthesis, "synthesis", violations)

    # 4. Plan text checks (avoiding false positives on negated disclosures)
    if isinstance(plan_text, str) and plan_text:
        for lineno, line in enumerate(plan_text.splitlines(), start=1):
            loc = f"plan_text:{lineno}"
            for pat in _PLAN_DIV_ZERO_PATTERNS:
                if pat.search(line):
                    violations.append({
                        "code": "division_by_zero",
                        "location": loc,
                        "message": f"Division-by-zero artifact in plan text: {line.strip()[:120]}",
                    })
                    break
            for pat in _PLAN_PAST_PAPER_REQUEST_PATTERNS:
                match = pat.search(line)
                if match:
                    prefix = line[max(0, match.start() - 32):match.start()].lower()
                    if not re.search(r"\b(?:never|do\s+not|don't)\s+(?:ask\b|request\b|prompt\b)", prefix):
                        violations.append({
                            "code": "past_paper_request",
                            "location": loc,
                            "message": f"Follow-up request for past papers forbidden in no-exam run: {line.strip()[:120]}",
                        })
                        break
            for pat in _PLAN_ABSENT_READER_PATTERNS:
                if pat.search(line):
                    violations.append({
                        "code": "absent_exam_reader_reference",
                        "location": loc,
                        "message": f"Plan references absent exam reader: {line.strip()[:120]}",
                    })
                    break
            for pat in _PLAN_FREQ_PATTERNS:
                if pat.search(line) and not _NEGATION_RE.search(line):
                    violations.append({
                        "code": "invented_historical_data",
                        "location": loc,
                        "message": f"Invented historical frequency claim in no-exam plan: {line.strip()[:120]}",
                    })
                    break
            if _PLAN_YEAR_PATTERN.search(line) and not _NEGATION_RE.search(line):
                violations.append({
                    "code": "invented_historical_data",
                    "location": loc,
                    "message": f"Invented exam year in no-exam plan: {line.strip()[:120]}",
                })
            gd_match = _PLAN_GRADE_DIST_PATTERN.search(line)
            if gd_match and _check_value_not_unavailable(gd_match.group(1)):
                violations.append({
                    "code": "invented_historical_data",
                    "location": loc,
                    "message": f"Invented grade distribution in no-exam plan: {line.strip()[:120]}",
                })
            hr_match = _PLAN_HIST_RUBRIC_PATTERN.search(line)
            if hr_match and _check_value_not_unavailable(hr_match.group(1)):
                violations.append({
                    "code": "invented_historical_data",
                    "location": loc,
                    "message": f"Invented historical rubric in no-exam plan: {line.strip()[:120]}",
                })
            pi_match = _PLAN_PAST_INSTRUCTOR_PATTERN.search(line)
            if pi_match and _check_value_not_unavailable(pi_match.group(1)):
                violations.append({
                    "code": "invented_historical_data",
                    "location": loc,
                    "message": f"Invented past instructor in no-exam plan: {line.strip()[:120]}",
                })

    codes = {v["code"] for v in violations}
    result = {
        "ok": not violations,
        "violations": violations,
        "checks": {
            "zero_exam_reader_dispatches": "exam_reader_dispatch" not in codes,
            "zero_exam_reader_timers": "exam_reader_timer" not in codes,
            "no_retired_worker_roles": "retired_worker_role" not in codes,
            "no_absent_exam_reader_references": "absent_exam_reader_reference" not in codes,
            "no_invented_historical_data": "invented_historical_data" not in codes,
            "no_zero_historical_measures": "zero_historical_measure" not in codes,
            "no_division_by_zero": "division_by_zero" not in codes,
            "no_past_paper_requests": "past_paper_request" not in codes,
            "worker_and_retry_limits_respected": (
                "worker_cap_exceeded" not in codes and "retry_limit_exceeded" not in codes
            ),
        },
    }
    if raise_on_error and violations:
        raise NoExamInvariantError(violations)
    return result


def _load_accepted_material_chunks(
    root: Path,
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Load only accepted immutable material chunks recorded in checkpoints.json."""
    ledger = checkpoints.load_ledger(root)
    chunks: list[dict[str, Any]] = []
    attempt_ids: list[str] = []
    ledger_gaps: list[dict[str, Any]] = []
    for aid in sorted((ledger.get("attempts") or {}).keys()):
        att = ledger["attempts"][aid]
        if not isinstance(att, dict):
            continue
        role = str(att.get("role") or "")
        accepted_map = att.get("accepted_chunks") or {}
        if role == "exam_reader":
            continue
        if role == "difficult_scan" and _record_targets_exam_source(att):
            continue
        loaded_material_chunks: list[dict[str, Any]] = []
        loaded_exam_only_chunk = False
        if accepted_map:
            cdir = checkpoints.chunk_dir(root, aid)
            for cid in sorted(accepted_map.keys()):
                meta = accepted_map[cid]
                fname = str(meta.get("file") or f"{cid}.json")
                fpath = cdir / fname
                if not fpath.is_file():
                    continue
                payload = json.loads(fpath.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    continue
                has_material = role in {"course_reader", "td_tp_reader"} or any(
                    payload.get(k) for k in ("topics", "exercises", "tps", "learning_outcomes", "terminology")
                )
                if has_material:
                    loaded_material_chunks.append(payload)
                elif role == "difficult_scan":
                    loaded_exam_only_chunk = True
        if role == "difficult_scan" and loaded_exam_only_chunk and not loaded_material_chunks:
            continue
        for g in att.get("gaps") or ():
            entry = copy.deepcopy(g) if isinstance(g, dict) else {"reason": str(g)}
            entry.setdefault("attempt_id", aid)
            ledger_gaps.append(entry)
        if loaded_material_chunks:
            chunks.extend(loaded_material_chunks)
            attempt_ids.append(aid)
    return (chunks, attempt_ids, ledger_gaps)


def _material_reference(raw: dict[str, Any]) -> dict[str, Any]:
    """Carry worker locators through reconciliation into study tasks."""
    fields = {key: copy.deepcopy(raw[key]) for key in ("pages", "exercise", "subpart") if raw.get(key)}
    span = raw.get("span")
    if "pages" not in fields and isinstance(span, dict) and span.get("kind") == "page":
        start, end = span.get("start"), span.get("end")
        if type(start) is int and type(end) is int and 1 <= start <= end:
            fields["pages"] = [start, end]
    return fields


def _check_locator_and_span(
    *,
    item_id: str,
    item_kind: str,
    locator: str,
    span: Any,
    chunk_ref: str,
    inv_files: dict[str, Any],
    missing_references: list[dict[str, Any]],
    uncertainty: list[str],
) -> None:
    if not locator:
        missing_references.append({
            "kind": "missing_source_locator",
            "item_kind": item_kind,
            "item_id": item_id,
            "chunk_ref": chunk_ref,
        })
        uncertainty.append(f"{item_kind} {item_id} ({chunk_ref}) is missing a source locator")
    elif inv_files and locator not in inv_files:
        missing_references.append({
            "kind": "source_not_in_inventory",
            "item_kind": item_kind,
            "item_id": item_id,
            "locator": locator,
            "chunk_ref": chunk_ref,
        })
        uncertainty.append(f"{item_kind} {item_id} ({chunk_ref}) references source not in inventory: {locator}")
    if not span:
        missing_references.append({
            "kind": "missing_span",
            "item_kind": item_kind,
            "item_id": item_id,
            "locator": locator or None,
            "chunk_ref": chunk_ref,
        })
        uncertainty.append(f"{item_kind} {item_id} ({chunk_ref}) is missing a page/section span")


def _validate_prerequisites_nonfatal(topics: list[dict[str, Any]]) -> dict[str, Any]:
    topic_ids = {str(t["topic_id"]) for t in topics if t.get("topic_id")}
    missing: list[dict[str, str]] = []
    graph: dict[str, list[str]] = {}
    for topic in topics:
        tid = str(topic["topic_id"])
        prereqs = [str(p) for p in (topic.get("prerequisites") or ())]
        graph[tid] = prereqs
        for prereq in prereqs:
            if prereq not in topic_ids:
                missing.append({"topic_id": tid, "missing_prerequisite": prereq})

    visiting: set[str] = set()
    visited: set[str] = set()
    cycles: list[list[str]] = []

    def dfs(node: str, stack: list[str]) -> None:
        visiting.add(node)
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt in visiting:
                start = stack.index(nxt)
                cycles.append(stack[start:] + [nxt])
            elif nxt in graph and nxt not in visited:
                dfs(nxt, stack)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for tid in sorted(graph):
        if tid not in visited:
            dfs(tid, [])
    return {"valid": not missing and not cycles, "missing": missing, "cycles": cycles}


def _dedupe_append(target: list[str], value: str) -> None:
    if value and value not in target:
        target.append(value)


def _merge_passage(passages: list[dict[str, Any]], incoming: dict[str, Any]) -> None:
    """A later chunk can add rationale to an already identified reading."""
    rationale = ("without_it", "justification", "needed_by_task_ids")

    def identity(passage: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in passage.items() if k not in rationale}

    key = identity(incoming)
    for passage in passages:
        if identity(passage) == key:
            for field in rationale:
                if incoming.get(field) and not passage.get(field):
                    passage[field] = incoming[field]
            return
    passages.append(incoming)


def _merge_reading_evidence(topic: dict[str, Any], raw: dict[str, Any], locator: str, source_id: str) -> None:
    """Keep passage-specific evidence attached to its source across overlapping chunks."""
    for key in ("without_it", "justification", "needed_by_task_ids", "passage_title", "section_heading"):
        if raw.get(key):
            topic.setdefault(key, copy.deepcopy(raw[key]))
    for key in ("passages", "missing_foundations", "bridging_exercises"):
        items = raw.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            entry = copy.deepcopy(item)
            if key == "passages":
                if not isinstance(entry, dict):
                    continue
                if "locator" not in entry and "source_locator" not in entry:
                    entry["locator"] = locator
                if (entry.get("locator") or entry.get("source_locator")) == locator:
                    entry.setdefault("source_id", source_id)
                entry.update(_material_reference(entry))
                _merge_passage(topic.setdefault(key, []), entry)
                continue
            bucket = topic.setdefault(key, [])
            if entry not in bucket:
                bucket.append(entry)


def reconcile_material_findings(
    root: str | Path,
    *,
    material_chunks: list[dict[str, Any]] | None = None,
    exam_evidence: dict[str, Any] | None = None,
    inventory: dict[str, Any] | None = None,
    exclusions: list[Any] | tuple[Any, ...] | None = None,
    announcements: list[Any] | tuple[Any, ...] | None = None,
    declarations: dict[str, Any] | None = None,
    owner_role: str = "parent",
    write: bool = False,
) -> dict[str, Any]:
    """Reconcile accepted immutable course/TD/TP worker chunks with optional exam evidence.

    Parent-only writer. Never mutates worker chunk files. Flags missing prerequisites,
    missing source references, conflicting topic definitions, unreadable gaps, and
    unmatched exam questions without computing exam recurrence ratios.
    """
    checkpoints.require_parent_writer(owner_role, "reconciled course map")
    canonical_root = subject_state.resolve_subject_root(root)
    decl = declarations if isinstance(declarations, dict) else {}
    equipment_available = decl.get("equipment_available")
    study_minutes = int(decl["study_minutes"]) if decl.get("study_minutes") is not None else None

    if isinstance(inventory, dict) and isinstance(inventory.get("files"), dict):
        inv_files = dict(inventory["files"])
    else:
        inv_path = canonical_root / subject_state.STATE_DIR_NAME / "inventory.json"
        inv_loaded = _load_json_file(inv_path) if inv_path.is_file() else {}
        inv_files = dict(inv_loaded.get("files") or {}) if isinstance(inv_loaded, dict) else {}
    inv_ids = {
        rel: str(entry["source_id"])
        for rel, entry in inv_files.items()
        if isinstance(rel, str) and isinstance(entry, dict) and entry.get("source_id")
    }

    if material_chunks is None:
        raw_chunks, reconciled_attempts, gaps = _load_accepted_material_chunks(canonical_root)
    else:
        raw_chunks = [copy.deepcopy(c) for c in material_chunks]
        reconciled_attempts = sorted({
            str(c.get("attempt_id")) for c in raw_chunks if isinstance(c, dict) and c.get("attempt_id")
        })
        gaps = []

    topics_by_id: dict[str, dict[str, Any]] = {}
    tds_by_id: dict[str, dict[str, Any]] = {}
    tps_by_id: dict[str, dict[str, Any]] = {}
    learning_outcomes: list[dict[str, Any]] = []
    terminology: list[dict[str, Any]] = []
    worked_examples: list[dict[str, Any]] = []
    unsolved_examples: list[dict[str, Any]] = []
    required_methods: list[str] = []
    exclusion_records: list[dict[str, Any]] = []
    announcement_records: list[dict[str, Any]] = []
    rubrics: list[dict[str, Any]] = []
    uncertainty: list[str] = []
    theory_gaps: list[str] = []
    missing_references: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    course_sources: dict[str, dict[str, Any]] = {}
    td_sources: dict[str, dict[str, Any]] = {}
    tp_sources: dict[str, dict[str, Any]] = {}

    for chunk in raw_chunks:
        aid = str(chunk.get("attempt_id") or "direct")
        cid = str(chunk.get("chunk_id") or "chunk")
        chunk_ref = f"{aid}:{cid}"

        for sp in chunk.get("spans") or ():
            if not isinstance(sp, dict):
                continue
            disp = str(sp.get("disposition") or "").strip().casefold()
            if disp in {"unreadable", "gap"}:
                gap_entry = {
                    "source": sp.get("source") or sp.get("locator"),
                    "pages": copy.deepcopy(sp.get("pages")),
                    "disposition": disp,
                    "reason": str(sp.get("reason") or f"{disp} span"),
                    "chunk_ref": chunk_ref,
                }
                gaps.append(gap_entry)
                _dedupe_append(uncertainty, f"{chunk_ref}: {gap_entry['reason']} ({gap_entry['source']})")

        for u_note in chunk.get("uncertainty") or ():
            _dedupe_append(uncertainty, str(u_note))
        for m_ref in chunk.get("missing_references") or ():
            entry = copy.deepcopy(m_ref) if isinstance(m_ref, dict) else {"detail": str(m_ref)}
            entry.setdefault("kind", "worker_flagged_missing_reference")
            entry.setdefault("chunk_ref", chunk_ref)
            missing_references.append(entry)

        for raw_topic in chunk.get("topics") or ():
            if not isinstance(raw_topic, dict):
                continue
            tid = str(raw_topic.get("topic_id") or "").strip()
            if not tid:
                continue
            locator = str(raw_topic.get("locator") or raw_topic.get("source_locator") or "").strip()
            if locator:
                locator = subject_state.normalize_rel_posix(locator)
            span = copy.deepcopy(raw_topic.get("span")) if raw_topic.get("span") else None
            _check_locator_and_span(
                item_id=tid,
                item_kind="topic",
                locator=locator,
                span=span,
                chunk_ref=chunk_ref,
                inv_files=inv_files,
                missing_references=missing_references,
                uncertainty=uncertainty,
            )
            sid = str(raw_topic.get("source_id") or inv_ids.get(locator) or locator or tid)
            if locator:
                course_sources.setdefault(locator, {"source_id": sid, "locator": locator, "read_status": "worker_reconciled"})
            title = str(raw_topic.get("title") or tid).strip()
            prereqs = sorted({str(p) for p in (raw_topic.get("prerequisites") or ()) if str(p).strip()})
            methods = [str(m) for m in (raw_topic.get("required_methods") or ()) if str(m).strip()]
            topic_unc = [str(u) for u in (raw_topic.get("uncertainty") or ()) if str(u).strip()]
            for u in topic_unc:
                _dedupe_append(uncertainty, u)
            for m in methods:
                _dedupe_append(required_methods, m)

            if tid not in topics_by_id:
                topics_by_id[tid] = {
                    **_material_reference(raw_topic),
                    "topic_id": tid,
                    "title": title,
                    "source_id": sid,
                    "locator": locator,
                    "span": span,
                    "prerequisites": prereqs,
                    "terminology": list(raw_topic.get("terminology") or ()),
                    "worked_examples": copy.deepcopy(raw_topic.get("worked_examples") or []),
                    "unsolved_examples": copy.deepcopy(raw_topic.get("unsolved_examples") or []),
                    "required_methods": list(dict.fromkeys(methods)),
                    "emphasized": bool(raw_topic.get("emphasized", False)),
                    "emphasis_reasons": list(raw_topic.get("emphasis_reasons") or ()),
                    "td_links": [],
                    "tp_links": [],
                    "excluded": bool(raw_topic.get("excluded", False)),
                    "exclusion_reason": raw_topic.get("exclusion_reason"),
                    "uncertainty": list(dict.fromkeys(topic_unc)),
                    "edition": raw_topic.get("edition"),
                    "source_chunks": [chunk_ref],
                }
            else:
                existing = topics_by_id[tid]
                _dedupe_append(existing["source_chunks"], chunk_ref)
                if title != existing["title"] or sorted(prereqs) != sorted(existing["prerequisites"]):
                    conflicts.append({
                        "kind": "conflicting_topic_definition",
                        "topic_id": tid,
                        "existing": {"title": existing["title"], "prerequisites": list(existing["prerequisites"])},
                        "incoming": {"title": title, "prerequisites": list(prereqs), "chunk_ref": chunk_ref},
                    })
                    _dedupe_append(
                        uncertainty,
                        f"Conflicting definition for {tid} between {existing['source_chunks'][0]} and {chunk_ref}",
                    )
                for p in prereqs:
                    _dedupe_append(existing["prerequisites"], p)
                for m in methods:
                    _dedupe_append(existing["required_methods"], m)
                for u in topic_unc:
                    _dedupe_append(existing["uncertainty"], u)
                if raw_topic.get("emphasized"):
                    existing["emphasized"] = True
                if raw_topic.get("excluded"):
                    existing["excluded"] = True
                    existing["exclusion_reason"] = existing["exclusion_reason"] or raw_topic.get("exclusion_reason")
            _merge_reading_evidence(topics_by_id[tid], raw_topic, locator, sid)

        for raw_ex in chunk.get("exercises") or ():
            if not isinstance(raw_ex, dict):
                continue
            ex_id = str(raw_ex.get("exercise_id") or "").strip()
            if not ex_id:
                continue
            locator = str(raw_ex.get("locator") or raw_ex.get("source_locator") or "").strip()
            if locator:
                locator = subject_state.normalize_rel_posix(locator)
            span = copy.deepcopy(raw_ex.get("span")) if raw_ex.get("span") else None
            _check_locator_and_span(
                item_id=ex_id,
                item_kind="td_exercise",
                locator=locator,
                span=span,
                chunk_ref=chunk_ref,
                inv_files=inv_files,
                missing_references=missing_references,
                uncertainty=uncertainty,
            )
            sid = str(raw_ex.get("source_id") or inv_ids.get(locator) or locator or ex_id)
            if locator:
                td_sources.setdefault(locator, {"source_id": sid, "locator": locator, "read_status": "worker_reconciled"})
            ex_unc = [str(u) for u in (raw_ex.get("uncertainty") or ()) if str(u).strip()]
            for u in ex_unc:
                _dedupe_append(uncertainty, u)
            rec = {
                **_material_reference(raw_ex),
                "exercise_id": ex_id,
                "title": str(raw_ex.get("title") or ex_id),
                "prompt": str(raw_ex.get("prompt") or ""),
                "source_id": sid,
                "locator": locator,
                "span": span,
                "topic_ids": list(dict.fromkeys(str(t) for t in (raw_ex.get("topic_ids") or ()) if str(t).strip())),
                "methods": list(dict.fromkeys(str(m) for m in (raw_ex.get("methods") or ()) if str(m).strip())),
                "worked": bool(raw_ex.get("worked", False)),
                "answered": bool(raw_ex.get("answered", raw_ex.get("worked", False))),
                "excluded": bool(raw_ex.get("excluded", False)),
                "uncertainty": ex_unc,
                "source_chunks": [chunk_ref],
            }
            if ex_id not in tds_by_id:
                tds_by_id[ex_id] = rec
            else:
                _dedupe_append(tds_by_id[ex_id]["source_chunks"], chunk_ref)

        for raw_tp in chunk.get("tps") or ():
            if not isinstance(raw_tp, dict):
                continue
            tp_id = str(raw_tp.get("tp_id") or "").strip()
            if not tp_id:
                continue
            locator = str(raw_tp.get("locator") or raw_tp.get("source_locator") or "").strip()
            if locator:
                locator = subject_state.normalize_rel_posix(locator)
            span = copy.deepcopy(raw_tp.get("span")) if raw_tp.get("span") else None
            _check_locator_and_span(
                item_id=tp_id,
                item_kind="tp",
                locator=locator,
                span=span,
                chunk_ref=chunk_ref,
                inv_files=inv_files,
                missing_references=missing_references,
                uncertainty=uncertainty,
            )
            sid = str(raw_tp.get("source_id") or inv_ids.get(locator) or locator or tp_id)
            if locator:
                tp_sources.setdefault(locator, {"source_id": sid, "locator": locator, "read_status": "worker_reconciled"})
            tp_rec = _build_tp_record(
                tp_id=tp_id,
                title=str(raw_tp.get("title") or locator or tp_id),
                source_id=sid,
                locator=locator,
                span=span or {},
                raw=raw_tp,
                equipment_available=equipment_available,
                study_minutes=study_minutes,
            )
            tp_rec.update(_material_reference(raw_tp))
            tp_rec["source_chunks"] = [chunk_ref]
            if tp_id not in tps_by_id:
                tps_by_id[tp_id] = tp_rec
                for u in tp_rec.get("uncertainty") or ():
                    _dedupe_append(uncertainty, u)
            else:
                _dedupe_append(tps_by_id[tp_id]["source_chunks"], chunk_ref)

        learning_outcomes.extend(copy.deepcopy(list(chunk.get("learning_outcomes") or [])))
        terminology.extend(copy.deepcopy(list(chunk.get("terminology") or [])))
        worked_examples.extend(copy.deepcopy(list(chunk.get("worked_examples") or [])))
        unsolved_examples.extend(copy.deepcopy(list(chunk.get("unsolved_examples") or [])))
        rubrics.extend(copy.deepcopy(list(chunk.get("rubrics") or [])))
        for ex_item in chunk.get("exclusions") or ():
            exclusion_records.append(copy.deepcopy(ex_item) if isinstance(ex_item, dict) else {"target": str(ex_item), "reason": "excluded in worker chunk"})
        for ann_item in chunk.get("announcements") or ():
            announcement_records.append(copy.deepcopy(ann_item) if isinstance(ann_item, dict) else {"text": str(ann_item), "topic_ids": sorted(set(_TOPIC_ID_RE.findall(str(ann_item))))})

    for excl in exclusions or ():
        exclusion_records.append(
            copy.deepcopy(excl) if isinstance(excl, dict) else {"target": str(excl), "reason": "explicit exclusion", "source": {"kind": "declaration"}}
        )
    for ann in announcements or ():
        announcement_records.append(
            copy.deepcopy(ann) if isinstance(ann, dict) else {"text": str(ann), "topic_ids": sorted(set(_TOPIC_ID_RE.findall(str(ann)))), "emphasis": "high", "source": {"kind": "declaration"}}
        )

    topics = [topics_by_id[k] for k in sorted(topics_by_id)]
    td_records = [tds_by_id[k] for k in sorted(tds_by_id)]
    tp_records = [tps_by_id[k] for k in sorted(tps_by_id)]

    # Flag missing theory when only TD/TP chunks were reconciled.
    if not course_sources and (td_sources or tp_sources):
        _dedupe_append(theory_gaps, "No course lecture findings supplied; theory and prerequisites are provisional from TD/TP findings.")
        _dedupe_append(uncertainty, "Provisional objectives only: full syllabus coverage cannot be claimed without course materials.")

    # Validate prerequisites without crashing so parent sees every gap/cycle explicitly.
    prereq_validation = _validate_prerequisites_nonfatal(topics)
    for m in prereq_validation["missing"]:
        missing_references.append({
            "kind": "missing_prerequisite",
            "topic_id": m["topic_id"],
            "missing_id": m["missing_prerequisite"],
        })
        _dedupe_append(uncertainty, f"Topic {m['topic_id']} references missing prerequisite {m['missing_prerequisite']}")
    for cyc in prereq_validation["cycles"]:
        conflicts.append({"kind": "cyclic_prerequisite", "cycle": list(cyc)})
        _dedupe_append(uncertainty, f"Cyclic prerequisite detected: {' -> '.join(cyc)}")

    # Apply exclusions to topics.
    for excl in exclusion_records:
        target_lc = str(excl.get("target") or "").lower()
        for topic in topics:
            if target_lc and (target_lc == topic["topic_id"].lower() or target_lc in topic["title"].lower()):
                topic["excluded"] = True
                topic["exclusion_reason"] = str(excl.get("reason") or "excluded")

    # Resolve TD/TP links across all batches; flag references to missing topics.
    method_counts: dict[str, int] = {}
    for ex in td_records:
        for method in ex.get("methods") or ():
            mk = method.lower()
            method_counts[mk] = method_counts.get(mk, 0) + 1
    for ex in td_records:
        ex["is_repetition"] = any(method_counts.get(m.lower(), 0) >= 2 for m in ex.get("methods") or ())

    td_tp_links: list[dict[str, Any]] = []
    for ex in td_records:
        for tid in ex["topic_ids"]:
            if tid in topics_by_id:
                link = {
                    **_material_reference(ex),
                    "td_id": ex["exercise_id"],
                    "source_id": ex["source_id"],
                    "locator": ex["locator"],
                    "span": ex["span"],
                    "topic_id": tid,
                    "methods": ex["methods"],
                    "is_repetition": ex["is_repetition"],
                    "kind": "td_link",
                }
                topics_by_id[tid]["td_links"].append(link)
                td_tp_links.append(link)
            else:
                missing_references.append({
                    "kind": "missing_topic_reference",
                    "item_kind": "td_exercise",
                    "item_id": ex["exercise_id"],
                    "missing_id": tid,
                    "locator": ex["locator"] or None,
                })
                _dedupe_append(uncertainty, f"TD exercise {ex['exercise_id']} references missing topic {tid}")

    for tp in tp_records:
        for tid in tp["topic_ids"]:
            if tid in topics_by_id:
                link = {
                    **_material_reference(tp),
                    "tp_id": tp["tp_id"],
                    "source_id": tp["source_id"],
                    "locator": tp["locator"],
                    "span": tp["span"],
                    "topic_id": tid,
                    "deliverables": tp["deliverables"],
                    "kind": "tp_link",
                }
                topics_by_id[tid]["tp_links"].append(link)
                td_tp_links.append(link)
            else:
                missing_references.append({
                    "kind": "missing_topic_reference",
                    "item_kind": "tp",
                    "item_id": tp["tp_id"],
                    "missing_id": tid,
                    "locator": tp["locator"] or None,
                })
                _dedupe_append(uncertainty, f"TP {tp['tp_id']} references missing topic {tid}")

    # Reconcile optional exam evidence (links and gaps only; no recurrence ratio math here).
    exam_links: list[dict[str, Any]] = []
    unmatched_exam_questions: list[dict[str, Any]] = []
    exam_evidence_present = exam_evidence is not None
    if isinstance(exam_evidence, dict):
        for g in exam_evidence.get("unresolved_gaps") or ():
            gaps.append(copy.deepcopy(g) if isinstance(g, dict) else {"reason": str(g)})
            _dedupe_append(uncertainty, f"Exam evidence gap: {g.get('reason') if isinstance(g, dict) else g}")
        for amb in exam_evidence.get("ambiguous_matches") or ():
            _dedupe_append(uncertainty, f"Ambiguous exam match flagged: {amb.get('source') if isinstance(amb, dict) else amb}")
        for frag in exam_evidence.get("unmatched_fragments") or ():
            gaps.append(copy.deepcopy(frag) if isinstance(frag, dict) else {"reason": str(frag)})

        for q in exam_evidence.get("question_bank") or ():
            if not isinstance(q, dict):
                continue
            qid = str(q.get("canonical_id") or q.get("id") or "unknown")
            q_loc = str(q.get("source_locator") or q.get("locator") or "").strip()
            if q_loc:
                q_loc = subject_state.normalize_rel_posix(q_loc)
            if q_loc and inv_files and q_loc not in inv_files:
                missing_references.append({
                    "kind": "source_not_in_inventory",
                    "item_kind": "exam_question",
                    "item_id": qid,
                    "locator": q_loc,
                })
                _dedupe_append(uncertainty, f"Exam question {qid} references source not in inventory: {q_loc}")
            q_topics = [str(t) for t in (q.get("topic_ids") or ()) if str(t).strip()]
            known_topics = [tid for tid in q_topics if tid in topics_by_id]
            unknown_topics = [tid for tid in q_topics if tid not in topics_by_id]
            for utid in unknown_topics:
                missing_references.append({
                    "kind": "missing_exam_topic",
                    "item_kind": "exam_question",
                    "item_id": qid,
                    "missing_id": utid,
                    "locator": q_loc or None,
                })
                _dedupe_append(uncertainty, f"Exam question {qid} references topic missing from course map: {utid}")

            matched_practice: list[dict[str, Any]] = []
            for tid in known_topics:
                matched_practice.extend(topics_by_id[tid]["td_links"])
                matched_practice.extend(topics_by_id[tid]["tp_links"])

            link_entry = {
                "canonical_id": qid,
                "source_locator": q_loc or None,
                "span": copy.deepcopy(q.get("span")),
                "topic_ids": known_topics,
                "missing_topic_ids": unknown_topics,
                "technique": q.get("technique"),
                "final_scope": q.get("final_scope"),
                "td_tp_links": matched_practice,
            }
            exam_links.append(link_entry)

            if not known_topics or not matched_practice or q.get("final_scope") == "unresolved":
                reason = (
                    "unresolved_exam_scope"
                    if q.get("final_scope") == "unresolved"
                    else ("missing_topic_in_materials" if not known_topics else "no_matching_td_tp_exercise")
                )
                unmatched_exam_questions.append({
                    "canonical_id": qid,
                    "source_locator": q_loc or None,
                    "topic_ids": q_topics,
                    "reason": reason,
                })
                _dedupe_append(uncertainty, f"Exam question {qid} unmatched ({reason})")

    course_map: dict[str, Any] = {
        "schema_version": subject_state.SCHEMA_VERSION,
        "root": canonical_root.as_posix(),
        "sources": {
            "courses": [course_sources[k] for k in sorted(course_sources)],
            "tds": [td_sources[k] for k in sorted(td_sources)],
            "tps": [tp_sources[k] for k in sorted(tp_sources)],
        },
        "reconciled_attempts": reconciled_attempts,
        "learning_outcomes": learning_outcomes,
        "topics": topics,
        "terminology": terminology,
        "worked_examples": worked_examples,
        "unsolved_examples": unsolved_examples,
        "required_methods": required_methods,
        "tds": td_records,
        "tps": tp_records,
        "td_tp_links": td_tp_links,
        "exclusions": exclusion_records,
        "announcements": announcement_records,
        "rubrics": rubrics,
        "exam_evidence_present": exam_evidence_present,
        "exam_links": exam_links,
        "unmatched_exam_questions": unmatched_exam_questions,
        "missing_references": missing_references,
        "conflicts": conflicts,
        "gaps": gaps,
        "theory_gaps": theory_gaps,
        "uncertainty": uncertainty,
        "untrusted_content_executed": False,
        "prerequisite_validation": prereq_validation,
    }
    if write:
        state_dir = subject_state.ensure_state_dir(canonical_root)
        subject_state.atomic_write_json(state_dir / COURSE_MAP_FILENAME, course_map)
    return course_map


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _load_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_optional_json_arg(path_str: str | None) -> Any:
    if not path_str:
        return None
    return _load_json_file(Path(path_str))


def _load_inventory_for_root(root: Path, explicit_path: str | None = None) -> dict[str, Any]:
    target = Path(explicit_path) if explicit_path else root / subject_state.STATE_DIR_NAME / "inventory.json"
    if not target.is_file():
        return {"files": {}}
    loaded = _load_json_file(target)
    return loaded if isinstance(loaded, dict) else {"files": {}}


def _load_or_build_course_map(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "course_map", None):
        return _load_json_file(Path(args.course_map))
    saved = root / subject_state.STATE_DIR_NAME / COURSE_MAP_FILENAME
    if saved.is_file():
        return _load_json_file(saved)
    inv = _load_inventory_for_root(root, getattr(args, "inventory", None))
    files = inv.get("files") if isinstance(inv.get("files"), dict) else {}
    courses = sorted(k for k, v in files.items() if isinstance(v, dict) and v.get("role") == "course")
    tds = sorted(k for k, v in files.items() if isinstance(v, dict) and v.get("role") == "td")
    tps = sorted(k for k, v in files.items() if isinstance(v, dict) and v.get("role") == "tp")
    return build_course_map(root, courses, tds, tps, write=False)


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def _add_common_args(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--root", default=None, help="Explicit subject root directory.")
    sub.add_argument("--json", action="store_true", dest="as_json", help="Emit compact JSON output.")


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description="Curriculum-first analysis and no-exam invariants.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_cls = subparsers.add_parser("classify", help="Classify the D03 evidence regime.")
    _add_common_args(p_cls)
    p_cls.add_argument("--inventory", default=None, help="Optional path to inventory JSON.")
    p_cls.add_argument("--declarations", default=None, help="Optional path to declarations JSON.")

    p_map = subparsers.add_parser("map", help="Build a course map from curriculum sources.")
    _add_common_args(p_map)
    p_map.add_argument("--inventory", default=None, help="Optional path to inventory JSON.")
    p_map.add_argument("--courses", nargs="*", default=None, help="Explicit course relative locators.")
    p_map.add_argument("--tds", nargs="*", default=None, help="Explicit TD relative locators.")
    p_map.add_argument("--tps", nargs="*", default=None, help="Explicit TP relative locators.")
    p_map.add_argument("--exclusions", default=None, help="Optional exclusions JSON file.")
    p_map.add_argument("--announcements", default=None, help="Optional announcements JSON file.")
    p_map.add_argument("--declarations", default=None, help="Optional declarations JSON file.")
    p_map.add_argument("--no-write", action="store_true", help="Do not persist .exam-prep/course-map.json.")

    p_pri = subparsers.add_parser("prioritize", help="Derive curriculum-based priorities.")
    _add_common_args(p_pri)
    p_pri.add_argument("--inventory", default=None, help="Optional path to inventory JSON.")
    p_pri.add_argument("--declarations", default=None, help="Optional path to declarations JSON.")
    p_pri.add_argument("--course-map", default=None, help="Optional path to course-map JSON.")
    p_pri.add_argument("--profile", default=None, help="Optional path to student profile JSON.")
    p_pri.add_argument("--no-write", action="store_true", help="Do not persist .exam-prep/curriculum-priorities.json.")

    p_rec = subparsers.add_parser("reconcile", help="Reconcile accepted course/TD/TP worker chunks with optional exam evidence.")
    _add_common_args(p_rec)
    p_rec.add_argument("--chunks", default=None, help="Optional JSON file with material chunk list (defaults to accepted ledger chunks).")
    p_rec.add_argument("--exam-evidence", default=None, help="Optional reconciled exam evidence JSON file.")
    p_rec.add_argument("--inventory", default=None, help="Optional path to inventory JSON.")
    p_rec.add_argument("--exclusions", default=None, help="Optional exclusions JSON file.")
    p_rec.add_argument("--announcements", default=None, help="Optional announcements JSON file.")
    p_rec.add_argument("--declarations", default=None, help="Optional declarations JSON file.")
    p_rec.add_argument("--no-write", action="store_true", help="Do not persist .exam-prep/course-map.json.")

    p_val = subparsers.add_parser("validate", help="Validate no-exam invariants.")
    _add_common_args(p_val)
    p_val.add_argument("--state", default=None, help="Optional state JSON file.")
    p_val.add_argument("--queue", default=None, help="Optional queue JSON file.")
    p_val.add_argument("--timers", default=None, help="Optional timers JSON file.")
    p_val.add_argument("--synthesis", default=None, help="Optional synthesis/priorities JSON file.")
    p_val.add_argument("--plan", default=None, help="Optional plan text/Markdown file.")

    args = parser.parse_args(argv)
    try:
        root = subject_state.resolve_subject_root(args.root)
    except subject_state.UnsafeRootError as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    try:
        if args.command == "classify":
            inv = _load_inventory_for_root(root, args.inventory)
            decl = _load_optional_json_arg(args.declarations)
            res = classify_evidence_regime(inv, decl)
            _emit({"ok": True, "root": root.as_posix(), **res}, as_json=args.as_json)
            return 0

        if args.command == "map":
            inv = _load_inventory_for_root(root, args.inventory)
            files = inv.get("files") if isinstance(inv.get("files"), dict) else {}
            courses = args.courses if args.courses is not None else sorted(
                k for k, v in files.items() if isinstance(v, dict) and v.get("role") == "course"
            )
            tds = args.tds if args.tds is not None else sorted(
                k for k, v in files.items() if isinstance(v, dict) and v.get("role") == "td"
            )
            tps = args.tps if args.tps is not None else sorted(
                k for k, v in files.items() if isinstance(v, dict) and v.get("role") == "tp"
            )
            excl = _load_optional_json_arg(args.exclusions) or []
            ann = _load_optional_json_arg(args.announcements) or []
            decl = _load_optional_json_arg(args.declarations)
            cmap = build_course_map(root, courses, tds, tps, excl, ann, write=not args.no_write, declarations=decl)
            _emit({"ok": True, **cmap}, as_json=args.as_json)
            return 0

        if args.command == "prioritize":
            inv = _load_inventory_for_root(root, args.inventory)
            decl = _load_optional_json_arg(args.declarations)
            regime = classify_evidence_regime(inv, decl)
            cmap = _load_or_build_course_map(root, args)
            prof = _load_optional_json_arg(args.profile)
            pri = derive_curriculum_priorities(cmap, regime, prof)
            if not args.no_write:
                state_dir = subject_state.ensure_state_dir(root)
                subject_state.atomic_write_json(state_dir / CURRICULUM_PRIORITIES_FILENAME, pri)
            _emit({"ok": True, "root": root.as_posix(), **pri}, as_json=args.as_json)
            return 0

        if args.command == "reconcile":
            chunks = _load_optional_json_arg(args.chunks)
            exam_ev = _load_optional_json_arg(args.exam_evidence)
            inv = _load_optional_json_arg(args.inventory)
            excl = _load_optional_json_arg(args.exclusions) or []
            ann = _load_optional_json_arg(args.announcements) or []
            decl = _load_optional_json_arg(args.declarations)
            res = reconcile_material_findings(
                root,
                material_chunks=chunks,
                exam_evidence=exam_ev,
                inventory=inv,
                exclusions=excl,
                announcements=ann,
                declarations=decl,
                write=not args.no_write,
            )
            _emit({"ok": True, **res}, as_json=args.as_json)
            return 0

        if args.command == "validate":
            state = _load_optional_json_arg(args.state)
            queue = _load_optional_json_arg(args.queue)
            timers = _load_optional_json_arg(args.timers)
            synth = _load_optional_json_arg(args.synthesis)
            plan_text = Path(args.plan).read_text(encoding="utf-8") if args.plan else ""
            res = validate_no_exam_invariants(state, queue, timers, synth, plan_text)
            _emit({"root": root.as_posix(), **res}, as_json=args.as_json)
            return 0 if res["ok"] else 1
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    sys.exit(main())
