"""Evidence synthesis, frequency denominators, TD/TP bridges, and priority ranking (D08, D09)."""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

try:
    from scripts import checkpoints, curriculum, evidence, markdown_lint, progress, subject_state
except ImportError:
    import checkpoints
    import curriculum
    import evidence
    import markdown_lint
    import progress
    import subject_state

SYNTHESIS_SCHEMA_VERSION = "1.2.0"
PREREQUISITE_GRAPH_SCHEMA_VERSION = "1.3.0"
SELECTION_RATIONALE_SCHEMA_VERSION = "1.3.0"
SYNTHESIS_DIR_REL = ".exam-prep/synthesis"
PLANNING_DIR_REL = ".exam-prep/planning"
PREREQUISITE_GRAPH_FILENAME = "prerequisite-graph.json"
PREREQUISITE_GRAPH_REL = f"{PLANNING_DIR_REL}/{PREREQUISITE_GRAPH_FILENAME}"
SELECTION_RATIONALE_FILENAME = "selection-rationale.json"
SELECTION_RATIONALE_REL = f"{PLANNING_DIR_REL}/{SELECTION_RATIONALE_FILENAME}"
EXAM_PATTERNS_FILENAME = "EXAM_PATTERNS.md"
INSUFFICIENT_EVIDENCE = "insufficient_evidence"
UNAVAILABLE = "unavailable"
PREREQUISITE_TERMINATION_KINDS: tuple[str, ...] = (
    "source_backed_foundation",
    "mastered_topic",
    "missing_foundation_gap",
)

SYNTHESIS_FILENAMES: dict[str, str] = {
    "question_bank": "question-bank.json",
    "exercise_patterns": "exercise-patterns.json",
    "frequency_matrix": "frequency-matrix.json",
    "td_tp_mapping": "td-tp-mapping.json",
    "instructor_grading_notes": "instructor-grading-notes.json",
    "topic_priorities": "topic-priorities.json",
}

PLANNER_BRIEF_JSON_REL = f"{PLANNING_DIR_REL}/planner-brief.json"
PLANNER_BRIEF_MD_REL = f"{PLANNING_DIR_REL}/planner-brief.md"

RELATIONSHIP_TYPES: tuple[str, ...] = (
    "exact_repetition",
    "modified_repetition",
    "combined_repetition",
    "chapter_only_similarity",
)

CHANGE_DIMENSIONS: frozenset[str] = frozenset({
    "direction",
    "condition",
    "constraint",
    "representation",
    "input",
    "proof",
    "method",
    "allowed_technique",
})

HIGH_VALUE_TIERS: frozenset[str] = frozenset({"core", "high"})


class VaguePatternLabelError(ValueError):
    """Raised when an exercise-pattern label is vague or chapter-only."""


class RelationshipValidationError(ValueError):
    """Raised when a comparison relationship is invalid or missing required evidence."""


class TraceabilityError(ValueError):
    """Raised when core/high-value priorities lack task coverage or explicit omissions."""

    def __init__(self, violations: list[dict[str, Any]]) -> None:
        self.violations = list(violations)
        summary = "; ".join(v.get("message", "") for v in self.violations)
        super().__init__(f"Priority traceability violation(s): {summary}")


class SpoilerLeakError(ValueError):
    """Raised when protected mock statements, keys, or locators leak into student-facing text."""


class PrerequisiteGraphError(ValueError):
    """Raised when a prerequisite graph is missing, cyclic, dangling, or ungrounded."""

    def __init__(self, violations: list[dict[str, Any]]) -> None:
        self.violations = list(violations)
        summary = "; ".join(str(v.get("message") or v.get("kind") or "") for v in self.violations)
        super().__init__(f"Prerequisite graph validation failed: {summary}")


class SelectionRationaleError(ValueError):
    """Raised when selection-rationale validation fails (missing rationale, unexcused repeat, or bad coverage)."""

    def __init__(self, violations: list[dict[str, Any]]) -> None:
        self.violations = list(violations)
        summary = "; ".join(str(v.get("message") or v.get("kind") or "") for v in self.violations)
        super().__init__(f"Selection rationale validation failed: {summary}")


_SECTION_PREFIX_RE = re.compile(
    r"^(?:chapter|ch\.?|chapitre|unit|module|section|lecture|part|week|topic|td|tp)"
    r"\s*\d+(?:\.\d+)*\s*(?:[:\-–—]\s*(.*))?$",
    re.I,
)

_ACTION_VERB_MODALITIES: dict[str, str] = evidence.ACTION_VERB_MODALITIES

_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÿ0-9_']+")


def _infer_recursion_style(text: str) -> str:
    lowered = text.casefold()
    has_rec = bool(re.search(r"\brecursiv(?:e|ely|ion)\b|\brécursif\b|\brécursive\b", lowered))
    has_iter = bool(re.search(r"\biterativ(?:e|ely|ion)\b|\bitératif\b|\bitérative\b|\bstack loop\b", lowered))
    if has_rec and has_iter:
        return "mixed"
    if has_rec:
        return "recursive"
    if has_iter:
        return "iterative"
    return "unspecified"


def validate_pattern_label(
    label: str,
    *,
    action: str = "",
    method: str = "",
    constraints: list[str] | None = None,
    output_desc: str = "",
) -> dict[str, Any]:
    """Validate that an exercise-pattern label names a concrete student action, not a bare chapter/topic."""
    if not isinstance(label, str) or not label.strip():
        raise VaguePatternLabelError("Exercise pattern label must be a non-empty actionable description.")
    cleaned = " ".join(label.strip().split())

    prefix_match = _SECTION_PREFIX_RE.match(cleaned)
    if prefix_match:
        remainder = (prefix_match.group(1) or "").strip()
        if not remainder:
            raise VaguePatternLabelError(
                f"Vague chapter-only exercise pattern label rejected: {label!r}. "
                "Specify what the student must produce, using which method and constraints."
            )
        target_text = remainder
    else:
        target_text = cleaned

    tokens = [t.casefold() for t in _TOKEN_RE.findall(target_text)]
    if not tokens:
        raise VaguePatternLabelError(f"Invalid exercise pattern label: {label!r}")

    # Detect explicit action verb from the label (preferred) or action field
    action_verb = ""
    modality = "unspecified"
    for tok in tokens:
        if tok in _ACTION_VERB_MODALITIES:
            action_verb = tok
            modality = _ACTION_VERB_MODALITIES[tok]
            break

    if not action_verb and isinstance(action, str) and action.strip():
        for tok in _TOKEN_RE.findall(action.strip()):
            low = tok.casefold()
            if low in _ACTION_VERB_MODALITIES:
                action_verb = low
                modality = _ACTION_VERB_MODALITIES[low]
                break

    if not action_verb:
        raise VaguePatternLabelError(
            f"Vague chapter/topic-only exercise pattern label rejected: {label!r}. "
            "Include an actionable verb describing what the student must produce."
        )

    # Require at least one concrete object word beyond the verb (unless output_desc/method supplies it)
    non_verb_words = [
        t for t in tokens
        if t != action_verb and t not in {"a", "an", "the", "of", "in", "on", "to", "for", "and", "or", "by", "via", "with", "using"}
    ]
    if not non_verb_words and not (method.strip() or output_desc.strip()):
        raise VaguePatternLabelError(
            f"Exercise pattern label is too vague (missing target object/method): {label!r}"
        )

    combined_text = " ".join(
        p for p in (cleaned, action, method, output_desc, " ".join(constraints or ())) if p
    )
    return {
        "valid": True,
        "label": cleaned,
        "action_verb": action_verb,
        "modality": modality,
        "recursion_style": _infer_recursion_style(combined_text),
    }


def _norm_attr(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        items = sorted(str(x).strip().casefold() for x in value if str(x).strip())
        return "|".join(items)
    return " ".join(str(value).strip().casefold().split())


def _canonical_dimension(dim: str) -> str:
    cleaned = dim.strip().casefold().replace(" ", "_")
    if cleaned == "allowed_technique":
        return "method"
    return cleaned


def _item_id(item: dict[str, Any]) -> str:
    for key in ("canonical_id", "id", "td_id", "tp_id", "question_id", "source_id"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "unknown"


def _detect_item_changes(source_item: dict[str, Any], target_item: dict[str, Any]) -> list[dict[str, str]]:
    detected: list[dict[str, str]] = []
    field_map = (
        ("direction", "direction"),
        ("condition", "condition"),
        ("conditions", "condition"),
        ("constraint", "constraint"),
        ("constraints", "constraint"),
        ("representation", "representation"),
        ("input", "input"),
        ("proof", "proof"),
        ("proof_requirement", "proof"),
        ("method", "method"),
        ("allowed_technique", "method"),
        ("technique", "method"),
    )
    seen_dims: set[str] = set()
    for field, dim in field_map:
        if field not in source_item or field not in target_item:
            continue
        if dim in seen_dims:
            continue
        src_val = _norm_attr(source_item.get(field))
        tgt_val = _norm_attr(target_item.get(field))
        if src_val and tgt_val and src_val != tgt_val:
            seen_dims.add(dim)
            detected.append({
                "dimension": dim,
                "from": str(source_item.get(field)),
                "to": str(target_item.get(field)),
                "description": f"{dim} changed from {source_item.get(field)} to {target_item.get(field)}",
            })
    return detected


def classify_relationship(
    source_item: dict[str, Any],
    target_item: dict[str, Any],
    *,
    declared_kind: str | None = None,
    changes: list[dict[str, Any]] | None = None,
    component_ids: list[str] | tuple[str, ...] | None = None,
    component_families: list[str] | tuple[str, ...] | None = None,
    combined_family_id: str | None = None,
    evidence: str = "",
    confidence: str = "medium",
) -> dict[str, Any]:
    """Assign and validate one D08 relationship between two exercises/questions."""
    if not isinstance(source_item, dict) or not isinstance(target_item, dict):
        raise RelationshipValidationError("source_item and target_item must be dicts.")

    detected_changes = _detect_item_changes(source_item, target_item)

    if declared_kind is None:
        if component_ids and len(component_ids) >= 2:
            kind = "combined_repetition"
        elif detected_changes or (changes is not None and len(changes) > 0):
            kind = "modified_repetition"
        else:
            src_act = _norm_attr(source_item.get("action"))
            tgt_act = _norm_attr(target_item.get("action"))
            src_tech = _norm_attr(source_item.get("technique") or source_item.get("method"))
            tgt_tech = _norm_attr(target_item.get("technique") or target_item.get("method"))
            if src_act and tgt_act and src_act == tgt_act and src_tech == tgt_tech:
                kind = "exact_repetition"
            else:
                kind = "chapter_only_similarity"
    else:
        kind = str(declared_kind).strip().casefold()

    if kind not in RELATIONSHIP_TYPES:
        raise RelationshipValidationError(
            f"Unsupported relationship type {declared_kind!r}; expected one of {RELATIONSHIP_TYPES}."
        )

    normalized_changes: list[dict[str, str]] = []
    if changes is not None:
        for ch in changes:
            if not isinstance(ch, dict):
                raise RelationshipValidationError("Each change entry must be a dict.")
            raw_dim = str(ch.get("dimension") or "").strip().casefold().replace(" ", "_")
            if raw_dim not in CHANGE_DIMENSIONS:
                raise RelationshipValidationError(
                    f"Unsupported change dimension {ch.get('dimension')!r}; expected one of {sorted(CHANGE_DIMENSIONS)}."
                )
            desc = str(ch.get("description") or "").strip()
            src_desc = ch.get("from")
            tgt_desc = ch.get("to")
            if not desc and (src_desc is None or tgt_desc is None):
                raise RelationshipValidationError(
                    f"Change on dimension {raw_dim!r} must include a description or both from/to values."
                )
            if not desc:
                desc = f"{raw_dim} changed from {src_desc} to {tgt_desc}"
            normalized_changes.append({
                "dimension": _canonical_dimension(raw_dim),
                "raw_dimension": raw_dim,
                "from": "" if src_desc is None else str(src_desc),
                "to": "" if tgt_desc is None else str(tgt_desc),
                "description": desc,
            })

    if kind == "modified_repetition":
        if not normalized_changes:
            if detected_changes:
                missing_dims = sorted(d["dimension"] for d in detected_changes)
                raise RelationshipValidationError(
                    f"modified_repetition must explicitly name every change; missing: {', '.join(missing_dims)}."
                )
            raise RelationshipValidationError(
                "modified_repetition must explicitly name at least one change in direction, condition, "
                "constraint, representation, input, proof, or method."
            )
        declared_dims = {c["dimension"] for c in normalized_changes}
        missing_detected = [d["dimension"] for d in detected_changes if d["dimension"] not in declared_dims]
        if missing_detected:
            raise RelationshipValidationError(
                "modified_repetition omitted detected change dimension(s): "
                + ", ".join(sorted(missing_detected))
            )

    norm_comp_ids = [str(x).strip() for x in (component_ids or ()) if str(x).strip()]
    norm_comp_fams = [str(x).strip() for x in (component_families or ()) if str(x).strip()]
    norm_comb_fam = str(combined_family_id or "").strip()

    if kind == "combined_repetition":
        if len(norm_comp_ids) < 2:
            raise RelationshipValidationError(
                "combined_repetition must preserve at least two component_ids."
            )
        if not norm_comb_fam:
            raise RelationshipValidationError(
                "combined_repetition must preserve combined_family_id."
            )

    counts_for_recurrence = kind != "chapter_only_similarity"
    return {
        "from_id": _item_id(source_item),
        "to_id": _item_id(target_item),
        "relationship": kind,
        "counts_for_recurrence": counts_for_recurrence,
        "changes": normalized_changes,
        "component_ids": norm_comp_ids if kind == "combined_repetition" else [],
        "component_families": norm_comp_fams if kind == "combined_repetition" else [],
        "combined_family_id": norm_comb_fam if kind == "combined_repetition" else None,
        "evidence": str(evidence or "").strip(),
        "confidence": str(confidence or "unknown").strip().casefold(),
    }


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _effective_mark(record: dict[str, Any]) -> tuple[int | float | None, bool]:
    pm = record.get("printed_marks")
    cm = record.get("correction_marks")
    pm_num = pm if _is_num(pm) else None
    cm_num = cm if _is_num(cm) else None
    if pm_num is not None and cm_num is not None and float(pm_num) != float(cm_num):
        # Preserve statement marks as primary while flagging conflict; never silently overwrite
        return (pm_num, True)
    if pm_num is not None:
        return (pm_num, False)
    if cm_num is not None:
        return (cm_num, False)
    return (None, False)


def allocate_marks(
    exercises: list[dict[str, Any]],
    subquestions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Allocate printed submarks once and keep exercise-level marks labeled shared (D03)."""
    ex_by_id: dict[str, dict[str, Any]] = {}
    for ex in exercises:
        eid = str(ex.get("canonical_exercise_id") or ex.get("exercise_id") or "").strip()
        if eid:
            ex_by_id[eid] = ex

    sqs_by_ex: dict[str, list[dict[str, Any]]] = {}
    for sq in subquestions:
        eid = str(sq.get("canonical_exercise_id") or sq.get("exercise_id") or "").strip()
        sqs_by_ex.setdefault(eid, []).append(sq)

    by_question: dict[str, dict[str, Any]] = {}
    shared_pools: dict[str, dict[str, Any]] = {}
    excluded_marks: list[dict[str, Any]] = []
    mark_conflicts: list[dict[str, Any]] = []
    by_family: dict[str, dict[str, Any]] = {}

    def _ensure_family(fid: str) -> dict[str, Any]:
        return by_family.setdefault(
            fid,
            {
                "direct_marks": 0,
                "shared_pool_ids": [],
                "shared_marks_upper_bound": 0,
                "exclusive_total": 0,
                "unknown_mark_questions": [],
            },
        )

    total_unique_marks: float = 0.0
    allocated_ex_ids: set[str] = set()

    for eid, sqs in sorted(sqs_by_ex.items()):
        ex = ex_by_id.get(eid)
        ex_total, ex_conflict = _effective_mark(ex) if ex else (None, False)
        if ex_conflict and ex is not None:
            mark_conflicts.append({
                "scope": "exercise",
                "parent_exercise_id": eid,
                "statement_marks": ex.get("printed_marks"),
                "correction_marks": ex.get("correction_marks"),
            })

        any_submark = any(_effective_mark(sq)[0] is not None for sq in sqs)
        all_submarks_present = bool(sqs) and all(_effective_mark(sq)[0] is not None for sq in sqs)

        if any_submark:
            submark_sum = 0.0
            in_scope_sum = 0.0
            for sq in sqs:
                qid = str(sq.get("canonical_id") or sq.get("subquestion_id") or "").strip()
                fid = str(sq.get("family_id") or "").strip()
                scope = str(sq.get("final_scope") or "in_scope").strip().casefold()
                mk, sq_conflict = _effective_mark(sq)
                if sq_conflict:
                    mark_conflicts.append({
                        "scope": "subquestion",
                        "canonical_id": qid,
                        "statement_marks": sq.get("printed_marks"),
                        "correction_marks": sq.get("correction_marks"),
                    })
                if mk is not None:
                    submark_sum += float(mk)
                if scope == "excluded":
                    excluded_marks.append({
                        "canonical_id": qid,
                        "parent_exercise_id": eid or None,
                        "marks": mk,
                        "reason": str(sq.get("scope_reason") or "excluded"),
                        "transferred": False,
                        "reassigned_to": None,
                    })
                    by_question[qid] = {
                        "status": "excluded",
                        "shared": False,
                        "parent_exercise_id": eid or None,
                        "allocated_marks": mk,
                        "shared_total": None,
                        "transferred": False,
                        "reassigned_to": None,
                    }
                    continue
                if mk is not None:
                    in_scope_sum += float(mk)
                    by_question[qid] = {
                        "status": "direct",
                        "shared": False,
                        "parent_exercise_id": eid or None,
                        "allocated_marks": mk,
                        "shared_total": None,
                    }
                    if fid:
                        fam = _ensure_family(fid)
                        fam["direct_marks"] = _clean_num(float(fam["direct_marks"]) + float(mk))
                else:
                    by_question[qid] = {
                        "status": "unknown",
                        "shared": False,
                        "parent_exercise_id": eid or None,
                        "allocated_marks": None,
                        "shared_total": None,
                    }
                    if fid:
                        _ensure_family(fid)["unknown_mark_questions"].append(qid)

            if all_submarks_present and ex_total is not None and abs(submark_sum - float(ex_total)) > 1e-6:
                mark_conflicts.append({
                    "scope": "submark_sum_mismatch",
                    "parent_exercise_id": eid,
                    "exercise_marks": ex_total,
                    "submarks_sum": _clean_num(submark_sum),
                })
            total_unique_marks += in_scope_sum
            allocated_ex_ids.add(eid)
        elif ex_total is not None:
            in_scope_sqs = [sq for sq in sqs if str(sq.get("final_scope") or "in_scope").strip().casefold() != "excluded"]
            excl_sqs = [sq for sq in sqs if str(sq.get("final_scope") or "in_scope").strip().casefold() == "excluded"]
            techniques = sorted({str(sq.get("family_id") or "").strip() for sq in in_scope_sqs if str(sq.get("family_id") or "").strip()})
            qids = [str(sq.get("canonical_id") or sq.get("subquestion_id") or "").strip() for sq in in_scope_sqs]

            if in_scope_sqs:
                shared_pools[eid] = {
                    "parent_exercise_id": eid,
                    "shared_total": ex_total,
                    "techniques": techniques,
                    "question_ids": qids,
                    "has_excluded_sibling": bool(excl_sqs),
                    "double_counted": False,
                }
                total_unique_marks += float(ex_total)
                allocated_ex_ids.add(eid)

            for sq in in_scope_sqs:
                qid = str(sq.get("canonical_id") or sq.get("subquestion_id") or "").strip()
                fid = str(sq.get("family_id") or "").strip()
                by_question[qid] = {
                    "status": "shared",
                    "shared": True,
                    "parent_exercise_id": eid,
                    "shared_total": ex_total,
                    "allocated_marks": None,
                }
                if fid:
                    fam = _ensure_family(fid)
                    if eid not in fam["shared_pool_ids"]:
                        fam["shared_pool_ids"].append(eid)
                        fam["shared_marks_upper_bound"] = _clean_num(
                            float(fam["shared_marks_upper_bound"]) + float(ex_total)
                        )
                    fam["exclusive_total"] = None

            for sq in excl_sqs:
                qid = str(sq.get("canonical_id") or sq.get("subquestion_id") or "").strip()
                excluded_marks.append({
                    "canonical_id": qid,
                    "parent_exercise_id": eid,
                    "marks": None,
                    "shared_parent_total": ex_total,
                    "reason": str(sq.get("scope_reason") or "excluded"),
                    "transferred": False,
                    "reassigned_to": None,
                })
                by_question[qid] = {
                    "status": "excluded",
                    "shared": True,
                    "parent_exercise_id": eid,
                    "allocated_marks": None,
                    "shared_total": ex_total,
                    "transferred": False,
                    "reassigned_to": None,
                }
        else:
            for sq in sqs:
                qid = str(sq.get("canonical_id") or sq.get("subquestion_id") or "").strip()
                fid = str(sq.get("family_id") or "").strip()
                scope = str(sq.get("final_scope") or "in_scope").strip().casefold()
                if scope == "excluded":
                    excluded_marks.append({
                        "canonical_id": qid,
                        "parent_exercise_id": eid or None,
                        "marks": None,
                        "reason": str(sq.get("scope_reason") or "excluded"),
                        "transferred": False,
                        "reassigned_to": None,
                    })
                    by_question[qid] = {
                        "status": "excluded",
                        "shared": False,
                        "parent_exercise_id": eid or None,
                        "allocated_marks": None,
                        "shared_total": None,
                        "transferred": False,
                        "reassigned_to": None,
                    }
                    continue
                by_question[qid] = {
                    "status": "unknown",
                    "shared": False,
                    "parent_exercise_id": eid or None,
                    "allocated_marks": None,
                    "shared_total": None,
                }
                if fid:
                    _ensure_family(fid)["unknown_mark_questions"].append(qid)

    for fam in by_family.values():
        fam["shared_pool_ids"].sort()
        fam["unknown_mark_questions"].sort()
        if not fam["shared_pool_ids"]:
            fam["exclusive_total"] = fam["direct_marks"]

    return {
        "total_unique_marks": _clean_num(total_unique_marks),
        "by_question": by_question,
        "by_family": by_family,
        "shared_pools": shared_pools,
        "excluded_marks": excluded_marks,
        "mark_conflicts": mark_conflicts,
    }


def _clean_num(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 4)


def _plural_type(assessment_type: str, count: int) -> str:
    base = assessment_type.strip().casefold() if assessment_type else "paper"
    if base in {"unknown", ""}:
        base = "paper"
    if count == 1:
        return base
    if base.endswith("z"):
        return base + "zes"
    if base.endswith("s"):
        return base
    return base + "s"


def _format_frequency_summary(
    occurrences: int,
    readable: int,
    indeterminate: int,
    assessment_type: str,
) -> str:
    type_label = _plural_type(assessment_type, readable)
    paper_word = "paper" if indeterminate == 1 else "papers"
    if readable == 0:
        if indeterminate > 0:
            return f"{INSUFFICIENT_EVIDENCE} (0 readable {type_label}, {indeterminate} additional {paper_word} indeterminate)"
        return INSUFFICIENT_EVIDENCE
    base = f"{occurrences} of {readable} readable {type_label}"
    if indeterminate > 0:
        return f"{base}, {indeterminate} additional {paper_word} indeterminate"
    return base


def _assessment_readability(
    assessment: dict[str, Any],
    readability_by_assessment: dict[str, str] | None,
    unreadable_sources: set[str],
) -> str:
    aid = str(assessment.get("canonical_assessment_id") or "")
    sid = str(assessment.get("sitting_id") or aid)
    if readability_by_assessment:
        raw = readability_by_assessment.get(sid) or readability_by_assessment.get(aid)
        if isinstance(raw, str) and raw.strip():
            norm = raw.strip().casefold()
            if norm in {"readable", "complete", "verified"}:
                return "readable"
            return "indeterminate"
    meta_read = assessment.get("readability")
    if isinstance(meta_read, str) and meta_read.strip():
        norm = meta_read.strip().casefold()
        if norm in {"readable", "complete", "verified"}:
            return "readable"
        return "indeterminate"
    if assessment.get("missing_pages") or assessment.get("indeterminate"):
        return "indeterminate"
    stmt_sources = {str(s).strip() for s in (assessment.get("statement_sources") or ()) if str(s).strip()}
    if stmt_sources and (stmt_sources & unreadable_sources):
        return "indeterminate"
    return "readable"


def _is_guidance_excluded(item: dict[str, Any]) -> bool:
    if item.get("excluded_by_guidance") is True:
        return True
    return str(item.get("exclusion_source") or "").strip().casefold() == "exam_guidance"


def _effective_family_id(q: dict[str, Any]) -> str:
    return str(q.get("family_id") or q.get("historical_family_id") or "").strip()


def _effective_topic_ids(q: dict[str, Any]) -> list[str]:
    raw = q.get("topic_ids") or q.get("historical_topic_ids") or ()
    return [str(t).strip() for t in raw if str(t).strip()]


def _indeterminate_reason(
    assessment: dict[str, Any],
    readability_by_assessment: dict[str, str] | None,
    unreadable_sources: set[str],
) -> str:
    aid = str(assessment.get("canonical_assessment_id") or "")
    sid = str(assessment.get("sitting_id") or aid)
    stmt_sources = {str(s).strip() for s in (assessment.get("statement_sources") or ()) if str(s).strip()}
    if stmt_sources and (stmt_sources & unreadable_sources):
        return "unreadable_source"
    if assessment.get("missing_pages"):
        return "missing_pages"
    if readability_by_assessment and (readability_by_assessment.get(sid) or readability_by_assessment.get(aid)):
        return "marked_indeterminate"
    if assessment.get("readability") or assessment.get("indeterminate"):
        return "marked_indeterminate"
    return "indeterminate"


def build_frequency_matrix(
    families: list[dict[str, Any]],
    assessments: list[dict[str, Any]],
    question_bank: list[dict[str, Any]],
    *,
    readability_by_assessment: dict[str, str] | None = None,
    relationships: list[dict[str, Any]] | None = None,
    marks_allocation: dict[str, Any] | None = None,
    span_dispositions: list[dict[str, Any]] | None = None,
    course_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build sitting-level frequency matrix separated by type, instructor, and syllabus period (B12, D02)."""
    unreadable_sources: set[str] = set()
    unreadable_spans: list[dict[str, Any]] = []
    for sp in span_dispositions or ():
        if not isinstance(sp, dict):
            continue
        disp = str(sp.get("disposition") or "").strip().casefold()
        if disp in {"unreadable", "gap"}:
            src = str(sp.get("source") or "").strip()
            if src:
                unreadable_sources.add(src)
                unreadable_spans.append({
                    "source": src,
                    "pages": copy.deepcopy(sp.get("pages")),
                    "disposition": disp,
                })

    # Separate synthetic assessments (never substantiate historical frequency)
    eligible_assessments: list[dict[str, Any]] = []
    excluded_synthetic: list[str] = []
    assessment_by_id: dict[str, dict[str, Any]] = {}
    assessment_by_sitting: dict[str, dict[str, Any]] = {}
    for a in assessments:
        aid = str(a.get("canonical_assessment_id") or a.get("assessment_id") or "").strip()
        sid = str(a.get("sitting_id") or aid).strip()
        if not sid:
            continue
        if a.get("synthetic") or a.get("counted_as_sitting") is False:
            if a.get("synthetic"):
                excluded_synthetic.append(aid or sid)
            continue
        if sid in assessment_by_sitting:
            # Collapse copies of the same sitting
            continue
        assessment_by_sitting[sid] = a
        if aid:
            assessment_by_id[aid] = a
        eligible_assessments.append(a)

    # Group eligible sittings by (assessment_type, instructor, syllabus_period)
    attributed_sources: set[str] = set()
    cohorts_map: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for a in eligible_assessments:
        for s in (a.get("statement_sources") or ()):
            s_str = str(s).strip()
            if s_str:
                attributed_sources.add(s_str)
        a_type = str(a.get("type") or a.get("assessment_type") or "unknown").strip().casefold() or "unknown"
        instructor = str(a.get("instructor") or "unknown").strip() or "unknown"
        period = str(a.get("syllabus_period") or a.get("course_edition") or "unknown").strip() or "unknown"
        cohorts_map.setdefault((a_type, instructor, period), []).append(a)

    unattributed_indeterminate_sources = sorted(
        (
            {
                "source": sp["source"],
                "pages": sp["pages"],
                "disposition": sp["disposition"],
                "reason": "unattributed_unreadable_source",
            }
            for sp in unreadable_spans
            if sp["source"] not in attributed_sources
        ),
        key=lambda item: (item["source"], str(item["pages"] or "")),
    )

    # Index non-excluded questions by (family_id, sitting_id)
    # Chapter-only similarity links are never added to recurrence counts.
    excluded_rel_count = sum(
        1
        for rel in (relationships or ())
        if isinstance(rel, dict) and str(rel.get("relationship") or rel.get("kind") or "").strip().casefold() == "chapter_only_similarity"
    )

    qs_by_fam_sit: dict[tuple[str, str], list[dict[str, Any]]] = {}
    guidance_excl_fams: dict[str, str | None] = {}
    for q in question_bank:
        scope = str(q.get("final_scope") or "in_scope").strip().casefold()
        q_guidance_excl = _is_guidance_excluded(q)
        if scope == "excluded" and not q_guidance_excl:
            continue
        fid = _effective_family_id(q)
        if not fid:
            continue
        if q_guidance_excl:
            guidance_excl_fams.setdefault(fid, str(q.get("scope_reason") or q.get("exclusion_reason") or "").strip() or None)
        aid = str(q.get("canonical_assessment_id") or "").strip()
        sid = str(q.get("sitting_id") or "").strip()
        if not sid and aid in assessment_by_id:
            sid = str(assessment_by_id[aid].get("sitting_id") or aid)
        if not sid or sid not in assessment_by_sitting:
            continue
        qs_by_fam_sit.setdefault((fid, sid), []).append(q)

    marks_by_q = (marks_allocation or {}).get("by_question") or {}
    sorted_cohort_keys = sorted(cohorts_map.keys())
    by_family: dict[str, dict[str, Any]] = {}
    by_type_rollup: dict[str, dict[str, int]] = {}
    by_instructor_rollup: dict[str, dict[str, int]] = {}
    by_period_rollup: dict[str, dict[str, int]] = {}
    fam_by_id: dict[str, dict[str, Any]] = {
        str(f.get("family_id") or "").strip(): f
        for f in families
        if str(f.get("family_id") or "").strip()
    }
    topic_meta: dict[str, dict[str, Any]] = {}
    for t in ((course_map or {}).get("topics") or ()):
        if not isinstance(t, dict):
            continue
        tid = str(t.get("topic_id") or "").strip()
        if tid:
            topic_meta[tid] = t
    topic_families: dict[str, set[str]] = {tid: set() for tid in topic_meta}
    for fid, fam in fam_by_id.items():
        for raw_tid in (fam.get("topic_ids") or ()):
            tid = str(raw_tid).strip()
            if tid:
                topic_families.setdefault(tid, set()).add(fid)
    for (_fid, _sid), hits in qs_by_fam_sit.items():
        for q in hits:
            for tid in _effective_topic_ids(q):
                topic_families.setdefault(tid, set()).add(_fid)

    for fam in families:
        fid = str(fam.get("family_id") or "").strip()
        if not fid:
            continue
        cohort_entries: list[dict[str, Any]] = []
        all_present: list[str] = []
        all_readable = 0
        all_indeterminate = 0
        all_subpart_hits = 0

        for a_type, instructor, period in sorted_cohort_keys:
            members = sorted(
                cohorts_map[(a_type, instructor, period)],
                key=lambda a: (
                    a.get("year") if isinstance(a.get("year"), int) else 9999,
                    str(a.get("sitting_id") or a.get("canonical_assessment_id") or ""),
                ),
            )
            present_sittings: list[str] = []
            absent_sittings: list[str] = []
            indeterminate_sittings: list[str] = []
            indeterminate_details: list[dict[str, Any]] = []
            subpart_hits = 0
            years: list[int] = []
            constraints: set[str] = set()
            variants: set[str] = set()
            confidences: set[str] = set()
            source_locators: set[str] = set()
            question_refs: list[dict[str, Any]] = []
            formulations: list[dict[str, Any]] = []
            seen_formulations: set[str] = set()
            variant_buckets: dict[str, dict[str, Any]] = {}
            direct_marks: float = 0.0
            shared_pool_totals: dict[str, float] = {}
            unknown_marks_sittings: list[str] = []

            for a in members:
                sid = str(a.get("sitting_id") or a.get("canonical_assessment_id") or "").strip()
                readability = _assessment_readability(a, readability_by_assessment, unreadable_sources)
                hits = qs_by_fam_sit.get((fid, sid), [])
                if hits:
                    # Confirmed readable presence counts in both numerator and denominator once per sitting
                    present_sittings.append(sid)
                    subpart_hits += len(hits)
                    a_year = a.get("year") if isinstance(a.get("year"), int) else None
                    if a_year is not None:
                        years.append(a_year)
                    sit_has_known_mark = False
                    for q in sorted(hits, key=lambda item: str(item.get("canonical_id") or "")):
                        qid = str(q.get("canonical_id") or "")
                        q_loc = str(q.get("source_locator") or "").strip()
                        if q_loc:
                            source_locators.add(q_loc)
                        q_constraints = [str(c).strip() for c in (q.get("constraints") or ()) if str(c).strip()]
                        for cs in q_constraints:
                            constraints.add(cs)
                        vid = str(q.get("variant_id")).strip() if q.get("variant_id") else ""
                        if vid:
                            variants.add(vid)
                        if q.get("confidence"):
                            confidences.add(str(q["confidence"]))
                        is_held = str(q.get("exposure_state") or "").strip().casefold() == "held"
                        raw_prompt = str(q.get("prompt") or "").strip()
                        q_ref: dict[str, Any] = {
                            "canonical_id": qid,
                            "assessment_id": a.get("canonical_assessment_id"),
                            "sitting_id": sid,
                            "year": a_year,
                            "session": a.get("session"),
                            "source_locator": q_loc or None,
                            "pages": copy.deepcopy(q.get("pages")),
                            "subpart": q.get("subpart"),
                            "variant_id": vid or None,
                            "constraints": sorted(set(q_constraints)),
                            "formulation": None if is_held else (raw_prompt or None),
                            "confidence": q.get("confidence", "unknown"),
                            "exposure_state": q.get("exposure_state", "unknown"),
                        }
                        if is_held:
                            q_ref["redacted"] = True
                        question_refs.append(q_ref)
                        if not is_held and raw_prompt:
                            norm_prompt = " ".join(raw_prompt.casefold().split())
                            if norm_prompt not in seen_formulations:
                                seen_formulations.add(norm_prompt)
                                formulations.append({
                                    "canonical_id": qid,
                                    "sitting_id": sid,
                                    "year": a_year,
                                    "text": raw_prompt,
                                    "source_locator": q_loc or None,
                                    "pages": copy.deepcopy(q.get("pages")),
                                    "subpart": q.get("subpart"),
                                    "variant_id": vid or None,
                                })
                        bucket_key = vid or "VAR-unspecified"
                        v_bucket = variant_buckets.setdefault(
                            bucket_key,
                            {
                                "variant_id": bucket_key,
                                "constraints": set(),
                                "sittings": set(),
                                "years": set(),
                                "question_ids": [],
                                "source_locators": set(),
                            },
                        )
                        v_bucket["constraints"].update(q_constraints)
                        v_bucket["sittings"].add(sid)
                        if a_year is not None:
                            v_bucket["years"].add(a_year)
                        if qid:
                            v_bucket["question_ids"].append(qid)
                        if q_loc:
                            v_bucket["source_locators"].add(q_loc)
                        m_info = marks_by_q.get(qid)
                        if isinstance(m_info, dict):
                            if m_info.get("status") == "direct" and _is_num(m_info.get("allocated_marks")):
                                direct_marks += float(m_info["allocated_marks"])
                                sit_has_known_mark = True
                            elif m_info.get("status") == "shared" and _is_num(m_info.get("shared_total")):
                                pid = str(m_info.get("parent_exercise_id") or qid)
                                shared_pool_totals[pid] = float(m_info["shared_total"])
                                sit_has_known_mark = True
                        elif _is_num(q.get("printed_marks")):
                            direct_marks += float(q["printed_marks"])
                            sit_has_known_mark = True
                    if not sit_has_known_mark:
                        unknown_marks_sittings.append(sid)
                elif readability == "readable":
                    absent_sittings.append(sid)
                else:
                    indeterminate_sittings.append(sid)
                    indeterminate_details.append({
                        "sitting_id": sid,
                        "assessment_id": a.get("canonical_assessment_id"),
                        "year": a.get("year") if isinstance(a.get("year"), int) else None,
                        "session": a.get("session"),
                        "statement_sources": sorted(str(s).strip() for s in (a.get("statement_sources") or ()) if str(s).strip()),
                        "reason": _indeterminate_reason(a, readability_by_assessment, unreadable_sources),
                    })

            occ = len(present_sittings)
            readable_den = len(present_sittings) + len(absent_sittings)
            indet_cnt = len(indeterminate_sittings)
            all_present.extend(present_sittings)
            all_readable += readable_den
            all_indeterminate += indet_cnt
            all_subpart_hits += subpart_hits

            if readable_den == 0:
                ratio = INSUFFICIENT_EVIDENCE
                status = INSUFFICIENT_EVIDENCE
            elif readable_den == 1:
                ratio = f"{occ}/1"
                status = "single_observation"
            else:
                ratio = f"{occ}/{readable_den}"
                status = "observed"

            sorted_years = sorted(set(years))
            cohort_id = f"{a_type}|{instructor}|{period}"
            member_sittings = sorted(present_sittings + absent_sittings + indeterminate_sittings)
            cohort_entries.append({
                "cohort_id": cohort_id,
                "assessment_type": a_type,
                "instructor": instructor,
                "syllabus_period": period,
                "member_sittings": member_sittings,
                "occurrences": occ,
                "readable_denominator": readable_den,
                "indeterminate_count": indet_cnt,
                "subpart_appearances": subpart_hits,
                "present_sittings": sorted(present_sittings),
                "absent_sittings": sorted(absent_sittings),
                "indeterminate_sittings": sorted(indeterminate_sittings),
                "indeterminate_details": indeterminate_details,
                "ratio": ratio,
                "status": status,
                "summary": _format_frequency_summary(occ, readable_den, indet_cnt, a_type),
                "is_recurring": occ >= 2,
                "years": sorted_years,
                "latest_year": max(sorted_years) if sorted_years else None,
                "source_locators": sorted(source_locators),
                "question_refs": question_refs,
                "formulations": formulations,
                "variant_details": [
                    {
                        "variant_id": vid,
                        "constraints": sorted(v["constraints"]),
                        "sittings": sorted(v["sittings"]),
                        "years": sorted(v["years"]),
                        "question_ids": sorted(v["question_ids"]),
                        "source_locators": sorted(v["source_locators"]),
                    }
                    for vid, v in sorted(variant_buckets.items())
                ],
                "observed_marks": {
                    "direct_marks": _clean_num(direct_marks),
                    "shared_pools": {k: _clean_num(v) for k, v in sorted(shared_pool_totals.items())},
                    "unknown_mark_sittings": sorted(unknown_marks_sittings),
                    "denominator_sittings": occ,
                },
                "constraints": sorted(constraints),
                "variants": sorted(variants),
                "confidence": sorted(confidences) if confidences else ["unknown"],
                "predicted_probability": UNAVAILABLE,
            })

            for rollup, key in (
                (by_type_rollup, a_type),
                (by_instructor_rollup, instructor),
                (by_period_rollup, period),
            ):
                bucket = rollup.setdefault(key, {"occurrences": 0, "readable": 0, "indeterminate": 0})
                bucket["occurrences"] += occ
                bucket["readable"] += readable_den
                bucket["indeterminate"] += indet_cnt

        overall_occ = len(set(all_present))
        if all_readable == 0:
            fam_status = INSUFFICIENT_EVIDENCE
        elif all_readable == 1:
            fam_status = "single_observation"
        else:
            fam_status = "observed"
        fam_excl_by_guidance = bool(
            _is_guidance_excluded(fam)
            or fid in guidance_excl_fams
            or any(
                tid in topic_meta and _is_guidance_excluded(topic_meta[tid])
                for tid in (str(t).strip() for t in (fam.get("topic_ids") or ()) if str(t).strip())
            )
        )
        fam_excl_reason = (
            str(fam.get("exclusion_reason") or "").strip()
            or guidance_excl_fams.get(fid)
            or next(
                (
                    str(topic_meta[tid].get("exclusion_reason") or "").strip()
                    for tid in (str(t).strip() for t in (fam.get("topic_ids") or ()) if str(t).strip())
                    if tid in topic_meta and _is_guidance_excluded(topic_meta[tid])
                ),
                "",
            )
            or None
        )
        fam_summary_entry: dict[str, Any] = {
            "family_id": fid,
            "label": fam.get("label", fid),
            "cohorts": cohort_entries,
            "total_present_sittings": overall_occ,
            "total_readable_sittings": all_readable,
            "total_indeterminate_sittings": all_indeterminate,
            "total_subpart_appearances": all_subpart_hits,
            "is_recurring_any_cohort": any(c["is_recurring"] for c in cohort_entries),
            "excluded_by_guidance": fam_excl_by_guidance,
            "exclusion_reason": fam_excl_reason if fam_excl_by_guidance else None,
            "status": fam_status,
            "predicted_probability": UNAVAILABLE,
        }
        if all_readable == 0:
            fam_summary_entry["ratio"] = INSUFFICIENT_EVIDENCE
        by_family[fid] = fam_summary_entry

    by_topic: dict[str, dict[str, Any]] = {}
    for tid in sorted(topic_families):
        t_info = topic_meta.get(tid) or {}
        fids = sorted(topic_families[tid])
        t_cohorts: list[dict[str, Any]] = []
        t_all_present: set[str] = set()
        t_all_readable = 0
        t_all_indeterminate = 0

        for a_type, instructor, period in sorted_cohort_keys:
            cohort_id = f"{a_type}|{instructor}|{period}"
            members = sorted(
                cohorts_map[(a_type, instructor, period)],
                key=lambda a: (
                    a.get("year") if isinstance(a.get("year"), int) else 9999,
                    str(a.get("sitting_id") or a.get("canonical_assessment_id") or ""),
                ),
            )
            qt_summaries: list[dict[str, Any]] = []
            union_present: set[str] = set()
            sum_of_type_occ = 0
            seen_qids: set[str] = set()
            topic_locators: set[str] = set()
            readable_members = {
                str(a.get("sitting_id") or a.get("canonical_assessment_id") or "").strip()
                for a in members
                if _assessment_readability(a, readability_by_assessment, unreadable_sources) == "readable"
            }
            for fid in fids:
                f_entry = by_family.get(fid)
                if not f_entry:
                    continue
                # Family assignments are a fallback only for questions without their own topics.
                matching = set()
                for a in members:
                    sid = str(a.get("sitting_id") or a.get("canonical_assessment_id") or "").strip()
                    for q in qs_by_fam_sit.get((fid, sid), ()):
                        if tid not in (_effective_topic_ids(q) or _effective_topic_ids(fam_by_id[fid])):
                            continue
                        matching.add(sid)
                        if q.get("canonical_id"):
                            seen_qids.add(str(q["canonical_id"]))
                        loc = str(q.get("source_locator") or "").strip()
                        if loc:
                            topic_locators.add(loc)
                union_present.update(matching)
                count = len(matching)
                denominator = len(readable_members | matching)
                uncertain = len(members) - denominator
                sum_of_type_occ += count
                qt_summaries.append({
                    "family_id": fid,
                    "label": f_entry["label"],
                    "occurrences": count,
                    "readable_denominator": denominator,
                    "indeterminate_count": uncertain,
                    "ratio": f"{count}/{denominator}" if denominator else INSUFFICIENT_EVIDENCE,
                    "summary": _format_frequency_summary(count, denominator, uncertain, a_type),
                    "present_sittings": sorted(matching),
                })

            present_sittings: list[str] = []
            absent_sittings: list[str] = []
            indeterminate_sittings: list[str] = []
            years: list[int] = []
            for a in members:
                sid = str(a.get("sitting_id") or a.get("canonical_assessment_id") or "").strip()
                if sid in union_present:
                    present_sittings.append(sid)
                    if isinstance(a.get("year"), int):
                        years.append(a["year"])
                elif sid in readable_members:
                    absent_sittings.append(sid)
                else:
                    indeterminate_sittings.append(sid)

            occ = len(present_sittings)
            readable_den = len(present_sittings) + len(absent_sittings)
            indet_cnt = len(indeterminate_sittings)
            t_all_present.update(present_sittings)
            t_all_readable += readable_den
            t_all_indeterminate += indet_cnt

            if readable_den == 0:
                ratio = INSUFFICIENT_EVIDENCE
                status = INSUFFICIENT_EVIDENCE
            elif readable_den == 1:
                ratio = f"{occ}/1"
                status = "single_observation"
            else:
                ratio = f"{occ}/{readable_den}"
                status = "observed"

            sorted_years = sorted(set(years))
            t_cohorts.append({
                "cohort_id": cohort_id,
                "assessment_type": a_type,
                "instructor": instructor,
                "syllabus_period": period,
                "member_sittings": sorted(present_sittings + absent_sittings + indeterminate_sittings),
                "occurrences": occ,
                "readable_denominator": readable_den,
                "indeterminate_count": indet_cnt,
                "subpart_appearances": len(seen_qids),
                "sum_of_type_occurrences": sum_of_type_occ,
                "present_sittings": sorted(present_sittings),
                "absent_sittings": sorted(absent_sittings),
                "indeterminate_sittings": sorted(indeterminate_sittings),
                "ratio": ratio,
                "status": status,
                "summary": _format_frequency_summary(occ, readable_den, indet_cnt, a_type),
                "is_recurring": occ >= 2,
                "years": sorted_years,
                "latest_year": max(sorted_years) if sorted_years else None,
                "question_types": qt_summaries,
                "source_locators": sorted(topic_locators),
                "predicted_probability": UNAVAILABLE,
            })

        if t_all_readable == 0:
            t_status = INSUFFICIENT_EVIDENCE
        elif t_all_readable == 1:
            t_status = "single_observation"
        else:
            t_status = "observed"
        present_fids = [fid for fid in fids if fid in by_family]
        t_excl_by_guidance = bool(
            _is_guidance_excluded(t_info)
            or (present_fids and all(by_family[fid].get("excluded_by_guidance") for fid in present_fids))
        )
        t_excl_reason = (
            str(t_info.get("exclusion_reason") or "").strip()
            or next(
                (str(by_family[fid].get("exclusion_reason") or "").strip() for fid in fids if by_family.get(fid, {}).get("exclusion_reason")),
                "",
            )
            or None
        )
        topic_entry: dict[str, Any] = {
            "topic_id": tid,
            "title": str(t_info.get("title") or tid),
            "family_ids": fids,
            "cohorts": t_cohorts,
            "total_present_sittings": len(t_all_present),
            "total_readable_sittings": t_all_readable,
            "total_indeterminate_sittings": t_all_indeterminate,
            "is_recurring_any_cohort": any(c["is_recurring"] for c in t_cohorts),
            "excluded_by_guidance": t_excl_by_guidance,
            "exclusion_reason": t_excl_reason if t_excl_by_guidance else None,
            "status": t_status,
            "predicted_probability": UNAVAILABLE,
        }
        if t_all_readable == 0:
            topic_entry["ratio"] = INSUFFICIENT_EVIDENCE
        by_topic[tid] = topic_entry

    cohort_membership = [
        {
            "cohort_id": f"{t}|{inst}|{per}",
            "assessment_type": t,
            "instructor": inst,
            "syllabus_period": per,
            "sittings": sorted(
                str(a.get("sitting_id") or a.get("canonical_assessment_id") or "")
                for a in cohorts_map[(t, inst, per)]
            ),
        }
        for t, inst, per in sorted_cohort_keys
    ]

    return {
        "schema_version": SYNTHESIS_SCHEMA_VERSION,
        "cohort_membership": cohort_membership,
        "by_family": by_family,
        "by_topic": by_topic,
        "dimensions": {
            "by_type": by_type_rollup,
            "by_instructor": by_instructor_rollup,
            "by_syllabus_period": by_period_rollup,
        },
        "excluded_chapter_only_links": excluded_rel_count,
        "excluded_synthetic_assessments": sorted(excluded_synthetic),
        "unattributed_indeterminate_sources": unattributed_indeterminate_sources,
        "predicted_probability": UNAVAILABLE,
    }


def _exercise_part(item: dict) -> str:
    part = str(item.get("subpart") or "").strip()
    inline = re.search(r"\(([^()]+)\)\s*$", str(item.get("exercise") or ""))
    return part or (inline.group(1).strip() if inline else "")


def build_td_tp_mapping(
    question_bank: list[dict[str, Any]],
    families: list[dict[str, Any]],
    course_map: dict[str, Any] | None = None,
    *,
    explicit_bridges: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build explicit TD/TP transfer bridges naming every change without fabricating missing links (D04)."""
    qs_by_family: dict[str, list[dict[str, Any]]] = {}
    q_by_id: dict[str, dict[str, Any]] = {}
    for q in question_bank:
        scope = str(q.get("final_scope") or "in_scope").strip().casefold()
        if scope == "excluded":
            continue
        qid = str(q.get("canonical_id") or "").strip()
        if qid:
            q_by_id[qid] = q
        fid = str(q.get("family_id") or "").strip()
        if fid:
            qs_by_family.setdefault(fid, []).append(q)

    bridges: list[dict[str, Any]] = []
    covered_families: set[str] = set()
    seen_bridge_keys: set[tuple[str, str, str, str]] = set()
    seq = 1

    # 1. Explicit validated bridges (preferred when supplied by synthesis/main agent)
    for eb in explicit_bridges or ():
        if not isinstance(eb, dict):
            continue
        fid = str(eb.get("family_id") or "").strip()
        target_qids = [str(x).strip() for x in (eb.get("target_question_ids") or ()) if str(x).strip()]
        tgt_item = q_by_id.get(target_qids[0], {}) if target_qids else {}
        src_kind = str(eb.get("source_kind") or ("tp" if eb.get("tp_id") else "td")).strip().casefold()
        src_ref = str(eb.get("source_ref") or eb.get("td_id") or eb.get("tp_id") or "").strip()
        rel_kind = eb.get("relationship")
        changes = eb.get("changes")
        src_meta = {
            "id": src_ref or "unknown",
            **{
                k: eb[k]
                for k in ("action", "technique", "method", "input", "direction", "condition", "constraint", "constraints", "representation", "proof")
                if k in eb
            },
        }
        rel = classify_relationship(
            src_meta,
            tgt_item or {"id": target_qids[0] if target_qids else fid},
            declared_kind=str(rel_kind) if rel_kind else None,
            changes=changes,
            component_ids=eb.get("component_ids"),
            component_families=eb.get("component_families"),
            combined_family_id=eb.get("combined_family_id"),
            evidence=str(eb.get("evidence") or ""),
            confidence=str(eb.get("confidence") or "medium"),
        )
        key = (fid, src_kind, src_ref, _exercise_part(eb))
        seen_bridge_keys.add(key)
        covered_families.add(fid)
        bridges.append({
            "bridge_id": str(eb.get("bridge_id") or f"BRG-{seq:03d}"),
            "family_id": fid,
            "target_question_ids": target_qids,
            "source_kind": src_kind,
            "source_ref": src_ref,
            "exam_format": eb.get("exam_format") or eb.get("question_format") or eb.get("format"),
            "subpart": eb.get("subpart"),
            "exercise": eb.get("exercise"),
            "source_id": eb.get("source_id"),
            "locator": eb.get("locator"),
            "span": eb.get("span"),
            "relationship": rel["relationship"],
            "counts_for_recurrence": rel["counts_for_recurrence"],
            "changes": rel["changes"],
            "component_ids": rel["component_ids"],
            "combined_family_id": rel["combined_family_id"],
            "prerequisites": list(eb.get("prerequisites") or ()),
            "evidence": rel["evidence"],
            "confidence": rel["confidence"],
            "transfer_training_required": rel["relationship"] in {"modified_repetition", "combined_repetition"},
        })
        seq += 1

    # 2. Derive bridges from question_bank td_tp_links not already covered explicitly
    for fam in families:
        fid = str(fam.get("family_id") or "").strip()
        if not fid:
            continue
        f_qs = qs_by_family.get(fid, [])
        for q in f_qs:
            for lnk in (q.get("td_tp_links") or ()):
                if not isinstance(lnk, dict):
                    continue
                src_kind = "tp" if lnk.get("tp_id") else ("worked_example" if lnk.get("example_id") else "td")
                src_ref = str(lnk.get("td_id") or lnk.get("tp_id") or lnk.get("example_id") or lnk.get("locator") or "").strip()
                key = (fid, src_kind, src_ref, _exercise_part(lnk))
                if key in seen_bridge_keys:
                    continue
                detected = _detect_item_changes(lnk, q)
                declared = lnk.get("relationship")
                changes_arg = lnk.get("changes") if lnk.get("changes") is not None else (detected if detected else None)
                rel = classify_relationship(
                    {**lnk, "id": src_ref or "unknown"},
                    q,
                    declared_kind=str(declared) if declared else ("modified_repetition" if detected else "exact_repetition"),
                    changes=changes_arg,
                    evidence=str(lnk.get("evidence") or f"linked from course map ({src_ref})"),
                    confidence=str(lnk.get("confidence") or "medium"),
                )
                seen_bridge_keys.add(key)
                covered_families.add(fid)
                bridges.append({
                    "bridge_id": f"BRG-{seq:03d}",
                    "family_id": fid,
                    "target_question_ids": [str(q.get("canonical_id") or "")],
                    "source_kind": src_kind,
                    "source_ref": src_ref,
                    "exam_format": lnk.get("exam_format") or lnk.get("question_format") or lnk.get("format"),
                    "subpart": lnk.get("subpart"),
                    "exercise": lnk.get("exercise"),
                    "source_id": lnk.get("source_id"),
                    "locator": lnk.get("locator"),
                    "span": lnk.get("span"),
                    "relationship": rel["relationship"],
                    "counts_for_recurrence": rel["counts_for_recurrence"],
                    "changes": rel["changes"],
                    "component_ids": rel["component_ids"],
                    "combined_family_id": rel["combined_family_id"],
                    "prerequisites": list(q.get("prerequisites") or ()),
                    "evidence": rel["evidence"],
                    "confidence": rel["confidence"],
                    "transfer_training_required": rel["relationship"] in {"modified_repetition", "combined_repetition"},
                })
                seq += 1

    # 3. Also check course_map TD/TP links matching family topic_ids (for no-exam or curriculum-grounded families)
    if isinstance(course_map, dict):
        topics_by_id = {
            str(t.get("topic_id")): t
            for t in (course_map.get("topics") or ())
            if isinstance(t, dict) and t.get("topic_id") and not t.get("excluded")
        }
        for fam in families:
            fid = str(fam.get("family_id") or "").strip()
            if not fid or fid in covered_families:
                continue
            for tid in (fam.get("topic_ids") or ()):
                topic = topics_by_id.get(str(tid))
                if not topic:
                    continue
                for kind, field, id_key in (("td", "td_links", "td_id"), ("tp", "tp_links", "tp_id")):
                    for lnk in (topic.get(field) or ()):
                        if not isinstance(lnk, dict):
                            continue
                        src_ref = str(lnk.get(id_key) or lnk.get("locator") or "").strip()
                        key = (fid, kind, src_ref, _exercise_part(lnk))
                        if key in seen_bridge_keys:
                            continue
                        seen_bridge_keys.add(key)
                        covered_families.add(fid)
                        bridges.append({
                            "bridge_id": f"BRG-{seq:03d}",
                            "family_id": fid,
                            "target_question_ids": [str(q.get("canonical_id") or "") for q in qs_by_family.get(fid, ())],
                            "source_kind": kind,
                            "source_ref": src_ref,
                            "exam_format": lnk.get("exam_format") or lnk.get("question_format") or lnk.get("format"),
                            "subpart": lnk.get("subpart"),
                            "exercise": lnk.get("exercise"),
                            "source_id": lnk.get("source_id"),
                            "locator": lnk.get("locator"),
                            "span": lnk.get("span"),
                            "relationship": "exact_repetition",
                            "counts_for_recurrence": True,
                            "changes": [],
                            "component_ids": [],
                            "combined_family_id": None,
                            "prerequisites": list(topic.get("prerequisites") or ()),
                            "evidence": f"curriculum link for topic {tid}",
                            "confidence": "medium",
                            "transfer_training_required": False,
                        })
                        seq += 1

    unmatched: list[dict[str, Any]] = []
    for fam in families:
        fid = str(fam.get("family_id") or "").strip()
        if fid and fid not in covered_families:
            unmatched.append({
                "family_id": fid,
                "label": fam.get("label", fid),
                "reason": "no matching TD/TP link in course map",
            })

    return {
        "schema_version": SYNTHESIS_SCHEMA_VERSION,
        "bridges": bridges,
        "unmatched": unmatched,
    }


def _derive_default_pattern_label(questions: list[dict[str, Any]], family_id: str) -> str:
    rep = questions[0] if questions else {}
    explicit = str(rep.get("pattern_label") or "").strip()
    if explicit:
        return explicit
    action = str(rep.get("action") or "").strip().replace("_", " ")
    technique = str(rep.get("technique") or "").strip().replace("_", " ")
    constraints = [str(c).strip() for c in (rep.get("constraints") or ()) if str(c).strip()]
    if action and technique:
        base = f"{action.capitalize()} {technique}"
        if constraints:
            base = f"{base} ({', '.join(constraints[:2])})"
        return base
    if technique:
        return technique
    if action:
        return action
    return family_id


def _build_exercise_patterns(
    question_bank: list[dict[str, Any]],
    *,
    family_overrides: dict[str, dict[str, Any]] | None = None,
    relationship_overrides: list[dict[str, Any]] | None = None,
    raw_similarity_links: list[dict[str, Any]] | None = None,
    course_map: dict[str, Any] | None = None,
    curriculum_priorities: dict[str, Any] | None = None,
    is_no_exam: bool = False,
) -> dict[str, Any]:
    overrides = family_overrides or {}
    q_by_id = {str(q.get("canonical_id") or ""): q for q in question_bank if q.get("canonical_id")}

    # Group eligible questions (plus guidance-excluded historical questions) by effective family_id
    by_fid: dict[str, list[dict[str, Any]]] = {}
    guidance_excl_topics: dict[str, dict[str, Any]] = {}
    for t in ((course_map or {}).get("topics") or ()):
        if isinstance(t, dict) and t.get("topic_id") and _is_guidance_excluded(t):
            guidance_excl_topics[str(t["topic_id"]).strip()] = t
    for q in question_bank:
        scope = str(q.get("final_scope") or "in_scope").strip().casefold()
        if scope == "excluded" and not _is_guidance_excluded(q):
            continue
        fid = _effective_family_id(q)
        if not fid:
            continue
        by_fid.setdefault(fid, []).append(q)

    # In no-exam mode, synthesize families from curriculum_priorities / family_overrides / course_map topics
    if not by_fid and is_no_exam and isinstance(curriculum_priorities, dict):
        topics_by_id = {
            str(t.get("topic_id")): t
            for t in ((course_map or {}).get("topics") or ())
            if isinstance(t, dict) and t.get("topic_id")
        }
        for pri in curriculum_priorities.get("priorities") or ():
            if not isinstance(pri, dict):
                continue
            tid = str(pri.get("topic_id") or "").strip()
            if not tid:
                continue
            fid = str(pri.get("family_id") or f"FAM-{tid}").strip()
            ov = overrides.get(fid) or {}
            topic_meta = topics_by_id.get(tid, {})
            methods = [str(m).strip() for m in (pri.get("required_methods") or topic_meta.get("required_methods") or ()) if str(m).strip()]
            raw_label = str(ov.get("label") or "").strip()
            if not raw_label:
                title = str(pri.get("title") or tid).strip()
                method_phrase = f" using {methods[0]}" if methods else ""
                raw_label = f"Solve {title}{method_phrase}"
            label_info = validate_pattern_label(
                raw_label,
                action=str(ov.get("action") or "solve"),
                method=str(ov.get("method") or (methods[0] if methods else "")),
                constraints=ov.get("constraints"),
            )
            by_fid[fid] = []
            overrides = {
                **overrides,
                fid: {
                    **ov,
                    "label": label_info["label"],
                    "topic_ids": list(ov.get("topic_ids") or [tid]),
                    "prerequisites": list(ov.get("prerequisites") or pri.get("prerequisites") or ()),
                    "methods": list(ov.get("methods") or methods),
                    "curriculum_priority": pri,
                },
            }

    # Ensure any explicitly supplied family_overrides are validated and included if tied to known items
    for fid in sorted(set(by_fid.keys()) | set(overrides.keys())):
        if fid not in by_fid:
            continue
        ov = overrides.get(fid) or {}
        qs = by_fid[fid]
        raw_label = str(ov.get("label") or _derive_default_pattern_label(qs, fid)).strip()
        action_hint = str(ov.get("action") or (qs[0].get("action") if qs else "") or "")
        method_hint = str(
            ov.get("method")
            or (qs[0].get("technique") if qs else "")
            or ((ov.get("methods") or [""])[0])
        )
        constraints_hint = list(ov.get("constraints") or ())
        if not constraints_hint:
            seen_c: list[str] = []
            for q in qs:
                for c in (q.get("constraints") or ()):
                    cs = str(c).strip()
                    if cs and cs not in seen_c:
                        seen_c.append(cs)
            constraints_hint = seen_c
        # Reject vague chapter-only labels strictly
        validate_pattern_label(
            raw_label,
            action=action_hint,
            method=method_hint,
            constraints=constraints_hint,
        )

    # Validate relationships from overrides and reconciled question_similarity_links
    validated_relationships: list[dict[str, Any]] = []
    combined_family_meta: dict[str, dict[str, Any]] = {}

    raw_rels = list(relationship_overrides or ()) + list(raw_similarity_links or ())
    for rel in raw_rels:
        if not isinstance(rel, dict):
            continue
        from_id = str(rel.get("from_id") or "").strip()
        to_id = str(rel.get("to_id") or "").strip()
        src_item = q_by_id.get(from_id, {"id": from_id or "unknown"})
        tgt_item = q_by_id.get(to_id, {"id": to_id or "unknown"})
        raw_kind = rel.get("relationship") or rel.get("kind")
        if raw_kind == "question_similarity":
            raw_kind = "chapter_only_similarity"
        validated = classify_relationship(
            src_item,
            tgt_item,
            declared_kind=str(raw_kind) if raw_kind else None,
            changes=rel.get("changes"),
            component_ids=rel.get("component_ids"),
            component_families=rel.get("component_families"),
            combined_family_id=rel.get("combined_family_id"),
            evidence=str(rel.get("evidence") or ""),
            confidence=str(rel.get("confidence") or "unknown"),
        )
        validated_relationships.append(validated)
        if validated["relationship"] == "combined_repetition" and validated["combined_family_id"]:
            combined_family_meta[validated["combined_family_id"]] = {
                "component_ids": list(validated["component_ids"]),
                "component_families": list(validated["component_families"]),
            }

    families: list[dict[str, Any]] = []
    for fid in sorted(by_fid.keys()):
        qs = by_fid[fid]
        ov = overrides.get(fid) or {}
        raw_label = str(ov.get("label") or _derive_default_pattern_label(qs, fid)).strip()
        action_hint = str(ov.get("action") or (qs[0].get("action") if qs else "") or "")
        method_hint = str(
            ov.get("method")
            or (qs[0].get("technique") if qs else "")
            or ((ov.get("methods") or [""])[0])
        )
        constraints = sorted(
            {
                str(c).strip()
                for c in (
                    list(ov.get("constraints") or ())
                    + [c for q in qs for c in (q.get("constraints") or ())]
                )
                if str(c).strip()
            }
        )
        label_info = validate_pattern_label(
            raw_label,
            action=action_hint,
            method=method_hint,
            constraints=constraints,
            output_desc=str(ov.get("expected_output") or ""),
        )
        topic_ids = sorted(
            {
                str(t).strip()
                for t in (
                    list(ov.get("topic_ids") or ())
                    + [t for q in qs for t in _effective_topic_ids(q)]
                )
                if str(t).strip()
            }
        )
        fam_excluded_by_guidance = bool(
            _is_guidance_excluded(ov)
            or (qs and all(str(q.get("final_scope") or "").strip().casefold() == "excluded" and _is_guidance_excluded(q) for q in qs))
            or any(tid in guidance_excl_topics for tid in topic_ids)
        )
        fam_exclusion_reason = None
        if fam_excluded_by_guidance:
            fam_exclusion_reason = (
                str(ov.get("exclusion_reason") or "").strip()
                or next((str(guidance_excl_topics[tid].get("exclusion_reason") or "").strip() for tid in topic_ids if tid in guidance_excl_topics and guidance_excl_topics[tid].get("exclusion_reason")), "")
                or next((str(q.get("scope_reason") or "").strip() for q in qs if q.get("scope_reason")), "")
                or "excluded by exam guidance"
            )
        prereqs = sorted(
            {
                str(p).strip()
                for p in (
                    list(ov.get("prerequisites") or ())
                    + [p for q in qs for p in (q.get("prerequisites") or ())]
                )
                if str(p).strip()
            }
        )
        variants = sorted(
            {str(q.get("variant_id")).strip() for q in qs if q.get("variant_id")}
            | {str(v).strip() for v in (ov.get("variants") or ()) if str(v).strip()}
        )
        common_mistakes = [str(m).strip() for m in (ov.get("common_mistakes") or ()) if str(m).strip()]
        chapters = sorted(
            {
                str(q.get("chapter")).strip()
                for q in qs
                if q.get("chapter")
            }
            | ({str(ov["chapter"]).strip()} if ov.get("chapter") else set())
        )
        is_combined = bool(ov.get("is_combined") or fid in combined_family_meta)
        comb_info = combined_family_meta.get(fid, {})
        comp_ids = list(ov.get("component_ids") or comb_info.get("component_ids") or ())
        comp_fams = list(ov.get("component_families") or comb_info.get("component_families") or ())
        # Separate exposure tracking: never expose held prompt text in catalog entries
        question_ids = sorted(str(q.get("canonical_id") or "") for q in qs if q.get("canonical_id"))
        held_qids = sorted(
            str(q.get("canonical_id") or "")
            for q in qs
            if q.get("exposure_state") == "held" and q.get("canonical_id")
        )
        families.append({
            "family_id": fid,
            "label": label_info["label"],
            "chapter": chapters[0] if chapters else None,
            "subtopic": ov.get("subtopic"),
            "topic_ids": topic_ids,
            "action": label_info["action_verb"],
            "method": method_hint or None,
            "modality": str(ov.get("modality") or label_info["modality"]),
            "recursion_style": str(ov.get("recursion_style") or label_info["recursion_style"]),
            "variants": variants,
            "constraints": constraints,
            "common_mistakes": common_mistakes,
            "prerequisites": prereqs,
            "is_combined": is_combined,
            "component_ids": comp_ids,
            "component_families": comp_fams,
            "question_ids": question_ids,
            "held_question_ids": held_qids,
            "excluded_by_guidance": fam_excluded_by_guidance,
            "exclusion_reason": fam_exclusion_reason,
            "confidence": str(
                ov.get("confidence")
                or (qs[0].get("confidence") if qs and qs[0].get("confidence") else "unknown")
            ),
            "_curriculum_priority": ov.get("curriculum_priority"),
        })

    return {
        "schema_version": SYNTHESIS_SCHEMA_VERSION,
        "families": families,
        "relationships": validated_relationships,
    }


def build_instructor_grading_notes(
    reconciled: dict[str, Any],
    course_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract evidenced presentation, method, notation, and partial-credit rules plus conflicts."""
    presentation_rules: list[dict[str, Any]] = []
    method_rules: list[dict[str, Any]] = []
    notation_conventions: list[dict[str, Any]] = []
    partial_credit_rules: list[dict[str, Any]] = []
    disputed_answers: list[dict[str, Any]] = []
    verified_errors: list[dict[str, Any]] = []

    for q in reconciled.get("question_bank") or ():
        if not isinstance(q, dict):
            continue
        cid = str(q.get("canonical_id") or "")
        is_held = q.get("exposure_state") == "held"
        for g in q.get("grading") or ():
            if not isinstance(g, dict):
                continue
            loc = g.get("evidence_locator") or g.get("locator") or q.get("source_locator")
            if g.get("partial_credit"):
                partial_credit_rules.append({
                    "canonical_id": cid,
                    "rule": str(g["partial_credit"]),
                    "evidence_locator": loc,
                    "confirmed": True,
                })
            if g.get("method_requirements"):
                method_rules.append({
                    "canonical_id": cid,
                    "rule": str(g["method_requirements"]),
                    "evidence_locator": loc,
                    "confirmed": True,
                })
            if g.get("presentation"):
                presentation_rules.append({
                    "canonical_id": cid,
                    "rule": str(g["presentation"]),
                    "evidence_locator": loc,
                    "confirmed": True,
                })
            if g.get("notation") or g.get("conventions"):
                notation_conventions.append({
                    "canonical_id": cid,
                    "convention": str(g.get("notation") or g.get("conventions")),
                    "evidence_locator": loc,
                    "source_type": "grading_rubric",
                    "labeled_as_error": False,
                })

        for ans in q.get("answers") or ():
            if not isinstance(ans, dict):
                continue
            status = str(ans.get("audit_status") or "").strip().casefold()
            if status in {"disputed", "ambiguous_statement", "incomplete_correction"}:
                disputed_answers.append({
                    "canonical_id": cid,
                    "answer_id": ans.get("answer_id"),
                    "audit_status": status,
                    "summary": "[redacted: held item]" if is_held else str(ans.get("summary") or ""),
                    "locator": ans.get("locator") or q.get("source_locator"),
                    "held": is_held,
                })
            elif status in {"math_error", "logic_error", "mathematical_error", "logical_error"}:
                verified_errors.append({
                    "canonical_id": cid,
                    "answer_id": ans.get("answer_id"),
                    "category": status,
                    "summary": "[redacted: held item]" if is_held else str(ans.get("summary") or ""),
                    "locator": ans.get("locator") or q.get("source_locator"),
                    "held": is_held,
                })
            elif status == "instructor_convention":
                notation_conventions.append({
                    "canonical_id": cid,
                    "convention": "[redacted: held item]" if is_held else str(ans.get("summary") or ""),
                    "evidence_locator": ans.get("locator") or q.get("source_locator"),
                    "source_type": "instructor_convention",
                    "labeled_as_error": False,
                })

    if isinstance(course_map, dict):
        for term in course_map.get("terminology") or ():
            if isinstance(term, dict) and term.get("term"):
                notation_conventions.append({
                    "term": str(term["term"]),
                    "convention": str(term.get("definition") or ""),
                    "evidence_locator": term.get("locator"),
                    "source_type": "course_terminology",
                    "labeled_as_error": False,
                })
        for rub in course_map.get("rubrics") or ():
            if isinstance(rub, dict):
                partial_credit_rules.append({
                    "rule": str(rub.get("text") or rub.get("rule") or ""),
                    "evidence_locator": rub.get("locator"),
                    "confirmed": True,
                })
        for ann in course_map.get("announcements") or ():
            if isinstance(ann, dict) and ann.get("text"):
                method_rules.append({
                    "rule": str(ann["text"]),
                    "topic_ids": list(ann.get("topic_ids") or ()),
                    "evidence_locator": ann.get("locator"),
                    "confirmed": True,
                    "source_type": "announcement",
                })

    return {
        "schema_version": SYNTHESIS_SCHEMA_VERSION,
        "presentation_rules": presentation_rules,
        "method_rules": method_rules,
        "notation_conventions": notation_conventions,
        "partial_credit_rules": partial_credit_rules,
        "disputed_answers": disputed_answers,
        "verified_errors": verified_errors,
        "mark_conflicts": copy.deepcopy(reconciled.get("mark_conflicts") or []),
    }


def _topological_family_order(families: list[dict[str, Any]]) -> list[str]:
    topic_to_fams: dict[str, list[str]] = {}
    for fam in families:
        fid = fam["family_id"]
        for tid in fam.get("topic_ids") or ():
            topic_to_fams.setdefault(tid, []).append(fid)

    deps: dict[str, set[str]] = {fam["family_id"]: set() for fam in families}
    for fam in families:
        fid = fam["family_id"]
        for p_tid in fam.get("prerequisites") or ():
            for p_fid in topic_to_fams.get(p_tid, ()):
                if p_fid != fid:
                    deps[fid].add(p_fid)

    ordered: list[str] = []
    remaining = set(deps.keys())
    while remaining:
        ready = sorted(fid for fid in remaining if not (deps[fid] & remaining))
        if not ready:
            # Break cycles deterministically without hiding them from upstream course_map validation
            ready = [sorted(remaining)[0]]
        for fid in ready:
            ordered.append(fid)
            remaining.remove(fid)
    return ordered


def _split_guidance_tokens(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned or cleaned.casefold() in {"none", "n/a", "no", "null"}:
            return []
        return [tok.strip() for tok in re.split(r"[,;\n]+", cleaned) if tok.strip()]
    if isinstance(raw, (list, tuple, set)):
        out: list[str] = []
        for item in raw:
            if isinstance(item, dict):
                val = item.get("topic_id") or item.get("family_id") or item.get("id") or item.get("title") or item.get("name")
                if val:
                    out.append(str(val).strip())
            elif item is not None and str(item).strip():
                out.append(str(item).strip())
        return out
    return []


def _normalize_exam_guidance(
    exam_guidance: dict[str, Any] | None,
    profile: dict[str, Any] | None = None,
    course_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize structured or intake-derived exam guidance without mutating historical counts."""
    prof = profile if isinstance(profile, dict) else {}
    g = exam_guidance if isinstance(exam_guidance, dict) else {}

    topic_lookup: dict[str, str] = {}
    for t in ((course_map or {}).get("topics") or ()):
        if isinstance(t, dict) and t.get("topic_id"):
            tid = str(t["topic_id"]).strip()
            topic_lookup[tid.casefold()] = tid
            title = str(t.get("title") or "").strip()
            if title:
                topic_lookup[title.casefold()] = tid

    def _resolve_topics(tokens: list[str]) -> set[str]:
        resolved: set[str] = set()
        for tok in tokens:
            low = tok.casefold()
            if low in topic_lookup:
                resolved.add(topic_lookup[low])
            else:
                matched = False
                for key, tid in topic_lookup.items():
                    if len(low) >= 4 and (low in key or key in low):
                        resolved.add(tid)
                        matched = True
                if not matched:
                    resolved.add(tok)
        return resolved

    prof_msg = str(
        g.get("professor_messages")
        if g.get("professor_messages") is not None
        else (prof.get("professor_messages") or "")
    ).strip()
    if prof_msg.casefold() in {"none", "n/a", "no"}:
        prof_msg = ""

    raw_excl_topics = _split_guidance_tokens(g.get("excluded_topics")) + _split_guidance_tokens(g.get("exclusions"))
    if not raw_excl_topics and prof.get("exclusions") is not None:
        raw_excl_topics = _split_guidance_tokens(prof.get("exclusions"))
    excluded_topics = _resolve_topics(raw_excl_topics)
    excluded_families = set(_split_guidance_tokens(g.get("excluded_families")))

    raw_emph_topics = _split_guidance_tokens(g.get("emphasized_topics")) + _split_guidance_tokens(g.get("priority_topics"))
    emphasized_topics = _resolve_topics(raw_emph_topics)
    emphasized_families = set(_split_guidance_tokens(g.get("emphasized_families")) + _split_guidance_tokens(g.get("priority_families")))

    exam_format = str(g.get("exam_format") or prof.get("exam_format") or "unknown").strip() or "unknown"
    hints = _split_guidance_tokens(g.get("hints"))
    scope_topics = _split_guidance_tokens(g.get("scope_topics") if g.get("scope_topics") is not None else prof.get("scope_topics"))

    scope_topics = [topic for topic in scope_topics if topic.casefold() not in {"confirmed_syllabus", "unknown", "all"}]
    return {
        "professor_messages": prof_msg,
        "emphasized_topics": sorted(emphasized_topics),
        "emphasized_families": sorted(emphasized_families),
        "excluded_topics": sorted(excluded_topics),
        "excluded_families": sorted(excluded_families),
        "exam_format": exam_format,
        "hints": hints,
        "scope_topics": sorted(_resolve_topics(scope_topics)),
        "has_guidance": bool(
            prof_msg
            or emphasized_topics
            or emphasized_families
            or excluded_topics
            or excluded_families
            or hints
            or scope_topics
            or (exam_format.casefold() not in {"unknown", ""})
        ),
    }


def rank_priorities(
    families: list[dict[str, Any]],
    frequency_matrix: dict[str, Any],
    td_tp_mapping: dict[str, Any],
    marks_allocation: dict[str, Any],
    *,
    course_map: dict[str, Any] | None = None,
    curriculum_priorities: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    exam_guidance: dict[str, Any] | None = None,
    regime: dict[str, Any] | None = None,
    task_links: dict[str, list[str]] | None = None,
    omissions: dict[str, dict[str, Any]] | None = None,
    completed_evidence: dict[str, list[str]] | None = None,
    exclusions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Rank exercise families using reasoned tiers without hardcoded weights or fabricated probabilities (D09)."""
    prof = profile if isinstance(profile, dict) else {}
    norm_guidance = _normalize_exam_guidance(exam_guidance, prof, course_map)
    g_emph_topics = set(norm_guidance["emphasized_topics"])
    g_emph_fams = set(norm_guidance["emphasized_families"])
    g_excl_topics = set(norm_guidance["excluded_topics"])
    g_excl_fams = set(norm_guidance["excluded_families"])
    mastered = {str(x) for x in (prof.get("mastered_topics") or ())}
    weak = {str(x) for x in (prof.get("weak_topics") or ())}
    is_no_exam = bool(
        (isinstance(regime, dict) and regime.get("is_no_exam"))
        or (isinstance(curriculum_priorities, dict) and curriculum_priorities.get("is_no_exam"))
    )

    bridges_by_fid: dict[str, list[dict[str, Any]]] = {}
    for br in td_tp_mapping.get("bridges") or ():
        bridges_by_fid.setdefault(str(br.get("family_id") or ""), []).append(br)
    unmatched_fids = {str(u.get("family_id") or "") for u in (td_tp_mapping.get("unmatched") or ())}

    # Compute prerequisite leverage across families
    topic_dependents: dict[str, int] = {}
    for fam in families:
        for p_tid in fam.get("prerequisites") or ():
            topic_dependents[p_tid] = topic_dependents.get(p_tid, 0) + 1

    freq_by_fid = frequency_matrix.get("by_family") or {}
    marks_by_fid = marks_allocation.get("by_family") or {}
    t_links = task_links or {}
    omit_map = omissions or {}
    comp_map = completed_evidence or {}

    priorities: list[dict[str, Any]] = []
    coverage_gaps: list[dict[str, Any]] = []

    if is_no_exam:
        # Strictly ground priorities in curriculum evidence; keep historical measures "unavailable"
        curr_pri_by_tid = {
            str(p.get("topic_id")): p
            for p in ((curriculum_priorities or {}).get("priorities") or ())
            if isinstance(p, dict) and p.get("topic_id")
        }
        for fam in families:
            fid = fam["family_id"]
            cpri = fam.get("_curriculum_priority")
            if not cpri and fam.get("topic_ids"):
                cpri = curr_pri_by_tid.get(fam["topic_ids"][0])
            cpri = cpri or {}
            tier = str(cpri.get("tier") or "partial")
            if tier == "supporting":
                tier = "partial"
            ev_links = list(cpri.get("evidence_links") or ())
            if not ev_links:
                for br in bridges_by_fid.get(fid, ()):
                    ev_links.append({
                        "evidence_type": f"{br['source_kind']}_bridge",
                        "id": br.get("source_ref"),
                        "locator": br.get("locator"),
                    })
            omit_rec = omit_map.get(fid)
            tids_no_exam = list(fam.get("topic_ids") or ())
            g_excl = bool(
                fam.get("excluded_by_guidance")
                or fid in g_excl_fams
                or any(t in g_excl_topics for t in tids_no_exam)
            )
            g_emph = (not g_excl) and bool(
                fid in g_emph_fams or any(t in g_emph_topics for t in tids_no_exam)
            )
            if not omit_rec and g_excl:
                omit_rec = {
                    "reason": str(fam.get("exclusion_reason") or "excluded by exam guidance"),
                    "source": "exam_guidance",
                    "excluded_by_guidance": True,
                }
            if omit_rec:
                tier = "omitted"
            elif g_emph:
                tier = "core"
            reason_txt = str(
                cpri.get("tier_reason")
                or "grounded in curriculum evidence (learning outcomes, TD repetitions, TP deliverables, rubrics, announcements)"
            )
            if g_excl:
                reason_txt += "; excluded by upcoming exam guidance"
            elif g_emph:
                reason_txt += "; emphasized by upcoming exam guidance"
            priorities.append({
                "family_id": fid,
                "label": fam["label"],
                "topic_ids": tids_no_exam,
                "tier": tier,
                "high_value": tier in HIGH_VALUE_TIERS,
                "tier_reason": reason_txt,
                "guidance_emphasized": g_emph,
                "guidance_excluded": g_excl,
                "guidance_impact": "excluded" if g_excl else ("emphasized" if g_emph else "none"),
                "prerequisites": list(fam.get("prerequisites") or ()),
                "curriculum_evidence": copy.deepcopy(cpri.get("curriculum_evidence") or {}),
                "historical_measures": {
                    "frequency": UNAVAILABLE,
                    "observed_marks": UNAVAILABLE,
                    "exam_years": UNAVAILABLE,
                    "historical_rubric": UNAVAILABLE,
                    "past_instructor": UNAVAILABLE,
                    "grade_distribution": UNAVAILABLE,
                },
                "evidence_links": ev_links,
                "source_ids": sorted({str(l.get("source_id")) for l in ev_links if l.get("source_id")}),
                "task_ids": list(t_links.get(fid) or ()),
                "completed_evidence": list(comp_map.get(fid) or ()),
                "omission": copy.deepcopy(omit_rec) if omit_rec else None,
                "is_combined": bool(fam.get("is_combined")),
                "component_ids": list(fam.get("component_ids") or ()),
                "component_families": list(fam.get("component_families") or ()),
                "confidence": str(cpri.get("confidence") or fam.get("confidence") or "medium"),
                "practice_blueprint": {
                    "worked_example_recommended": True,
                    "independent_variant_recommended": True,
                    "transfer_task_recommended": bool(bridges_by_fid.get(fid)),
                    "combined_practice_required": bool(fam.get("is_combined")),
                },
            })
            if fid in unmatched_fids:
                coverage_gaps.append({
                    "kind": "missing_td_tp_bridge",
                    "family_id": fid,
                    "detail": "no matching TD/TP link in course map",
                })

        tier_rank = {"core": 0, "high": 1, "partial": 2, "optional": 3, "omitted": 4}
        priorities.sort(
            key=lambda p: (
                tier_rank.get(p["tier"], 9),
                0 if p.get("guidance_emphasized") else 1,
                -sum(1 for t in p["topic_ids"] if t in weak),
                -sum(topic_dependents.get(t, 0) for t in p["topic_ids"]),
                p["family_id"],
            )
        )
        exec_order = _topological_family_order(families)
        for rank, item in enumerate(priorities, start=1):
            item["rank"] = rank
            item["execution_position"] = exec_order.index(item["family_id"]) + 1 if item["family_id"] in exec_order else rank

        return {
            "schema_version": SYNTHESIS_SCHEMA_VERSION,
            "is_no_exam": True,
            "evidence_used": list((curriculum_priorities or {}).get("evidence_used") or ()),
            "evidence_disclosure": str(
                (curriculum_priorities or {}).get("evidence_disclosure")
                or "Priorities grounded strictly in curriculum evidence; historical exam measures are unavailable."
            ),
            "exam_guidance": norm_guidance,
            "historical_measures": {
                "frequency": UNAVAILABLE,
                "observed_marks": UNAVAILABLE,
                "exam_years": UNAVAILABLE,
                "historical_rubric": UNAVAILABLE,
                "past_instructor": UNAVAILABLE,
                "grade_distribution": UNAVAILABLE,
            },
            "priorities": priorities,
            "execution_order": exec_order,
            "coverage_gaps": coverage_gaps,
            "exclusions": copy.deepcopy(exclusions or []),
            "weights_policy": "reasoned_tiers_no_hardcoded_weights",
        }

    # Exam / mixed mode: reasoned ordinal tiers without hardcoded cross-subject weights
    for fam in families:
        fid = fam["family_id"]
        f_entry = freq_by_fid.get(fid) or {}
        m_entry = marks_by_fid.get(fid) or {}
        fam_bridges = bridges_by_fid.get(fid, [])
        tids = list(fam.get("topic_ids") or ())
        is_mastered = bool(tids) and all(t in mastered for t in tids)
        is_weak = any(t in weak for t in tids)
        prereq_lev = sum(topic_dependents.get(t, 0) for t in tids)
        present_sittings = int(f_entry.get("total_present_sittings", 0))
        readable_sittings = int(f_entry.get("total_readable_sittings", 0))
        indet_sittings = int(f_entry.get("total_indeterminate_sittings", 0))
        is_recurring = bool(f_entry.get("is_recurring_any_cohort"))
        direct_marks = float(m_entry.get("direct_marks", 0) or 0)
        shared_bound = float(m_entry.get("shared_marks_upper_bound", 0) or 0)
        has_marks = direct_marks > 0 or shared_bound > 0
        latest_years = [c["latest_year"] for c in (f_entry.get("cohorts") or ()) if c.get("latest_year") is not None]
        latest_year = max(latest_years) if latest_years else None
        needs_transfer = any(b.get("transfer_training_required") for b in fam_bridges)

        reasons: list[str] = []
        if present_sittings > 1 and len(f_entry.get("cohorts") or []) > 1:
            reasons.append("recurring within comparable exams" if is_recurring else "observed in separate cohorts")
        elif is_recurring:
            reasons.append(f"recurring across {present_sittings} of {readable_sittings} readable sitting(s)")
        elif present_sittings == 1:
            reasons.append("observed once (single observation; not claimed as recurring)")
        else:
            reasons.append("no confirmed readable occurrence")

        if direct_marks > 0:
            reasons.append(f"{_clean_num(direct_marks)} direct mark(s) observed")
        if shared_bound > 0:
            pools = ", ".join(m_entry.get("shared_pool_ids") or ())
            reasons.append(f"participates in shared mark pool(s) {pools} (up to {_clean_num(shared_bound)}, not exclusive)")
        if latest_year is not None:
            reasons.append(f"latest observed year {latest_year}")
        if prereq_lev > 0:
            reasons.append(f"prerequisite for {prereq_lev} downstream topic(s)")
        if is_weak:
            reasons.append("flagged as weak topic in student profile")
        if is_mastered:
            reasons.append("reported as mastered in student profile")
        if needs_transfer:
            reasons.append("requires transfer practice across changed TD/TP conditions")
        if fam.get("is_combined"):
            reasons.append("combined repetition requiring combined practice or explicit missing-transfer disclosure")
        if indet_sittings > 0:
            reasons.append(f"{indet_sittings} indeterminate sitting(s) limit confidence")
            coverage_gaps.append({
                "kind": "indeterminate_sittings",
                "family_id": fid,
                "count": indet_sittings,
                "detail": f"{indet_sittings} additional paper(s) indeterminate for {fid}",
            })
        if fid in unmatched_fids:
            coverage_gaps.append({
                "kind": "missing_td_tp_bridge",
                "family_id": fid,
                "detail": "no matching TD/TP link in course map",
            })
        if fam.get("is_combined"):
            coverage_gaps.append({
                "kind": "combined_transfer_check",
                "family_id": fid,
                "component_ids": list(fam.get("component_ids") or ()),
                "detail": "schedule at least one combined practice task or disclose missing transfer",
            })

        omit_rec = omit_map.get(fid)
        g_excl = bool(
            fam.get("excluded_by_guidance")
            or fid in g_excl_fams
            or any(t in g_excl_topics for t in tids)
        )
        g_emph = (not g_excl) and bool(
            fid in g_emph_fams or any(t in g_emph_topics for t in tids)
        )
        if not omit_rec and g_excl:
            omit_rec = {
                "reason": str(fam.get("exclusion_reason") or "excluded by exam guidance"),
                "source": "exam_guidance",
                "excluded_by_guidance": True,
            }
        if g_excl:
            reasons.append("excluded by upcoming exam guidance (historical counts preserved)")
        elif g_emph:
            reasons.append("emphasized by upcoming exam guidance")

        if omit_rec:
            tier = "omitted"
        elif g_emph:
            tier = "core"
        elif is_mastered and not is_weak and not fam.get("is_combined"):
            tier = "optional"
        elif is_recurring or (present_sittings >= 1 and (has_marks or prereq_lev > 0 or is_weak or fam.get("is_combined"))):
            tier = "core"
        elif present_sittings >= 1 or fam_bridges:
            tier = "partial"
        else:
            tier = "optional"

        source_ids = sorted(
            {
                *(str(qid) for qid in (fam.get("question_ids") or ())),
                *(str(br.get("source_ref")) for br in fam_bridges if br.get("source_ref")),
            }
        )
        priorities.append({
            "family_id": fid,
            "label": fam["label"],
            "topic_ids": tids,
            "tier": tier,
            "high_value": tier in HIGH_VALUE_TIERS,
            "tier_reason": "; ".join(reasons),
            "guidance_emphasized": g_emph,
            "guidance_excluded": g_excl,
            "guidance_impact": "excluded" if g_excl else ("emphasized" if g_emph else "none"),
            "prerequisites": list(fam.get("prerequisites") or ()),
            "factors": {
                "observed_marks": {
                    "direct_marks": _clean_num(direct_marks),
                    "shared_pool_ids": list(m_entry.get("shared_pool_ids") or ()),
                    "shared_marks_upper_bound": _clean_num(shared_bound) if shared_bound > 0 else 0,
                },
                "recurrence": {
                    "present_sittings": present_sittings,
                    "readable_sittings": readable_sittings,
                    "indeterminate_sittings": indet_sittings,
                    "is_recurring": is_recurring,
                },
                "recency": {"latest_year": latest_year},
                "instructor_continuity": "separate_cohorts",
                "syllabus_match": "in_scope",
                "current_mastery": "mastered" if is_mastered else ("weak" if is_weak else "unknown"),
                "time_to_competence": "higher_if_transfer_or_combined" if (needs_transfer or fam.get("is_combined")) else "standard",
                "transfer_to_other_exercises": "combined" if fam.get("is_combined") else ("modified_bridge" if needs_transfer else "standard"),
                "prerequisite_leverage": prereq_lev,
                "source_confidence": fam.get("confidence", "unknown"),
            },
            "evidence_links": [
                *[{"evidence_type": "question", "id": qid} for qid in (fam.get("question_ids") or ())],
                *[
                    {"evidence_type": f"{br['source_kind']}_bridge", "id": br.get("source_ref"), "locator": br.get("locator")}
                    for br in fam_bridges
                ],
            ],
            "source_ids": source_ids,
            "task_ids": list(t_links.get(fid) or ()),
            "completed_evidence": list(comp_map.get(fid) or ()),
            "omission": copy.deepcopy(omit_rec) if omit_rec else None,
            "is_combined": bool(fam.get("is_combined")),
            "component_ids": list(fam.get("component_ids") or ()),
            "component_families": list(fam.get("component_families") or ()),
            "confidence": fam.get("confidence", "unknown"),
            "practice_blueprint": {
                "worked_example_recommended": True,
                "independent_variant_recommended": True,
                "transfer_task_recommended": needs_transfer,
                "combined_practice_required": bool(fam.get("is_combined")),
            },
        })

    tier_rank = {"core": 0, "high": 1, "partial": 2, "optional": 3, "omitted": 4}
    priorities.sort(
        key=lambda p: (
            tier_rank.get(p["tier"], 9),
            0 if p.get("guidance_emphasized") else 1,
            0 if p["factors"]["recurrence"]["is_recurring"] else 1,
            -p["factors"]["recurrence"]["present_sittings"],
            -float(p["factors"]["observed_marks"]["direct_marks"]),
            -p["factors"]["prerequisite_leverage"],
            p["family_id"],
        )
    )
    exec_order = _topological_family_order(families)
    for rank, item in enumerate(priorities, start=1):
        item["rank"] = rank
        item["execution_position"] = exec_order.index(item["family_id"]) + 1 if item["family_id"] in exec_order else rank

    return {
        "schema_version": SYNTHESIS_SCHEMA_VERSION,
        "is_no_exam": False,
        "exam_guidance": norm_guidance,
        "priorities": priorities,
        "execution_order": exec_order,
        "coverage_gaps": coverage_gaps,
        "exclusions": copy.deepcopy(exclusions or []),
        "weights_policy": "reasoned_tiers_no_hardcoded_weights",
        "predicted_probability": UNAVAILABLE,
    }


def synthesize_evidence(
    reconciled: dict[str, Any] | None,
    *,
    root: str | Path | None = None,
    course_map: dict[str, Any] | None = None,
    curriculum_priorities: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    exam_guidance: dict[str, Any] | None = None,
    regime: dict[str, Any] | None = None,
    relationship_overrides: list[dict[str, Any]] | None = None,
    family_overrides: dict[str, dict[str, Any]] | None = None,
    explicit_bridges: list[dict[str, Any]] | None = None,
    task_links: dict[str, list[str]] | None = None,
    omissions: dict[str, dict[str, Any]] | None = None,
    completed_evidence: dict[str, list[str]] | None = None,
    readability_by_assessment: dict[str, str] | None = None,
    write: bool = False,
    owner_role: str = "parent",
) -> dict[str, dict[str, Any]]:
    """Produce all six required D08/D09 synthesis products from reconciled evidence or curriculum-only state."""
    if write:
        checkpoints.require_parent_writer(owner_role, "synthesis products")
        if root is None:
            raise ValueError("root is required when write=True")

    is_no_exam = bool(
        (isinstance(regime, dict) and regime.get("is_no_exam"))
        or (reconciled is None and isinstance(curriculum_priorities, dict) and curriculum_priorities.get("is_no_exam"))
    )

    rec = reconciled if isinstance(reconciled, dict) else {
        "schema_version": SYNTHESIS_SCHEMA_VERSION,
        "assessments": [],
        "exercises": [],
        "question_bank": [],
        "alias_map": {"sources": {}, "assessments": {}, "questions": {}},
        "question_similarity_links": [],
        "mark_conflicts": [],
        "exclusions": [],
        "coverage": {"status": "no_exams", "span_dispositions": []},
        "planning_blocked": False,
        "planning_blockers": [],
    }

    if not is_no_exam:
        evidence.assert_planning_ready(rec)

    assessments = list(rec.get("assessments") or ())
    exercises = list(rec.get("exercises") or ())
    qbank = list(rec.get("question_bank") or ())
    marks_allocation = allocate_marks(exercises, qbank)

    patterns_product = _build_exercise_patterns(
        qbank,
        family_overrides=family_overrides,
        relationship_overrides=relationship_overrides,
        raw_similarity_links=list(rec.get("question_similarity_links") or ()),
        course_map=course_map,
        curriculum_priorities=curriculum_priorities,
        is_no_exam=is_no_exam,
    )
    families_clean = [
        {k: v for k, v in fam.items() if not k.startswith("_")}
        for fam in patterns_product["families"]
    ]
    families_with_internal = patterns_product["families"]
    patterns_product["families"] = families_clean

    span_disps = ((rec.get("coverage") or {}).get("span_dispositions") or [])
    if is_no_exam:
        frequency_product: dict[str, Any] = {
            "schema_version": SYNTHESIS_SCHEMA_VERSION,
            "is_no_exam": True,
            "historical_measures": {
                "frequency": UNAVAILABLE,
                "observed_marks": UNAVAILABLE,
                "exam_years": UNAVAILABLE,
                "grade_distribution": UNAVAILABLE,
            },
            "cohort_membership": [],
            "by_family": {},
            "by_topic": {},
            "dimensions": {"by_type": {}, "by_instructor": {}, "by_syllabus_period": {}},
            "excluded_chapter_only_links": 0,
            "excluded_synthetic_assessments": [],
            "unattributed_indeterminate_sources": [],
        }
    else:
        frequency_product = build_frequency_matrix(
            families_clean,
            assessments,
            qbank,
            readability_by_assessment=readability_by_assessment,
            relationships=patterns_product["relationships"],
            marks_allocation=marks_allocation,
            span_dispositions=span_disps,
            course_map=course_map,
        )

    td_tp_product = build_td_tp_mapping(
        qbank,
        families_clean,
        course_map=course_map,
        explicit_bridges=explicit_bridges,
    )
    grading_product = build_instructor_grading_notes(rec, course_map=course_map)
    priorities_product = rank_priorities(
        families_with_internal,
        frequency_product,
        td_tp_product,
        marks_allocation,
        course_map=course_map,
        curriculum_priorities=curriculum_priorities,
        profile=profile,
        exam_guidance=exam_guidance,
        regime=regime,
        task_links=task_links,
        omissions=omissions,
        completed_evidence=completed_evidence,
        exclusions=list(rec.get("exclusions") or ()),
    )
    if is_no_exam:
        curriculum.validate_no_exam_invariants(synthesis=priorities_product, raise_on_error=True)

    question_bank_product: dict[str, Any] = {
        "schema_version": SYNTHESIS_SCHEMA_VERSION,
        "assessments": copy.deepcopy(assessments),
        "exercises": copy.deepcopy(exercises),
        "questions": copy.deepcopy(qbank),
        "duplicate_map": copy.deepcopy(rec.get("alias_map") or {"sources": {}, "assessments": {}, "questions": {}}),
        "marks_allocation": marks_allocation,
        "exclusions": copy.deepcopy(rec.get("exclusions") or []),
        "coverage": copy.deepcopy(rec.get("coverage") or {}),
    }

    products: dict[str, dict[str, Any]] = {
        "question_bank": question_bank_product,
        "exercise_patterns": patterns_product,
        "frequency_matrix": frequency_product,
        "td_tp_mapping": td_tp_product,
        "instructor_grading_notes": grading_product,
        "topic_priorities": priorities_product,
    }

    if write and root is not None:
        canonical_root = subject_state.resolve_subject_root(root)
        subject_state.snapshot_subject(canonical_root)
        synth_dir = subject_state.ensure_state_dir(canonical_root) / "synthesis"
        synth_dir.mkdir(parents=True, exist_ok=True)
        for key, filename in SYNTHESIS_FILENAMES.items():
            subject_state.atomic_write_json(synth_dir / filename, products[key])

    return products


def _is_core_task(task: dict[str, Any]) -> bool:
    if task.get("extra") is True:
        return False
    slot = str(task.get("slot") or task.get("tier") or "").strip().casefold()
    if slot == "extra" or slot == "optional":
        return False
    if str(task.get("window") or "").strip().casefold() == "extra":
        return False
    return True


def _task_covers_family(task: dict[str, Any], family_id: str, topic_ids: set[str]) -> bool:
    if str(task.get("family_id") or "").strip() == family_id:
        return True
    if family_id in {str(x).strip() for x in (task.get("family_ids") or ())}:
        return True
    # Only match by topic_ids if the task did not explicitly declare a different family_id
    if not task.get("family_id") and not task.get("family_ids"):
        t_topics = {str(x).strip() for x in (task.get("topic_ids") or ()) if str(x).strip()}
        if task.get("topic_id"):
            t_topics.add(str(task["topic_id"]).strip())
        if topic_ids and (topic_ids & t_topics):
            return True
    return False


def validate_priority_traceability(
    topic_priorities: dict[str, Any],
    *,
    tasks: list[dict[str, Any]] | None = None,
    completed_evidence: dict[str, list[str]] | list[dict[str, Any]] | None = None,
    omissions: dict[str, dict[str, Any]] | list[dict[str, Any]] | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate D09/D14 traceability: core/high-value families -> core task | completed evidence | complete omission."""
    priorities = [p for p in (topic_priorities.get("priorities") or ()) if isinstance(p, dict)]
    known_fids = {str(p.get("family_id") or "").strip() for p in priorities if p.get("family_id")}
    task_list = [t for t in (tasks or ()) if isinstance(t, dict)]
    task_by_id = {str(t.get("id") or "").strip(): t for t in task_list if t.get("id")}

    # Normalize omissions keyed by family_id
    omit_by_fid: dict[str, dict[str, Any]] = {}
    if isinstance(omissions, dict):
        for fid, rec in omissions.items():
            if isinstance(rec, dict):
                omit_by_fid[str(fid).strip()] = rec
    elif isinstance(omissions, list):
        for rec in omissions:
            if isinstance(rec, dict) and rec.get("family_id"):
                omit_by_fid[str(rec["family_id"]).strip()] = rec

    # Normalize completed evidence keyed by family_id
    comp_by_fid: dict[str, list[str]] = {}
    if isinstance(completed_evidence, dict):
        for fid, items in completed_evidence.items():
            comp_by_fid[str(fid).strip()] = [str(x).strip() for x in (items or ()) if str(x).strip()]
    elif isinstance(completed_evidence, list):
        for rec in completed_evidence:
            if isinstance(rec, dict):
                fid = str(rec.get("family_id") or "").strip()
                cid = str(rec.get("id") or rec.get("task_id") or "").strip()
                if fid and cid:
                    comp_by_fid.setdefault(fid, []).append(cid)

    violations: list[dict[str, Any]] = []
    traced: list[dict[str, Any]] = []

    # Reject dangling omission IDs
    for fid in sorted(omit_by_fid):
        if fid not in known_fids:
            violations.append({
                "code": "dangling_omission_id",
                "family_id": fid,
                "message": f"Omission references unknown family_id {fid!r}.",
            })

    # Reject dangling task family references
    for tid, t in sorted(task_by_id.items()):
        t_fid = str(t.get("family_id") or "").strip()
        if t_fid and known_fids and t_fid not in known_fids:
            violations.append({
                "code": "dangling_family_id",
                "task_id": tid,
                "family_id": t_fid,
                "message": f"Task {tid!r} references unknown family_id {t_fid!r}.",
            })

    for pri in priorities:
        fid = str(pri.get("family_id") or "").strip()
        if not fid:
            continue
        tier = str(pri.get("tier") or "").strip().casefold()
        is_high_value = bool(pri.get("high_value") or tier in HIGH_VALUE_TIERS)
        topic_ids = {str(x).strip() for x in (pri.get("topic_ids") or ()) if str(x).strip()}

        # Check explicit priority->task_ids links are not dangling
        declared_task_ids = [str(x).strip() for x in (pri.get("task_ids") or ()) if str(x).strip()]
        valid_declared_core: list[str] = []
        for dtid in declared_task_ids:
            if dtid not in task_by_id:
                violations.append({
                    "code": "dangling_task_id",
                    "family_id": fid,
                    "task_id": dtid,
                    "message": f"Priority {fid!r} references missing task_id {dtid!r}.",
                })
            elif _is_core_task(task_by_id[dtid]):
                valid_declared_core.append(dtid)

        matched_core_tasks = [
            str(t.get("id") or "")
            for t in task_list
            if _is_core_task(t) and _task_covers_family(t, fid, topic_ids)
        ]
        core_task_ids = sorted(set(valid_declared_core + matched_core_tasks))
        extra_task_ids = sorted(
            str(t.get("id") or "")
            for t in task_list
            if not _is_core_task(t) and _task_covers_family(t, fid, topic_ids)
        )
        completed_ids = sorted(
            set(
                [str(x).strip() for x in (pri.get("completed_evidence") or ()) if str(x).strip()]
                + comp_by_fid.get(fid, [])
            )
        )
        omit_rec = omit_by_fid.get(fid) or (pri.get("omission") if isinstance(pri.get("omission"), dict) else None)

        if not is_high_value:
            traced.append({
                "family_id": fid,
                "tier": tier,
                "status": "non_core_exempt",
                "core_task_ids": core_task_ids,
                "extra_task_ids": extra_task_ids,
                "completed_evidence": completed_ids,
                "omission": omit_rec,
            })
            continue

        if omit_rec is not None:
            missing_fields = [
                f
                for f in ("reason", "cost", "recovery_option")
                if not isinstance(omit_rec.get(f), str) or not omit_rec.get(f, "").strip()
            ]
            if missing_fields:
                violations.append({
                    "code": "incomplete_omission",
                    "family_id": fid,
                    "missing_fields": missing_fields,
                    "message": (
                        f"Omission for core/high-value family {fid!r} missing required field(s): "
                        + ", ".join(missing_fields)
                    ),
                })
                continue
            traced.append({
                "family_id": fid,
                "tier": tier,
                "status": "omitted_with_reason",
                "source_ids": list(pri.get("source_ids") or ()),
                "core_task_ids": [],
                "completed_evidence": completed_ids,
                "omission": copy.deepcopy(omit_rec),
            })
            continue

        if completed_ids and not core_task_ids:
            traced.append({
                "family_id": fid,
                "tier": tier,
                "status": "covered_by_completed_evidence",
                "source_ids": list(pri.get("source_ids") or ()),
                "core_task_ids": [],
                "completed_evidence": completed_ids,
                "omission": None,
            })
            continue

        if not core_task_ids:
            detail = (
                f"Core/high-value family {fid!r} only appears in extra task(s) {extra_task_ids}; extras do not satisfy core coverage."
                if extra_task_ids
                else f"Core/high-value family {fid!r} has neither a core task, completed evidence, nor an explicit omission record."
            )
            violations.append({
                "code": "uncovered_core_priority",
                "family_id": fid,
                "tier": tier,
                "extra_task_ids": extra_task_ids,
                "message": detail,
            })
            continue

        # Combined repetition families require at least one combined practice task or disclosed missing transfer
        if pri.get("is_combined"):
            has_combined_task = any(
                bool(task_by_id.get(tid, {}).get("is_combined_practice") or task_by_id.get(tid, {}).get("combined"))
                for tid in core_task_ids
            )
            has_disclosure = bool(str(pri.get("missing_transfer_disclosure") or "").strip())
            if not has_combined_task and not has_disclosure:
                violations.append({
                    "code": "missing_combined_transfer",
                    "family_id": fid,
                    "core_task_ids": core_task_ids,
                    "message": (
                        f"Combined family {fid!r} lacks a combined practice task "
                        "or explicit missing_transfer_disclosure."
                    ),
                })
                continue

        traced.append({
            "family_id": fid,
            "tier": tier,
            "status": "covered_by_core_task",
            "source_ids": list(pri.get("source_ids") or ()),
            "core_task_ids": core_task_ids,
            "completed_evidence": completed_ids,
            "omission": None,
        })

    result = {
        "ok": not violations,
        "violations": violations,
        "traced": traced,
    }
    if raise_on_error and violations:
        raise TraceabilityError(violations)
    return result


def _sanitize_md_inline(text: str) -> str:
    """Keep student-facing Markdown free of raw LaTeX, dollar signs, HTML tags, and triple emphasis."""
    cleaned = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.replace("$", "").replace("***", "**").replace("___", "__")
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = cleaned.replace("\\", "")
    return " ".join(cleaned.split())


def _collect_protected_material(
    synthesis: dict[str, dict[str, Any]],
    held_ids: set[str] | frozenset[str] | list[str] | None,
    protected_snippets: set[str] | frozenset[str] | list[str] | None,
    protected_locators: set[str] | frozenset[str] | list[str] | None,
) -> tuple[set[str], set[str], set[str]]:
    held_set = {str(x).strip() for x in (held_ids or ()) if str(x).strip()}
    snippets = {str(s).strip() for s in (protected_snippets or ()) if str(s).strip()}
    locs = {str(l).strip() for l in (protected_locators or ()) if str(l).strip()}

    qb = synthesis.get("question_bank") or {}
    for q in qb.get("questions") or ():
        if not isinstance(q, dict):
            continue
        qid = str(q.get("canonical_id") or "").strip()
        if q.get("exposure_state") == "held" or (qid and qid in held_set):
            if qid:
                held_set.add(qid)
            prompt = str(q.get("prompt") or "").strip()
            if prompt:
                snippets.add(prompt)
            for ans in q.get("answers") or ():
                if isinstance(ans, dict):
                    summ = str(ans.get("summary") or "").strip()
                    if summ:
                        snippets.add(summ)
                    loc = str(ans.get("locator") or "").strip()
                    if loc:
                        locs.add(loc)
    return (held_set, snippets, locs)


def _assert_no_spoilers(text: str, snippets: set[str], target_name: str) -> None:
    lowered = text.casefold()
    for snip in sorted(snippets):
        if len(snip) >= 6 and snip.casefold() in lowered:
            raise SpoilerLeakError(
                f"Protected content leaked into {target_name}."
            )


def render_exam_patterns_md(
    synthesis: dict[str, dict[str, Any]],
    *,
    root: str | Path | None = None,
    held_ids: set[str] | frozenset[str] | list[str] | None = None,
    protected_snippets: set[str] | frozenset[str] | list[str] | None = None,
    protected_locators: set[str] | frozenset[str] | list[str] | None = None,
    write: bool = False,
    register_artifact: bool = True,
    revision: int = 1,
    dependencies: list[str] | tuple[str, ...] = (),
    owner_role: str = "parent",
) -> str:
    """Render spoiler-free optional EXAM_PATTERNS.md and optionally register it in ArtifactRegistry."""
    if write:
        checkpoints.require_parent_writer(owner_role, EXAM_PATTERNS_FILENAME)
        if root is None:
            raise ValueError("root is required when write=True")

    held_set, snippets, _locs = _collect_protected_material(
        synthesis, held_ids, protected_snippets, protected_locators
    )
    explicit_protected_locs = {str(l).strip() for l in (protected_locators or ()) if str(l).strip()}

    tp = synthesis.get("topic_priorities") or {}
    patterns = synthesis.get("exercise_patterns") or {}
    freq = synthesis.get("frequency_matrix") or {}
    td_tp = synthesis.get("td_tp_mapping") or {}
    gnotes = synthesis.get("instructor_grading_notes") or {}
    is_no_exam = bool(tp.get("is_no_exam"))

    fam_by_id = {
        str(f.get("family_id") or ""): f
        for f in (patterns.get("families") or ())
        if isinstance(f, dict) and f.get("family_id")
    }
    bridges_by_fid: dict[str, list[dict[str, Any]]] = {}
    for br in td_tp.get("bridges") or ():
        if isinstance(br, dict):
            bridges_by_fid.setdefault(str(br.get("family_id") or ""), []).append(br)
    freq_by_fid = freq.get("by_family") or {}

    lines: list[str] = []
    if is_no_exam:
        lines.append("# Curriculum Priorities and Practice Patterns")
        lines.append("")
        lines.append(
            _sanitize_md_inline(
                str(
                    tp.get("evidence_disclosure")
                    or "Priorities are derived strictly from curriculum evidence. Historical exam measures are unavailable."
                )
            )
        )
    else:
        lines.append("# Exam Patterns and Evidence Summary")
        lines.append("")
        lines.append(
            "Actionable exercise families, sitting-level frequencies (readable denominators only), "
            "TD/TP transfer bridges, and evidenced grading expectations. Protected mock statements and keys are omitted."
        )

    lines.append("")
    lines.append("## Ranked Patterns")
    lines.append("")

    for pri in tp.get("priorities") or ():
        if not isinstance(pri, dict):
            continue
        fid = str(pri.get("family_id") or "")
        fam = fam_by_id.get(fid, {})
        label = _sanitize_md_inline(str(pri.get("label") or fam.get("label") or fid))
        tier = _sanitize_md_inline(str(pri.get("tier") or "partial"))
        rank = pri.get("rank", "-")
        lines.append(f"### {rank}. {label} ({fid}, tier: {tier})")
        lines.append("")
        if fam.get("action") or fam.get("modality") or fam.get("recursion_style"):
            parts = []
            if fam.get("action"):
                parts.append(f"Action: {_sanitize_md_inline(fam['action'])}")
            if fam.get("modality") and fam["modality"] != "unspecified":
                parts.append(f"Mode: {_sanitize_md_inline(fam['modality'])}")
            if fam.get("recursion_style") and fam["recursion_style"] != "unspecified":
                parts.append(f"Style: {_sanitize_md_inline(fam['recursion_style'])}")
            if parts:
                lines.append("- " + " | ".join(parts))
        if fam.get("constraints"):
            lines.append("- Constraints: " + ", ".join(_sanitize_md_inline(c) for c in fam["constraints"]))
        if fam.get("prerequisites"):
            lines.append("- Prerequisites: " + ", ".join(_sanitize_md_inline(p) for p in fam["prerequisites"]))
        lines.append("- Why ranked here: " + _sanitize_md_inline(str(pri.get("tier_reason") or "evidenced priority")))

        if not is_no_exam:
            f_entry = freq_by_fid.get(fid) or {}
            cohorts = f_entry.get("cohorts") or []
            if cohorts:
                for coh in cohorts:
                    lines.append(
                        f"- Frequency ({_sanitize_md_inline(coh['assessment_type'])}, "
                        f"{_sanitize_md_inline(coh['instructor'])}, "
                        f"{_sanitize_md_inline(coh['syllabus_period'])}): "
                        f"{_sanitize_md_inline(coh['summary'])}"
                    )
            else:
                lines.append(f"- Frequency: {INSUFFICIENT_EVIDENCE}")
        else:
            lines.append("- Historical exam frequency: unavailable (no-exam curriculum route)")

        for br in bridges_by_fid.get(fid, ()):
            br_loc = str(br.get("locator") or "").strip()
            if br_loc and br_loc in explicit_protected_locs:
                raise SpoilerLeakError(
                    f"Protected locator {br_loc!r} referenced by bridge in {EXAM_PATTERNS_FILENAME}."
                )
            src_ref = _sanitize_md_inline(str(br.get("source_ref") or br.get("locator") or "TD/TP"))
            rel_label = _sanitize_md_inline(str(br.get("relationship") or "exact_repetition"))
            ch_list = br.get("changes") or []
            if ch_list:
                ch_text = "; ".join(_sanitize_md_inline(c.get("description") or c.get("dimension") or "") for c in ch_list)
                lines.append(f"- TD/TP bridge ({src_ref}, {rel_label}): {ch_text}")
            else:
                lines.append(f"- TD/TP bridge ({src_ref}, {rel_label})")

        if fam.get("is_combined") and fam.get("component_families"):
            lines.append(
                "- Combined from: " + ", ".join(_sanitize_md_inline(cf) for cf in fam["component_families"])
            )
        held_in_fam = sorted(set(str(x) for x in (fam.get("held_question_ids") or ())) | (set(str(x) for x in (fam.get("question_ids") or ())) & held_set))
        if held_in_fam:
            lines.append("- Protected unseen items (details hidden): " + ", ".join(held_in_fam))
        lines.append("")

    # Grading expectations (non-held rules only)
    lines.append("## Grading Notes and Conventions")
    lines.append("")
    if gnotes.get("partial_credit_rules"):
        for r in gnotes["partial_credit_rules"]:
            if str(r.get("canonical_id") or "") in held_set:
                continue
            lines.append("- Partial credit: " + _sanitize_md_inline(str(r.get("rule") or "")))
    if gnotes.get("method_rules"):
        for r in gnotes["method_rules"]:
            if str(r.get("canonical_id") or "") in held_set:
                continue
            lines.append("- Method rule: " + _sanitize_md_inline(str(r.get("rule") or "")))
    if gnotes.get("notation_conventions"):
        for r in gnotes["notation_conventions"]:
            if str(r.get("canonical_id") or "") in held_set:
                continue
            label = f"{_sanitize_md_inline(r['term'])}: " if r.get("term") else ""
            lines.append("- Convention: " + label + _sanitize_md_inline(str(r.get("convention") or "")))
    if not (gnotes.get("partial_credit_rules") or gnotes.get("method_rules") or gnotes.get("notation_conventions")):
        lines.append("- No confirmed grading rules or instructor conventions recorded.")
    lines.append("")

    gaps = tp.get("coverage_gaps") or []
    if gaps:
        lines.append("## Coverage Gaps")
        lines.append("")
        for g in gaps:
            lines.append(
                f"- {_sanitize_md_inline(str(g.get('family_id') or 'general'))}: "
                f"{_sanitize_md_inline(str(g.get('detail') or g.get('kind') or 'gap'))}"
            )
        lines.append("")

    md = "\n".join(lines).rstrip() + "\n"
    _assert_no_spoilers(md, snippets | explicit_protected_locs, EXAM_PATTERNS_FILENAME)

    if write and root is not None:
        canonical_root = subject_state.resolve_subject_root(root)
        target_path = canonical_root / EXAM_PATTERNS_FILENAME
        subject_state.atomic_write_text(target_path, md)
        if register_artifact:
            reg = subject_state.ArtifactRegistry(canonical_root, owner_role=owner_role)
            dep_list = list(dependencies) or [f"{SYNTHESIS_DIR_REL}/{fname}" for fname in SYNTHESIS_FILENAMES.values()]
            reg.register(
                artifact_id="EXAM_PATTERNS",
                kind=EXAM_PATTERNS_FILENAME,
                revision=revision,
                locator=EXAM_PATTERNS_FILENAME,
                sha256=subject_state.sha256_file(target_path),
                dependencies=dep_list,
                exposure_rule="spoiler_free",
                status="active",
            )

    return md


_REPORT_TEXT: dict[str, dict[str, str]] = {
    "english": {
        "title": "{module} Exam Patterns",
        "intro1": "Detailed question-type recurrence, variants, and linked past-exam evidence.",
        "intro2": "Historical recurrence counts are reported separately from upcoming exam guidance.",
        "h_guidance": "Upcoming exam guidance",
        "format": "Format: {value}",
        "emphasized": "Emphasized: {value}",
        "excluded_req": "Excluded from required work: {value}",
        "scope_topics": "In scope: {value}",
        "hints": "Hints: {value}",
        "instructor_guidance": "Instructor guidance: {value}",
        "no_guidance": "No upcoming exam guidance supplied; priorities rely on historical evidence alone.",
        "h_gap": "Evidence gap",
        "h_gaps": "Evidence gaps",
        "unusable_notice": "Past papers were found ({count} assessment(s)), but none are readable and comparable enough to establish a frequency denominator.",
        "no_ratio_notice": "No recurrence ratio is reported until readable comparable papers are supplied.",
        "unreadable_paper": "Unreadable paper: {ref}",
        "unreadable_source": "Unreadable source: {ref}",
        "unreadable_paper_excl": "Unreadable paper excluded from denominator: {ref}",
        "unreadable_source_excl": "Unreadable source excluded from denominator: {ref}",
        "h_hist_by_topic": "Historical evidence by topic",
        "ratio": "{pres}/{read} exams",
        "ratio_insufficient": "insufficient evidence (no readable denominator)",
        "indet_excl": ", {indet} unreadable excluded",
        "indet_paren": " ({indet} unreadable excluded)",
        "h_question_types": "Question types",
        "topic": "Topic: {value}",
        "priority": "Priority: {tier} — {reason}",
        "hist_evidence": "Historical evidence: **{ratio}**",
        "years": "Years: {value}",
        "sittings": "Sittings: {value}",
        "guidance_excl": "Upcoming exam guidance: excluded from required work ({reason}); historical count unchanged.",
        "guidance_emph": "Upcoming exam guidance: emphasized for upcoming exam; historical count unchanged.",
        "guidance_none": "Upcoming exam guidance: none affecting this question type.",
        "formulation": "Typical formulation: {value}",
        "variants": "Meaningful variants: {value}",
        "single_variant": "single observed formulation",
        "multiple_unlabeled_variants": "multiple observed formulations (no distinct variant labels recorded)",
        "linked_evidence": "Linked evidence:",
        "missing_ev": "Linked evidence: Missing reference (no question locator recorded)",
        "year_exam": "{year} exam",
        "default_excl_reason": "excluded by upcoming exam guidance",
        "default_tier_reason": "evidenced priority",
        "sep": ", ",
        "var_sep": "; ",
    },
    "french": {
        "title": "Motifs d'examen {module}",
        "intro1": "Récurrence détaillée par type de question, variantes et preuves d'examens antérieurs liées.",
        "intro2": "Les comptages historiques de récurrence sont présentés séparément des consignes pour le prochain examen.",
        "h_guidance": "Consignes pour le prochain examen",
        "format": "Format : {value}",
        "emphasized": "Mis en avant : {value}",
        "excluded_req": "Exclu du travail requis : {value}",
        "scope_topics": "Au programme : {value}",
        "hints": "Indications : {value}",
        "instructor_guidance": "Consigne de l'enseignant : {value}",
        "no_guidance": "Aucune consigne fournie pour le prochain examen ; les priorités reposent uniquement sur les preuves historiques.",
        "h_gap": "Lacune de preuves",
        "h_gaps": "Lacunes de preuves",
        "unusable_notice": "Des sujets antérieurs ont été trouvés ({count} épreuve(s)), mais aucun n'est suffisamment lisible et comparable pour établir un dénominateur de fréquence.",
        "no_ratio_notice": "Aucun ratio de récurrence n'est publié tant que des sujets lisibles et comparables ne sont pas fournis.",
        "unreadable_paper": "Sujet illisible : {ref}",
        "unreadable_source": "Source illisible : {ref}",
        "unreadable_paper_excl": "Sujet illisible exclu du dénominateur : {ref}",
        "unreadable_source_excl": "Source illisible exclue du dénominateur : {ref}",
        "h_hist_by_topic": "Preuves historiques par thème",
        "ratio": "{pres}/{read} examens",
        "ratio_insufficient": "preuves insuffisantes (aucun dénominateur lisible)",
        "indet_excl": ", {indet} illisible(s) exclu(s)",
        "indet_paren": " ({indet} illisible(s) exclu(s))",
        "h_question_types": "Types de questions",
        "topic": "Thème : {value}",
        "priority": "Priorité : {tier} — {reason}",
        "hist_evidence": "Preuves historiques : **{ratio}**",
        "years": "Années : {value}",
        "sittings": "Sessions : {value}",
        "guidance_excl": "Consignes pour le prochain examen : exclu du travail requis ({reason}) ; le comptage historique reste inchangé.",
        "guidance_emph": "Consignes pour le prochain examen : mis en avant pour le prochain examen ; le comptage historique reste inchangé.",
        "guidance_none": "Consignes pour le prochain examen : aucune ne concerne ce type de question.",
        "formulation": "Formulation typique : {value}",
        "variants": "Variantes significatives : {value}",
        "single_variant": "formulation unique observée",
        "multiple_unlabeled_variants": "plusieurs formulations observées (aucun libellé de variante distinct enregistré)",
        "linked_evidence": "Preuves liées :",
        "missing_ev": "Preuves liées : Référence manquante (aucun emplacement de question enregistré)",
        "year_exam": "examen {year}",
        "default_excl_reason": "exclu selon les consignes du prochain examen",
        "default_tier_reason": "priorité étayée",
        "sep": ", ",
        "var_sep": " ; ",
    },
    "arabic": {
        "title": "أنماط امتحانات {module}",
        "intro1": "تكرار مفصل لأنواع الأسئلة وتنويعاتها والأدلة المرتبطة من الامتحانات السابقة.",
        "intro2": "تُعرض إحصاءات التكرار التاريخي بشكل منفصل عن توجيهات الامتحان القادم.",
        "h_guidance": "توجيهات الامتحان القادم",
        "format": "الصيغة: {value}",
        "emphasized": "الموضوعات المؤكَّد عليها: {value}",
        "excluded_req": "مستبعد من العمل المطلوب: {value}",
        "scope_topics": "المواضيع المقررة: {value}",
        "hints": "تلميحات: {value}",
        "instructor_guidance": "توجيه الأستاذ: {value}",
        "no_guidance": "لم تُقدَّم توجيهات للامتحان القادم؛ تعتمد الأولويات على الأدلة التاريخية فقط.",
        "h_gap": "فجوة في الأدلة",
        "h_gaps": "فجوات في الأدلة",
        "unusable_notice": "تم العثور على أوراق امتحانات سابقة ({count})، لكن لا توجد أوراق مقروءة وقابلة للمقارنة بما يكفي لتحديد مقام للتكرار.",
        "no_ratio_notice": "لا تُعرض نسبة تكرار حتى تُقدَّم أوراق امتحانات مقروءة وقابلة للمقارنة.",
        "unreadable_paper": "ورقة غير مقروءة: {ref}",
        "unreadable_source": "مصدر غير مقروء: {ref}",
        "unreadable_paper_excl": "ورقة غير مقروءة مستبعدة من المقام: {ref}",
        "unreadable_source_excl": "مصدر غير مقروء مستبعد من المقام: {ref}",
        "h_hist_by_topic": "الأدلة التاريخية حسب الموضوع",
        "ratio": "{pres}/{read} امتحانات",
        "ratio_insufficient": "أدلة غير كافية (لا يوجد مقام مقروء)",
        "indet_excl": "، {indet} غير مقروءة مستبعدة",
        "indet_paren": " ({indet} غير مقروءة مستبعدة)",
        "h_question_types": "أنواع الأسئلة",
        "topic": "الموضوع: {value}",
        "priority": "الأولوية: {tier} — {reason}",
        "hist_evidence": "الأدلة التاريخية: **{ratio}**",
        "years": "السنوات: {value}",
        "sittings": "الدورات: {value}",
        "guidance_excl": "توجيهات الامتحان القادم: مستبعد من العمل المطلوب ({reason})؛ لم يتغير العدد التاريخي.",
        "guidance_emph": "توجيهات الامتحان القادم: مؤكَّد عليه للامتحان القادم؛ لم يتغير العدد التاريخي.",
        "guidance_none": "توجيهات الامتحان القادم: لا يوجد ما يؤثر على هذا النوع من الأسئلة.",
        "formulation": "الصياغة النموذجية: {value}",
        "variants": "التنويعات المهمة: {value}",
        "single_variant": "صياغة واحدة مرصودة",
        "multiple_unlabeled_variants": "عدة صياغات مرصودة (لم تُسجَّل تسميات مميَّزة للتنويعات)",
        "linked_evidence": "الأدلة المرتبطة:",
        "missing_ev": "الأدلة المرتبطة: مرجع مفقود (لا يوجد موقع سؤال مسجَّل)",
        "year_exam": "امتحان {year}",
        "default_excl_reason": "مستبعد وفق توجيهات الامتحان القادم",
        "default_tier_reason": "أولوية مدعومة بالأدلة",
        "sep": "، ",
        "var_sep": "؛ ",
    },
}


_PRIORITY_TIERS = {
    "french": {"core": "essentielle", "high": "élevée", "partial": "partielle",
               "supporting": "complémentaire", "optional": "facultative", "omitted": "écartée"},
    "arabic": {"core": "أساسية", "high": "عالية", "partial": "جزئية",
               "supporting": "مساندة", "optional": "اختيارية", "omitted": "مستبعدة"},
}

# Match whole generated clauses in saved priorities. Leave editorial reasons intact.
_PRIORITY_REASONS = (
    (r"recurring within comparable exams", "récurrent dans des examens comparables", "متكرر في امتحانات قابلة للمقارنة"),
    (r"observed in separate cohorts", "observé dans des groupes distincts", "ظهر في مجموعات منفصلة"),
    (r"recurring across (\d+) of (\d+) readable sitting\(s\)",
     "récurrent dans {} examens lisibles sur {}", "متكرر في {} من أصل {} امتحانات مقروءة"),
    (r"observed once \(single observation; not claimed as recurring\)",
     "observé une seule fois, récurrence non établie", "ظهر مرة واحدة، فلا يمكن تأكيد تكراره"),
    (r"no confirmed readable occurrence",
     "aucune occurrence lisible confirmée", "لا ظهور مؤكد في الامتحانات المقروءة"),
    (r"([\d.]+) direct mark\(s\) observed",
     "points attribués directement : {}", "النقاط المباشرة المرصودة: {}"),
    (r"participates in shared mark pool\(s\) (.*?) \(up to ([\d.]+), not exclusive\)",
     "barème partagé {} (jusqu’à {} points non exclusifs)", "نقاط مشتركة ضمن {} (حتى {} نقاط غير حصرية)"),
    (r"latest observed year (\d+)", "dernière apparition en {}", "آخر ظهور عام {}"),
    (r"prerequisite for (\d+) downstream topic\(s\)",
     "prérequis pour {} thèmes", "متطلب سابق لعدد من المواضيع: {}"),
    (r"flagged as weak topic in student profile",
     "point faible selon le profil étudiant", "نقطة ضعف حسب ملف الطالب"),
    (r"reported as mastered in student profile",
     "maîtrisé selon le profil étudiant", "متقن حسب ملف الطالب"),
    (r"requires transfer practice across changed TD/TP conditions",
     "à pratiquer dans des conditions de TD/TP différentes", "يتطلب التدريب في ظروف مختلفة في TD/TP"),
    (r"combined repetition requiring combined practice or explicit missing-transfer disclosure",
     "combinaison récurrente à pratiquer ensemble ou à signaler comme non travaillée",
     "نمط مركب متكرر يتطلب تدريبًا مشتركًا أو توضيح غياب هذا التدريب"),
    (r"(\d+) indeterminate sitting\(s\) limit confidence",
     "{} examens indéterminés limitent la confiance", "عدد الامتحانات غير المحسومة التي تحد من الثقة: {}"),
    (r"excluded by upcoming exam guidance \(historical counts preserved\)",
     "exclu selon les consignes du prochain examen (historique inchangé)",
     "مستبعد وفق توجيهات الامتحان القادم (دون تغيير الأعداد التاريخية)"),
    (r"emphasized by upcoming exam guidance",
     "mis en avant dans les consignes du prochain examen", "أكدت عليه توجيهات الامتحان القادم"),
)


def _priority_reason(reason: str, language: str) -> str:
    if language == "english":
        return reason
    translated = []
    remaining = reason
    while remaining:
        for pattern, french, arabic in _PRIORITY_REASONS:
            match = re.match(pattern + r"(?:; |$)", remaining)
            if match:
                translated.append((french if language == "french" else arabic).format(*match.groups()))
                remaining = remaining[match.end():]
                break
        else:
            return reason
    return ("، " if language == "arabic" else ", ").join(translated)


def exclusion_detail(reason: str, language: str) -> str:
    if reason.strip() in {"", "excluded", "excluded by exam guidance", "excluded by upcoming exam guidance"}:
        return _REPORT_TEXT[language]["default_excl_reason"]
    return reason


def _cohort_context(cohort: dict[str, Any]) -> list[str]:
    values = [str(cohort.get(key) or "").strip() for key in ("instructor", "syllabus_period")]
    return [value if value.casefold() != "unknown" else "" for value in values]


def comparability_note(freq: dict[str, Any], lang: str) -> str:
    if all(all(_cohort_context(c)) for c in freq.get("cohort_membership", [])):
        return ""
    return {
        "english": "Missing instructor or syllabus details limit comparisons across exams.",
        "french": "Des informations manquantes sur l’enseignant ou le programme limitent la comparaison des examens.",
        "arabic": "نقص المعلومات عن الأستاذ أو المنهج يحدّ من دقة المقارنة بين الامتحانات.",
    }[lang]


def _recurrence_rows(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Only comparable sittings share a ratio. Older products may only have totals."""
    cohorts = entry.get("cohorts") or []
    rows = []
    for cohort in cohorts or [{}]:
        present = int(cohort.get("occurrences", entry.get("total_present_sittings", 0)))
        readable = int(cohort.get("readable_denominator", entry.get("total_readable_sittings", 0)))
        row = {
            "present_sittings": present,
            "readable_sittings": readable,
            "indeterminate_sittings": int(cohort.get("indeterminate_count", entry.get("total_indeterminate_sittings", 0))),
            "ratio": f"{present}/{readable}" if readable else INSUFFICIENT_EVIDENCE,
        }
        if len(cohorts) > 1:
            context = _cohort_context(cohort)
            label = str(cohort["assessment_type"])
            if any(context):
                label += " / " + " / ".join(value or "—" for value in context)
            row["cohort"] = label
        rows.append(row)
    return rows


def _recurrence_summary(entry: dict[str, Any]) -> dict[str, Any]:
    rows = _recurrence_rows(entry)
    return rows[0] if len(rows) == 1 else {"cohorts": rows}


_ASSESSMENT_TYPE_LABELS: dict[str, dict[str, str]] = {
    "english": {
        "final": "final",
        "midterm": "midterm",
        "retake": "retake",
        "resit": "resit",
        "rattrapage": "retake",
        "quiz": "quiz",
        "partial": "midterm",
        "partiel": "midterm",
        "exam": "exam",
    },
    "french": {
        "final": "examen final",
        "midterm": "partiel",
        "retake": "rattrapage",
        "resit": "rattrapage",
        "rattrapage": "rattrapage",
        "quiz": "contrôle",
        "partial": "partiel",
        "partiel": "partiel",
        "exam": "examen",
    },
    "arabic": {
        "final": "امتحان نهائي",
        "midterm": "امتحان نصفي",
        "retake": "امتحان استدراكي",
        "resit": "امتحان استدراكي",
        "rattrapage": "امتحان استدراكي",
        "quiz": "اختبار قصير",
        "partial": "امتحان نصفي",
        "partiel": "امتحان نصفي",
        "exam": "امتحان",
    },
}

_PLACEHOLDER_VARIANT_RE = re.compile(
    r"^(?:v|var|variant|opt|option|case|type|q|ex|item|id)(?:[_-][A-Za-z0-9]{1,8}|\d+)$"
    r"|^(?:default|standard|base|main|normal|basic|single|none|unknown|other|tbd|placeholder|tmp|temp)$",
    re.I,
)
_OPAQUE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _assessment_source_stem(assessment: dict[str, Any]) -> str:
    src = str(assessment.get("source_locator") or "").strip()
    if not src:
        srcs = assessment.get("statement_sources") or ()
        src = str(srcs[0]).strip() if srcs else ""
    return Path(src).stem if src else ""


def _format_sitting_description(
    sid: str,
    assessment: dict[str, Any] | None,
    *,
    lang: str,
    disambiguate: bool = False,
) -> str | None:
    """Return a human-readable sitting description grounded in assessment metadata without leaking raw IDs."""
    if isinstance(assessment, dict):
        for key in ("sitting_label", "display_label", "title", "label"):
            val = str(assessment.get(key) or "").strip()
            if val:
                return val
        year = assessment.get("year")
        raw_type = str(assessment.get("assessment_type") or assessment.get("type") or "").strip().casefold()
        type_map = _ASSESSMENT_TYPE_LABELS.get(lang, _ASSESSMENT_TYPE_LABELS["english"])
        type_lbl = type_map.get(raw_type) or (raw_type if raw_type and " " in raw_type else type_map["exam"])
        if isinstance(year, int) and not isinstance(year, bool):
            base = f"{year} {type_lbl}" if lang == "english" else f"{type_lbl} {year}"
            if disambiguate:
                extra = str(assessment.get("syllabus_period") or "").strip()
                if not extra or extra == str(year):
                    extra = _assessment_source_stem(assessment)
                if extra and extra.casefold() not in base.casefold():
                    return f"{base} ({extra})"
            return base
        stem = _assessment_source_stem(assessment)
        if stem:
            return stem
    clean_sid = str(sid or "").strip()
    if clean_sid and " " in clean_sid and not _OPAQUE_KEY_RE.fullmatch(clean_sid):
        return clean_sid
    return None


def _is_placeholder_variant_id(vid: str, *, family_id: str, family_label: str) -> bool:
    clean = vid.strip()
    if not clean:
        return True
    if _PLACEHOLDER_VARIANT_RE.fullmatch(clean):
        return True
    low = clean.casefold()
    if family_id and low == family_id.strip().casefold():
        return True
    if " " not in clean and "_" not in clean and "-" not in clean:
        label_tokens = {tok.casefold() for tok in re.findall(r"[A-Za-z0-9]+", family_label)}
        if low in label_tokens:
            return True
    return False


def _collect_meaningful_variants(
    f_entry: dict[str, Any],
    qs: list[dict[str, Any]],
    *,
    family_id: str,
    family_label: str,
) -> tuple[list[str], int]:
    """Return (meaningful_display_variants, distinct_variant_count) without leaking placeholder keys."""
    raw_entries: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    def _register(vid: str, label: str, constraints: list[str]) -> None:
        key = vid or label or "|".join(constraints)
        if not key:
            return
        if key not in raw_entries:
            raw_entries[key] = {"vid": vid, "label": label, "constraints": []}
            order.append(key)
        entry = raw_entries[key]
        if label and not entry["label"]:
            entry["label"] = label
        for c in constraints:
            c_clean = str(c).strip()
            if c_clean and c_clean not in entry["constraints"]:
                entry["constraints"].append(c_clean)

    for coh in (f_entry.get("cohorts") or ()):
        for vd in (coh.get("variant_details") or ()):
            if not isinstance(vd, dict):
                continue
            _register(
                str(vd.get("variant_id") or "").strip(),
                str(vd.get("variant_label") or vd.get("label") or vd.get("description") or "").strip(),
                [str(c) for c in (vd.get("constraints") or ()) if str(c).strip()],
            )
    for q in qs:
        _register(
            str(q.get("variant_id") or "").strip(),
            str(q.get("variant_label") or q.get("variant_description") or "").strip(),
            [str(c) for c in (q.get("constraints") or ()) if str(c).strip()],
        )

    distinct_count = len(order)
    display: list[str] = []
    seen_disp: set[str] = set()
    for key in order:
        entry = raw_entries[key]
        vid = entry["vid"]
        vlabel = entry["label"]
        c_txt = ", ".join(entry["constraints"])
        text = ""
        if vlabel:
            text = f"{vlabel} ({c_txt})" if c_txt else vlabel
        elif c_txt:
            is_meaningful_vid = (
                bool(vid)
                and not _is_placeholder_variant_id(vid, family_id=family_id, family_label=family_label)
                and (" " in vid or "_" in vid or "-" in vid)
            )
            text = f"{vid} ({c_txt})" if is_meaningful_vid else c_txt
        elif vid and not _is_placeholder_variant_id(vid, family_id=family_id, family_label=family_label):
            if distinct_count > 1 or " " in vid:
                text = vid
        if text and text.casefold() not in seen_disp:
            seen_disp.add(text.casefold())
            display.append(text)
    return display, distinct_count


def render_module_exam_patterns_md(
    synthesis: dict[str, dict[str, Any]],
    *,
    module_name: str,
    exam_guidance: dict[str, Any] | None = None,
    root: str | Path | None = None,
    write: bool = False,
    register_artifact: bool = True,
    revision: int = 1,
    dependencies: list[str] | tuple[str, ...] = (),
    owner_role: str = "parent",
    output_language: str | None = None,
    language_mix_instructions: str | None = None,
    native_pdf_subject_id: str | None = None,
) -> str:
    """Render <Module> exam patterns.md with linked evidence and guidance separated from history (#23, #24)."""
    report_name = subject_state.module_output_names(module_name, include_report=True)["report"]
    if write:
        checkpoints.require_parent_writer(owner_role, report_name)
        if root is None:
            raise ValueError("root is required when write=True")

    tp = synthesis.get("topic_priorities") or {}
    patterns = synthesis.get("exercise_patterns") or {}
    freq = synthesis.get("frequency_matrix") or {}
    qb = synthesis.get("question_bank") or {}
    assessments = [a for a in (qb.get("assessments") or ()) if isinstance(a, dict)]
    is_no_exam = bool(tp.get("is_no_exam") or freq.get("is_no_exam") or not assessments)
    if is_no_exam:
        raise ValueError("Cannot render exam patterns report when no past papers are available.")

    raw_lang = output_language if output_language is not None else tp.get("output_language")
    lang_cfg = markdown_lint.rendering_language(
        raw_lang,
        language_mix_instructions or tp.get("language_mix_instructions"),
    )
    base_lang = lang_cfg["base"]
    tx = _REPORT_TEXT[base_lang]

    def _heading(level: str, text: str) -> str:
        return f"{level} {text}"

    def _bullet(text: str) -> str:
        return f"- {text}"

    canonical_root = Path(root).resolve() if root is not None else None
    norm_guidance = _normalize_exam_guidance(
        exam_guidance if exam_guidance is not None else tp.get("exam_guidance")
    )
    g_emph_topics = set(norm_guidance["emphasized_topics"])
    g_excl_topics = set(norm_guidance["excluded_topics"])
    g_emph_fams = set(norm_guidance["emphasized_families"])
    g_excl_fams = set(norm_guidance["excluded_families"])

    by_family_freq = freq.get("by_family") or {}
    by_topic_freq = freq.get("by_topic") or {}
    topic_title_by_id: dict[str, str] = {
        str(tid).strip(): str((te or {}).get("title") or "").strip()
        for tid, te in by_topic_freq.items()
        if str(tid).strip() and str((te or {}).get("title") or "").strip()
    }
    assessment_by_sid: dict[str, dict[str, Any]] = {}
    for a in assessments:
        for key in (a.get("sitting_id"), a.get("canonical_assessment_id")):
            k = str(key or "").strip()
            if k and k not in assessment_by_sid:
                assessment_by_sid[k] = a
    fam_by_id = {
        str(f.get("family_id") or ""): f
        for f in (patterns.get("families") or ())
        if isinstance(f, dict) and f.get("family_id")
    }
    qs_by_fid: dict[str, list[dict[str, Any]]] = {}
    for q in (qb.get("questions") or ()):
        if isinstance(q, dict):
            fid = _effective_family_id(q)
            if fid:
                qs_by_fid.setdefault(fid, []).append(q)

    any_readable = any(int((e or {}).get("total_readable_sittings", 0)) > 0 for e in by_family_freq.values())
    unattr_indet = list(freq.get("unattributed_indeterminate_sources") or ())
    unreadable_assessments = [
        a for a in assessments
        if str(a.get("readability") or "").strip().casefold() in {"indeterminate", "unreadable"}
        or bool(a.get("indeterminate"))
    ]

    mod_disp = _sanitize_md_inline(module_name)
    lines: list[str] = [
        _heading("#", tx["title"].format(module=mod_disp)),
        "",
        tx["intro1"],
        tx["intro2"],
        "",
    ]

    # Upcoming exam guidance section (distinct from historical evidence)
    lines.extend([_heading("##", tx["h_guidance"]), ""])
    has_guidance = False
    if norm_guidance["exam_format"].casefold() not in {"", "unknown"}:
        lines.append(_bullet(tx["format"].format(value=_sanitize_md_inline(norm_guidance["exam_format"]))))
        has_guidance = True
    def _display_guidance_target(raw_id: str) -> str:
        if raw_id in topic_title_by_id:
            return topic_title_by_id[raw_id]
        fam_entry = fam_by_id.get(raw_id)
        if isinstance(fam_entry, dict) and str(fam_entry.get("label") or "").strip():
            return str(fam_entry["label"]).strip()
        return raw_id

    if g_emph_topics or g_emph_fams:
        labels = sorted({_display_guidance_target(x) for x in (g_emph_topics | g_emph_fams)})
        lines.append(_bullet(tx["emphasized"].format(value=tx["sep"].join(_sanitize_md_inline(x) for x in labels))))
        has_guidance = True
    if g_excl_topics or g_excl_fams:
        labels = sorted({_display_guidance_target(x) for x in (g_excl_topics | g_excl_fams)})
        lines.append(_bullet(tx["excluded_req"].format(value=tx["sep"].join(_sanitize_md_inline(x) for x in labels))))
        has_guidance = True
    for field in ("scope_topics", "hints"):
        if norm_guidance[field]:
            value = tx["sep"].join(_sanitize_md_inline(x) for x in norm_guidance[field])
            lines.append(_bullet(tx[field].format(value=value)))
            has_guidance = True
    if norm_guidance["professor_messages"]:
        message = _sanitize_md_inline(norm_guidance["professor_messages"])
        lines.append(_bullet(tx["instructor_guidance"].format(value=message)))
        has_guidance = True
    if not has_guidance:
        lines.append(_bullet(tx["no_guidance"]))
    lines.append("")

    def _statement_refs(assessment: dict[str, Any]) -> str:
        sources = assessment.get("statement_sources") or [assessment.get("source_locator")]
        sid = str(assessment.get("sitting_id") or assessment.get("canonical_assessment_id") or "")
        label = _format_sitting_description(sid, assessment, lang=base_lang)
        return tx["sep"].join(
            markdown_lint.format_source_ref_md(source, label=label, root=canonical_root, lang=base_lang)
            for source in dict.fromkeys(sources)
        )

    # Unusable papers / evidence gap disclosure (no fabricated ratios)
    if not any_readable:
        lines.extend([
            _heading("##", tx["h_gap"]),
            "",
            _bullet(tx["unusable_notice"].format(count=str(len(assessments)))),
            _bullet(tx["no_ratio_notice"]),
        ])
        for a in unreadable_assessments:
            ref_str = _statement_refs(a)
            lines.append(_bullet(tx["unreadable_paper"].format(ref=ref_str)))
        for src in unattr_indet:
            ref_str = markdown_lint.format_source_ref_md(src, root=canonical_root, lang=base_lang)
            lines.append(_bullet(tx["unreadable_source"].format(ref=ref_str)))
        lines.append("")
        md = "\n".join(lines).rstrip() + "\n"
        if canonical_root is not None:
            markdown_lint.lint_markdown(md, doc_name=report_name, root=canonical_root, raise_on_error=True)
        if write and canonical_root is not None:
            target_path = canonical_root / report_name
            subject_state.atomic_write_text(target_path, md)
            if register_artifact:
                reg = subject_state.ArtifactRegistry(canonical_root, owner_role=owner_role)
                dep_list = list(dependencies) or [f"{SYNTHESIS_DIR_REL}/{fname}" for fname in SYNTHESIS_FILENAMES.values()]
                reg.register(
                    artifact_id=f"MODULE_EXAM_PATTERNS:{module_name}",
                    kind=report_name,
                    revision=revision,
                    locator=report_name,
                    sha256=subject_state.sha256_file(target_path),
                    dependencies=dep_list,
                    exposure_rule="public",
                    status="active",
                )
        return md

    def _ratios(entry: dict[str, Any], *, topic: bool):
        for row in _recurrence_rows(entry):
            prefix = _sanitize_md_inline(row["cohort"]) + ": " if "cohort" in row else ""
            if not row["readable_sittings"]:
                ratio = tx["ratio_insufficient"]
            else:
                ratio = tx["ratio"].format(pres=row["present_sittings"], read=row["readable_sittings"])
            indet = row["indeterminate_sittings"]
            suffix = tx["indet_excl" if topic else "indet_paren"].format(indet=str(indet)) if indet else ""
            yield prefix + (f"**{ratio}**" if topic else ratio) + suffix

    if note := comparability_note(freq, base_lang):
        lines.extend([note, ""])

    # Topic historical recurrence summary (union of distinct comparable sittings)
    if by_topic_freq:
        lines.extend([_heading("##", tx["h_hist_by_topic"]), ""])
        for tid in sorted(by_topic_freq.keys()):
            te = by_topic_freq[tid] or {}
            title = _sanitize_md_inline(str(te.get("title") or tid))
            for ratio in _ratios(te, topic=True):
                lines.append(_bullet(f"{title}: {ratio}"))
        lines.append("")

    # Question types (including excluded ones so history stays truthful)
    lines.extend([_heading("##", tx["h_question_types"]), ""])
    priorities_list = [p for p in (tp.get("priorities") or ()) if isinstance(p, dict)]
    seen_fids: set[str] = set()
    ordered_entries: list[tuple[dict[str, Any], str]] = []
    for pri in priorities_list:
        fid = str(pri.get("family_id") or "")
        if fid and fid not in seen_fids:
            seen_fids.add(fid)
            ordered_entries.append((pri, fid))
    for fid in sorted(by_family_freq.keys()):
        if fid not in seen_fids:
            ordered_entries.append(({"family_id": fid, "label": by_family_freq[fid].get("label", fid), "tier": "omitted", "rank": "-"}, fid))

    for pri, fid in ordered_entries:
        fam = fam_by_id.get(fid, {})
        f_entry = by_family_freq.get(fid) or {}
        qs = qs_by_fid.get(fid, [])
        raw_label = _sanitize_md_inline(str(pri.get("label") or fam.get("label") or f_entry.get("label") or fid))
        rank = pri.get("rank", "-")
        tier = _sanitize_md_inline(str(pri.get("tier") or "partial"))
        tier = _PRIORITY_TIERS.get(base_lang, {}).get(tier, tier)
        tier_reason = _sanitize_md_inline(_priority_reason(
            str(pri.get("tier_reason") or tx["default_tier_reason"]), base_lang
        ))
        topic_ids = sorted({str(t).strip() for t in (pri.get("topic_ids") or fam.get("topic_ids") or ()) if str(t).strip()})

        sittings_set: set[str] = set()
        years_set: set[int] = set()
        for coh in (f_entry.get("cohorts") or ()):
            for sid in (coh.get("present_sittings") or ()):
                sittings_set.add(str(sid))
            for yr in (coh.get("years") or ()):
                if isinstance(yr, int):
                    years_set.add(yr)
        for q in qs:
            if q.get("sitting_id"):
                sittings_set.add(str(q["sitting_id"]))
            if isinstance(q.get("year"), int):
                years_set.add(q["year"])

        variants_list, distinct_variant_count = _collect_meaningful_variants(
            f_entry,
            qs,
            family_id=fid,
            family_label=raw_label,
        )

        # Build supported human sitting descriptions without exposing synthetic IDs like final24.
        sorted_sids = sorted(sittings_set)
        raw_sitting_labels = [
            _format_sitting_description(sid, assessment_by_sid.get(sid), lang=base_lang, disambiguate=False)
            for sid in sorted_sids
        ]
        sitting_counts: dict[str, int] = {}
        for lbl in raw_sitting_labels:
            if lbl:
                sitting_counts[lbl] = sitting_counts.get(lbl, 0) + 1
        sitting_descriptions: list[str] = []
        for sid, base_lbl in zip(sorted_sids, raw_sitting_labels):
            if not base_lbl:
                continue
            final_lbl = (
                _format_sitting_description(sid, assessment_by_sid.get(sid), lang=base_lang, disambiguate=True)
                if sitting_counts.get(base_lbl, 0) > 1
                else base_lbl
            )
            if final_lbl and final_lbl not in sitting_descriptions:
                sitting_descriptions.append(final_lbl)

        formulation = ""
        for q in qs:
            prompt = str(q.get("prompt") or "").strip()
            if prompt:
                formulation = _sanitize_md_inline(prompt)
                break
        if not formulation:
            formulation = _sanitize_md_inline(str(fam.get("action") or raw_label))

        is_excl = bool(
            pri.get("guidance_excluded")
            or f_entry.get("excluded_by_guidance")
            or fid in g_excl_fams
            or any(tid in g_excl_topics for tid in topic_ids)
        )
        excl_reason = (
            str((pri.get("omission") or {}).get("reason") or "").strip()
            or str(f_entry.get("exclusion_reason") or "").strip()
            or tx["default_excl_reason"]
        )
        is_emph = bool(
            pri.get("guidance_emphasized")
            or fid in g_emph_fams
            or any(tid in g_emph_topics for tid in topic_ids)
        )

        lines.append(_heading("###", f"{rank}. {raw_label}"))
        lines.append("")
        if topic_ids:
            display_topics = list(dict.fromkeys(_sanitize_md_inline(topic_title_by_id.get(t) or t) for t in topic_ids))
            lines.append(_bullet(tx["topic"].format(value=tx["sep"].join(display_topics))))
        lines.append(_bullet(tx["priority"].format(tier=tier, reason=tier_reason)))
        for ratio in _ratios(f_entry, topic=False):
            lines.append(_bullet(tx["hist_evidence"].format(ratio=ratio)))
        if years_set:
            yrs_val = ", ".join(str(y) for y in sorted(years_set))
            lines.append(_bullet(tx["years"].format(value=yrs_val)))
        if sitting_descriptions:
            sit_val = tx["sep"].join(_sanitize_md_inline(s) for s in sitting_descriptions)
            lines.append(_bullet(tx["sittings"].format(value=sit_val)))
        if is_excl:
            lines.append(_bullet(tx["guidance_excl"].format(reason=_sanitize_md_inline(exclusion_detail(excl_reason, base_lang)))))
        elif is_emph:
            lines.append(_bullet(tx["guidance_emph"]))
        else:
            lines.append(_bullet(tx["guidance_none"]))
        lines.append(_bullet(tx["formulation"].format(value=formulation)))
        if variants_list:
            vars_fmt = tx["var_sep"].join(_sanitize_md_inline(v) for v in variants_list)
            lines.append(_bullet(tx["variants"].format(value=vars_fmt)))
        elif distinct_variant_count > 1:
            lines.append(_bullet(tx["variants"].format(value=tx["multiple_unlabeled_variants"])))
        else:
            lines.append(_bullet(tx["variants"].format(value=tx["single_variant"])))

        if qs:
            lines.append(_bullet(tx["linked_evidence"]))
            for q in sorted(qs, key=lambda x: (str(x.get("year") or ""), str(x.get("canonical_id") or ""))):
                if q.get("year"):
                    yr_label = tx["year_exam"].format(year=str(q["year"]))
                else:
                    q_sid = str(q.get("sitting_id") or q.get("canonical_assessment_id") or "").strip()
                    yr_label = _format_sitting_description(q_sid, assessment_by_sid.get(q_sid), lang=base_lang)
                ref_md = markdown_lint.format_source_ref_md(
                    q.get("source_locator"),
                    label=yr_label,
                    pages=q.get("pages"),
                    exercise=q.get("exercise"),
                    subpart=q.get("subpart"),
                    root=canonical_root,
                    lang=base_lang,
                    native_pdf_subject_id=native_pdf_subject_id,
                )
                lines.append(f"  {_bullet(ref_md)}")
        else:
            lines.append(_bullet(tx["missing_ev"]))
        lines.append("")

    # Unreadable / indeterminate evidence gaps
    if unreadable_assessments or unattr_indet:
        lines.extend([_heading("##", tx["h_gaps"]), ""])
        for a in unreadable_assessments:
            ref_str = _statement_refs(a)
            lines.append(_bullet(tx["unreadable_paper_excl"].format(ref=ref_str)))
        for src in unattr_indet:
            ref_str = markdown_lint.format_source_ref_md(src, root=canonical_root, lang=base_lang)
            lines.append(_bullet(tx["unreadable_source_excl"].format(ref=ref_str)))
        lines.append("")

    md = "\n".join(lines).rstrip() + "\n"
    if canonical_root is not None:
        markdown_lint.lint_markdown(
            md,
            doc_name=report_name,
            root=canonical_root,
            allow_native_pdf_links=bool(native_pdf_subject_id),
            raise_on_error=True,
        )

    if write and canonical_root is not None:
        target_path = canonical_root / report_name
        subject_state.atomic_write_text(target_path, md)
        if register_artifact:
            reg = subject_state.ArtifactRegistry(canonical_root, owner_role=owner_role)
            dep_list = list(dependencies) or [f"{SYNTHESIS_DIR_REL}/{fname}" for fname in SYNTHESIS_FILENAMES.values()]
            reg.register(
                artifact_id=f"MODULE_EXAM_PATTERNS:{module_name}",
                kind=report_name,
                revision=revision,
                locator=report_name,
                sha256=subject_state.sha256_file(target_path),
                dependencies=dep_list,
                exposure_rule="public",
                status="active",
            )

    return md


def _order_topics_prereq_first(
    topic_ids: list[str],
    prereqs_by_tid: dict[str, list[str]],
    rank_index: dict[str, int],
) -> list[str]:
    """Place real in-scope prerequisites immediately before their dependent topics."""
    allowed = set(topic_ids)
    emitted: list[str] = []
    emitted_set: set[str] = set()

    def _emit(tid: str, visiting: set[str]) -> None:
        if tid in emitted_set or tid in visiting or tid not in allowed:
            return
        visiting.add(tid)
        deps = [p for p in prereqs_by_tid.get(tid, ()) if p in allowed and p not in emitted_set]
        deps.sort(key=lambda p: (rank_index.get(p, 9999), p))
        for dep in deps:
            _emit(dep, visiting)
        visiting.remove(tid)
        emitted.append(tid)
        emitted_set.add(tid)

    for tid in topic_ids:
        _emit(tid, set())
    return emitted


def _variant_learning_key(q: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    vid = str(q.get("variant_id") or "").strip()
    constraints = tuple(sorted(str(c).strip().casefold() for c in (q.get("constraints") or ()) if str(c).strip()))
    return (vid, constraints)


def _partition_distinct_exam_questions(
    questions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Partition questions into distinct-value representatives and skipped repetitive drills."""
    by_key: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]]] = {}
    for q in questions:
        if not isinstance(q, dict):
            continue
        if q.get("final_scope") == "out_of_scope":
            continue
        by_key.setdefault(_variant_learning_key(q), []).append(q)

    chosen: list[tuple[tuple[int, int, int, str], dict[str, Any]]] = []
    skipped: list[dict[str, Any]] = []
    for key, group in by_key.items():
        # Pick the best representative within this variant group: complete locators + most recent year
        def _rep_score(item: dict[str, Any]) -> tuple[int, int, int, int, str]:
            has_loc = 1 if str(item.get("source_locator") or "").strip() else 0
            has_pages = 1 if item.get("pages") else 0
            has_ex_sub = 1 if (item.get("exercise") and item.get("subpart")) else 0
            year = item.get("year") if isinstance(item.get("year"), int) else 0
            return (-has_loc, -has_pages, -has_ex_sub, -year, str(item.get("canonical_id") or ""))

        group_sorted = sorted(group, key=_rep_score)
        best = group_sorted[0]
        # More common / simpler variant first, rarer / harder (more constraints) after
        vid_low = key[0].casefold()
        is_harder = 1 if any(tok in vid_low for tok in ("hard", "multi", "edge", "combined", "advanced")) else 0
        order_key = (is_harder, -len(group), len(key[1]), key[0])
        chosen.append((order_key, best))
        best_qid = str(best.get("canonical_id") or "").strip()
        for dup in group_sorted[1:]:
            skipped.append({
                "question": dup,
                "covered_by_question_id": best_qid,
                "variant_id": key[0] or None,
                "constraints": list(key[1]),
            })

    chosen.sort(key=lambda pair: pair[0])
    return ([pair[1] for pair in chosen], skipped)


def _select_distinct_exam_questions(
    questions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Select one representative per distinct learning-value variant, ordered standard -> harder/distinct."""
    return _partition_distinct_exam_questions(questions)[0]


def _normalize_page_span_token(pages: Any = None, span: Any = None) -> str:
    """Normalize a page int/range or span dict/string into a deterministic identity token."""
    if isinstance(pages, int) and not isinstance(pages, bool) and pages >= 1:
        return str(pages)
    if isinstance(pages, (list, tuple)) and len(pages) == 2:
        a, b = pages
        if type(a) is int and type(b) is int and 1 <= a <= b:
            return f"{a}" if a == b else f"{a}-{b}"
    if isinstance(pages, dict):
        a, b = pages.get("start"), pages.get("end")
        if type(a) is int and type(b) is int and 1 <= a <= b:
            return f"{a}" if a == b else f"{a}-{b}"
    if isinstance(span, dict):
        a, b = span.get("start"), span.get("end")
        if type(a) is int and type(b) is int and 1 <= a <= b:
            kind = str(span.get("kind") or "").strip().casefold()
            rng = f"{a}" if a == b else f"{a}-{b}"
            return f"{kind}:{rng}" if kind and kind != "page" else rng
        if span.get("label"):
            return " ".join(str(span["label"]).replace("–", "-").replace("—", "-").split()).strip().casefold()
    if isinstance(span, str) and span.strip():
        return " ".join(span.replace("–", "-").replace("—", "-").split()).strip().casefold()
    return ""


def _extract_passage_label(item: dict[str, Any], fallback: str = "") -> str:
    """Extract verbatim section heading, passage title, or worked-example identifier."""
    for key in ("passage_label", "section_heading", "passage_title", "reading_label", "heading", "worked_example", "label", "title"):
        raw = item.get(key)
        if isinstance(raw, str) and raw.strip():
            return " ".join(raw.split()).strip()
        if isinstance(raw, dict):
            nested = raw.get("title") or raw.get("label") or raw.get("id")
            if isinstance(nested, str) and nested.strip():
                return " ".join(nested.split()).strip()
    return " ".join(fallback.split()).strip() if fallback else ""


def reading_evidence_complete(task_id: str, entry: dict[str, Any], live_ids: set[str]) -> bool:
    """Reject missing dependencies and boilerplate from earlier draft generators."""
    needed = entry.get("needed_by_task_ids")
    raw = entry.get("without_it")
    if not isinstance(raw, str):
        return False
    reason = " ".join(raw.split()).casefold().rstrip(".!")
    return bool(
        isinstance(needed, list) and needed
        and all(isinstance(dep, str) and dep != task_id and dep in live_ids for dep in needed)
        and len(reason) >= 8 and reason not in {"placeholder", "required", "necessary", "to be determined", "looks good", "all checked", "no issues"}
        and not reason.startswith(("no dependent task identified", "reviewer should verify"))
        and "to teach the steps in" not in reason
    )


def _extract_raw_justification(item: dict[str, Any]) -> dict[str, Any]:
    """Read optional private reading justification fields from a passage or topic dict."""
    raw = item.get("justification") if isinstance(item.get("justification"), dict) else {}
    raw_needed = raw.get("needed_by_task_ids")
    if raw_needed is None:
        raw_needed = item.get("needed_by_task_ids")
    needed: list[str] = []
    if isinstance(raw_needed, (list, tuple)):
        for entry in raw_needed:
            tok = str(entry).strip()
            if tok and tok not in needed:
                needed.append(tok)
    raw_without = raw.get("without_it")
    if raw_without is None:
        raw_without = item.get("without_it")
    without_it = " ".join(str(raw_without).split()).strip() if isinstance(raw_without, str) else ""
    out: dict[str, Any] = {}
    if raw_needed is not None:
        out["needed_by_task_ids"] = needed
    if without_it:
        out["without_it"] = without_it
    return out


def task_identity_key(task: dict[str, Any]) -> str:
    """Return a deterministic semantic identity key independent of display order or source renames."""
    existing = str(task.get("task_key") or "").strip()
    if existing:
        return existing
    kind = str(task.get("kind") or "task").strip().casefold()
    topic_id = str(task.get("topic_id") or "").strip().casefold()
    if kind == "read":
        src_ref = str(task.get("source_id") or task.get("source_locator") or "").strip().casefold()
        pid_tok = str(task.get("passage_id") or "").strip().casefold()
        span_tok = _normalize_page_span_token(task.get("pages"), task.get("span"))
        lbl_tok = str(task.get("passage_label") or "").strip().casefold()
        if not any((src_ref, pid_tok, span_tok, lbl_tok)):
            return f"read:{topic_id}"
        parts = ["read", topic_id, src_ref]
        if pid_tok:
            parts.append(pid_tok)
        elif span_tok:
            parts.append(span_tok)
            if lbl_tok:
                parts.append(lbl_tok)
        elif lbl_tok:
            parts.append(lbl_tok)
        return ":".join(parts)
    if kind == "bridging":
        src_ref = str(task.get("source_id") or task.get("source_locator") or "bridge").strip().casefold()
        item = str(task.get("item_id") or task.get("exercise") or task.get("title") or "").strip().casefold()
        sub = _exercise_part(task).casefold()
        return f"bridging:{topic_id}:{src_ref}:{item}:{sub}"
    if kind == "td_tp":
        src_ref = str(task.get("source_id") or task.get("source_kind") or "td").strip().casefold()
        item = str(task.get("item_id") or task.get("exercise") or "").strip().casefold()
        sub = _exercise_part(task).casefold()
        return f"td_tp:{topic_id}:{src_ref}:{item}:{sub}"
    if kind == "exam_practice":
        qid = str(task.get("question_id") or "").strip()
        if qid:
            return f"exam:{qid}"
        fam = str(task.get("family_id") or "").strip().casefold()
        yr = str(task.get("year") or "").strip()
        ex = str(task.get("exercise") or "").strip().casefold()
        sub = str(task.get("subpart") or "").strip().casefold()
        return f"exam:{topic_id}:{fam}:{yr}:{ex}:{sub}"
    title = str(task.get("title") or "").strip().casefold()
    return f"{kind}:{topic_id}:{title}"


def _parse_task_num(task_id: Any) -> int:
    if not isinstance(task_id, str):
        return 0
    m = re.fullmatch(r"T(\d+)", task_id.strip())
    return int(m.group(1)) if m else 0


_GAP_TRANSLATIONS = {
    "english": {
        "no_past_exams": "No past exams available; priorities use curriculum emphasis and recurrence is unavailable.",
        "missing_reading_evidence": "No course reading locator found for {target}.",
        "missing_foundation": "Supplied materials skip {target}; review this foundation before starting this task.",
        "missing_td_tp_practice": "No matching TD/TP exercise found for {target}.",
        "missing_td_tp_bridge": "No matching TD/TP exercise found for {target}.",
        "indeterminate_sittings": "{count} additional paper(s) indeterminate for {target}.",
        "combined_transfer_check": "Schedule at least one combined practice task for {target} or disclose missing transfer.",
    },
    "french": {
        "no_past_exams": "Aucun ancien sujet disponible. Les priorités suivent le programme.",
        "indeterminate_exam_evidence": "Les sujets illisibles ou incertains sont exclus du dénominateur ({papers} épreuves, {sources} sources non attribuées).",
        "missing_exam_denominator": "Aucune épreuve lisible et comparable ne permet de calculer la récurrence.",
        "missing_reading_evidence": "Référence de lecture introuvable pour {target}.",
        "missing_foundation": "Les supports fournis omettent {target} ; révisez cette base avant cette tâche.",
        "missing_td_tp_practice": "Aucun exercice de TD ou TP correspondant à {target}.",
        "missing_td_tp_bridge": "Aucun lien avec un TD ou TP pour {target}.",
        "indeterminate_sittings": "Nombre de sujets incertains pour {target} — {count}.",
        "combined_transfer_check": "Prévoir un exercice combiné pour {target} ou signaler son absence.",
    },
    "arabic": {
        "no_past_exams": "لا تتوفر امتحانات سابقة. تستند الأولويات إلى المنهج.",
        "indeterminate_exam_evidence": "استُبعدت الأدلة غير المقروءة أو غير المؤكدة من المقام ({papers} امتحانات، {sources} مصادر غير منسوبة).",
        "missing_exam_denominator": "لا يوجد امتحان مقروء وقابل للمقارنة لحساب التكرار.",
        "missing_reading_evidence": "لم يُعثر على مرجع للقراءة في موضوع {target}.",
        "missing_foundation": "المواد لا تغطي {target}؛ راجعه قبل هذه المهمة.",
        "missing_td_tp_practice": "لا يوجد تمرين تطبيقي مناسب لموضوع {target}.",
        "missing_td_tp_bridge": "لا يوجد رابط بتمرين تطبيقي لموضوع {target}.",
        "indeterminate_sittings": "عدد الامتحانات غير المؤكدة لموضوع {target} — {count}.",
        "combined_transfer_check": "أدرج تمرينًا مركبًا لموضوع {target} أو وضّح غيابه.",
    },
}


def gap_detail(gap: dict, language: str) -> str:
    if gap.get("custom_detail"):
        return str(gap.get("original_detail") or gap.get("detail") or gap.get("kind") or "gap")
    template = _GAP_TRANSLATIONS.get(language, {}).get(gap.get("kind"))
    if template:
        unknown_num = "؟" if language == "arabic" else "?"
        target = (
            gap.get("foundation")
            or gap.get("title")
            or gap.get("family_label")
            or gap.get("target")
        )
        return template.format(
            target=target,
            count=gap.get("count", unknown_num),
            papers=gap.get("papers", unknown_num),
            sources=gap.get("sources", unknown_num),
        )
    return gap.get("original_detail") or gap.get("detail") or gap.get("kind") or "gap"


def student_facing_gaps(study_plan: dict[str, Any], language: str) -> list[str]:
    """Consolidate duplicate student-facing missing-TD/TP summaries while keeping private records intact."""
    raw_gaps = [g for g in (study_plan.get("gaps") or ()) if isinstance(g, dict)]
    if not raw_gaps:
        return []

    topic_titles: dict[str, str] = {}
    family_topics: dict[str, list[str]] = {}
    family_labels: dict[str, str] = {}

    def _register_family(fid: str, flbl: str, tid: str) -> None:
        if not fid:
            return
        if tid and tid not in family_topics.setdefault(fid, []):
            family_topics[fid].append(tid)
        if flbl and fid not in family_labels:
            family_labels[fid] = flbl

    for blk_key in ("core_topics", "optional_topics"):
        for blk in (study_plan.get(blk_key) or ()):
            if not isinstance(blk, dict):
                continue
            tid = str(blk.get("topic_id") or "").strip()
            title = str(blk.get("title") or "").strip()
            if tid and title:
                topic_titles[tid] = title
            for qt in (blk.get("question_types") or ()):
                if isinstance(qt, dict):
                    _register_family(str(qt.get("family_id") or "").strip(), str(qt.get("label") or "").strip(), tid)
            for task in (blk.get("tasks") or ()):
                if isinstance(task, dict):
                    _register_family(str(task.get("family_id") or "").strip(), str(task.get("family_label") or "").strip(), tid)

    practice_gap_tids: set[str] = set()
    practice_gap_titles: set[str] = set()
    for g in raw_gaps:
        if g.get("kind") == "missing_td_tp_practice":
            for cand in (g.get("topic_id"), g.get("target")):
                if isinstance(cand, str) and cand.strip():
                    practice_gap_tids.add(cand.strip())
            t_lbl = str(g.get("title") or "").strip()
            if t_lbl:
                practice_gap_titles.add(t_lbl.casefold())

    rendered: list[str] = []
    seen_rendered: set[str] = set()
    for g in raw_gaps:
        kind = str(g.get("kind") or "").strip()
        target_str = str(g.get("target") or "").strip()
        g_tids: list[str] = []
        if isinstance(g.get("topic_ids"), list):
            g_tids = [str(x).strip() for x in g["topic_ids"] if str(x).strip()]
        elif isinstance(g.get("topic_id"), str) and g["topic_id"].strip():
            g_tids = [g["topic_id"].strip()]
        elif target_str in family_topics:
            g_tids = list(family_topics[target_str])
        elif target_str in topic_titles:
            g_tids = [target_str]

        if kind == "missing_td_tp_bridge":
            if g_tids and all(tid in practice_gap_tids for tid in g_tids):
                continue
            g_title = str(g.get("title") or "").strip()
            if g_title and g_title.casefold() in practice_gap_titles:
                continue

        enriched = dict(g)
        if not enriched.get("title"):
            resolved_titles = [topic_titles[t] for t in g_tids if t in topic_titles]
            if resolved_titles:
                enriched["title"] = ", ".join(dict.fromkeys(resolved_titles))
        if not enriched.get("family_label") and target_str in family_labels:
            enriched["family_label"] = family_labels[target_str]

        text = gap_detail(enriched, language)
        norm = " ".join(text.split()).strip()
        if norm and norm.casefold() not in seen_rendered:
            seen_rendered.add(norm.casefold())
            rendered.append(text)
    return rendered


def _matches_exam_format(item: dict, requested: str) -> bool:
    """Use declared formats and recognizable question actions, leaving general guidance open."""
    formats = {
        "mcq": r"\b(?:mcqs?|qcm|multiple[- ]choice)\b",
        "coding": r"\b(?:code|coding|programming|implement|implementation)\b",
        "trace": r"\b(?:trace|tracing|dry run)\b",
        "theory": r"\b(?:theory|theoretical|explain|definition)\b",
        "proof": r"\b(?:prove|proofs?)\b",
        "written": r"\bwritten\b",
        "oral": r"\boral\b",
        "practical": r"\b(?:practical|lab)\b",
    }
    def categories(value):
        return {key for key, pattern in formats.items() if re.search(pattern, value, re.I)}

    wanted = categories(requested)
    declared = item.get("exam_format") or item.get("question_format") or item.get("format")
    if "practical" in wanted:
        wanted.add("coding")
    if "oral" in wanted:
        wanted.add("theory")
    if declared:
        actual = categories(str(declared))
        if actual and wanted:
            return bool(actual & wanted)
        return requested.casefold() in {"", "unknown", "mixed"} or str(declared).casefold() in requested.casefold()
    if not wanted or "written" in wanted:
        return True
    actual = categories(" ".join(str(item.get(k) or "") for k in
                                 ("question_type", "action", "pattern_label", "prompt", "title", "family_id")))
    return bool(actual & wanted) if actual else "only" not in requested.casefold()


def _resolve_mastered_topic_ids(
    profile: dict[str, Any] | None,
    cm_topics: dict[str, dict[str, Any]],
    by_topic_freq: dict[str, Any],
) -> tuple[list[str], set[str]]:
    """Resolve opportunistic mastered_topics from profile against known topic IDs and titles."""
    prof = profile if isinstance(profile, dict) else {}
    raw_tokens = _split_guidance_tokens(prof.get("mastered_topics"))
    if not raw_tokens:
        return ([], set())

    lookup: dict[str, str] = {}
    for tid, cm_t in cm_topics.items():
        lookup[tid.casefold()] = tid
        title = str(cm_t.get("title") or "").strip()
        if title:
            lookup[title.casefold()] = tid
    for tid, entry in by_topic_freq.items():
        lookup.setdefault(str(tid).casefold(), str(tid))
        if isinstance(entry, dict):
            title = str(entry.get("title") or "").strip()
            if title:
                lookup.setdefault(title.casefold(), str(tid))

    resolved: set[str] = set()
    for tok in raw_tokens:
        low = tok.casefold()
        if low in lookup:
            resolved.add(lookup[low])
            continue
        for key, tid in lookup.items():
            if len(low) >= 4 and (low in key or key in low):
                resolved.add(tid)
    return (raw_tokens, resolved)


def _collect_completed_task_ids(
    root: str | Path | None,
    profile: dict[str, Any] | None,
    prev_plan: dict[str, Any] | None,
    explicit_completed: set[str] | list[str] | tuple[str, ...] | None,
) -> set[str]:
    """Collect already-checked task IDs from explicit input, profile, previous plan, and current on-disk checklists."""
    completed: set[str] = {
        str(x).strip() for x in (explicit_completed or ()) if isinstance(x, str) and str(x).strip()
    }
    if root is None:
        return completed | progress.saved_completed_ids(profile or {}, prev_plan)
    canonical = subject_state.resolve_subject_root(root)
    return progress.reconcile_module_progress(
        canonical, canonical / subject_state.STATE_DIR_NAME,
        profile_override=profile, study_plan=prev_plan, explicit_completed=completed,
    )["checked"]


_MAX_CHAINS_PER_TARGET = 64


def _topic_node_id(topic_id: str) -> str:
    return f"topic:{topic_id}"


def _qt_node_id(family_id: str) -> str:
    return f"qt:{family_id}"


def _task_node_id(task_id: str) -> str:
    return f"task:{task_id}"


def _concept_node_id(label: str, *, scope_suffix: str = "") -> str:
    base = f"concept:{_slug_node_token(label)}"
    if scope_suffix:
        return f"{base}:{_slug_node_token(scope_suffix)}"
    return base


def _is_mastered_terminal(node: dict[str, Any]) -> bool:
    return node.get("mastered") is True and node.get("termination") in (None, "mastered_topic")


def _iter_plan_tasks(study_plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect tasks in plan order across flat lists and nested topic blocks without duplicate IDs."""
    ordered: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _add(task: Any) -> None:
        if not isinstance(task, dict):
            return
        task_id = str(task.get("id") or "").strip()
        if not task_id or task_id in seen_ids:
            return
        seen_ids.add(task_id)
        ordered.append(task)

    for key in ("tasks", "optional_tasks"):
        for task in study_plan.get(key) or ():
            _add(task)
    for blk_key in ("core_topics", "optional_topics"):
        for blk in study_plan.get(blk_key) or ():
            if isinstance(blk, dict):
                for task in blk.get("tasks") or ():
                    _add(task)
    return ordered


def _normalize_missing_foundation(raw_mf: Any) -> dict[str, Any] | None:
    if isinstance(raw_mf, str) and raw_mf.strip():
        f_name = raw_mf.strip()
        return {
            "foundation": f_name,
            "detail": f"Supplied materials skip {f_name}; review this foundation before starting this task.",
            "custom_detail": False,
            "task_scoped": False,
        }
    if isinstance(raw_mf, dict):
        f_name = str(raw_mf.get("foundation") or raw_mf.get("prerequisite") or raw_mf.get("title") or "").strip()
        raw_detail = str(raw_mf.get("detail") or "").strip()
        if not f_name and not raw_detail:
            return None
        entry: dict[str, Any] = {
            "foundation": f_name or raw_detail,
            "detail": raw_detail or f"Supplied materials skip {f_name}; review this foundation before starting this task.",
            "custom_detail": bool(raw_detail),
            "task_scoped": any(
                bool(raw_mf.get(k)) for k in ("dependent_task_id", "dependent_task_kind", "exercise", "question_id")
            ),
        }
        for match_key in ("dependent_task_id", "dependent_task_kind", "exercise", "question_id", "prerequisite_id"):
            if raw_mf.get(match_key):
                entry[match_key] = str(raw_mf[match_key]).strip()
        return entry
    return None


def _match_dependent_task(mf_entry: dict[str, Any], block_tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
    if mf_entry.get("dependent_task_id"):
        found = next((t for t in block_tasks if t.get("id") == mf_entry["dependent_task_id"]), None)
        if found is not None:
            return found
    if mf_entry.get("question_id"):
        found = next((t for t in block_tasks if t.get("question_id") == mf_entry["question_id"]), None)
        if found is not None:
            return found
    if mf_entry.get("exercise"):
        ex_low = mf_entry["exercise"].casefold()
        found = next((t for t in block_tasks if str(t.get("exercise") or "").casefold() == ex_low), None)
        if found is not None:
            return found
    if mf_entry.get("dependent_task_kind"):
        kind_low = mf_entry["dependent_task_kind"].casefold()
        found = next((t for t in block_tasks if str(t.get("kind") or "").casefold() == kind_low), None)
        if found is not None:
            return found
    return block_tasks[0] if block_tasks else None


def _resolve_planning_scope(
    synthesis_products: dict[str, dict[str, Any]],
    *,
    course_map: dict[str, Any] | None,
    exam_guidance: dict[str, Any] | None,
    profile: dict[str, Any] | None,
) -> dict[str, Any]:
    """Resolve guidance, mastered topics, allowed prerequisite closure, and in-scope topics."""
    tp = synthesis_products.get("topic_priorities") or {}
    freq = synthesis_products.get("frequency_matrix") or {}
    prof = profile if isinstance(profile, dict) else {}

    guidance = dict(tp.get("exam_guidance") or {})
    for key in ("scope_topics", "exam_format"):
        if key in prof:
            guidance[key] = prof[key]
    guidance.update(prof.get("exam_guidance") or {})
    norm_guidance = _normalize_exam_guidance(
        exam_guidance if exam_guidance is not None else guidance,
        prof,
        course_map,
    )
    g_excl_topics = set(norm_guidance["excluded_topics"])
    g_excl_fams = set(norm_guidance["excluded_families"])
    scope = set(norm_guidance["scope_topics"])

    cm_topics: dict[str, dict[str, Any]] = {}
    for t in ((course_map or {}).get("topics") or ()):
        if isinstance(t, dict) and t.get("topic_id"):
            cm_topics[str(t["topic_id"]).strip()] = t
    by_topic_freq = freq.get("by_topic") or {}
    priorities_list = [p for p in (tp.get("priorities") or ()) if isinstance(p, dict)]

    mastered_raw, mastered_tids = _resolve_mastered_topic_ids(prof, cm_topics, by_topic_freq)
    mastered_raw_lower = {r.casefold() for r in mastered_raw}

    def _is_topic_mastered(tid: str) -> bool:
        cm_t = cm_topics.get(tid) or {}
        title = str(cm_t.get("title") or (by_topic_freq.get(tid) or {}).get("title") or tid).strip()
        return (
            tid in mastered_tids
            or tid.casefold() in mastered_raw_lower
            or title.casefold() in mastered_raw_lower
        )

    allowed_topics = scope.copy()
    pending = list(scope - g_excl_topics)
    while pending:
        current = pending.pop()
        if _is_topic_mastered(current):
            continue
        deps = list(cm_topics.get(current, {}).get("prerequisites") or ())
        for pri in priorities_list:
            if current in (pri.get("topic_ids") or ()):
                deps.extend(pri.get("prerequisites") or ())
        for dep in deps:
            if dep not in allowed_topics and dep not in g_excl_topics:
                allowed_topics.add(dep)
                pending.append(dep)

    fams_by_tid: dict[str, list[dict[str, Any]]] = {}
    for pri in priorities_list:
        tids = [str(t).strip() for t in (pri.get("topic_ids") or ()) if str(t).strip()]
        if not tids:
            tids = [str(pri.get("family_id") or "unknown")]
        for tid in tids:
            fams_by_tid.setdefault(tid, []).append(pri)

    all_tids = sorted(set(cm_topics.keys()) | set(by_topic_freq.keys()) | set(fams_by_tid.keys()))
    in_scope_tids: list[str] = []
    for tid in all_tids:
        cm_t = cm_topics.get(tid) or {}
        t_fams = fams_by_tid.get(tid, [])
        is_excl = bool(
            cm_t.get("excluded")
            or tid in g_excl_topics
            or (scope and tid not in allowed_topics)
            or (t_fams and all(
                p.get("tier") == "omitted"
                or p.get("guidance_excluded")
                or str(p.get("family_id") or "") in g_excl_fams
                for p in t_fams
            ))
        )
        if not is_excl:
            in_scope_tids.append(tid)

    referenced_as_prereq: set[str] = set()
    for tid in in_scope_tids:
        if _is_topic_mastered(tid):
            continue
        cm_t = cm_topics.get(tid) or {}
        for pr in cm_t.get("prerequisites") or ():
            pr_s = str(pr).strip()
            if pr_s:
                referenced_as_prereq.add(pr_s)
        for pri in fams_by_tid.get(tid, ()):
            for pr in pri.get("prerequisites") or ():
                pr_s = str(pr).strip()
                if pr_s:
                    referenced_as_prereq.add(pr_s)
    for pri in priorities_list:
        if pri.get("tier") == "omitted" or pri.get("guidance_excluded") or str(pri.get("family_id") or "") in g_excl_fams:
            continue
        for pr in pri.get("prerequisites") or ():
            pr_s = str(pr).strip()
            if pr_s:
                referenced_as_prereq.add(pr_s)

    return {
        "tp": tp,
        "freq": freq,
        "is_no_exam": bool(tp.get("is_no_exam") or freq.get("is_no_exam")),
        "norm_guidance": norm_guidance,
        "g_excl_topics": g_excl_topics,
        "g_excl_fams": g_excl_fams,
        "scope": scope,
        "allowed_topics": allowed_topics,
        "cm_topics": cm_topics,
        "by_topic_freq": by_topic_freq,
        "priorities_list": priorities_list,
        "fams_by_tid": fams_by_tid,
        "all_tids": all_tids,
        "in_scope_tids": in_scope_tids,
        "mastered_raw": mastered_raw,
        "mastered_tids": mastered_tids,
        "mastered_raw_lower": mastered_raw_lower,
        "is_topic_mastered": _is_topic_mastered,
        "referenced_as_prereq": referenced_as_prereq,
    }


def _topic_source_locator(cm_topic: dict[str, Any] | None) -> tuple[str, Any, Any]:
    """Return (locator, pages, source_id) from a course_map topic or its passages."""
    if not isinstance(cm_topic, dict):
        return ("", None, None)
    loc = str(cm_topic.get("locator") or "").strip()
    if loc:
        return (loc, copy.deepcopy(cm_topic.get("pages")), cm_topic.get("source_id"))
    for passage in cm_topic.get("passages") or ():
        if isinstance(passage, dict):
            p_loc = str(passage.get("locator") or passage.get("source_locator") or "").strip()
            if p_loc:
                return (
                    p_loc,
                    copy.deepcopy(passage.get("pages")),
                    passage.get("source_id") if passage.get("source_id") is not None else cm_topic.get("source_id"),
                )
    return ("", None, cm_topic.get("source_id"))


def _slug_node_token(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().casefold()).strip("_")
    return cleaned or "unnamed"


def _is_valid_missing_foundation_gap(gap: Any) -> bool:
    return (
        isinstance(gap, dict)
        and str(gap.get("kind") or "").strip() == "missing_foundation"
        and bool(str(gap.get("foundation") or "").strip())
        and bool(str(gap.get("detail") or "").strip())
    )


def _collect_target_chains(
    start_id: str,
    nodes: dict[str, dict[str, Any]],
) -> tuple[list[list[str]], bool]:
    """Return deduplicated simple chains from start_id to terminal endpoints."""
    chains: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    truncated = False

    def _walk(node_id: str, path: list[str]) -> None:
        nonlocal truncated
        if truncated:
            return
        node = nodes.get(node_id)
        if not isinstance(node, dict):
            return
        if _is_mastered_terminal(node):
            tup = tuple(path)
            if tup not in seen:
                seen.add(tup)
                chains.append(list(tup))
            return
        prereqs = [str(p) for p in (node.get("prerequisites") or ()) if str(p) in nodes and str(p) not in path]
        if not prereqs:
            tup = tuple(path)
            if tup not in seen:
                seen.add(tup)
                chains.append(list(tup))
                if len(chains) >= _MAX_CHAINS_PER_TARGET:
                    truncated = True
            return
        for prereq in prereqs:
            if len(chains) >= _MAX_CHAINS_PER_TARGET:
                truncated = True
                return
            _walk(prereq, path + [prereq])

    _walk(start_id, [start_id])
    return (chains, truncated)


def load_prerequisite_graph(root: str | Path) -> dict[str, Any] | None:
    """Load persisted .exam-prep/planning/prerequisite-graph.json or return None if absent."""
    canonical_root = subject_state.resolve_subject_root(root)
    path = canonical_root / PREREQUISITE_GRAPH_REL
    if not path.is_file():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"Invalid prerequisite graph document at {PREREQUISITE_GRAPH_REL}")
    return doc


def validate_prerequisite_graph(
    graph: Any,
    *,
    study_plan: dict[str, Any] | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate cycles, dangling refs, and zero-prior-knowledge endpoints deterministically."""
    violations: list[dict[str, Any]] = []

    def _fail(kind: str, message: str, **ctx: Any) -> None:
        violations.append({"kind": kind, "message": message, **ctx})

    def _finalize(
        *,
        source_backed: list[str] | None = None,
        mastered_nodes: list[str] | None = None,
        gap_nodes: list[str] | None = None,
        checked_targets: int = 0,
    ) -> dict[str, Any]:
        result = {
            "ok": len(violations) == 0,
            "violations": violations,
            "terminal_endpoints": {
                "source_backed_foundations": source_backed or [],
                "mastered_topics": mastered_nodes or [],
                "missing_foundation_gaps": gap_nodes or [],
            },
            "checked_targets": checked_targets,
        }
        if raise_on_error and violations:
            raise PrerequisiteGraphError(violations)
        return result

    if not isinstance(graph, dict):
        _fail("invalid_schema", "Prerequisite graph must be a JSON object.")
        return _finalize()

    raw_nodes = graph.get("nodes")
    if not isinstance(raw_nodes, dict):
        _fail("invalid_schema", "Prerequisite graph 'nodes' must be an object.")
        return _finalize()

    nodes: dict[str, dict[str, Any]] = {}
    for nid, nval in raw_nodes.items():
        if not isinstance(nid, str) or not nid.strip() or not isinstance(nval, dict):
            _fail("invalid_schema", f"Node entry {nid!r} must map a non-empty ID to an object.")
            continue
        nodes[nid] = nval

    # 1. Dangling prerequisite references and target references.
    for nid in sorted(nodes):
        node = nodes[nid]
        if _is_mastered_terminal(node):
            continue
        prereqs = node.get("prerequisites")
        if prereqs is None:
            continue
        if not isinstance(prereqs, list):
            _fail("invalid_schema", f"Node {nid!r} 'prerequisites' must be a list.", node_id=nid)
            continue
        for prereq in prereqs:
            pr_id = str(prereq or "").strip()
            if not pr_id or pr_id not in nodes:
                _fail(
                    "dangling_reference",
                    f"Node {nid!r} references missing prerequisite {prereq!r}.",
                    node_id=nid,
                    missing_prerequisite=pr_id,
                )

    targets = graph.get("targets") if isinstance(graph.get("targets"), dict) else {}
    target_ids: list[str] = []
    for t_group in ("question_types", "study_tasks"):
        raw_list = targets.get(t_group) or []
        if not isinstance(raw_list, list):
            _fail("invalid_schema", f"targets.{t_group} must be a list.")
            continue
        for tid in raw_list:
            tid_s = str(tid or "").strip()
            if not tid_s or tid_s not in nodes:
                _fail(
                    "dangling_reference",
                    f"targets.{t_group} references missing node {tid!r}.",
                    target_id=tid_s,
                    group=t_group,
                )
            else:
                target_ids.append(tid_s)

    # 2. Cycle detection (recursion stops at mastered_topic nodes).
    visiting: set[str] = set()
    visited: set[str] = set()

    def _dfs(nid: str, stack: list[str]) -> None:
        visiting.add(nid)
        stack.append(nid)
        node = nodes[nid]
        if not _is_mastered_terminal(node):
            for prereq in node.get("prerequisites") or ():
                pr_id = str(prereq or "").strip()
                if pr_id not in nodes:
                    continue
                if pr_id in visiting:
                    start = stack.index(pr_id)
                    cycle = stack[start:] + [pr_id]
                    _fail(
                        "cycle",
                        "Cyclic prerequisite dependency detected: " + " -> ".join(cycle),
                        cycle=cycle,
                    )
                elif pr_id not in visited:
                    _dfs(pr_id, stack)
        stack.pop()
        visiting.remove(nid)
        visited.add(nid)

    for nid in sorted(nodes):
        if nid not in visited:
            _dfs(nid, [])

    # 3. Terminal endpoint grounding checks.
    source_backed: list[str] = []
    mastered_nodes: list[str] = []
    gap_nodes: list[str] = []
    for nid in sorted(nodes):
        node = nodes[nid]
        term = node.get("termination")
        is_target_kind = node.get("kind") in {"study_task", "question_type"}
        has_locator = bool(str(node.get("source_locator") or "").strip())
        has_gap = _is_valid_missing_foundation_gap(node.get("evidence_gap"))
        prereqs = node.get("prerequisites") if isinstance(node.get("prerequisites"), list) else []

        if term is not None and term not in PREREQUISITE_TERMINATION_KINDS:
            _fail("invalid_termination", f"Node {nid!r} has invalid termination {term!r}.", node_id=nid)
            continue

        if node.get("mastered") is True:
            if not _is_mastered_terminal(node):
                _fail("invalid_termination", f"Mastered node {nid!r} must terminate as 'mastered_topic'.", node_id=nid)
            else:
                mastered_nodes.append(nid)
            continue

        if not prereqs:
            if term == "source_backed_foundation":
                if not has_locator or is_target_kind:
                    _fail(
                        "invalid_termination",
                        f"Node {nid!r} cannot terminate as 'source_backed_foundation' without a foundational source_locator.",
                        node_id=nid,
                    )
                else:
                    source_backed.append(nid)
            elif term == "mastered_topic":
                _fail(
                    "invalid_termination",
                    f"Node {nid!r} claims 'mastered_topic' without mastered=true.",
                    node_id=nid,
                )
            elif term == "missing_foundation_gap":
                if not has_gap:
                    _fail(
                        "invalid_termination",
                        f"Node {nid!r} claims 'missing_foundation_gap' without valid evidence_gap.",
                        node_id=nid,
                    )
                else:
                    gap_nodes.append(nid)
            elif has_locator and not is_target_kind:
                source_backed.append(nid)
            elif has_gap:
                gap_nodes.append(nid)
            else:
                _fail(
                    "ungrounded_prerequisite",
                    f"Prerequisite chain node {nid!r} has no source-backed foundation, mastered topic, or evidence gap.",
                    node_id=nid,
                )
        elif term is not None:
            _fail(
                "invalid_termination",
                f"Non-terminal node {nid!r} with prerequisites cannot claim termination {term!r}.",
                node_id=nid,
            )

    # 4. When study_plan is supplied, verify task coverage and inline evidence-gap callouts in plan order.
    if isinstance(study_plan, dict):
        plan_tasks = _iter_plan_tasks(study_plan)
        study_task_targets = set(str(x) for x in (targets.get("study_tasks") or ()))
        for task in plan_tasks:
            task_id = str(task["id"]).strip()
            task_node_id = _task_node_id(task_id)
            if task_node_id not in nodes or task_node_id not in study_task_targets:
                _fail(
                    "missing_task_node",
                    f"Study task {task_id!r} is missing from prerequisite graph.",
                    task_id=task_id,
                )

        # Nodes referenced as prerequisites by another topic (or question_type outside its own topic_ids)
        # cannot downgrade to missing_reading_evidence.
        prereq_of_other_node: set[str] = set()
        for node in nodes.values():
            kind = node.get("kind")
            if kind not in {"topic", "question_type"} or _is_mastered_terminal(node):
                continue
            own_topic_nodes = {
                _topic_node_id(str(t).strip())
                for t in (node.get("topic_ids") or ())
                if str(t).strip()
            }
            for prereq in node.get("prerequisites") or ():
                prereq_id = str(prereq).strip()
                if kind == "question_type" and prereq_id in own_topic_nodes:
                    continue
                prereq_of_other_node.add(prereq_id)

        def _gap_tokens(gap_node_id: str) -> set[str]:
            gap_node = nodes.get(gap_node_id) or {}
            evidence_gap = gap_node.get("evidence_gap") if isinstance(gap_node.get("evidence_gap"), dict) else {}
            tokens = set()
            for raw in (
                gap_node_id,
                gap_node_id.split(":", 1)[-1],
                gap_node.get("topic_id"),
                gap_node.get("label"),
                evidence_gap.get("foundation"),
                evidence_gap.get("prerequisite_id"),
            ):
                tok = str(raw or "").strip().casefold()
                if tok:
                    tokens.add(tok)
            return tokens

        def _reachable_gap_nodes(start_node_id: str) -> list[str]:
            found: list[str] = []
            seen_walk: set[str] = set()
            stack = [start_node_id]
            while stack:
                current_id = stack.pop()
                if current_id in seen_walk or current_id not in nodes:
                    continue
                seen_walk.add(current_id)
                current_node = nodes[current_id]
                if _is_mastered_terminal(current_node):
                    continue
                if current_node.get("termination") == "missing_foundation_gap" or _is_valid_missing_foundation_gap(current_node.get("evidence_gap")):
                    found.append(current_id)
                    continue
                for prereq in current_node.get("prerequisites") or ():
                    stack.append(str(prereq).strip())
            return sorted(set(found))

        plan_reading_gap_targets = {
            str(g.get("target") or "").strip().casefold()
            for g in (study_plan.get("gaps") or ())
            if isinstance(g, dict) and g.get("kind") == "missing_reading_evidence"
        }
        plan_reading_gap_topics = {
            str(g.get("topic_id") or "").strip().casefold()
            for g in (study_plan.get("gaps") or ())
            if isinstance(g, dict) and g.get("kind") == "missing_reading_evidence" and g.get("topic_id")
        }

        seen_callout_tokens: set[str] = set()
        for task in plan_tasks:
            for callout in task.get("missing_foundations") or ():
                if isinstance(callout, str) and callout.strip():
                    seen_callout_tokens.add(callout.strip().casefold())
                elif isinstance(callout, dict) and str(callout.get("detail") or "").strip():
                    for key in ("foundation", "prerequisite_id", "node_id"):
                        val = str(callout.get(key) or "").strip().casefold()
                        if val:
                            seen_callout_tokens.add(val)
            task_id = str(task["id"]).strip()
            task_node_id = _task_node_id(task_id)
            if task_node_id not in nodes:
                continue
            for gap_node_id in _reachable_gap_nodes(task_node_id):
                gap_node = nodes[gap_node_id]
                evidence_gap = gap_node.get("evidence_gap") if isinstance(gap_node.get("evidence_gap"), dict) else {}
                if (
                    evidence_gap.get("gap_kind") == "missing_reading_evidence"
                    and gap_node_id not in prereq_of_other_node
                ):
                    gap_topic_id = str(gap_node.get("topic_id") or "").strip().casefold()
                    if (
                        gap_topic_id in plan_reading_gap_targets
                        or gap_topic_id in plan_reading_gap_topics
                        or any(t.startswith(f"{gap_topic_id}:") for t in plan_reading_gap_targets if gap_topic_id)
                    ):
                        continue
                if not (_gap_tokens(gap_node_id) & seen_callout_tokens):
                    _fail(
                        "unflagged_missing_foundation",
                        f"Study task {task_id!r} depends on missing foundation {gap_node_id!r} without an inline evidence gap callout at or before this task.",
                        task_id=task_id,
                        gap_node_id=gap_node_id,
                    )

    return _finalize(
        source_backed=source_backed,
        mastered_nodes=mastered_nodes,
        gap_nodes=gap_nodes,
        checked_targets=len(set(target_ids)),
    )


def build_prerequisite_graph(
    synthesis_products: dict[str, dict[str, Any]],
    *,
    course_map: dict[str, Any] | None = None,
    exam_guidance: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    study_plan: dict[str, Any] | None = None,
    root: str | Path | None = None,
    write: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Build, validate, and optionally persist the recursive prerequisite graph."""
    if write:
        checkpoints.require_parent_writer(owner_role, "prerequisite graph")
        if root is None:
            raise ValueError("root is required when write=True")

    resolved = _resolve_planning_scope(
        synthesis_products,
        course_map=course_map,
        exam_guidance=exam_guidance,
        profile=profile,
    )
    is_no_exam = resolved["is_no_exam"]
    g_excl_fams = resolved["g_excl_fams"]
    scope = resolved["scope"]
    cm_topics = resolved["cm_topics"]
    by_topic_freq = resolved["by_topic_freq"]
    priorities_list = resolved["priorities_list"]
    fams_by_tid = resolved["fams_by_tid"]
    in_scope_tids = resolved["in_scope_tids"]
    in_scope_set = set(in_scope_tids)
    mastered_raw = resolved["mastered_raw"]
    is_topic_mastered = resolved["is_topic_mastered"]
    referenced_as_prereq = resolved["referenced_as_prereq"]

    # Index explicit missing_foundations from course_map (per-topic and top-level).
    explicit_mfs_by_tid: dict[str, list[dict[str, Any]]] = {}
    for tid, cm_t in cm_topics.items():
        for raw_mf in cm_t.get("missing_foundations") or ():
            norm_mf = _normalize_missing_foundation(raw_mf)
            if norm_mf is not None:
                explicit_mfs_by_tid.setdefault(tid, []).append(norm_mf)
    for raw_mf in (course_map or {}).get("missing_foundations") or ():
        if isinstance(raw_mf, dict) and raw_mf.get("topic_id"):
            norm_mf = _normalize_missing_foundation(raw_mf)
            if norm_mf is not None:
                explicit_mfs_by_tid.setdefault(str(raw_mf["topic_id"]).strip(), []).append(norm_mf)

    nodes: dict[str, dict[str, Any]] = {}
    qt_targets: list[str] = []
    task_targets: list[str] = []

    def _ensure_concept_gap_node(mf_entry: dict[str, Any], *, scope_suffix: str = "") -> str:
        cnid = _concept_node_id(mf_entry["foundation"])
        existing = nodes.get(cnid)
        if existing is not None:
            existing_detail = str((existing.get("evidence_gap") or {}).get("detail") or "").strip()
            if existing_detail != mf_entry["detail"] and scope_suffix:
                cnid = _concept_node_id(mf_entry["foundation"], scope_suffix=scope_suffix)
        if cnid not in nodes:
            nodes[cnid] = {
                "id": cnid,
                "kind": "concept",
                "label": mf_entry["foundation"],
                "prerequisites": [],
                "mastered": False,
                "evidence_gap": {
                    "kind": "missing_foundation",
                    "foundation": mf_entry["foundation"],
                    "detail": mf_entry["detail"],
                },
                "termination": "missing_foundation_gap",
            }
            if mf_entry.get("prerequisite_id"):
                nodes[cnid]["evidence_gap"]["prerequisite_id"] = mf_entry["prerequisite_id"]
        return cnid

    def _ensure_topic_node(tid: str) -> str:
        nid = _topic_node_id(tid)
        if nid in nodes:
            return nid
        cm_t = cm_topics.get(tid) or {}
        t_freq = by_topic_freq.get(tid) or {}
        title = str(cm_t.get("title") or t_freq.get("title") or tid).strip()
        is_mastered = is_topic_mastered(tid)
        loc, pages, src_id = _topic_source_locator(cm_t)
        raw_prereqs: list[str] = []
        for pr in cm_t.get("prerequisites") or ():
            pr_s = str(pr).strip()
            if pr_s and pr_s not in raw_prereqs:
                raw_prereqs.append(pr_s)
        for pri in fams_by_tid.get(tid, ()):
            for pr in pri.get("prerequisites") or ():
                pr_s = str(pr).strip()
                if pr_s and pr_s not in raw_prereqs:
                    raw_prereqs.append(pr_s)
        node: dict[str, Any] = {
            "id": nid,
            "kind": "topic",
            "label": title,
            "topic_id": tid,
            "prerequisites": [] if is_mastered else [_topic_node_id(p) for p in raw_prereqs],
            "mastered": is_mastered,
            "evidence_gap": None,
            "termination": "mastered_topic" if is_mastered else None,
        }
        if is_mastered and raw_prereqs:
            node["stopped_prerequisites"] = list(raw_prereqs)
        if loc:
            node["source_locator"] = loc
        if pages is not None:
            node["pages"] = pages
        if src_id is not None:
            node["source_id"] = src_id
        nodes[nid] = node
        if is_mastered:
            return nid
        for pr in raw_prereqs:
            _ensure_topic_node(pr)
        # Attach explicit missing_foundations (task-scoped entries attach to tasks when study_plan is supplied).
        for mf_entry in explicit_mfs_by_tid.get(tid, ()):
            if mf_entry["task_scoped"] and isinstance(study_plan, dict):
                continue
            cnid = _ensure_concept_gap_node(mf_entry, scope_suffix=tid)
            if cnid not in node["prerequisites"]:
                node["prerequisites"].append(cnid)
        if not node["prerequisites"]:
            if loc:
                node["termination"] = "source_backed_foundation"
            elif tid in referenced_as_prereq:
                node["evidence_gap"] = {
                    "kind": "missing_foundation",
                    "foundation": title,
                    "prerequisite_id": tid,
                    "detail": f"Supplied materials skip {title}; review this foundation before starting this task.",
                }
                node["termination"] = "missing_foundation_gap"
            else:
                node["evidence_gap"] = {
                    "kind": "missing_foundation",
                    "gap_kind": "missing_reading_evidence",
                    "foundation": title,
                    "detail": f"No course reading locator found for {title}.",
                }
                node["termination"] = "missing_foundation_gap"
        return nid

    for tid in in_scope_tids:
        _ensure_topic_node(tid)
    # Build question-type target nodes.
    for pri in sorted(priorities_list, key=lambda p: (int(p.get("rank", 999)), str(p.get("family_id") or ""))):
        fid = str(pri.get("family_id") or "").strip()
        if not fid or pri.get("tier") == "omitted" or pri.get("guidance_excluded") or fid in g_excl_fams:
            continue
        tids = [str(t).strip() for t in (pri.get("topic_ids") or ()) if str(t).strip()]
        if scope and tids and not (set(tids) & in_scope_set):
            continue
        q_prereqs: list[str] = []
        for tid in tids:
            if tid in in_scope_set or _topic_node_id(tid) in nodes:
                q_prereqs.append(_ensure_topic_node(tid))
        for pr in pri.get("prerequisites") or ():
            pr_s = str(pr).strip()
            if pr_s:
                pr_nid = _ensure_topic_node(pr_s)
                if pr_nid not in q_prereqs:
                    q_prereqs.append(pr_nid)
        qnid = _qt_node_id(fid)
        nodes[qnid] = {
            "id": qnid,
            "kind": "question_type",
            "label": str(pri.get("label") or fid).strip(),
            "family_id": fid,
            "topic_ids": tids,
            "prerequisites": q_prereqs,
            "mastered": False,
            "evidence_gap": None,
            "termination": None,
        }
        qt_targets.append(qnid)

    # Build study-task target nodes when a drafted study_plan is provided.
    if isinstance(study_plan, dict):
        all_tasks = _iter_plan_tasks(study_plan)
        for task in all_tasks:
            task_id = str(task["id"]).strip()
            tnid = _task_node_id(task_id)
            task_prereqs: list[str] = []
            fam_id = str(task.get("family_id") or "").strip()
            topic_id = str(task.get("topic_id") or "").strip()
            if fam_id and _qt_node_id(fam_id) in nodes:
                task_prereqs.append(_qt_node_id(fam_id))
            elif topic_id:
                task_prereqs.append(_ensure_topic_node(topic_id))
            task_node: dict[str, Any] = {
                "id": tnid,
                "kind": "study_task",
                "label": str(task.get("title") or task_id).strip(),
                "task_id": task_id,
                "topic_id": topic_id or None,
                "family_id": fam_id or None,
                "prerequisites": task_prereqs,
                "mastered": False,
                "evidence_gap": None,
                "termination": None,
            }
            if str(task.get("source_locator") or "").strip():
                task_node["source_locator"] = str(task["source_locator"]).strip()
            nodes[tnid] = task_node
            task_targets.append(tnid)

        # Bind task-scoped explicit missing_foundations to their matching study_task node(s).
        tasks_by_tid: dict[str, list[dict[str, Any]]] = {}
        for task in all_tasks:
            t_tid = str(task.get("topic_id") or "").strip()
            if t_tid:
                tasks_by_tid.setdefault(t_tid, []).append(task)
        for tid, entries in explicit_mfs_by_tid.items():
            block_tasks = tasks_by_tid.get(tid, [])
            for mf_entry in entries:
                if not mf_entry["task_scoped"]:
                    continue
                dep_task = _match_dependent_task(mf_entry, block_tasks)
                if dep_task is not None:
                    dep_task_id = str(dep_task["id"]).strip()
                    cnid = _ensure_concept_gap_node(mf_entry, scope_suffix=f"{tid}_{dep_task_id}")
                    eg = nodes[cnid]["evidence_gap"]
                    eg.setdefault("inline_before_task_id", dep_task_id)
                    id_list = eg.setdefault("inline_before_task_ids", [])
                    if dep_task_id not in id_list:
                        id_list.append(dep_task_id)
                    dep_tnid = _task_node_id(dep_task_id)
                    if cnid not in nodes[dep_tnid]["prerequisites"]:
                        nodes[dep_tnid]["prerequisites"].append(cnid)

    validation = validate_prerequisite_graph(
        {
            "nodes": nodes,
            "targets": {"question_types": qt_targets, "study_tasks": task_targets},
        },
        study_plan=study_plan,
        raise_on_error=True,
    )

    chains: dict[str, list[list[str]]] = {}
    truncated_targets: list[str] = []
    for target_id in qt_targets + task_targets:
        target_chains, was_truncated = _collect_target_chains(target_id, nodes)
        chains[target_id] = target_chains
        if was_truncated:
            truncated_targets.append(target_id)

    graph: dict[str, Any] = {
        "schema_version": PREREQUISITE_GRAPH_SCHEMA_VERSION,
        "stage": "prerequisite_graph",
        "is_no_exam": is_no_exam,
        "mastered_topics": mastered_raw,
        "nodes": nodes,
        "targets": {
            "question_types": qt_targets,
            "study_tasks": task_targets,
        },
        "chains": chains,
        "terminal_endpoints": validation["terminal_endpoints"],
        "validation": {
            "ok": validation["ok"],
            "violations": validation["violations"],
        },
    }
    if truncated_targets:
        graph["chains_truncated_targets"] = truncated_targets

    if write and root is not None:
        canonical_root = subject_state.resolve_subject_root(root)
        plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
        plan_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_json(plan_dir / PREREQUISITE_GRAPH_FILENAME, graph)

    return graph


_BASE_VAGUE_TOKENS: frozenset[str] = frozenset({
    "placeholder",
    "required",
    "necessary",
    "to be determined",
    "tbd",
    "ok",
    "okay",
    "none",
    "n/a",
    "na",
    "nil",
    "pass",
    "passed",
    "clean",
    "checked",
    "all checked",
    "looks good",
    "lgtm",
    "no issues",
    "nothing found",
    "todo",
})

_VAGUE_SELECTION_TOKENS: frozenset[str] = _BASE_VAGUE_TOKENS | frozenset({
    "same",
    "extra",
    "extra practice",
    "practice",
    "more practice",
    "more",
    "repeat",
    "repetitive",
    "representative",
    "distinct_variation",
    "distinct variation",
})

_BOILERPLATE_SELECTION_PREFIXES: tuple[str, ...] = (
    "extra practice",
    "more practice",
    "placeholder",
    "same as",
    "to be determined",
    "tbd ",
)


def _is_concrete_rationale_text(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    cleaned = " ".join(value.split()).strip()
    if len(cleaned) < 8:
        return False
    low = cleaned.casefold().rstrip(".!")
    if low in _VAGUE_SELECTION_TOKENS:
        return False
    return not low.startswith(_BOILERPLATE_SELECTION_PREFIXES)


def _is_explicitly_repetitive(entry: dict[str, Any]) -> bool:
    if not isinstance(entry, dict):
        return False
    return bool(
        entry.get("is_repetitive") is True
        or entry.get("repetitive") is True
        or str(entry.get("learning_value") or "").strip().casefold() in {"repetitive", "repetition"}
    )


def _record_and_find_duplicate(
    tid: str,
    skill_keys: list[str],
    phys_keys: list[str],
    seen_skill_keys: dict[str, str],
    seen_phys_keys: dict[str, str],
) -> str | None:
    """Track canonical skill and physical keys and return the first matching task ID if duplicated."""
    duplicate_of: str | None = None
    for sk in skill_keys:
        if sk in seen_skill_keys:
            if duplicate_of is None:
                duplicate_of = seen_skill_keys[sk]
        else:
            seen_skill_keys[sk] = tid
    for pk in phys_keys:
        if pk in seen_phys_keys:
            if duplicate_of is None:
                duplicate_of = seen_phys_keys[pk]
        else:
            seen_phys_keys[pk] = tid
    return duplicate_of


def _exercise_skill_key(entry: dict[str, Any]) -> str:
    explicit = str(entry.get("skill_key") or "").strip()
    if explicit:
        return explicit.casefold()
    kind = str(entry.get("kind") or "").strip().casefold()
    topic_id = str(entry.get("topic_id") or "").strip().casefold()
    fam_id = str(entry.get("family_id") or "").strip().casefold()
    if kind == "exam_practice" or fam_id:
        vid = str(entry.get("variant_id") or "").strip().casefold()
        constraints = ",".join(sorted(str(c).strip().casefold() for c in (entry.get("constraints") or ()) if str(c).strip()))
        if fam_id:
            return f"{kind or 'exam_practice'}:{topic_id}:{fam_id}:{vid}:{constraints}"
    return ""


def _exercise_physical_key(entry: dict[str, Any]) -> str:
    topic_id = str(entry.get("topic_id") or "").strip().casefold()
    loc = str(entry.get("source_locator") or entry.get("locator") or "").strip().casefold()
    ex = str(entry.get("exercise") or "").strip().casefold()
    sub = str(entry.get("subpart") or "").strip().casefold()
    if loc and ex:
        return f"loc:{topic_id}:{loc}:{ex}:{sub}"
    return ""


def _derive_distinct_learning_value(task: dict[str, Any]) -> str:
    existing = str(task.get("distinct_learning_value") or "").strip()
    if existing:
        return existing
    kind = str(task.get("kind") or "exercise").strip().casefold()
    topic_label = str(task.get("topic_label") or task.get("topic_id") or "this topic").strip()
    fam_label = str(task.get("family_label") or task.get("family_id") or "").strip()
    variant_id = str(task.get("variant_id") or "").strip()
    constraints = [str(c).strip() for c in (task.get("constraints") or ()) if str(c).strip()]
    ex_label = str(task.get("exercise_label") or "").strip()
    ex_ref = str(task.get("exercise") or task.get("item_id") or "").strip()
    src_kind = str(task.get("source_kind") or "TD/TP").strip().upper()

    if kind == "exam_practice":
        base = fam_label or topic_label
        qualifiers: list[str] = []
        if variant_id:
            qualifiers.append(f"variant {variant_id}")
        if constraints:
            qualifiers.append(f"constraints: {', '.join(constraints)}")
        lv = str(task.get("learning_value") or "").strip().casefold()
        verb = "Introduces" if lv != "distinct_variation" else "Adds distinct variation for"
        if qualifiers:
            return f"{verb} {base} ({'; '.join(qualifiers)}) in {topic_label}."
        return f"{verb} {base} using exam-style formulation in {topic_label}."
    if kind == "bridging":
        label = ex_label or ex_ref or str(task.get("title") or "bridge exercise").strip()
        return f"Bridges reading into first application for {topic_label} via {label}."
    if kind == "td_tp":
        if ex_label:
            return f"Builds {topic_label} skill: {ex_label}."
        if ex_ref:
            return f"Applies {topic_label} concepts through {src_kind} {ex_ref}."
        return f"Applies {topic_label} concepts through targeted {src_kind} practice."
    title = str(task.get("title") or "").strip()
    return f"Teaches distinct skill in {topic_label}: {title}." if title else f"Teaches distinct skill in {topic_label}."


def _normalize_section_label(raw: Any, default: str = "core") -> str:
    val = str(raw or default).strip().casefold()
    if val in {"optional", "excellence", "road_to_excellence"}:
        return "optional"
    return "core"


def load_selection_rationale(root: str | Path) -> dict[str, Any] | None:
    """Load persisted .exam-prep/planning/selection-rationale.json or return None if absent."""
    canonical_root = subject_state.resolve_subject_root(root)
    path = canonical_root / SELECTION_RATIONALE_REL
    if not path.is_file():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"Invalid selection rationale document at {SELECTION_RATIONALE_REL}")
    return doc


def validate_selection_rationale(
    rationale: Any,
    *,
    study_plan: dict[str, Any] | None = None,
    require_reading_minimality: bool = True,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Deterministically validate reading minimality, distinct learning value, skipped drills, and repetition guards."""
    violations: list[dict[str, Any]] = []

    def _fail(kind: str, message: str, **ctx: Any) -> None:
        violations.append({"kind": kind, "message": message, **ctx})

    def _finalize(
        *,
        reading_count: int = 0,
        selected_count: int = 0,
        excused_count: int = 0,
        skipped_count: int = 0,
    ) -> dict[str, Any]:
        result = {
            "ok": len(violations) == 0,
            "violations": violations,
            "summary": {
                "reading_count": reading_count,
                "selected_exercise_count": selected_count,
                "excused_repetitive_count": excused_count,
                "skipped_drill_count": skipped_count,
            },
        }
        if raise_on_error and violations:
            raise SelectionRationaleError(violations)
        return result

    if not isinstance(rationale, dict):
        _fail("invalid_schema", "Selection rationale must be a JSON object.")
        return _finalize()

    readings = rationale.get("readings")
    selected_exercises = rationale.get("selected_exercises")
    skipped_drills = rationale.get("skipped_drills")
    if not isinstance(readings, list) or not isinstance(selected_exercises, list) or not isinstance(skipped_drills, list):
        _fail(
            "invalid_schema",
            "Selection rationale must contain list fields 'readings', 'selected_exercises', and 'skipped_drills'.",
        )
        return _finalize()

    plan_tasks_by_id: dict[str, dict[str, Any]] = {}
    plan_read_ids: set[str] = set()
    plan_exercise_ids: set[str] = set()
    if isinstance(study_plan, dict):
        for task in _iter_plan_tasks(study_plan):
            tid = str(task.get("id") or "").strip()
            if not tid:
                continue
            plan_tasks_by_id[tid] = task
            if str(task.get("kind") or "").strip().casefold() == "read":
                plan_read_ids.add(tid)
            else:
                plan_exercise_ids.add(tid)

    # Collect live task IDs for reading dependency validation.
    seen_reading_ids: set[str] = set()
    seen_exercise_ids: set[str] = set()
    for entry in readings:
        if isinstance(entry, dict) and str(entry.get("task_id") or "").strip():
            seen_reading_ids.add(str(entry["task_id"]).strip())
    for entry in selected_exercises:
        if isinstance(entry, dict) and str(entry.get("task_id") or "").strip():
            seen_exercise_ids.add(str(entry["task_id"]).strip())
    live_ids = set(plan_tasks_by_id.keys()) | seen_reading_ids | seen_exercise_ids

    # 1. Validate readings and minimality justifications.
    checked_read_ids: set[str] = set()
    for idx, entry in enumerate(readings):
        if not isinstance(entry, dict):
            _fail("invalid_reading_entry", f"readings[{idx}] must be an object.")
            continue
        tid = str(entry.get("task_id") or "").strip()
        if not tid:
            _fail("invalid_reading_entry", f"readings[{idx}] is missing task_id.")
            continue
        if tid in checked_read_ids:
            _fail("duplicate_reading_entry", f"Duplicate reading entry for task {tid!r}.", task_id=tid)
            continue
        checked_read_ids.add(tid)
        if plan_tasks_by_id and tid not in plan_read_ids:
            _fail("dangling_reading_entry", f"Reading entry {tid!r} does not match a reading task in study_plan.", task_id=tid)
        if require_reading_minimality and not reading_evidence_complete(tid, entry, live_ids):
            _fail(
                "incomplete_reading_minimality",
                f"Reading {tid!r} lacks a passage-specific minimality justification (without_it and live needed_by_task_ids).",
                task_id=tid,
            )
    for missing_read_id in sorted(plan_read_ids - checked_read_ids):
        _fail(
            "missing_reading_entry",
            f"Reading task {missing_read_id!r} is missing from selection-rationale.json.",
            task_id=missing_read_id,
        )

    # 2. Validate selected exercises, distinct learning value, and repetitive-drill guard.
    checked_ex_ids: set[str] = set()
    ex_by_id: dict[str, dict[str, Any]] = {}
    first_by_skill_key: dict[str, str] = {}
    first_by_phys_key: dict[str, str] = {}
    excused_count = 0

    for idx, entry in enumerate(selected_exercises):
        if not isinstance(entry, dict):
            _fail("invalid_exercise_entry", f"selected_exercises[{idx}] must be an object.")
            continue
        tid = str(entry.get("task_id") or "").strip()
        if not tid:
            _fail("invalid_exercise_entry", f"selected_exercises[{idx}] is missing task_id.")
            continue
        if tid in checked_ex_ids:
            _fail("duplicate_exercise_entry", f"Duplicate selected_exercises entry for task {tid!r}.", task_id=tid)
            continue
        checked_ex_ids.add(tid)

        plan_task = plan_tasks_by_id.get(tid) or {}
        if plan_tasks_by_id and tid not in plan_exercise_ids:
            _fail(
                "dangling_exercise_entry",
                f"Selected exercise {tid!r} does not match an exercise task in study_plan.",
                task_id=tid,
            )

        # Keep authoritative study_plan task metadata non-shadowable by selection-rationale.json.
        merged: dict[str, Any] = {**entry, **plan_task} if plan_task else dict(entry)
        section = _normalize_section_label(merged.get("section"))
        ex_by_id[tid] = merged

        dlv = entry.get("distinct_learning_value")
        if not dlv and plan_task:
            dlv = plan_task.get("distinct_learning_value")
        if not _is_concrete_rationale_text(dlv):
            _fail(
                "missing_distinct_learning_value",
                f"Selected exercise {tid!r} ({section}) lacks a concrete distinct_learning_value rationale.",
                task_id=tid,
                section=section,
            )

        # Detect collisions across both authoritative study_plan fields and any explicit entry overrides.
        skill_keys: list[str] = []
        for candidate_key in (_exercise_skill_key(plan_task) if plan_task else "", _exercise_skill_key(entry)):
            if candidate_key and candidate_key not in skill_keys:
                skill_keys.append(candidate_key)
        phys_keys: list[str] = []
        for candidate_pk in (_exercise_physical_key(plan_task) if plan_task else "", _exercise_physical_key(entry)):
            if candidate_pk and candidate_pk not in phys_keys:
                phys_keys.append(candidate_pk)

        explicit_rep = _is_explicitly_repetitive(plan_task) or _is_explicitly_repetitive(entry)
        duplicate_of = _record_and_find_duplicate(tid, skill_keys, phys_keys, first_by_skill_key, first_by_phys_key)

        is_repeat = explicit_rep or duplicate_of is not None
        if "repetition_reason" in entry:
            rep_reason = entry.get("repetition_reason")
        elif plan_task:
            rep_reason = plan_task.get("repetition_reason")
        else:
            rep_reason = None

        if is_repeat:
            if _is_concrete_rationale_text(rep_reason):
                excused_count += 1
            else:
                ref_note = f" (repeats {duplicate_of!r})" if duplicate_of else ""
                section_label = "Essential (80/20)" if section == "core" else "Road to Excellence"
                _fail(
                    "unexcused_repetitive_drill",
                    f"Repetitive drill {tid!r} in {section_label}{ref_note} requires a concrete repetition_reason.",
                    task_id=tid,
                    section=section,
                    duplicate_of=duplicate_of,
                )

    for missing_ex_id in sorted(plan_exercise_ids - checked_ex_ids):
        _fail(
            "missing_exercise_entry",
            f"Exercise task {missing_ex_id!r} is missing from selection-rationale.json.",
            task_id=missing_ex_id,
        )

    # 3. Validate skipped drills and covered_by_task_id skill coverage.
    for idx, entry in enumerate(skipped_drills):
        if not isinstance(entry, dict):
            _fail("invalid_skipped_drill", f"skipped_drills[{idx}] must be an object.")
            continue
        drill_id = str(entry.get("drill_id") or entry.get("question_id") or entry.get("item_id") or "").strip()
        if not drill_id:
            _fail("invalid_skipped_drill", f"skipped_drills[{idx}] is missing drill_id.")
            drill_id = f"skipped[{idx}]"
        covered_id = str(entry.get("covered_by_task_id") or "").strip()
        if not covered_id:
            _fail(
                "missing_covered_by_task_id",
                f"Skipped drill {drill_id!r} is missing required covered_by_task_id.",
                drill_id=drill_id,
            )
            continue
        if covered_id in checked_read_ids or covered_id in plan_read_ids:
            _fail(
                "covering_task_not_exercise",
                f"Skipped drill {drill_id!r} references reading task {covered_id!r} instead of an exercise study task.",
                drill_id=drill_id,
                covered_by_task_id=covered_id,
            )
            continue
        covering = ex_by_id.get(covered_id)
        if covering is None or (plan_tasks_by_id and covered_id not in plan_exercise_ids):
            _fail(
                "invalid_covered_by_task_id",
                f"Skipped drill {drill_id!r} references unknown or unassigned covered_by_task_id {covered_id!r}.",
                drill_id=drill_id,
                covered_by_task_id=covered_id,
            )
            continue

        skip_skill = _exercise_skill_key(entry)
        cov_skill = _exercise_skill_key(covering)
        skip_fam = str(entry.get("family_id") or "").strip().casefold()
        cov_fam = str(covering.get("family_id") or "").strip().casefold()
        skip_topic = str(entry.get("topic_id") or "").strip().casefold()
        cov_topic = str(covering.get("topic_id") or "").strip().casefold()

        if skip_skill and cov_skill and skip_skill != cov_skill:
            _fail(
                "covering_task_skill_mismatch",
                f"Skipped drill {drill_id!r} (skill {skip_skill!r}) is not covered by {covered_id!r} (skill {cov_skill!r}).",
                drill_id=drill_id,
                covered_by_task_id=covered_id,
            )
        elif skip_fam and cov_fam and skip_fam != cov_fam:
            _fail(
                "covering_task_skill_mismatch",
                f"Skipped drill {drill_id!r} (question type {skip_fam!r}) is not covered by {covered_id!r} (question type {cov_fam!r}).",
                drill_id=drill_id,
                covered_by_task_id=covered_id,
            )
        elif (skip_fam and not cov_fam) or (skip_skill and not cov_skill):
            _fail(
                "covering_task_skill_mismatch",
                f"Skipped drill {drill_id!r} references {covered_id!r}, which lacks matching skill/question type metadata.",
                drill_id=drill_id,
                covered_by_task_id=covered_id,
            )
        elif not skip_skill and not skip_fam and skip_topic and cov_topic and skip_topic != cov_topic:
            _fail(
                "covering_task_skill_mismatch",
                f"Skipped drill {drill_id!r} (topic {skip_topic!r}) is not covered by {covered_id!r} (topic {cov_topic!r}).",
                drill_id=drill_id,
                covered_by_task_id=covered_id,
            )
        elif not skip_skill and not skip_fam and not skip_topic:
            _fail(
                "covering_task_skill_mismatch",
                f"Skipped drill {drill_id!r} lacks skill_key, family_id, and topic_id metadata to verify coverage by {covered_id!r}.",
                drill_id=drill_id,
                covered_by_task_id=covered_id,
            )

    return _finalize(
        reading_count=len(readings),
        selected_count=len(selected_exercises),
        excused_count=excused_count,
        skipped_count=len(skipped_drills),
    )


def build_selection_rationale(
    study_plan: dict[str, Any],
    *,
    skipped_drills: list[dict[str, Any]] | None = None,
    root: str | Path | None = None,
    write: bool = False,
    owner_role: str = "parent",
    require_valid: bool = False,
) -> dict[str, Any]:
    """Build and optionally persist .exam-prep/planning/selection-rationale.json from a study plan."""
    if write:
        checkpoints.require_parent_writer(owner_role, "selection rationale")
        if root is None:
            raise ValueError("root is required when write=True")
    if not isinstance(study_plan, dict):
        raise ValueError("study_plan must be a dict.")

    readings: list[dict[str, Any]] = []
    selected_exercises: list[dict[str, Any]] = []
    reading_justs = study_plan.get("reading_justifications") if isinstance(study_plan.get("reading_justifications"), dict) else {}

    seen_skill_keys: dict[str, str] = {}
    seen_phys_keys: dict[str, str] = {}

    for task in _iter_plan_tasks(study_plan):
        tid = str(task.get("id") or "").strip()
        if not tid:
            continue
        kind = str(task.get("kind") or "").strip().casefold()
        section = _normalize_section_label(task.get("section"))
        if kind == "read":
            just = task.get("justification") if isinstance(task.get("justification"), dict) else {}
            indexed_just = reading_justs.get(tid) if isinstance(reading_justs.get(tid), dict) else {}
            needed = just.get("needed_by_task_ids")
            if needed is None:
                needed = indexed_just.get("needed_by_task_ids")
            without_it = just.get("without_it")
            if without_it is None:
                without_it = indexed_just.get("without_it")
            reading_entry: dict[str, Any] = {
                "task_id": tid,
                "topic_id": task.get("topic_id"),
                "section": section,
                "source_locator": task.get("source_locator"),
                "pages": copy.deepcopy(task.get("pages")),
                "passage_label": task.get("passage_label"),
                "needed_by_task_ids": list(needed or ()),
                "without_it": str(without_it or "").strip(),
            }
            readings.append(reading_entry)
            continue

        skill_key = _exercise_skill_key(task)
        phys_key = _exercise_physical_key(task)
        duplicate_of = _record_and_find_duplicate(
            tid,
            [skill_key] if skill_key else [],
            [phys_key] if phys_key else [],
            seen_skill_keys,
            seen_phys_keys,
        )

        rep_reason_raw = task.get("repetition_reason")
        rep_reason = str(rep_reason_raw).strip() if isinstance(rep_reason_raw, str) and rep_reason_raw.strip() else None
        is_rep = _is_explicitly_repetitive(task) or duplicate_of is not None
        ex_entry: dict[str, Any] = {
            "task_id": tid,
            "kind": kind or "exercise",
            "section": section,
            "topic_id": task.get("topic_id"),
            "family_id": task.get("family_id"),
            "skill_key": skill_key or None,
            "learning_value": task.get("learning_value"),
            "distinct_learning_value": _derive_distinct_learning_value(task),
            "question_id": task.get("question_id"),
            "exercise": task.get("exercise"),
            "subpart": task.get("subpart"),
            "source_locator": task.get("source_locator"),
            "variant_id": task.get("variant_id"),
            "constraints": list(task.get("constraints") or ()),
            "is_repetitive": is_rep,
            "repetition_reason": rep_reason,
        }
        if duplicate_of is not None:
            ex_entry["duplicate_of"] = duplicate_of
        selected_exercises.append(ex_entry)

    norm_skipped = [copy.deepcopy(item) for item in (skipped_drills or ()) if isinstance(item, dict)]

    rationale: dict[str, Any] = {
        "schema_version": SELECTION_RATIONALE_SCHEMA_VERSION,
        "stage": "selection_rationale",
        "readings": readings,
        "selected_exercises": selected_exercises,
        "skipped_drills": norm_skipped,
    }
    validation = validate_selection_rationale(
        rationale,
        study_plan=study_plan,
        require_reading_minimality=True,
        raise_on_error=require_valid,
    )
    rationale["validation"] = {
        "ok": validation["ok"],
        "violations": validation["violations"],
    }
    rationale["summary"] = validation["summary"]

    if write and root is not None:
        canonical_root = subject_state.resolve_subject_root(root)
        plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
        plan_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_json(plan_dir / SELECTION_RATIONALE_FILENAME, rationale)

    return rationale


def _merge_graph_prereqs(
    prereqs_by_tid: dict[str, list[str]],
    prerequisite_graph: dict[str, Any] | None,
) -> None:
    """Fold topic-level prerequisite edges from a validated prerequisite graph into prereqs_by_tid."""
    if not isinstance(prerequisite_graph, dict):
        return
    nodes = prerequisite_graph.get("nodes")
    if not isinstance(nodes, dict):
        return
    for nid, node in nodes.items():
        if not isinstance(node, dict) or node.get("kind") != "topic" or node.get("mastered") is True:
            continue
        tid = str(node.get("topic_id") or (nid[len("topic:"):] if str(nid).startswith("topic:") else "")).strip()
        if not tid or tid not in prereqs_by_tid:
            continue
        deps = prereqs_by_tid[tid]
        for raw_pr in node.get("prerequisites") or ():
            pr_s = str(raw_pr).strip()
            if not pr_s:
                continue
            pr_node = nodes.get(pr_s)
            if isinstance(pr_node, dict) and pr_node.get("kind") == "topic":
                pr_tid = str(pr_node.get("topic_id") or pr_s[len("topic:"):]).strip()
            elif pr_s.startswith("topic:"):
                pr_tid = pr_s[len("topic:"):].strip()
            else:
                continue
            if pr_tid and pr_tid != tid and pr_tid not in deps:
                deps.append(pr_tid)


def _preserve_custom_graph_edges(
    final_graph: dict[str, Any],
    source_graph: dict[str, Any] | None,
    *,
    study_plan: dict[str, Any],
) -> dict[str, Any]:
    """Carry custom valid prerequisite edges from a supplied/pre-draft graph into final_graph."""
    if not isinstance(source_graph, dict):
        return final_graph
    src_nodes = source_graph.get("nodes")
    dst_nodes = final_graph.get("nodes")
    if not isinstance(src_nodes, dict) or not isinstance(dst_nodes, dict):
        return final_graph
    changed = False
    task_referenced: set[str] = {
        str(raw_pr).strip()
        for node in dst_nodes.values()
        if isinstance(node, dict) and node.get("kind") == "study_task"
        for raw_pr in (node.get("prerequisites") or ())
    }
    task_scoped_concept_sigs: set[tuple[str, str]] = set()
    for nid, node in dst_nodes.items():
        if not isinstance(node, dict) or node.get("kind") != "concept":
            continue
        eg = node.get("evidence_gap") if isinstance(node.get("evidence_gap"), dict) else None
        if eg is None:
            continue
        if nid in task_referenced or eg.get("inline_before_task_id") or eg.get("inline_before_task_ids"):
            sig = (str(eg.get("foundation") or "").strip(), str(eg.get("detail") or "").strip())
            if sig != ("", ""):
                task_scoped_concept_sigs.add(sig)
    for nid, src_node in src_nodes.items():
        if not isinstance(src_node, dict) or src_node.get("kind") not in {"topic", "question_type"}:
            continue
        dst_node = dst_nodes.get(nid)
        if not isinstance(dst_node, dict) or dst_node.get("mastered") is True:
            continue
        dst_prereqs = list(dst_node.get("prerequisites") or ())
        for raw_pr in src_node.get("prerequisites") or ():
            pr_id = str(raw_pr).strip()
            if not pr_id or pr_id in dst_prereqs:
                continue
            src_pr = src_nodes.get(pr_id)
            if isinstance(src_pr, dict) and src_pr.get("kind") == "concept":
                eg = src_pr.get("evidence_gap") if isinstance(src_pr.get("evidence_gap"), dict) else None
                if eg is not None:
                    sig = (str(eg.get("foundation") or "").strip(), str(eg.get("detail") or "").strip())
                    if sig in task_scoped_concept_sigs:
                        continue
            if pr_id not in dst_nodes and isinstance(src_pr, dict):
                dst_nodes[pr_id] = copy.deepcopy(src_pr)
            if pr_id in dst_nodes:
                dst_prereqs.append(pr_id)
                changed = True
        if dst_prereqs != list(dst_node.get("prerequisites") or ()):
            dst_node["prerequisites"] = dst_prereqs
            if dst_node.get("kind") == "topic" and dst_node.get("termination") in {
                "source_backed_foundation",
                "missing_foundation_gap",
            }:
                dst_node["termination"] = None
                dst_node["evidence_gap"] = None
    if not changed:
        return final_graph
    validation = validate_prerequisite_graph(final_graph, study_plan=study_plan, raise_on_error=True)
    targets = final_graph.get("targets") or {}
    chains: dict[str, list[list[str]]] = {}
    truncated_targets: list[str] = []
    for target_id in list(targets.get("question_types") or ()) + list(targets.get("study_tasks") or ()):
        target_chains, was_truncated = _collect_target_chains(target_id, dst_nodes)
        chains[target_id] = target_chains
        if was_truncated:
            truncated_targets.append(target_id)
    final_graph["chains"] = chains
    if truncated_targets:
        final_graph["chains_truncated_targets"] = truncated_targets
    else:
        final_graph.pop("chains_truncated_targets", None)
    final_graph["terminal_endpoints"] = validation["terminal_endpoints"]
    final_graph["validation"] = {"ok": validation["ok"], "violations": validation["violations"]}
    return final_graph


def _predraft_graph_covers_inputs(
    candidate: dict[str, Any],
    expected_base: dict[str, Any],
    *,
    excluded_topic_ids: set[str] | None = None,
) -> bool:
    cand_nodes = candidate.get("nodes")
    exp_nodes = expected_base.get("nodes")
    if not isinstance(cand_nodes, dict) or not isinstance(exp_nodes, dict):
        return False
    if bool(candidate.get("is_no_exam")) != bool(expected_base.get("is_no_exam")):
        return False
    if list(candidate.get("mastered_topics") or ()) != list(expected_base.get("mastered_topics") or ()):
        return False
    for nid, node in exp_nodes.items():
        if not isinstance(node, dict) or node.get("kind") not in {"topic", "question_type"}:
            continue
        cand_node = cand_nodes.get(nid)
        if not isinstance(cand_node, dict):
            return False
        if node.get("kind") == "topic" and bool(cand_node.get("mastered")) != bool(node.get("mastered")):
            return False
    if excluded_topic_ids:
        for nid, cand_node in cand_nodes.items():
            if isinstance(cand_node, dict) and cand_node.get("kind") == "topic":
                tid = str(cand_node.get("topic_id") or (nid[len("topic:"):] if str(nid).startswith("topic:") else "")).strip()
                if tid in excluded_topic_ids:
                    return False
    return True


def build_study_plan(
    synthesis_products: dict[str, dict[str, Any]],
    *,
    strategy: str | None = None,
    course_map: dict[str, Any] | None = None,
    exam_guidance: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    previous_plan: dict[str, Any] | None = None,
    prerequisite_graph: dict[str, Any] | None = None,
    task_id_map: dict[str, str] | None = None,
    completed_ids: set[str] | list[str] | tuple[str, ...] | None = None,
    root: str | Path | None = None,
    write: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Build a budget-free progressive two-section study plan (Essential 80/20 + Road to Excellence)."""
    del strategy  # Retired setting.
    options = dict(course_map=course_map, exam_guidance=exam_guidance, profile=profile,
                   previous_plan=previous_plan, task_id_map=task_id_map, completed_ids=completed_ids,
                   owner_role=owner_role, root=root, write=write)
    if prerequisite_graph is not None:
        validate_prerequisite_graph(prerequisite_graph, raise_on_error=True)
    if not write:
        return _draft_study_plan(synthesis_products, prerequisite_graph=prerequisite_graph, **options)

    checkpoints.require_parent_writer(owner_role, "study plan")
    if root is None:
        raise ValueError("root is required when write=True")
    canonical = subject_state.resolve_subject_root(root)
    graph_path = canonical / PREREQUISITE_GRAPH_REL
    previous_graph = load_prerequisite_graph(canonical)
    # A completed plan's graph contains task nodes from the previous revision.
    graph = prerequisite_graph
    if graph is None and previous_graph is not None and not previous_graph.get("targets", {}).get("study_tasks"):
        validate_prerequisite_graph(previous_graph, raise_on_error=True)
        expected_base = build_prerequisite_graph(
            synthesis_products, course_map=course_map, exam_guidance=exam_guidance,
            profile=profile, write=False, owner_role=owner_role,
        )
        resolved_check = _resolve_planning_scope(
            synthesis_products,
            course_map=course_map,
            exam_guidance=exam_guidance,
            profile=profile,
        )
        excl_tids = set(resolved_check["g_excl_topics"]) | {
            tid for tid, cm_t in resolved_check["cm_topics"].items() if cm_t.get("excluded")
        }
        if _predraft_graph_covers_inputs(previous_graph, expected_base, excluded_topic_ids=excl_tids):
            graph = previous_graph
    with subject_state.preserve_update(canonical):
        try:
            if graph is None:
                graph = build_prerequisite_graph(
                    synthesis_products, course_map=course_map, exam_guidance=exam_guidance,
                    profile=profile, root=canonical, write=True, owner_role=owner_role)
            elif graph != previous_graph:
                graph_path.parent.mkdir(parents=True, exist_ok=True)
                subject_state.atomic_write_json(graph_path, graph)
            return _draft_study_plan(synthesis_products, prerequisite_graph=graph, **options)
        except Exception:
            if previous_graph is None:
                graph_path.unlink(missing_ok=True)
            elif graph != previous_graph:
                subject_state.atomic_write_json(graph_path, previous_graph)
            raise


def _draft_study_plan(
    synthesis_products, *, course_map, exam_guidance, profile, previous_plan,
    prerequisite_graph, task_id_map, completed_ids, root, write, owner_role,
) -> dict[str, Any]:
    resolved_scope = _resolve_planning_scope(
        synthesis_products,
        course_map=course_map,
        exam_guidance=exam_guidance,
        profile=profile,
    )
    tp = resolved_scope["tp"]
    freq = resolved_scope["freq"]
    td_tp = synthesis_products.get("td_tp_mapping") or {}
    qb = synthesis_products.get("question_bank") or {}
    patterns = synthesis_products.get("exercise_patterns") or {}
    is_no_exam = resolved_scope["is_no_exam"]
    norm_guidance = resolved_scope["norm_guidance"]
    g_emph_topics = set(norm_guidance["emphasized_topics"])
    g_emph_fams = set(norm_guidance["emphasized_families"])
    g_excl_topics = resolved_scope["g_excl_topics"]
    g_excl_fams = resolved_scope["g_excl_fams"]
    by_topic_freq = resolved_scope["by_topic_freq"]
    by_family_freq = freq.get("by_family") or {}
    priorities_list = resolved_scope["priorities_list"]
    cm_topics = resolved_scope["cm_topics"]
    scope = resolved_scope["scope"]
    allowed_topics = resolved_scope["allowed_topics"]
    exam_format = norm_guidance["exam_format"]
    fams_by_tid = resolved_scope["fams_by_tid"]
    all_tids = resolved_scope["all_tids"]
    referenced_as_prereq = resolved_scope["referenced_as_prereq"]

    # Index TD/TP bridges by family_id
    bridges_by_fid: dict[str, list[dict[str, Any]]] = {}
    for br in (td_tp.get("bridges") or ()):
        if isinstance(br, dict) and br.get("family_id") and _matches_exam_format(br, exam_format):
            bridges_by_fid.setdefault(str(br["family_id"]).strip(), []).append(br)

    # Index exam questions by family_id
    qs_by_fid: dict[str, list[dict[str, Any]]] = {}
    for q in (qb.get("questions") or ()):
        if isinstance(q, dict):
            fid = _effective_family_id(q)
            if fid and _matches_exam_format(q, exam_format):
                if scope and q.get("topic_ids") and not scope.intersection(q["topic_ids"]):
                    continue
                qs_by_fid.setdefault(fid, []).append(q)

    # Separate excluded vs in-scope topics without mutating frequency_matrix
    excluded: list[dict[str, Any]] = []
    in_scope_tids: list[str] = []
    prereqs_by_tid: dict[str, list[str]] = {}

    for tid in all_tids:
        cm_t = cm_topics.get(tid) or {}
        t_fams = fams_by_tid.get(tid, [])
        t_freq = by_topic_freq.get(tid) or {}
        is_excl = bool(
            cm_t.get("excluded")
            or tid in g_excl_topics
            or (scope and tid not in allowed_topics)
            or (t_fams and all(
                p.get("tier") == "omitted"
                or p.get("guidance_excluded")
                or str(p.get("family_id") or "") in g_excl_fams
                for p in t_fams
            ))
        )
        if is_excl:
            excl_reason = (
                str(cm_t.get("exclusion_reason") or "").strip()
                or next(
                    (str((p.get("omission") or {}).get("reason") or "").strip() for p in t_fams if p.get("omission")),
                    "",
                )
                or "excluded by exam guidance"
            )
            excluded.append({
                "topic_id": tid,
                "title": str(cm_t.get("title") or t_freq.get("title") or tid),
                "reason": excl_reason,
                "excluded_by_guidance": bool(tid in g_excl_topics or any(p.get("guidance_excluded") for p in t_fams)),
                "historical_recurrence": (
                    _recurrence_summary(t_freq)
                    if (not is_no_exam and t_freq)
                    else UNAVAILABLE
                ),
            })
            continue
        in_scope_tids.append(tid)
        raw_prereqs = list(cm_t.get("prerequisites") or ())
        for p in t_fams:
            for pr in (p.get("prerequisites") or ()):
                if pr not in raw_prereqs:
                    raw_prereqs.append(pr)
        prereqs_by_tid[tid] = [str(p).strip() for p in raw_prereqs if str(p).strip()]

    _merge_graph_prereqs(prereqs_by_tid, prerequisite_graph)

    # Score and rank in-scope topics by recurrence + upcoming exam relevance (or curriculum emphasis)
    def _topic_sort_key(tid: str) -> tuple[Any, ...]:
        t_fams = [p for p in fams_by_tid.get(tid, []) if p.get("tier") != "omitted" and str(p.get("family_id") or "") not in g_excl_fams]
        t_freq = by_topic_freq.get(tid) or {}
        g_emph = bool(tid in g_emph_topics or any(p.get("guidance_emphasized") or str(p.get("family_id") or "") in g_emph_fams for p in t_fams))
        if is_no_exam:
            tier_map = {"core": 0, "high": 1, "partial": 2, "supporting": 2, "optional": 3}
            best_tier = min((tier_map.get(str(p.get("tier") or "partial"), 9) for p in t_fams), default=3)
            cm_emph = 0 if (cm_topics.get(tid) or {}).get("emphasized") else 1
            best_rank = min((int(p.get("rank", 999)) for p in t_fams), default=999)
            return (0 if g_emph else 1, best_tier, cm_emph, best_rank, tid)
        present = int(t_freq.get("total_present_sittings", 0))
        recurring = 0 if t_freq.get("is_recurring_any_cohort", present >= 2) else 1
        best_rank = min((int(p.get("rank", 999)) for p in t_fams), default=999)
        return (0 if g_emph else 1, recurring, -present, best_rank, tid)

    ranked_in_scope = sorted(in_scope_tids, key=_topic_sort_key)
    rank_index = {tid: idx for idx, tid in enumerate(ranked_in_scope)}

    # Identify core topic set (smallest useful core for 80/20, and shared starting core for Excellence)
    core_seed: set[str] = set()
    for tid in ranked_in_scope:
        t_fams = [p for p in fams_by_tid.get(tid, []) if p.get("tier") != "omitted" and str(p.get("family_id") or "") not in g_excl_fams]
        t_freq = by_topic_freq.get(tid) or {}
        g_emph = bool(tid in g_emph_topics or any(p.get("guidance_emphasized") or str(p.get("family_id") or "") in g_emph_fams for p in t_fams))
        if is_no_exam:
            if g_emph or any(str(p.get("tier") or "") == "core" for p in t_fams):
                core_seed.add(tid)
        else:
            present = int(t_freq.get("total_present_sittings", 0))
            is_rec = t_freq.get("is_recurring_any_cohort", present >= 2)
            is_comb = any(bool(p.get("is_combined")) for p in t_fams)
            is_weak = any((p.get("factors") or {}).get("current_mastery") == "weak" for p in t_fams)
            if g_emph or is_rec or is_comb or is_weak:
                core_seed.add(tid)

    # Fallback if no topic met strict core threshold (e.g. single exam or curriculum with only 'high' topics)
    if not core_seed and ranked_in_scope:
        if is_no_exam:
            high_tids = [
                tid for tid in ranked_in_scope
                if any(str(p.get("tier") or "") in {"core", "high"} for p in fams_by_tid.get(tid, []))
                or (cm_topics.get(tid) or {}).get("emphasized")
            ]
            core_seed.update(high_tids or ranked_in_scope[:1])
        else:
            core_seed.add(ranked_in_scope[0])

    # Pull real in-scope prerequisites of core topics into core so prerequisites always precede dependent work
    in_scope_set = set(in_scope_tids)
    queue = list(core_seed)
    while queue:
        cur = queue.pop()
        for pr in prereqs_by_tid.get(cur, ()):
            if pr in in_scope_set and pr not in core_seed:
                core_seed.add(pr)
                queue.append(pr)

    core_ranked = [tid for tid in ranked_in_scope if tid in core_seed]
    core_ordered = _order_topics_prereq_first(core_ranked, prereqs_by_tid, rank_index)
    remaining_ranked = [tid for tid in ranked_in_scope if tid not in core_seed]
    remaining_ordered = _order_topics_prereq_first(remaining_ranked, prereqs_by_tid, rank_index)

    gaps: list[dict[str, Any]] = []
    seen_gap_keys: set[tuple[str, str]] = set()

    def _add_gap(kind: str, target: str, detail: str, **context) -> None:
        key = (kind, target)
        if key not in seen_gap_keys:
            seen_gap_keys.add(key)
            gaps.append({"kind": kind, "target": target, "detail": detail, **context})

    if is_no_exam:
        _add_gap(
            "no_past_exams",
            "module",
            "No past exams available; priorities use curriculum emphasis and recurrence is unavailable.",
        )
    else:
        # Check indeterminate papers & zero-denominator gaps from frequency_matrix and assessments
        total_indet = sum(int((e or {}).get("total_indeterminate_sittings", 0)) for e in by_family_freq.values())
        unattr_indet = list(freq.get("unattributed_indeterminate_sources") or ())
        indet_assessments = [
            a for a in (qb.get("assessments") or ())
            if isinstance(a, dict)
            and (
                str(a.get("readability") or "").strip().casefold() in {"indeterminate", "unreadable"}
                or bool(a.get("indeterminate"))
            )
        ]
        if total_indet > 0 or unattr_indet or indet_assessments:
            _add_gap(
                "indeterminate_exam_evidence",
                "module",
                f"Indeterminate or unreadable exam evidence excluded from denominators ({len(indet_assessments)} assessment(s), {len(unattr_indet)} unattributed source(s)).",
                papers=len(indet_assessments), sources=len(unattr_indet),
            )
        has_assessments = bool(qb.get("assessments"))
        any_readable = any(int((e or {}).get("total_readable_sittings", 0)) > 0 for e in by_family_freq.values())
        if has_assessments and not any_readable:
            _add_gap(
                "missing_exam_denominator",
                "module",
                "Past papers exist but no readable comparable sitting established a denominator.",
            )

    known_id_map: dict[str, str] = {}
    legacy_read_spans: dict[tuple[str, str, str], str] = {}
    eff_prev_plan = previous_plan
    if eff_prev_plan is None and root is not None:
        try:
            prev_path = subject_state.resolve_subject_root(root) / subject_state.STATE_DIR_NAME / "planning" / "study-plan.json"
            if prev_path.is_file():
                loaded_prev = json.loads(prev_path.read_text(encoding="utf-8"))
                if isinstance(loaded_prev, dict):
                    eff_prev_plan = loaded_prev
        except (OSError, ValueError, json.JSONDecodeError):
            eff_prev_plan = None
    if root is not None:
        try:
            prog_path = subject_state.resolve_subject_root(root) / subject_state.STATE_DIR_NAME / "progress.json"
            if prog_path.is_file():
                loaded_prog = json.loads(prog_path.read_text(encoding="utf-8"))
                if isinstance(loaded_prog, dict) and isinstance(loaded_prog.get("task_id_map"), dict):
                    for k, v in loaded_prog["task_id_map"].items():
                        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                            known_id_map[k.strip()] = v.strip()
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    if isinstance(eff_prev_plan, dict):
        if isinstance(eff_prev_plan.get("task_id_map"), dict):
            for k, v in eff_prev_plan["task_id_map"].items():
                if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                    known_id_map[k.strip()] = v.strip()
        prev_tasks_iter: list[dict[str, Any]] = []
        for list_key in ("tasks", "optional_tasks"):
            for pt in (eff_prev_plan.get(list_key) or ()):
                if isinstance(pt, dict):
                    prev_tasks_iter.append(pt)
        for blk_key in ("core_topics", "optional_topics"):
            for blk in (eff_prev_plan.get(blk_key) or ()):
                if isinstance(blk, dict):
                    for pt in (blk.get("tasks") or ()):
                        if isinstance(pt, dict):
                            prev_tasks_iter.append(pt)
        for pt in prev_tasks_iter:
            pid = str(pt.get("id") or "").strip()
            if pid:
                pkey = task_identity_key(pt)
                known_id_map.setdefault(pkey, pid)
                if str(pt.get("kind") or "").strip().casefold() == "read":
                    pt_tid = str(pt.get("topic_id") or "").strip().casefold()
                    if pt_tid and pkey == f"read:{pt_tid}":
                        pt_src = str(pt.get("source_id") or pt.get("source_locator") or "").strip().casefold()
                        pt_span = _normalize_page_span_token(pt.get("pages"), pt.get("span"))
                        if pt_src and pt_span:
                            legacy_read_spans.setdefault((pt_tid, pt_src, pt_span), pid)
    if isinstance(task_id_map, dict):
        for k, v in task_id_map.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                known_id_map[k.strip()] = v.strip()

    mastered_raw, mastered_tids = _resolve_mastered_topic_ids(profile, cm_topics, by_topic_freq)
    mastered_raw_lower = {r.casefold() for r in mastered_raw}
    completed_set = _collect_completed_task_ids(root, profile, eff_prev_plan, completed_ids)
    skipped_mastered_topics: list[str] = []
    top_missing_foundations: dict[str, list[dict[str, Any]]] = {}
    for mf in ((course_map or {}).get("missing_foundations") or ()):
        if isinstance(mf, dict) and mf.get("topic_id"):
            top_missing_foundations.setdefault(str(mf["topic_id"]).strip(), []).append(mf)

    legacy = progress.legacy_task_labels(subject_state.resolve_subject_root(root) / subject_state.STATE_DIR_NAME) if root else {}
    reserved = set(known_id_map.values()) | set(legacy)
    task_counter = max((_parse_task_num(v) for v in reserved), default=0)
    assigned_this_plan: set[str] = set()
    scheduled_questions: set[str] = set()
    updated_id_map: dict[str, str] = dict(known_id_map)
    pending_skipped_drills: list[dict[str, Any]] = []

    def _lookup_existing_task_id(task_obj: dict[str, Any], *, is_sole_read: bool = False) -> str | None:
        tkey = task_identity_key(task_obj)
        existing_id = known_id_map.get(tkey)
        if existing_id is None and str(task_obj.get("kind") or "").strip().casefold() == "read":
            r_tid = str(task_obj.get("topic_id") or "").strip().casefold()
            r_src = str(task_obj.get("source_id") or task_obj.get("source_locator") or "").strip().casefold()
            r_span = _normalize_page_span_token(task_obj.get("pages"), task_obj.get("span"))
            if r_tid and r_src and r_span:
                existing_id = legacy_read_spans.get((r_tid, r_src, r_span))
            if existing_id is None and is_sole_read and r_tid:
                existing_id = known_id_map.get(f"read:{r_tid}")
        return existing_id

    def _is_already_checked(task_candidate: dict[str, Any], *, is_sole_read: bool = False) -> bool:
        existing_id = _lookup_existing_task_id(task_candidate, is_sole_read=is_sole_read)
        return bool(existing_id and existing_id in completed_set)

    def _assign_task_id(task_obj: dict[str, Any], *, is_sole_read: bool = False) -> dict[str, Any]:
        nonlocal task_counter
        tkey = task_identity_key(task_obj)
        existing_id = _lookup_existing_task_id(task_obj, is_sole_read=is_sole_read)
        if existing_id and existing_id not in assigned_this_plan:
            tid_val = existing_id
        else:
            task_counter += 1
            while f"T{task_counter:02d}" in assigned_this_plan:
                task_counter += 1
            tid_val = f"T{task_counter:02d}"
        assigned_this_plan.add(tid_val)
        task_obj["id"] = tid_val
        task_obj["task_key"] = tkey
        if tid_val in completed_set:
            task_obj["checked"] = True
        updated_id_map[tkey] = tid_val
        return task_obj

    def _build_topic_block(tid: str, *, section: str, full_variants: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        cm_t = cm_topics.get(tid) or {}
        t_freq = by_topic_freq.get(tid) or {}
        t_fams = [
            p for p in fams_by_tid.get(tid, [])
            if p.get("tier") != "omitted" and str(p.get("family_id") or "") not in g_excl_fams
        ]
        t_fams.sort(key=lambda p: (int(p.get("rank", 999)), str(p.get("family_id") or "")))
        title = str(cm_t.get("title") or t_freq.get("title") or tid)
        is_mastered = tid in mastered_tids

        topic_tasks: list[dict[str, Any]] = []
        extra_opt_tasks: list[dict[str, Any]] = []

        # 1. Precise reading from course_map (multiple disjoint passages or legacy single reading; skip unchecked intro readings for mastered topics)
        raw_passages = [p for p in (cm_t.get("passages") or ()) if isinstance(p, dict)]
        if raw_passages:
            seen_read_keys: dict[str, int] = {}
            emitted_any_read = False
            for p_idx, passage in enumerate(raw_passages, start=1):
                if "locator" in passage:
                    p_loc = str(passage.get("locator") or "").strip()
                elif "source_locator" in passage:
                    p_loc = str(passage.get("source_locator") or "").strip()
                else:
                    p_loc = str(cm_t.get("locator") or "").strip()
                p_id = str(passage.get("passage_id") or "").strip() or None
                p_label = _extract_passage_label(passage, fallback=title)
                if not p_loc:
                    if not is_mastered:
                        gap_target = f"{tid}:{p_id}" if p_id else f"{tid}:passage-{p_idx}"
                        _add_gap(
                            "missing_reading_evidence",
                            gap_target,
                            f"No course reading locator found for passage {p_label or gap_target} in topic {tid} ({title}).",
                            title=p_label or title,
                        )
                    continue
                p_pages = copy.deepcopy(passage.get("pages")) if "pages" in passage else None
                raw_span = passage.get("span")
                p_span = (
                    copy.deepcopy(raw_span)
                    if isinstance(raw_span, dict)
                    else (str(raw_span or "").strip() or None)
                )
                read_obj: dict[str, Any] = {
                    "kind": "read",
                    "section": section,
                    "topic_id": tid,
                    "title": f"Read {p_label}" if p_label else f"Read {title}",
                    "source_id": passage.get("source_id") if passage.get("source_id") is not None else cm_t.get("source_id"),
                    "source_locator": p_loc,
                    "pages": p_pages,
                    "span": p_span,
                    "worked_examples": copy.deepcopy(passage.get("worked_examples") or []),
                }
                if p_id:
                    read_obj["passage_id"] = p_id
                if p_label:
                    read_obj["passage_label"] = p_label
                raw_just = _extract_raw_justification(passage)
                if raw_just:
                    read_obj["justification"] = raw_just
                base_key = task_identity_key(read_obj)
                count = seen_read_keys.get(base_key, 0) + 1
                seen_read_keys[base_key] = count
                if count > 1:
                    span_tok = _normalize_page_span_token(p_pages, p_span)
                    read_obj["task_key"] = f"{base_key}:{span_tok}" if span_tok and span_tok not in base_key else f"{base_key}:{count}"
                sole_read = len(raw_passages) == 1
                if not is_mastered or _is_already_checked(read_obj, is_sole_read=sole_read):
                    topic_tasks.append(_assign_task_id(read_obj, is_sole_read=sole_read))
                    emitted_any_read = True
            if not is_mastered and not emitted_any_read and not any(g.get("kind") == "missing_reading_evidence" and str(g.get("target") or "").startswith(tid) for g in gaps):
                _add_gap("missing_reading_evidence", tid, f"No course reading locator found for topic {tid} ({title}).", title=title)
        else:
            reading_loc = str(cm_t.get("locator") or "").strip()
            if reading_loc:
                raw_span = cm_t.get("span")
                p_span = (
                    copy.deepcopy(raw_span)
                    if isinstance(raw_span, dict)
                    else (str(raw_span or "").strip() or None)
                )
                single_label = _extract_passage_label(cm_t, fallback=title)
                read_obj = {
                    "kind": "read",
                    "section": section,
                    "topic_id": tid,
                    "title": f"Read {title}",
                    "source_id": cm_t.get("source_id"),
                    "source_locator": reading_loc,
                    "pages": copy.deepcopy(cm_t.get("pages")),
                    "span": p_span,
                    "worked_examples": copy.deepcopy(cm_t.get("worked_examples") or []),
                }
                if single_label:
                    read_obj["passage_label"] = single_label
                raw_just = _extract_raw_justification(cm_t)
                if raw_just:
                    read_obj["justification"] = raw_just
                if not is_mastered or _is_already_checked(read_obj, is_sole_read=True):
                    topic_tasks.append(_assign_task_id(read_obj, is_sole_read=True))
            elif not is_mastered:
                _add_gap("missing_reading_evidence", tid, f"No course reading locator found for {title}.", topic_id=tid, title=title)

        # 1b. Simple bridging exercise(s) from course_map (skip unchecked bridging for mastered topics)
        raw_bridging: list[Any] = list(cm_t.get("bridging_exercises") or ())
        if isinstance(cm_t.get("bridging_exercise"), dict):
            raw_bridging.append(cm_t["bridging_exercise"])
        for br in raw_bridging:
            if not isinstance(br, dict):
                continue
            br_cand: dict[str, Any] = {
                "kind": "bridging",
                "section": section,
                "topic_id": tid,
                "is_bridging": True,
                "is_foundation": True,
                "title": str(br.get("title") or f"Bridge exercise for {title}").strip(),
                "source_id": br.get("source_id"),
                "source_locator": str(br.get("locator") or br.get("source_locator") or "").strip(),
                "pages": copy.deepcopy(br.get("pages")),
                "span": str(br.get("span") or "").strip() or None,
                "exercise": str(br.get("exercise") or br.get("item_id") or "").strip() or None,
                "subpart": str(br.get("subpart") or "").strip() or None,
                "item_id": br.get("item_id") or br.get("bridge_id") or br.get("exercise"),
            }
            if not is_mastered or _is_already_checked(br_cand):
                topic_tasks.append(_assign_task_id(br_cand))

        prerequisite_only = bool(scope and tid not in scope)
        if prerequisite_only:
            t_fams = []
        # 2. Introductory TD/TP work where useful (avoiding whole-sheet dumps by default)
        td_candidates: list[dict[str, Any]] = []
        seen_td_ref: dict[tuple[str, str, str], dict[str, Any]] = {}
        for link in list(cm_t.get("td_links") or ()) + list(cm_t.get("tp_links") or ()):
            if prerequisite_only or not isinstance(link, dict) or not _matches_exam_format(link, exam_format):
                continue
            loc = str(link.get("locator") or "").strip()
            ex_id = str(link.get("exercise") or link.get("td_id") or link.get("tp_id") or "").strip()
            alt_id = str(link.get("td_id") or link.get("tp_id") or ex_id).strip()
            part = _exercise_part(link)
            if not (loc or ex_id):
                continue
            existing_cand = seen_td_ref.get((loc, ex_id, part)) or seen_td_ref.get((loc, alt_id, part))
            if existing_cand is not None:
                pending_skipped_drills.append({
                    "drill_id": str(link.get("td_id") or link.get("tp_id") or ex_id or loc).strip(),
                    "kind": "td_tp",
                    "topic_id": tid,
                    "source_locator": loc,
                    "exercise": ex_id or None,
                    "subpart": part or None,
                    "_covered_by_cand": existing_cand,
                    "reason": f"Duplicate TD/TP drill covering the same exercise as {existing_cand.get('exercise') or existing_cand.get('item_id')}.",
                })
                continue
            role_low = str(link.get("role") or "").strip().casefold()
            is_found = bool(link.get("is_foundation") or role_low in {"foundation", "intro", "introductory", "bridging"})
            is_br = bool(link.get("is_bridging") or role_low == "bridging")
            ex_label = str(link.get("label") or link.get("title") or "").strip() or None
            cand: dict[str, Any] = {
                "source_kind": "tp" if link.get("tp_id") else "td",
                "source_id": link.get("source_id"),
                "source_locator": loc,
                "pages": copy.deepcopy(link.get("pages")),
                "span": str(link.get("span") or "").strip() or None,
                "exercise": ex_id or None,
                "subpart": str(link.get("subpart") or "").strip() or None,
                "exercise_label": ex_label,
                "item_id": link.get("td_id") or link.get("tp_id"),
            }
            if is_found:
                cand["is_foundation"] = True
            if is_br:
                cand["is_bridging"] = True
            seen_td_ref[(loc, ex_id, part)] = cand
            seen_td_ref[(loc, alt_id, part)] = cand
            td_candidates.append(cand)
        for p in t_fams:
            fid = str(p.get("family_id") or "")
            for br in bridges_by_fid.get(fid, ()):
                loc = str(br.get("locator") or "").strip()
                ex_id = str(br.get("source_ref") or "").strip()
                br_ex = str(br.get("exercise") or ex_id or "").strip()
                part = _exercise_part(br)
                if not (loc or ex_id or br_ex):
                    continue
                existing_cand = seen_td_ref.get((loc, ex_id, part)) or seen_td_ref.get((loc, br_ex, part))
                if existing_cand is not None:
                    same_item_id = bool(ex_id and ex_id == str(existing_cand.get("item_id") or "").strip())
                    if not same_item_id:
                        pending_skipped_drills.append({
                            "drill_id": str(ex_id or br_ex or loc).strip(),
                            "kind": str(br.get("source_kind") or "td"),
                            "topic_id": tid,
                            "source_locator": loc,
                            "exercise": br_ex or None,
                            "subpart": part or None,
                            "_covered_by_cand": existing_cand,
                            "reason": f"Duplicate TD/TP bridge covering the same exercise as {existing_cand.get('exercise') or existing_cand.get('item_id')}.",
                        })
                    continue
                ex_label = str(br.get("label") or br.get("title") or "").strip() or None
                cand = {
                    "source_kind": str(br.get("source_kind") or "td"),
                    "source_id": br.get("source_id"),
                    "source_locator": loc,
                    "pages": copy.deepcopy(br.get("pages")),
                    "span": str(br.get("span") or "").strip() or None,
                    "exercise": br_ex or None,
                    "subpart": str(br.get("subpart") or "").strip() or None,
                    "exercise_label": ex_label,
                    "item_id": ex_id or None,
                }
                seen_td_ref[(loc, ex_id, part)] = cand
                seen_td_ref[(loc, br_ex, part)] = cand
                td_candidates.append(cand)

        if td_candidates:
            # Essential (80/20) selects up to 2 targeted exercises; extra distinct exercises move to Road to Excellence
            selected_td = td_candidates if full_variants else td_candidates[:2]
            deferred_td = [] if full_variants else td_candidates[2:]
            for cand in selected_td:
                td_task: dict[str, Any] = {
                    "kind": "td_tp",
                    "section": section,
                    "topic_id": tid,
                    "topic_label": title,
                    "title": f"Solve {cand['exercise'] or cand['source_kind'].upper()} for {title}",
                    **cand,
                }
                if is_mastered and (td_task.get("is_foundation") or td_task.get("is_bridging")) and not _is_already_checked(td_task):
                    continue
                assigned_td = _assign_task_id(td_task)
                cand["_assigned_task"] = assigned_td
                topic_tasks.append(assigned_td)
            for cand in deferred_td:
                td_opt: dict[str, Any] = {
                    "kind": "td_tp",
                    "section": "optional",
                    "topic_id": tid,
                    "topic_label": title,
                    "title": f"Solve {cand['exercise'] or cand['source_kind'].upper()} for {title}",
                    **cand,
                }
                if is_mastered and (td_opt.get("is_foundation") or td_opt.get("is_bridging")) and not _is_already_checked(td_opt):
                    continue
                assigned_td_opt = _assign_task_id(td_opt)
                cand["_assigned_task"] = assigned_td_opt
                extra_opt_tasks.append(assigned_td_opt)
        elif not prerequisite_only and not is_mastered:
            _add_gap("missing_td_tp_practice", tid, f"No matching TD/TP exercise found for {title}.", topic_id=tid, title=title)

        # 3. Representative past questions & variations with distinct learning value
        if not is_no_exam:
            for p in t_fams:
                fid = str(p.get("family_id") or "")
                f_label = str(p.get("label") or fid)
                distinct_qs, skipped_qs = _partition_distinct_exam_questions([
                    q for q in qs_by_fid.get(fid, [])
                    if tid in (_effective_topic_ids(q) or [tid])
                ])
                for sk in skipped_qs:
                    dup_q = sk["question"]
                    dup_qid = str(dup_q.get("canonical_id") or "").strip()
                    if not dup_qid:
                        continue
                    pending_skipped_drills.append({
                        "drill_id": dup_qid,
                        "kind": "exam_practice",
                        "topic_id": tid,
                        "family_id": fid,
                        "source_locator": str(dup_q.get("source_locator") or "").strip(),
                        "exercise": str(dup_q.get("exercise") or "").strip() or None,
                        "subpart": str(dup_q.get("subpart") or "").strip() or None,
                        "variant_id": sk["variant_id"],
                        "constraints": list(sk["constraints"]),
                        "_covered_by_question_id": sk["covered_by_question_id"],
                        "reason": f"Same question type ({fid}) and variant constraints already covered.",
                    })
                if not distinct_qs:
                    continue
                for idx, q in enumerate(distinct_qs):
                    qid = str(q.get("canonical_id") or "").strip()
                    if qid and qid in scheduled_questions:
                        continue
                    scheduled_questions.add(qid)
                    lv = "representative" if idx == 0 else "distinct_variation"
                    task_obj = _assign_task_id({
                        "kind": "exam_practice",
                        "section": section if (full_variants or idx == 0 or (idx == 1 and bool(p.get("is_combined")))) else "optional",
                        "topic_id": tid,
                        "topic_label": title,
                        "family_id": fid,
                        "family_label": f_label,
                        "title": f"Solve {f_label} ({q.get('year') or 'exam'} {q.get('exercise') or q.get('canonical_id')})",
                        "question_id": q.get("canonical_id"),
                        "assessment_id": q.get("canonical_assessment_id"),
                        "year": q.get("year"),
                        "source_locator": str(q.get("source_locator") or "").strip(),
                        "pages": copy.deepcopy(q.get("pages")),
                        "exercise": str(q.get("exercise") or "").strip() or None,
                        "subpart": str(q.get("subpart") or "").strip() or None,
                        "variant_id": str(q.get("variant_id") or "").strip() or None,
                        "constraints": list(q.get("constraints") or ()),
                        "learning_value": lv,
                    })
                    if task_obj["section"] == section:
                        topic_tasks.append(task_obj)
                    else:
                        extra_opt_tasks.append(task_obj)

        # 4. Missing foundational concepts: attach inline callout to dependent task and record in gaps
        candidate_mfs: list[dict[str, Any]] = []
        explicit_foundations_low: set[str] = set()
        for raw_mf in list(cm_t.get("missing_foundations") or ()) + list(top_missing_foundations.get(tid) or ()):
            norm_mf = _normalize_missing_foundation(raw_mf)
            if norm_mf is None:
                continue
            explicit_foundations_low.add(norm_mf["foundation"].casefold())
            candidate_mfs.append(norm_mf)

        if not is_mastered:
            if (
                tid in referenced_as_prereq
                and not prereqs_by_tid.get(tid)
                and not _topic_source_locator(cm_t)[0]
                and tid.casefold() not in explicit_foundations_low
                and title.casefold() not in explicit_foundations_low
            ):
                candidate_mfs.append({
                    "foundation": title,
                    "prerequisite_id": tid,
                    "detail": f"Supplied materials skip {title}; review this foundation before starting this task.",
                    "custom_detail": False,
                    "task_scoped": False,
                })
            for pr in prereqs_by_tid.get(tid, ()):
                pr_low = pr.casefold()
                if pr in mastered_tids or pr_low in mastered_raw_lower or pr_low in explicit_foundations_low:
                    continue
                pr_cm = cm_topics.get(pr)
                pr_title = str((pr_cm or {}).get("title") or pr).strip()
                if pr_title.casefold() in explicit_foundations_low:
                    continue
                if pr_cm is None or not _topic_source_locator(pr_cm)[0]:
                    candidate_mfs.append({
                        "foundation": pr_title,
                        "prerequisite_id": pr,
                        "detail": f"Supplied materials skip {pr_title}; review this foundation before starting this task.",
                        "custom_detail": False,
                        "task_scoped": False,
                    })

        all_block_tasks = topic_tasks + extra_opt_tasks
        for mf_item in candidate_mfs:
            dep_task = _match_dependent_task(mf_item, all_block_tasks)

            callout_entry: dict[str, Any] = {
                "foundation": mf_item["foundation"],
                "detail": mf_item["detail"],
                "custom_detail": mf_item["custom_detail"],
            }
            if dep_task is not None:
                callout_entry["dependent_task_id"] = dep_task["id"]
                dep_task.setdefault("missing_foundations", []).append(callout_entry)
            gap_target = f"{tid}:{mf_item['foundation']}"
            _add_gap(
                "missing_foundation",
                gap_target,
                mf_item["detail"],
                topic_id=tid,
                title=title,
                foundation=mf_item["foundation"],
                dependent_task_id=dep_task["id"] if dep_task is not None else None,
                custom_detail=mf_item["custom_detail"],
            )

        # Build concise recurrence summary (distinct from exam guidance)
        if is_no_exam:
            recurrence_summary: Any = UNAVAILABLE
            qt_counts: list[dict[str, Any]] = []
        else:
            recurrence_summary = _recurrence_summary(t_freq)
            qt_counts = []
            rows = recurrence_summary.get("cohorts", [recurrence_summary])
            for row, cohort in zip(rows, t_freq.get("cohorts") or [{}]):
                types = {qt["family_id"]: qt for qt in cohort.get("question_types", [])}
                counts = []
                for p in t_fams:
                    fid = str(p.get("family_id") or "")
                    qt = types.get(fid, {})
                    fe = {} if cohort else (by_family_freq.get(fid) or {})
                    counts.append({
                        "family_id": fid,
                        "label": str(p.get("label") or fid),
                        "present_sittings": int(qt.get("occurrences", fe.get("total_present_sittings", 0))),
                        "readable_sittings": int(qt.get("readable_denominator", fe.get("total_readable_sittings", 0))),
                        "guidance_emphasized": bool(p.get("guidance_emphasized")),
                    })
                if "cohort" in row:
                    row["question_types"] = counts
                else:
                    qt_counts = counts

        guidance_notes: list[str] = []
        if tid in g_emph_topics or any(p.get("guidance_emphasized") for p in t_fams):
            guidance_notes.append("Emphasized by upcoming exam guidance")
        if norm_guidance["exam_format"].casefold() not in {"unknown", ""}:
            guidance_notes.append(f"Upcoming exam format: {norm_guidance['exam_format']}")

        block = {
            "topic_id": tid,
            "title": title,
            "section": section,
            "prerequisites": [pr for pr in prereqs_by_tid.get(tid, ()) if pr in in_scope_set],
            "recurrence": recurrence_summary,
            "question_types": qt_counts,
            "guidance_notes": guidance_notes,
            "tasks": topic_tasks,
        }
        return (block, extra_opt_tasks)

    core_topics: list[dict[str, Any]] = []
    optional_topics: list[dict[str, Any]] = []
    all_active_tasks: list[dict[str, Any]] = []
    all_optional_tasks: list[dict[str, Any]] = []
    followup_blocks: list[dict[str, Any]] = []

    core_pos = 1
    for tid in core_ordered:
        block, extra_opt = _build_topic_block(
            tid,
            section="core",
            full_variants=False,
        )
        if block["tasks"]:
            block["order"] = core_pos
            core_pos += 1
            core_topics.append(block)
            all_active_tasks.extend(block["tasks"])
        elif tid in mastered_tids:
            skipped_mastered_topics.append(tid)
        else:
            block["order"] = core_pos
            core_pos += 1
            core_topics.append(block)
        if extra_opt:
            followup_blocks.append({
                "topic_id": tid,
                "title": block["title"],
                "section": "optional",
                "is_followup": True,
                "prerequisites": [],
                "recurrence": copy.deepcopy(block["recurrence"]),
                "question_types": copy.deepcopy(block["question_types"]),
                "guidance_notes": list(block["guidance_notes"]),
                "tasks": extra_opt,
            })

    followup_blocks.sort(key=lambda b: rank_index.get(b["topic_id"], 9999))
    next_pos = len(core_topics) + 1
    for fblock in followup_blocks:
        fblock["order"] = next_pos
        next_pos += 1
        optional_topics.append(fblock)
        all_optional_tasks.extend(fblock["tasks"])

    for tid in remaining_ordered:
        block, extra_opt = _build_topic_block(
            tid,
            section="optional",
            full_variants=True,
        )
        if extra_opt:
            block["tasks"].extend(extra_opt)
        if not block["tasks"] and tid in mastered_tids:
            skipped_mastered_topics.append(tid)
            continue
        block["order"] = next_pos
        next_pos += 1
        optional_topics.append(block)
        all_optional_tasks.extend(block["tasks"])

    if legacy:
        tasks = all_active_tasks + all_optional_tasks
        matches = progress.match_legacy_tasks(legacy, tasks)
        for task in tasks:
            key = task["task_key"]
            if key in matches and key not in known_id_map and matches[key] not in assigned_this_plan:
                task["id"] = updated_id_map[key] = matches[key]

    # Populate private reading justifications after all final task IDs are locked.
    all_plan_tasks = all_active_tasks + all_optional_tasks
    live_task_ids = {
        str(t_obj.get("id") or "").strip()
        for t_obj in all_plan_tasks
        if str(t_obj.get("id") or "").strip()
    }
    non_read_ids_by_tid: dict[str, list[str]] = {}
    all_ids_by_tid: dict[str, list[str]] = {}
    dependents_by_tid: dict[str, list[str]] = {}
    for dep_tid, prs in prereqs_by_tid.items():
        for pr in prs:
            dependents_by_tid.setdefault(pr, []).append(dep_tid)
    for t_obj in all_plan_tasks:
        t_tid = str(t_obj.get("topic_id") or "").strip()
        t_id = str(t_obj.get("id") or "").strip()
        if not t_tid or not t_id:
            continue
        all_ids_by_tid.setdefault(t_tid, []).append(t_id)
        if str(t_obj.get("kind") or "").strip().casefold() != "read":
            non_read_ids_by_tid.setdefault(t_tid, []).append(t_id)
    reading_justifications: dict[str, dict[str, Any]] = {}
    for t_obj in all_plan_tasks:
        if str(t_obj.get("kind") or "").strip().casefold() != "read":
            continue
        t_id = str(t_obj.get("id") or "").strip()
        t_tid = str(t_obj.get("topic_id") or "").strip()
        existing_just = _extract_raw_justification(t_obj)
        needed = existing_just.get("needed_by_task_ids")
        if needed is not None:
            needed = [dep for dep in needed if dep in live_task_ids and dep != t_id]
        else:
            needed = list(non_read_ids_by_tid.get(t_tid) or ())
            if not needed:
                for dep_tid in dependents_by_tid.get(t_tid, ()):
                    for dep_id in all_ids_by_tid.get(dep_tid, ()):
                        if dep_id != t_id and dep_id not in needed:
                            needed.append(dep_id)
        just_entry = {"needed_by_task_ids": needed, "without_it": existing_just.get("without_it", "")}
        if not reading_evidence_complete(t_id, just_entry, live_task_ids):
            just_entry["requires_resolution"] = True
        t_obj["justification"] = just_entry
        if t_id:
            reading_justifications[t_id] = copy.deepcopy(just_entry)

    # Propagate synthesis & course_map gaps (retaining separate private bridge records with topic/title metadata)
    priorities_by_fid = {
        str(p.get("family_id") or "").strip(): p
        for p in priorities_list
        if str(p.get("family_id") or "").strip()
    }
    for cg in (tp.get("coverage_gaps") or ()):
        if isinstance(cg, dict):
            fid = str(cg.get("family_id") or "").strip()
            cg_tid = str(cg.get("topic_id") or "").strip()
            pri_meta = priorities_by_fid.get(fid) or {}
            cg_tids = [cg_tid] if cg_tid else [str(t).strip() for t in (pri_meta.get("topic_ids") or ()) if str(t).strip()]
            resolved_titles = [
                str((cm_topics.get(t) or {}).get("title") or (by_topic_freq.get(t) or {}).get("title") or "").strip()
                for t in cg_tids
            ]
            resolved_titles = [t for t in resolved_titles if t]
            fam_label = str(pri_meta.get("label") or "").strip()
            gap_ctx: dict[str, Any] = {"count": cg.get("count")}
            if cg_tids:
                gap_ctx["topic_ids"] = cg_tids
            if resolved_titles:
                gap_ctx["title"] = ", ".join(dict.fromkeys(resolved_titles))
            if fam_label:
                gap_ctx["family_label"] = fam_label
            _add_gap(
                str(cg.get("kind") or "coverage_gap"),
                str(fid or cg_tid or "general"),
                str(cg.get("detail") or cg.get("kind") or "coverage gap"),
                **gap_ctx,
            )

    language_profile = profile or {}
    if root is not None and not language_profile.get("output_language"):
        saved_profile = subject_state.resolve_subject_root(root) / subject_state.STATE_DIR_NAME / "student-profile.json"
        if saved_profile.is_file():
            language_profile = json.loads(saved_profile.read_text(encoding="utf-8-sig"))
    lang_cfg = markdown_lint.rendering_language(
        language_profile.get("output_language"), language_profile.get("language_mix_instructions"),
    )
    for gap in gaps:
        localized = gap_detail(gap, lang_cfg["base"])
        if localized != gap["detail"]:
            gap["original_detail"] = gap["detail"]
            gap["detail"] = localized
    for task in all_active_tasks + all_optional_tasks:
        for mf in task.get("missing_foundations") or ():
            if isinstance(mf, dict) and not mf.get("custom_detail"):
                localized = gap_detail({"kind": "missing_foundation", **mf}, lang_cfg["base"])
                if localized != mf.get("detail"):
                    mf["original_detail"] = mf.get("detail")
                    mf["detail"] = localized
    plan: dict[str, Any] = {
        "schema_version": SYNTHESIS_SCHEMA_VERSION,
        "planning_mode": "simplified",
        "plan_model": "progressive",
        "output_language": lang_cfg["mode"],
        "is_no_exam": is_no_exam,
        "requires_time_budget": False,
        "retired_features_dropped": [
            "scheduling",
            "time_budgets",
            "diagnostics",
            "solutions",
            "mocks",
            "reserved_questions",
        ],
        "exam_guidance": norm_guidance,
        "core_topics": core_topics,
        "optional_topics": optional_topics,
        "tasks": all_active_tasks,
        "optional_tasks": all_optional_tasks,
        "task_id_map": updated_id_map,
        "reading_justifications": reading_justifications,
        "excluded": excluded,
        "gaps": gaps,
        "evidence_disclosure": (
            str(tp.get("evidence_disclosure") or "Priorities grounded in curriculum emphasis; recurrence is unavailable.")
            if is_no_exam
            else "Historical recurrence counts are preserved separately from upcoming exam guidance."
        ),
    }
    if mastered_raw:
        plan["mastered_topics"] = mastered_raw
    if skipped_mastered_topics:
        plan["skipped_mastered_topics"] = skipped_mastered_topics
    if lang_cfg["disclosure"]:
        plan["language_migration_disclosure"] = lang_cfg["disclosure"]

    if prerequisite_graph is not None:
        supplied_nodes = prerequisite_graph.get("nodes") if isinstance(prerequisite_graph.get("nodes"), dict) else {}
        missing_for_plan: list[dict[str, Any]] = []
        for task in _iter_plan_tasks(plan):
            fam_id = str(task.get("family_id") or "").strip()
            topic_id = str(task.get("topic_id") or "").strip()
            if fam_id and _qt_node_id(fam_id) not in supplied_nodes:
                missing_for_plan.append({
                    "kind": "missing_question_type_node",
                    "message": f"Supplied prerequisite graph lacks question type node {_qt_node_id(fam_id)!r} required by task {task['id']!r}.",
                })
            elif topic_id and _topic_node_id(topic_id) not in supplied_nodes:
                missing_for_plan.append({
                    "kind": "missing_topic_node",
                    "message": f"Supplied prerequisite graph lacks topic node {_topic_node_id(topic_id)!r} required by task {task['id']!r}.",
                })
        if missing_for_plan:
            raise PrerequisiteGraphError(missing_for_plan)

    if write and root is not None:
        # Resolve skipped repetitive drills against final locked task IDs.
        task_by_id: dict[str, dict[str, Any]] = {}
        task_id_by_question_id: dict[str, str] = {}
        for t_obj in all_plan_tasks:
            q_id = str(t_obj.get("question_id") or "").strip()
            t_id = str(t_obj.get("id") or "").strip()
            if t_id:
                task_by_id[t_id] = t_obj
            if q_id and t_id:
                task_id_by_question_id[q_id] = t_id
        resolved_skipped_drills: list[dict[str, Any]] = []
        seen_skipped_keys: set[tuple[str, str, str]] = set()
        for sk in pending_skipped_drills:
            cov_task_id = ""
            if "_covered_by_question_id" in sk:
                cov_task_id = task_id_by_question_id.get(str(sk["_covered_by_question_id"] or "").strip(), "")
            elif isinstance(sk.get("_covered_by_cand"), dict):
                assigned_ref = sk["_covered_by_cand"].get("_assigned_task")
                if isinstance(assigned_ref, dict):
                    cov_task_id = str(assigned_ref.get("id") or "").strip()
            if not cov_task_id or cov_task_id not in live_task_ids:
                continue
            cov_task = task_by_id.get(cov_task_id) or {}
            dedup_key = (str(sk.get("drill_id") or ""), str(sk.get("topic_id") or ""), cov_task_id)
            if dedup_key in seen_skipped_keys:
                continue
            seen_skipped_keys.add(dedup_key)
            clean_sk = {k: v for k, v in sk.items() if not k.startswith("_")}
            clean_sk["covered_by_task_id"] = cov_task_id
            if clean_sk.get("kind") == "exam_practice":
                # Use the covering task's skill_key when a multi-topic question was assigned under a sibling topic.
                cov_skill = _exercise_skill_key(cov_task)
                clean_sk["skill_key"] = cov_skill or _exercise_skill_key(clean_sk) or None
            resolved_skipped_drills.append(clean_sk)

        plan["prerequisite_graph_rel"] = PREREQUISITE_GRAPH_REL
        plan["requires_prerequisite_graph"] = True
        plan["selection_rationale_rel"] = SELECTION_RATIONALE_REL
        plan["requires_selection_rationale"] = True
        plan["requires_five_audits"] = True
        final_graph = build_prerequisite_graph(
            synthesis_products,
            course_map=course_map,
            exam_guidance=exam_guidance,
            profile=profile,
            study_plan=plan,
            write=False,
            owner_role=owner_role,
        )
        final_graph = _preserve_custom_graph_edges(final_graph, prerequisite_graph, study_plan=plan)
        selection_rationale = build_selection_rationale(
            plan,
            skipped_drills=resolved_skipped_drills,
            write=False,
            owner_role=owner_role,
        )
        canonical_root = subject_state.resolve_subject_root(root)
        # Snapshot last-known-good state before writing prerequisite-graph.json, selection-rationale.json, or study-plan.json.
        subject_state.snapshot_subject(canonical_root)
        plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
        plan_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_json(plan_dir / PREREQUISITE_GRAPH_FILENAME, final_graph)
        subject_state.atomic_write_json(plan_dir / SELECTION_RATIONALE_FILENAME, selection_rationale)
        subject_state.atomic_write_json(plan_dir / "study-plan.json", plan)
        manifest = subject_state.StateManifest(canonical_root, owner_role=owner_role)
        if manifest.exists():
            manifest.update(
                requires_prerequisite_graph=True,
                prerequisite_graph_rel=PREREQUISITE_GRAPH_REL,
                requires_selection_rationale=True,
                selection_rationale_rel=SELECTION_RATIONALE_REL,
                requires_five_audits=True,
            )

    return plan


def build_planner_brief(
    synthesis: dict[str, dict[str, Any]],
    *,
    profile: dict[str, Any] | None = None,
    daily_budgets: list[dict[str, Any]] | dict[str, Any] | None = None,
    approved_scope: dict[str, Any] | list[str] | None = None,
    exclusions: list[dict[str, Any]] | None = None,
    requested_outputs: list[str] | None = None,
    protected_ids: list[str] | set[str] | frozenset[str] | None = None,
    deeper_lookups: list[str] | None = None,
    strategy: str | None = None,
    exam_guidance: dict[str, Any] | None = None,
    study_plan: dict[str, Any] | None = None,
    prerequisite_graph: dict[str, Any] | None = None,
    selection_rationale: dict[str, Any] | None = None,
    root: str | Path | None = None,
    write: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Build compact planner-brief JSON and Markdown with direct evidence IDs (no raw archive dumps) (D09, #22)."""
    if write:
        checkpoints.require_parent_writer(owner_role, "planner brief")
        if root is None:
            raise ValueError("root is required when write=True")

    del strategy  # Retired setting: ignored in progressive two-section planning.
    is_simplified = (
        daily_budgets is None
        and protected_ids is None
        and (
            study_plan is not None
            or exam_guidance is not None
            or bool((profile or {}).get("module_name"))
        )
    )
    held_set, snippets, _locs = _collect_protected_material(synthesis, protected_ids, None, None)

    tp = synthesis.get("topic_priorities") or {}
    patterns = synthesis.get("exercise_patterns") or {}
    freq = synthesis.get("frequency_matrix") or {}
    td_tp = synthesis.get("td_tp_mapping") or {}
    gnotes = synthesis.get("instructor_grading_notes") or {}
    qb = synthesis.get("question_bank") or {}
    is_no_exam = bool(tp.get("is_no_exam"))

    fam_by_id = {
        str(f.get("family_id") or ""): f
        for f in (patterns.get("families") or ())
        if isinstance(f, dict) and f.get("family_id")
    }
    freq_by_fid = freq.get("by_family") or {}
    bridges_by_fid: dict[str, list[dict[str, Any]]] = {}
    for br in td_tp.get("bridges") or ():
        if isinstance(br, dict):
            bridges_by_fid.setdefault(str(br.get("family_id") or ""), []).append(br)

    # Compact ranked family rows (never embed raw prompts or raw worker payloads)
    ranked_families: list[dict[str, Any]] = []
    prerequisites: dict[str, list[str]] = {}
    representative_locators: list[dict[str, Any]] = []
    seen_rep_keys: set[tuple[str, str]] = set()

    for pri in tp.get("priorities") or ():
        if not isinstance(pri, dict):
            continue
        fid = str(pri.get("family_id") or "")
        fam = fam_by_id.get(fid, {})
        prereqs = list(pri.get("prerequisites") or fam.get("prerequisites") or ())
        prerequisites[fid] = prereqs

        freq_summaries = (
            ["unavailable (no-exam mode)"]
            if is_no_exam
            else [str(c.get("summary") or INSUFFICIENT_EVIDENCE) for c in ((freq_by_fid.get(fid) or {}).get("cohorts") or ())]
        )
        ranked_families.append({
            "rank": pri.get("rank"),
            "execution_position": pri.get("execution_position"),
            "family_id": fid,
            "label": pri.get("label") or fam.get("label") or fid,
            "tier": pri.get("tier"),
            "tier_reason": pri.get("tier_reason"),
            "prerequisites": prereqs,
            "source_ids": list(pri.get("source_ids") or ()),
            "frequency_summaries": freq_summaries or [INSUFFICIENT_EVIDENCE],
            "is_combined": bool(pri.get("is_combined")),
            "component_families": list(pri.get("component_families") or ()),
            "confidence": pri.get("confidence", "unknown"),
            "omission": pri.get("omission"),
        })

        for br in bridges_by_fid.get(fid, ()):
            ref = str(br.get("source_ref") or br.get("locator") or "")
            loc = str(br.get("locator") or "")
            if (fid, ref) not in seen_rep_keys and (ref or loc):
                seen_rep_keys.add((fid, ref))
                representative_locators.append({
                    "family_id": fid,
                    "source_kind": br.get("source_kind"),
                    "source_ref": ref,
                    "locator": loc,
                    "span": br.get("span"),
                    "relationship": br.get("relationship"),
                    "changes": [c.get("description") for c in (br.get("changes") or ())],
                })

    # Compact grading rules & disputed answers (held items stay redacted)
    grading_rules = {
        "partial_credit": [
            {"rule": r.get("rule"), "locator": r.get("evidence_locator")}
            for r in (gnotes.get("partial_credit_rules") or ())
            if str(r.get("canonical_id") or "") not in held_set
        ],
        "method_rules": [
            {"rule": r.get("rule"), "locator": r.get("evidence_locator")}
            for r in (gnotes.get("method_rules") or ())
            if str(r.get("canonical_id") or "") not in held_set
        ],
        "presentation_rules": [
            {"rule": r.get("rule"), "locator": r.get("evidence_locator")}
            for r in (gnotes.get("presentation_rules") or ())
            if str(r.get("canonical_id") or "") not in held_set
        ],
        "notation_conventions": [
            {"term": r.get("term"), "convention": r.get("convention"), "locator": r.get("evidence_locator")}
            for r in (gnotes.get("notation_conventions") or ())
            if str(r.get("canonical_id") or "") not in held_set
        ],
    }

    disputed_answers = [
        {
            "canonical_id": d.get("canonical_id"),
            "audit_status": d.get("audit_status"),
            "locator": d.get("locator"),
            "held": bool(d.get("held") or str(d.get("canonical_id") or "") in held_set),
            "summary": "[redacted: held item]" if (d.get("held") or str(d.get("canonical_id") or "") in held_set) else d.get("summary"),
        }
        for d in (gnotes.get("disputed_answers") or ())
    ]

    deliberate_exclusions = copy.deepcopy(
        exclusions if exclusions is not None else (tp.get("exclusions") or qb.get("exclusions") or [])
    )

    eff_prereq_graph = prerequisite_graph
    if eff_prereq_graph is None and root is not None:
        eff_prereq_graph = load_prerequisite_graph(root)
    eff_selection = selection_rationale
    if eff_selection is None and root is not None:
        eff_selection = load_selection_rationale(root)

    lookups = list(deeper_lookups) if deeper_lookups is not None else [
        ".exam-prep/evidence/reconciled.json",
        ".exam-prep/evidence/raw/",
        *[f"{SYNTHESIS_DIR_REL}/{fname}" for fname in SYNTHESIS_FILENAMES.values()],
        ".exam-prep/course-map.json",
    ]
    if isinstance(eff_prereq_graph, dict) and PREREQUISITE_GRAPH_REL not in lookups:
        lookups.append(PREREQUISITE_GRAPH_REL)
    if isinstance(eff_selection, dict) and SELECTION_RATIONALE_REL not in lookups:
        lookups.append(SELECTION_RATIONALE_REL)

    evidence_and_uncertainty = {
        "is_no_exam": is_no_exam,
        "evidence_used": list(tp.get("evidence_used") or ()),
        "evidence_disclosure": tp.get("evidence_disclosure"),
        "historical_measures": tp.get("historical_measures") if is_no_exam else "available_per_cohort",
        "coverage_status": (qb.get("coverage") or {}).get("status", "unknown"),
        "coverage_gaps": list(tp.get("coverage_gaps") or ()),
        "mark_conflicts_count": len(gnotes.get("mark_conflicts") or ()),
        "predicted_probability": UNAVAILABLE,
    }

    prof = profile if isinstance(profile, dict) else {}
    norm_guidance = _normalize_exam_guidance(
        exam_guidance if exam_guidance is not None else tp.get("exam_guidance"),
        prof,
    )
    module_name = str(prof.get("module_name") or prof.get("subject") or "").strip()
    if requested_outputs is not None:
        resolved_outputs = list(requested_outputs)
    elif is_simplified and module_name:
        resolved_outputs = (
            [f"{module_name} plan.md", f"{module_name} plan mobile.txt"]
            if is_no_exam
            else [f"{module_name} plan.md", f"{module_name} plan mobile.txt", f"{module_name} exam patterns.md"]
        )
    elif is_simplified:
        resolved_outputs = ["plan.md", "plan mobile.txt"] if is_no_exam else ["plan.md", "plan mobile.txt", "exam patterns.md"]
    else:
        resolved_outputs = ["STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"]

    by_topic_freq = freq.get("by_topic") or {}
    topic_recurrence: dict[str, Any] = {}
    for tid, t_entry in by_topic_freq.items():
        if isinstance(t_entry, dict):
            topic_recurrence[tid] = {
                "title": t_entry.get("title", tid),
                **_recurrence_summary(t_entry),
                "excluded_by_guidance": bool(t_entry.get("excluded_by_guidance")),
            }

    brief: dict[str, Any] = {
        "schema_version": SYNTHESIS_SCHEMA_VERSION,
        "planning_mode": "simplified" if is_simplified else "legacy",
        "effective_profile": copy.deepcopy(prof),
        "approved_scope": copy.deepcopy(approved_scope if approved_scope is not None else {}),
        "exam_guidance": norm_guidance,
        "topic_recurrence": topic_recurrence,
        "prerequisites": prerequisites,
        "ranked_families": ranked_families,
        "evidence_and_uncertainty": evidence_and_uncertainty,
        "representative_td_tp_locators": representative_locators,
        "grading_rules": grading_rules,
        "disputed_answers": disputed_answers,
        "deliberate_exclusions": deliberate_exclusions,
        "requested_outputs": resolved_outputs,
        "deeper_lookup_references": lookups,
    }
    if is_simplified:
        brief["requires_time_budget"] = False
        brief["retired_features_dropped"] = [
            "scheduling",
            "time_budgets",
            "diagnostics",
            "solutions",
            "mocks",
            "reserved_questions",
        ]
        if isinstance(study_plan, dict):
            brief["study_plan_summary"] = {
                "plan_model": study_plan.get("plan_model") or "progressive",
                "core_topic_ids": [t.get("topic_id") for t in (study_plan.get("core_topics") or ())],
                "optional_topic_ids": [t.get("topic_id") for t in (study_plan.get("optional_topics") or ())],
                "core_task_count": len(study_plan.get("tasks") or ()),
                "optional_task_count": len(study_plan.get("optional_tasks") or ()),
                "excluded_topic_ids": [e.get("topic_id") for e in (study_plan.get("excluded") or ())],
                "gap_count": len(study_plan.get("gaps") or ()),
            }
    else:
        brief["budget_by_day"] = copy.deepcopy(daily_budgets if daily_budgets is not None else [])
        brief["protected_ids"] = sorted(held_set)
    if isinstance(eff_prereq_graph, dict):
        pg_targets = eff_prereq_graph.get("targets") if isinstance(eff_prereq_graph.get("targets"), dict) else {}
        brief["prerequisite_graph_summary"] = {
            "schema_version": eff_prereq_graph.get("schema_version"),
            "node_count": len(eff_prereq_graph.get("nodes") or {}),
            "question_type_count": len(pg_targets.get("question_types") or ()),
            "study_task_count": len(pg_targets.get("study_tasks") or ()),
            "terminal_endpoints": copy.deepcopy(eff_prereq_graph.get("terminal_endpoints") or {}),
            "validation_ok": bool((eff_prereq_graph.get("validation") or {}).get("ok")),
        }
    if isinstance(eff_selection, dict):
        sel_summary = eff_selection.get("summary") if isinstance(eff_selection.get("summary"), dict) else {}
        brief["selection_rationale_summary"] = {
            "schema_version": eff_selection.get("schema_version"),
            "reading_count": len(eff_selection.get("readings") or ()),
            "selected_exercise_count": len(eff_selection.get("selected_exercises") or ()),
            "excused_repetitive_count": int(sel_summary.get("excused_repetitive_count", 0)),
            "skipped_drill_count": len(eff_selection.get("skipped_drills") or ()),
            "validation_ok": bool((eff_selection.get("validation") or {}).get("ok")),
        }

    md_lines = [
        "# Planner Brief",
        "",
        "## Effective Profile",
        f"- Mode: {'no-exam curriculum route' if is_no_exam else 'evidence-synthesized exam route'}",
        f"- Profile keys: {', '.join(sorted(prof.keys())) or 'none supplied'}",
        "",
    ]
    if not is_simplified:
        md_lines.extend([
            "## Budget By Day",
            f"- Entries: {json.dumps(brief['budget_by_day'], ensure_ascii=False)}",
            "",
        ])
    else:
        md_lines.extend([
            "## Exam Guidance",
            f"- Professor messages: {_sanitize_md_inline(norm_guidance['professor_messages'] or 'none')}",
            f"- Emphasized topics: {', '.join(norm_guidance['emphasized_topics']) or 'none'}",
            f"- Excluded topics: {', '.join(norm_guidance['excluded_topics']) or 'none'}",
            f"- Exam format: {_sanitize_md_inline(norm_guidance['exam_format'])}",
            "",
        ])
    md_lines.extend([
        "## Approved Scope",
        f"- Scope: {json.dumps(brief['approved_scope'], ensure_ascii=False)}",
        "",
        "## Ranked Families and Prerequisites",
    ])
    for rf in ranked_families:
        prereq_txt = ", ".join(rf["prerequisites"]) or "none"
        md_lines.append(
            f"- {rf['rank']}. [{rf['tier']}] {rf['family_id']}: {_sanitize_md_inline(rf['label'])} "
            f"(prereqs: {prereq_txt}; freq: {'; '.join(_sanitize_md_inline(s) for s in rf['frequency_summaries'])})"
        )
    md_lines.extend([
        "",
        "## Evidence and Uncertainty",
        f"- Coverage status: {evidence_and_uncertainty['coverage_status']}",
        f"- Coverage gaps: {len(evidence_and_uncertainty['coverage_gaps'])}",
        f"- Mark conflicts: {evidence_and_uncertainty['mark_conflicts_count']}",
        "",
        "## Representative TD/TP Locators",
    ])
    for rep in representative_locators:
        md_lines.append(
            f"- {rep['family_id']}: {rep['source_kind']} {rep['source_ref']} ({rep['locator']}, {rep['relationship']})"
        )
    md_lines.extend([
        "",
        "## Grading Rules and Disputed Answers",
        f"- Partial credit rules: {len(grading_rules['partial_credit'])}, method rules: {len(grading_rules['method_rules'])}, conventions: {len(grading_rules['notation_conventions'])}",
        f"- Disputed answers: {', '.join(str(d['canonical_id']) for d in disputed_answers) or 'none'}",
        "",
    ])
    if not is_simplified:
        md_lines.extend([
            "## Protected IDs (details withheld)",
            f"- {', '.join(brief['protected_ids']) or 'none'}",
            "",
        ])
    md_lines.extend([
        "## Deliberate Exclusions",
        f"- Count: {len(deliberate_exclusions)}",
        "",
        "## Requested Outputs",
        "- " + ", ".join(brief["requested_outputs"]),
        "",
        "## Deeper Lookup References",
    ])
    for path_ref in lookups:
        md_lines.append(f"- {path_ref}")
    brief_md = "\n".join(md_lines).rstrip() + "\n"
    brief_json_str = json.dumps(brief, ensure_ascii=False, indent=2) + "\n"

    _assert_no_spoilers(brief_json_str, snippets, "planner-brief.json")
    _assert_no_spoilers(brief_md, snippets, "planner-brief.md")

    if write and root is not None:
        canonical_root = subject_state.resolve_subject_root(root)
        plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
        plan_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_text(plan_dir / "planner-brief.json", brief_json_str)
        subject_state.atomic_write_text(plan_dir / "planner-brief.md", brief_md)

    return brief


def _load_json_if_exists(path: Path) -> Any:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _load_synthesis_dir(root: Path) -> dict[str, dict[str, Any]]:
    synth_dir = root / subject_state.STATE_DIR_NAME / "synthesis"
    loaded: dict[str, dict[str, Any]] = {}
    for key, fname in SYNTHESIS_FILENAMES.items():
        data = _load_json_if_exists(synth_dir / fname)
        if data is None:
            raise FileNotFoundError(f"Missing synthesis product: {(synth_dir / fname).as_posix()}")
        loaded[key] = data
    return loaded


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Evidence synthesis, frequency denominators, and priority ranking (D08, D09).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_syn = sub.add_parser("synthesize", help="Generate all six synthesis products under .exam-prep/synthesis/.")
    p_syn.add_argument("--root", default=None, help="Explicit subject root directory.")
    p_syn.add_argument("--reconciled", default=None, help="Path to reconciled.json.")
    p_syn.add_argument("--course-map", default=None, dest="course_map", help="Path to course-map.json.")
    p_syn.add_argument("--curriculum-priorities", default=None, dest="curriculum_priorities")
    p_syn.add_argument("--profile", default=None, help="Path to student-profile.json.")
    p_syn.add_argument("--family-overrides", default=None, dest="family_overrides")
    p_syn.add_argument("--relationship-overrides", default=None, dest="relationship_overrides")
    p_syn.add_argument("--explicit-bridges", default=None, dest="explicit_bridges")
    p_syn.add_argument("--readability", default=None, help="Path to readability map JSON.")
    p_syn.add_argument("--no-write", action="store_true", help="Do not write synthesis JSON files.")
    p_syn.add_argument("--owner-role", default="parent", dest="owner_role")
    p_syn.add_argument("--json", action="store_true", dest="as_json")

    p_pat = sub.add_parser("patterns", help="Render spoiler-free optional EXAM_PATTERNS.md.")
    p_pat.add_argument("--root", default=None)
    p_pat.add_argument("--write", action="store_true")
    p_pat.add_argument("--no-register", action="store_true")
    p_pat.add_argument("--revision", type=int, default=1)
    p_pat.add_argument("--owner-role", default="parent", dest="owner_role")
    p_pat.add_argument("--json", action="store_true", dest="as_json")

    p_br = sub.add_parser("brief", help="Build compact planner-brief.json and planner-brief.md.")
    p_br.add_argument("--root", default=None)
    p_br.add_argument("--profile", default=None)
    p_br.add_argument("--guidance", default=None, help="Path to exam guidance JSON.")
    p_br.add_argument("--write", action="store_true")
    p_br.add_argument("--owner-role", default="parent", dest="owner_role")
    p_br.add_argument("--json", action="store_true", dest="as_json")

    p_pg = sub.add_parser("prerequisites", help="Build and validate persisted recursive prerequisite graph under .exam-prep/planning/.")
    p_pg.add_argument("--root", default=None)
    p_pg.add_argument("--course-map", default=None, dest="course_map")
    p_pg.add_argument("--profile", default=None)
    p_pg.add_argument("--guidance", default=None, help="Path to exam guidance JSON.")
    p_pg.add_argument("--study-plan", default=None, dest="study_plan")
    p_pg.add_argument("--write", action="store_true")
    p_pg.add_argument("--owner-role", default="parent", dest="owner_role")
    p_pg.add_argument("--json", action="store_true", dest="as_json")

    p_vpg = sub.add_parser("validate-prerequisites", help="Validate persisted or supplied prerequisite-graph.json.")
    p_vpg.add_argument("--root", default=None)
    p_vpg.add_argument("--graph", default=None)
    p_vpg.add_argument("--study-plan", default=None, dest="study_plan")
    p_vpg.add_argument("--json", action="store_true", dest="as_json")

    p_sel = sub.add_parser("selection", help="Build and validate persisted selection-rationale.json under .exam-prep/planning/.")
    p_sel.add_argument("--root", default=None)
    p_sel.add_argument("--study-plan", default=None, dest="study_plan")
    p_sel.add_argument("--skipped", default=None, help="Path to JSON list of skipped repetitive drills.")
    p_sel.add_argument("--write", action="store_true")
    p_sel.add_argument("--require-valid", action="store_true", dest="require_valid")
    p_sel.add_argument("--owner-role", default="parent", dest="owner_role")
    p_sel.add_argument("--json", action="store_true", dest="as_json")

    p_vsel = sub.add_parser("validate-selection", help="Validate persisted or supplied selection-rationale.json.")
    p_vsel.add_argument("--root", default=None)
    p_vsel.add_argument("--rationale", default=None)
    p_vsel.add_argument("--study-plan", default=None, dest="study_plan")
    p_vsel.add_argument("--json", action="store_true", dest="as_json")

    p_plan = sub.add_parser("plan", help="Build budget-free progressive two-section study plan under .exam-prep/planning/.")
    p_plan.add_argument("--root", default=None)
    p_plan.add_argument("--course-map", default=None, dest="course_map")
    p_plan.add_argument("--profile", default=None)
    p_plan.add_argument("--guidance", default=None, help="Path to exam guidance JSON.")
    p_plan.add_argument("--write", action="store_true")
    p_plan.add_argument("--owner-role", default="parent", dest="owner_role")
    p_plan.add_argument("--json", action="store_true", dest="as_json")

    p_tr = sub.add_parser("validate-traceability", help="Validate D14 priority traceability.")
    p_tr.add_argument("--root", default=None)
    p_tr.add_argument("--priorities", default=None)
    p_tr.add_argument("--tasks", default=None)
    p_tr.add_argument("--omissions", default=None)
    p_tr.add_argument("--completed", default=None)
    p_tr.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    try:
        root = subject_state.resolve_subject_root(args.root)
        if args.command == "synthesize":
            rec_path = Path(args.reconciled) if args.reconciled else root / evidence.RECONCILED_REL
            rec = _load_json_if_exists(rec_path)
            cm_path = Path(args.course_map) if args.course_map else root / subject_state.STATE_DIR_NAME / curriculum.COURSE_MAP_FILENAME
            cm = _load_json_if_exists(cm_path)
            cp_path = Path(args.curriculum_priorities) if args.curriculum_priorities else root / subject_state.STATE_DIR_NAME / curriculum.CURRICULUM_PRIORITIES_FILENAME
            cp = _load_json_if_exists(cp_path)
            prof_path = Path(args.profile) if args.profile else root / subject_state.STATE_DIR_NAME / "student-profile.json"
            prof = _load_json_if_exists(prof_path)
            fam_ov = _load_json_if_exists(Path(args.family_overrides)) if args.family_overrides else None
            rel_ov = _load_json_if_exists(Path(args.relationship_overrides)) if args.relationship_overrides else None
            bridges = _load_json_if_exists(Path(args.explicit_bridges)) if args.explicit_bridges else None
            read_map = _load_json_if_exists(Path(args.readability)) if args.readability else None
            products = synthesize_evidence(
                rec,
                root=root,
                course_map=cm,
                curriculum_priorities=cp,
                profile=prof,
                family_overrides=fam_ov,
                relationship_overrides=rel_ov,
                explicit_bridges=bridges,
                readability_by_assessment=read_map,
                write=not args.no_write,
                owner_role=args.owner_role,
            )
            _emit(
                {
                    "ok": True,
                    "root": root.as_posix(),
                    "products": sorted(products.keys()),
                    "family_count": len(products["exercise_patterns"]["families"]),
                },
                as_json=args.as_json,
            )
            return 0

        if args.command == "patterns":
            products = _load_synthesis_dir(root)
            md = render_exam_patterns_md(
                products,
                root=root,
                write=bool(args.write),
                register_artifact=not args.no_register,
                revision=args.revision,
                owner_role=args.owner_role,
            )
            if args.as_json:
                _emit({"ok": True, "root": root.as_posix(), "locator": EXAM_PATTERNS_FILENAME, "chars": len(md)}, as_json=True)
            else:
                print(md, end="")
            return 0

        if args.command == "brief":
            products = _load_synthesis_dir(root)
            prof_path = Path(args.profile) if args.profile else root / subject_state.STATE_DIR_NAME / "student-profile.json"
            prof = _load_json_if_exists(prof_path)
            guidance_obj = _load_json_if_exists(Path(args.guidance)) if args.guidance else None
            plan = _load_json_if_exists(root / subject_state.STATE_DIR_NAME / "planning" / "study-plan.json")
            brief = build_planner_brief(
                products,
                study_plan=plan,
                profile=prof,
                exam_guidance=guidance_obj,
                root=root,
                write=bool(args.write),
                owner_role=args.owner_role,
            )
            _emit({"ok": True, "root": root.as_posix(), **brief}, as_json=args.as_json)
            return 0

        if args.command == "prerequisites":
            products = _load_synthesis_dir(root)
            cm_path = Path(args.course_map) if args.course_map else root / subject_state.STATE_DIR_NAME / curriculum.COURSE_MAP_FILENAME
            cm = _load_json_if_exists(cm_path)
            prof_path = Path(args.profile) if args.profile else root / subject_state.STATE_DIR_NAME / "student-profile.json"
            prof = _load_json_if_exists(prof_path)
            guidance_obj = _load_json_if_exists(Path(args.guidance)) if args.guidance else None
            plan_obj = _load_json_if_exists(Path(args.study_plan)) if args.study_plan else None
            try:
                graph = build_prerequisite_graph(
                    products,
                    course_map=cm,
                    exam_guidance=guidance_obj,
                    profile=prof,
                    study_plan=plan_obj,
                    root=root,
                    write=bool(args.write),
                    owner_role=args.owner_role,
                )
            except PrerequisiteGraphError as exc:
                _emit({"ok": False, "error": str(exc), "violations": exc.violations}, as_json=args.as_json)
                return 1
            _emit({"ok": True, "root": root.as_posix(), **graph}, as_json=args.as_json)
            return 0

        if args.command == "validate-prerequisites":
            graph_path = Path(args.graph) if args.graph else root / PREREQUISITE_GRAPH_REL
            graph_obj = _load_json_if_exists(graph_path)
            if graph_obj is None:
                _emit({"ok": False, "error": f"Missing prerequisite graph: {graph_path.as_posix()}"}, as_json=args.as_json)
                return 2
            plan_path = Path(args.study_plan) if args.study_plan else root / PLANNING_DIR_REL / "study-plan.json"
            plan_obj = _load_json_if_exists(plan_path)
            res = validate_prerequisite_graph(graph_obj, study_plan=plan_obj)
            _emit(res, as_json=args.as_json)
            return 0 if res["ok"] else 1

        if args.command == "selection":
            plan_path = Path(args.study_plan) if args.study_plan else root / PLANNING_DIR_REL / "study-plan.json"
            plan_obj = _load_json_if_exists(plan_path)
            if plan_obj is None:
                _emit({"ok": False, "error": f"Missing study plan: {plan_path.as_posix()}"}, as_json=args.as_json)
                return 2
            if args.skipped:
                skipped_path = Path(args.skipped)
                if not skipped_path.is_file():
                    _emit({"ok": False, "error": f"Missing skipped-drills file: {skipped_path.as_posix()}"}, as_json=args.as_json)
                    return 2
                skipped_obj = json.loads(skipped_path.read_text(encoding="utf-8"))
                if not isinstance(skipped_obj, list):
                    _emit({"ok": False, "error": f"Skipped-drills file must contain a JSON list: {skipped_path.as_posix()}"}, as_json=args.as_json)
                    return 2
            else:
                existing_sel = _load_json_if_exists(root / SELECTION_RATIONALE_REL)
                skipped_obj = existing_sel.get("skipped_drills") if isinstance(existing_sel, dict) else None
            try:
                rationale = build_selection_rationale(
                    plan_obj,
                    skipped_drills=skipped_obj if isinstance(skipped_obj, list) else None,
                    root=root,
                    write=bool(args.write),
                    owner_role=args.owner_role,
                    require_valid=bool(args.require_valid),
                )
            except SelectionRationaleError as exc:
                _emit({"ok": False, "error": str(exc), "violations": exc.violations}, as_json=args.as_json)
                return 1
            _emit({"ok": True, "root": root.as_posix(), **rationale}, as_json=args.as_json)
            return 0

        if args.command == "validate-selection":
            rat_path = Path(args.rationale) if args.rationale else root / SELECTION_RATIONALE_REL
            rat_obj = _load_json_if_exists(rat_path)
            if rat_obj is None:
                _emit({"ok": False, "error": f"Missing selection rationale: {rat_path.as_posix()}"}, as_json=args.as_json)
                return 2
            plan_path = Path(args.study_plan) if args.study_plan else root / PLANNING_DIR_REL / "study-plan.json"
            plan_obj = _load_json_if_exists(plan_path)
            res = validate_selection_rationale(rat_obj, study_plan=plan_obj)
            _emit(res, as_json=args.as_json)
            return 0 if res["ok"] else 1

        if args.command == "plan":
            products = _load_synthesis_dir(root)
            cm_path = Path(args.course_map) if args.course_map else root / subject_state.STATE_DIR_NAME / curriculum.COURSE_MAP_FILENAME
            cm = _load_json_if_exists(cm_path)
            prof_path = Path(args.profile) if args.profile else root / subject_state.STATE_DIR_NAME / "student-profile.json"
            prof = _load_json_if_exists(prof_path)
            guidance_obj = _load_json_if_exists(Path(args.guidance)) if args.guidance else None
            plan = build_study_plan(
                products,
                course_map=cm,
                exam_guidance=guidance_obj,
                profile=prof,
                root=root,
                write=bool(args.write),
                owner_role=args.owner_role,
            )
            _emit({"ok": True, "root": root.as_posix(), **plan}, as_json=args.as_json)
            return 0

        if args.command == "validate-traceability":
            pri_path = Path(args.priorities) if args.priorities else root / SYNTHESIS_DIR_REL / SYNTHESIS_FILENAMES["topic_priorities"]
            tp = json.loads(pri_path.read_text(encoding="utf-8"))
            tasks_data = _load_json_if_exists(Path(args.tasks)) if args.tasks else None
            if isinstance(tasks_data, dict) and isinstance(tasks_data.get("tasks"), list):
                tasks_list = tasks_data["tasks"]
            elif isinstance(tasks_data, list):
                tasks_list = tasks_data
            else:
                tasks_list = []
            omit_data = _load_json_if_exists(Path(args.omissions)) if args.omissions else None
            comp_data = _load_json_if_exists(Path(args.completed)) if args.completed else None
            res = validate_priority_traceability(
                tp,
                tasks=tasks_list,
                omissions=omit_data,
                completed_evidence=comp_data,
            )
            _emit(res, as_json=args.as_json)
            return 0 if res["ok"] else 1
    except (
        OSError,
        ValueError,
        json.JSONDecodeError,
        subject_state.UnsafeRootError,
        subject_state.WriterOwnershipError,
        evidence.ReconciliationBlockedError,
    ) as exc:
        if getattr(args, "as_json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
