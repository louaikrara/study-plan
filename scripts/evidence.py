"""Two-stage evidence validation, cross-batch reconciliation, and deduplication (D06, D07)."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

try:
    from scripts import checkpoints, subject_state
except ImportError:
    import checkpoints
    import subject_state

EVIDENCE_SCHEMA_VERSION = "1.2.0"
RAW_RETURNS_REL = ".exam-prep/evidence/raw"
RECONCILED_REL = ".exam-prep/evidence/reconciled.json"

STAGE1_RECORD_TYPES: tuple[str, ...] = (
    "batch",
    "assessments",
    "exercises",
    "subquestions",
    "grading",
    "answers",
    "relationships",
)

VALID_SPAN_DISPOSITIONS: frozenset[str] = checkpoints.VALID_DISPOSITIONS
NON_QUESTION_DISPOSITIONS: frozenset[str] = checkpoints.NON_QUESTION_DISPOSITIONS
VALID_SCOPE_VALUES: frozenset[str] = frozenset({
    "in_scope",
    "excluded",
    "supporting_technique",
    "unresolved",
})
VALID_EXPOSURE_STATES: frozenset[str] = frozenset({
    "unseen",
    "exposed",
    "attempted",
    "held",
    "unknown",
})
VALID_CONFIDENCE_LABELS: frozenset[str] = frozenset({
    "high",
    "medium",
    "low",
    "unknown",
})
VALID_AUDIT_STATUSES: frozenset[str] = frozenset({
    "verified_correct",
    "instructor_convention",
    "math_error",
    "mathematical_error",
    "logic_error",
    "logical_error",
    "ambiguous_statement",
    "incomplete_correction",
    "unreadable",
    "no_official_solution",
    "generated_unverified",
    "generated_awaiting_verification",
    "unverified",
    "disputed",
})

DOCUMENT_RELATIONSHIP_KINDS: frozenset[str] = frozenset({
    "exact_duplicate",
    "probable_scan_match",
    "continuation_pair",
    "correction_pair",
    "mislabeled_file",
    "same_sitting",
    "alias",
})
QUESTION_SIMILARITY_KINDS: frozenset[str] = frozenset({
    "exact_repetition",
    "modified_repetition",
    "combined_repetition",
    "chapter_only_similarity",
    "question_similarity",
})

ACTION_VERB_MODALITIES: dict[str, str] = {
    "draw": "draw",
    "sketch": "draw",
    "plot": "draw",
    "diagram": "draw",
    "illustrate": "draw",
    "dessiner": "draw",
    "code": "code",
    "implement": "code",
    "write": "code",
    "program": "code",
    "build": "code",
    "encode": "code",
    "test": "code",
    "debug": "code",
    "implémenter": "code",
    "écrire": "code",
    "trace": "trace",
    "simulate": "trace",
    "walk": "trace",
    "step": "trace",
    "execute": "trace",
    "follow": "trace",
    "tracer": "trace",
    "prove": "prove",
    "show": "prove",
    "demonstrate": "prove",
    "justify": "prove",
    "verify": "prove",
    "derive": "prove",
    "deduce": "prove",
    "prouver": "prove",
    "démontrer": "prove",
    "vérifier": "prove",
    "sort": "apply",
    "compute": "compute",
    "calculate": "compute",
    "evaluate": "compute",
    "solve": "compute",
    "diagonalize": "compute",
    "reduce": "compute",
    "factor": "compute",
    "invert": "compute",
    "find": "compute",
    "determine": "compute",
    "convert": "transform",
    "transform": "transform",
    "rewrite": "transform",
    "translate": "transform",
    "design": "design",
    "construct": "design",
    "formulate": "design",
    "model": "design",
    "compare": "analyze",
    "analyze": "analyze",
    "analyse": "analyze",
    "diagnose": "analyze",
    "identify": "analyze",
    "classify": "analyze",
    "explain": "explain",
    "state": "explain",
    "define": "explain",
    "describe": "explain",
    "calculer": "compute",
    "résoudre": "compute",
    "diagonaliser": "compute",
    "trier": "apply",
    "construire": "design",
    "convertir": "transform",
    "comparer": "analyze",
    "analyser": "analyze",
    "expliquer": "explain",
}
_MODALITY_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÿ0-9']+")


def canonical_action_modality(action: str) -> str:
    """Map synonymous action verbs to a shared modality while keeping distinct skills separate."""
    raw = str(action or "").strip()
    if not raw:
        return "general"
    for tok in _MODALITY_TOKEN_RE.findall(raw.replace("_", " ")):
        mod = ACTION_VERB_MODALITIES.get(tok.casefold())
        if mod:
            return mod
    return _slug_id(raw)


class EvidenceValidationError(ValueError):
    """Raised when Stage 1 validation fails fatally."""

    def __init__(self, repairs: list[dict[str, Any]]) -> None:
        self.repairs = list(repairs)
        super().__init__("; ".join(r.get("message", "") for r in self.repairs))


class AliasCycleError(ValueError):
    """Raised when an alias map contains a cycle or references a missing canonical ID."""


class ReconciliationBlockedError(RuntimeError):
    """Raised when Stage 2 planning prerequisites are incomplete."""

    def __init__(self, blockers: list[dict[str, Any]]) -> None:
        self.blockers = list(blockers)
        super().__init__("; ".join(b.get("message", "") for b in self.blockers))


def _repair(
    record_type: str,
    record_id: str,
    field: str,
    code: str,
    message: str,
    action: str,
) -> dict[str, Any]:
    return {
        "record_type": record_type,
        "record_id": record_id,
        "field": field,
        "code": code,
        "message": message,
        "action": action,
    }


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_unknown_marker(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip().casefold() == "unknown":
        return True
    if isinstance(value, dict) and value.get("unknown") is True:
        return True
    return False


def _source_total_pages(
    source: str,
    assigned_sources: dict[str, Any] | None,
) -> int | None:
    if not assigned_sources or source not in assigned_sources:
        return None
    meta = assigned_sources[source]
    if _is_int(meta) and meta >= 1:
        return int(meta)
    if isinstance(meta, dict):
        pages = meta.get("pages")
        if _is_int(pages) and pages >= 1:
            return int(pages)
    return None


def _validate_span_or_locator(
    value: Any,
    *,
    record_type: str,
    record_id: str,
    field: str,
    assigned_sources: dict[str, Any] | None,
    require_disposition: bool = False,
) -> list[dict[str, Any]]:
    repairs: list[dict[str, Any]] = []
    if isinstance(value, str):
        if not value.strip():
            repairs.append(
                _repair(
                    record_type,
                    record_id,
                    field,
                    "missing_field",
                    f"{record_id}.{field} must be a non-empty locator string or object",
                    f"Supply a valid source locator for {record_id}.{field}.",
                )
            )
        return repairs
    if not isinstance(value, dict):
        repairs.append(
            _repair(
                record_type,
                record_id,
                field,
                "type_mismatch",
                f"{record_id}.{field} must be a locator string or object",
                f"Replace {record_id}.{field} with a valid locator string or dict.",
            )
        )
        return repairs

    src = value.get("source") or value.get("source_id") or value.get("locator")
    if not _is_nonempty_str(src):
        repairs.append(
            _repair(
                record_type,
                record_id,
                f"{field}.source",
                "missing_field",
                f"{record_id}.{field} missing source locator",
                f"Add source/locator to {record_id}.{field}.",
            )
        )
        src_str = ""
    else:
        src_str = str(src).strip()

    if "pages" in value and value["pages"] is not None:
        pages = value["pages"]
        if not isinstance(pages, list) or len(pages) != 2 or not all(_is_int(p) for p in pages):
            repairs.append(
                _repair(
                    record_type,
                    record_id,
                    f"{field}.pages",
                    "invalid_page_span",
                    f"{record_id}.{field}.pages must be a [start, end] integer pair (got {pages!r})",
                    f"Fix {record_id}.{field}.pages to a valid 1-based [start, end] integer pair.",
                )
            )
        else:
            lo, hi = pages
            if lo < 1 or hi < lo:
                repairs.append(
                    _repair(
                        record_type,
                        record_id,
                        f"{field}.pages",
                        "invalid_page_span",
                        f"{record_id}.{field}.pages out of order or < 1: [{lo}, {hi}]",
                        f"Fix {record_id}.{field}.pages so 1 <= start <= end.",
                    )
                )
            elif src_str:
                total = _source_total_pages(src_str, assigned_sources)
                if total is not None and hi > total:
                    repairs.append(
                        _repair(
                            record_type,
                            record_id,
                            f"{field}.pages",
                            "invalid_page_span",
                            f"{record_id}.{field}.pages [{lo}, {hi}] exceeds {src_str} page count ({total})",
                            f"Clamp or verify {record_id}.{field}.pages within 1..{total}.",
                        )
                    )

    if require_disposition or ("disposition" in value and value["disposition"] is not None):
        disp = str(value.get("disposition") or "").strip().casefold()
        if disp not in VALID_SPAN_DISPOSITIONS:
            repairs.append(
                _repair(
                    record_type,
                    record_id,
                    f"{field}.disposition",
                    "invalid_disposition",
                    f"{record_id}.{field}.disposition {value.get('disposition')!r} is invalid",
                    f"Set disposition to one of {sorted(VALID_SPAN_DISPOSITIONS)}.",
                )
            )
    return repairs


def _validate_optional_mark(
    value: Any,
    *,
    record_type: str,
    record_id: str,
    field: str,
) -> tuple[float | int | None, list[dict[str, Any]]]:
    if value is None:
        return (None, [])
    if isinstance(value, dict) and value.get("unknown") is True:
        return (None, [])
    if _is_number(value):
        if value < 0:
            return (
                None,
                [
                    _repair(
                        record_type,
                        record_id,
                        field,
                        "invalid_value",
                        f"{record_id}.{field} must be >= 0 (got {value!r})",
                        f"Provide a nonnegative number or null for {record_id}.{field}.",
                    )
                ],
            )
        return (value, [])
    return (
        None,
        [
            _repair(
                record_type,
                record_id,
                field,
                "type_mismatch",
                f"{record_id}.{field} must be a number or null (got {type(value).__name__})",
                f"Replace {record_id}.{field} with a numeric mark value or null (never stringify unknown marks as 0).",
            )
        ],
    )


def _validate_confidence(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip().casefold() in VALID_CONFIDENCE_LABELS:
        return True
    if _is_number(value) and 0.0 <= float(value) <= 1.0:
        return True
    return False


def _validate_batch_record(
    batch: Any,
    *,
    expected_source_versions: dict[str, str] | None,
    assigned_sources: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    repairs: list[dict[str, Any]] = []
    if not isinstance(batch, dict):
        return (
            None,
            [
                _repair(
                    "batch",
                    "batch",
                    "batch",
                    "missing_field",
                    "batch record must be an object",
                    "Provide a valid batch metadata object.",
                )
            ],
        )

    batch_id = batch.get("batch_id")
    attempt_id = batch.get("attempt_id")
    rec_label = str(batch_id) if _is_nonempty_str(batch_id) else "batch"

    if not _is_nonempty_str(batch_id):
        repairs.append(
            _repair("batch", rec_label, "batch_id", "missing_local_id", "batch.batch_id is required", "Set batch.batch_id.")
        )
    if not _is_nonempty_str(attempt_id):
        repairs.append(
            _repair("batch", rec_label, "attempt_id", "missing_local_id", "batch.attempt_id is required", "Set batch.attempt_id.")
        )

    src_vers = batch.get("source_versions")
    if not isinstance(src_vers, dict) or not src_vers:
        repairs.append(
            _repair(
                "batch",
                rec_label,
                "source_versions",
                "missing_field",
                "batch.source_versions must be a non-empty object",
                "Include source_versions mapping each assigned source to its version/fingerprint.",
            )
        )
    elif expected_source_versions is not None:
        for src, ver in src_vers.items():
            if src in expected_source_versions and str(ver) != str(expected_source_versions[src]):
                repairs.append(
                    _repair(
                        "batch",
                        rec_label,
                        f"source_versions.{src}",
                        "source_version_mismatch",
                        f"batch.source_versions[{src!r}]={ver!r} != expected {expected_source_versions[src]!r}",
                        f"Re-read or verify {src} against expected version {expected_source_versions[src]!r}.",
                    )
                )

    for span_field, req_disp in (("assigned_spans", False), ("completed_spans", True)):
        spans = batch.get(span_field)
        if not isinstance(spans, list):
            repairs.append(
                _repair(
                    "batch",
                    rec_label,
                    span_field,
                    "type_mismatch",
                    f"batch.{span_field} must be a list",
                    f"Provide a list for batch.{span_field}.",
                )
            )
        else:
            for idx, sp in enumerate(spans):
                repairs.extend(
                    _validate_span_or_locator(
                        sp,
                        record_type="batch",
                        record_id=f"{rec_label}.{span_field}[{idx}]",
                        field=span_field,
                        assigned_sources=assigned_sources,
                        require_disposition=req_disp,
                    )
                )

    for list_field in ("gaps", "duplicates", "uncertainty"):
        val = batch.get(list_field)
        if not isinstance(val, list):
            repairs.append(
                _repair(
                    "batch",
                    rec_label,
                    list_field,
                    "type_mismatch",
                    f"batch.{list_field} must be a list",
                    f"Provide a list (possibly empty) for batch.{list_field}.",
                )
            )

    elapsed = batch.get("elapsed_seconds")
    if not _is_unknown_marker(elapsed) and (not _is_number(elapsed) or float(elapsed) < 0):
        repairs.append(
            _repair(
                "batch",
                rec_label,
                "elapsed_seconds",
                "type_mismatch",
                f"batch.elapsed_seconds must be a nonnegative number or unknown (got {elapsed!r})",
                "Provide numeric elapsed_seconds >= 0 or null with reason.",
            )
        )

    ret_loc = batch.get("return_location")
    if not _is_nonempty_str(ret_loc) and not _is_unknown_marker(ret_loc):
        repairs.append(
            _repair(
                "batch",
                rec_label,
                "return_location",
                "missing_field",
                "batch.return_location is required",
                "Provide return_location string or explicit unknown marker.",
            )
        )

    if repairs:
        return (None, repairs)
    return (copy.deepcopy(batch), [])


def validate_stage1_return(
    payload: dict[str, Any],
    *,
    assigned_sources: dict[str, Any] | None = None,
    expected_source_versions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate a Stage 1 worker return without requiring course_map or other batches."""
    if not isinstance(payload, dict):
        return {
            "schema_version": EVIDENCE_SCHEMA_VERSION,
            "stage": 1,
            "batch_id": None,
            "attempt_id": None,
            "status": "rejected",
            "valid": False,
            "accepted": {k: ([] if k != "batch" else None) for k in STAGE1_RECORD_TYPES} | {"chunks": []},
            "repairs": [
                _repair("batch", "payload", "payload", "type_mismatch", "Stage 1 payload must be a JSON object", "Submit a JSON object.")
            ],
            "mark_conflicts": [],
            "unknown_marks": [],
            "preserved_chunk_ids": [],
            "rejected_chunk_ids": [],
            "provisional": True,
        }

    repairs: list[dict[str, Any]] = []
    schema_ver = payload.get("schema_version")
    if not _is_nonempty_str(schema_ver):
        repairs.append(
            _repair("batch", "payload", "schema_version", "missing_field", "schema_version is required", "Set schema_version to '1.2.0'.")
        )

    accepted_batch, batch_repairs = _validate_batch_record(
        payload.get("batch"),
        expected_source_versions=expected_source_versions,
        assigned_sources=assigned_sources,
    )
    repairs.extend(batch_repairs)

    raw_batch = payload.get("batch") if isinstance(payload.get("batch"), dict) else {}
    batch_id = raw_batch.get("batch_id") if _is_nonempty_str(raw_batch.get("batch_id")) else None
    attempt_id = raw_batch.get("attempt_id") if _is_nonempty_str(raw_batch.get("attempt_id")) else None
    effective_versions = expected_source_versions
    if effective_versions is None and isinstance(raw_batch.get("source_versions"), dict):
        effective_versions = {str(k): str(v) for k, v in raw_batch["source_versions"].items()}
    assigned_spans = raw_batch.get("assigned_spans") if isinstance(raw_batch.get("assigned_spans"), list) else None

    def _get_list(key: str) -> list[Any]:
        val = payload.get(key)
        if val is None:
            return []
        if not isinstance(val, list):
            repairs.append(
                _repair(key, key, key, "type_mismatch", f"{key} must be a list", f"Provide a list for {key}.")
            )
            return []
        return val

    raw_assessments = _get_list("assessments")
    raw_exercises = _get_list("exercises")
    raw_subquestions = _get_list("subquestions")
    raw_grading = _get_list("grading")
    raw_answers = _get_list("answers")
    raw_relationships = _get_list("relationships")
    raw_chunks = _get_list("chunks")

    accepted_assessments: list[dict[str, Any]] = []
    accepted_exercises: list[dict[str, Any]] = []
    accepted_subquestions: list[dict[str, Any]] = []
    accepted_grading: list[dict[str, Any]] = []
    accepted_answers: list[dict[str, Any]] = []
    accepted_relationships: list[dict[str, Any]] = []
    accepted_chunks: list[dict[str, Any]] = []
    preserved_chunk_ids: list[str] = []
    rejected_chunk_ids: list[str] = []
    mark_conflicts: list[dict[str, Any]] = []
    unknown_marks: list[dict[str, Any]] = []

    assessment_ids: set[str] = set()
    exercise_ids: set[str] = set()
    subquestion_ids: set[str] = set()

    # Pass 1: assessments
    for idx, item in enumerate(raw_assessments):
        rec_id = f"assessments[{idx}]"
        if not isinstance(item, dict):
            repairs.append(_repair("assessment", rec_id, rec_id, "type_mismatch", f"{rec_id} must be an object", "Supply an assessment dict."))
            continue
        item_repairs: list[dict[str, Any]] = []
        aid = item.get("assessment_id")
        if not _is_nonempty_str(aid):
            item_repairs.append(_repair("assessment", rec_id, "assessment_id", "missing_local_id", f"{rec_id}.assessment_id is required", "Add a batch-local assessment_id."))
        else:
            rec_id = aid.strip()
            if rec_id in assessment_ids:
                item_repairs.append(_repair("assessment", rec_id, "assessment_id", "duplicate_local_id", f"Duplicate assessment_id: {rec_id}", "Make assessment_id unique within the batch."))

        year = item.get("year")
        if not _is_unknown_marker(year) and not _is_int(year):
            item_repairs.append(_repair("assessment", rec_id, "year", "type_mismatch", f"{rec_id}.year must be an integer or unknown", "Set year to an integer or null."))

        dur = item.get("duration_minutes", item.get("duration"))
        if not _is_unknown_marker(dur) and (not _is_number(dur) or float(dur) <= 0):
            item_repairs.append(_repair("assessment", rec_id, "duration_minutes", "type_mismatch", f"{rec_id}.duration_minutes must be > 0 or unknown", "Set duration_minutes to a positive number or null."))

        total_marks, m_repairs = _validate_optional_mark(item.get("total_marks"), record_type="assessment", record_id=rec_id, field="total_marks")
        item_repairs.extend(m_repairs)

        for src_list_field in ("statement_sources", "correction_sources"):
            s_list = item.get(src_list_field)
            if s_list is None:
                continue
            if not isinstance(s_list, list) or not all(_is_nonempty_str(s) for s in s_list):
                item_repairs.append(_repair("assessment", rec_id, src_list_field, "type_mismatch", f"{rec_id}.{src_list_field} must be a list of strings", f"Fix {rec_id}.{src_list_field}."))

        if item_repairs:
            repairs.extend(item_repairs)
            continue
        clean = copy.deepcopy(item)
        clean["assessment_id"] = rec_id
        clean["total_marks"] = total_marks
        if total_marks is None:
            unknown_marks.append({"record_type": "assessment", "record_id": rec_id, "field": "total_marks"})
        assessment_ids.add(rec_id)
        accepted_assessments.append(clean)

    # First collect valid exercise IDs candidates for parent_id forward refs
    raw_ex_id_set = {
        item["exercise_id"].strip()
        for item in raw_exercises
        if isinstance(item, dict) and _is_nonempty_str(item.get("exercise_id"))
    }
    raw_sq_id_set = {
        item["subquestion_id"].strip()
        for item in raw_subquestions
        if isinstance(item, dict) and _is_nonempty_str(item.get("subquestion_id"))
    }

    # Pass 2: exercises
    for idx, item in enumerate(raw_exercises):
        rec_id = f"exercises[{idx}]"
        if not isinstance(item, dict):
            repairs.append(_repair("exercise", rec_id, rec_id, "type_mismatch", f"{rec_id} must be an object", "Supply an exercise dict."))
            continue
        item_repairs = []
        eid = item.get("exercise_id")
        if not _is_nonempty_str(eid):
            item_repairs.append(_repair("exercise", rec_id, "exercise_id", "missing_local_id", f"{rec_id}.exercise_id is required", "Add a batch-local exercise_id."))
        else:
            rec_id = eid.strip()
            if rec_id in exercise_ids:
                item_repairs.append(_repair("exercise", rec_id, "exercise_id", "duplicate_local_id", f"Duplicate exercise_id: {rec_id}", "Make exercise_id unique within the batch."))

        aid = item.get("assessment_id")
        if not _is_nonempty_str(aid):
            item_repairs.append(_repair("exercise", rec_id, "assessment_id", "missing_local_id", f"{rec_id}.assessment_id is required", "Link exercise to a local assessment_id."))
        elif aid.strip() not in assessment_ids:
            item_repairs.append(_repair("exercise", rec_id, "assessment_id", "unknown_local_ref", f"{rec_id}.assessment_id {aid!r} not found in batch assessments", f"Fix {rec_id}.assessment_id or include assessment {aid!r}."))

        parent_id = item.get("parent_id")
        if parent_id is not None:
            if not _is_nonempty_str(parent_id):
                item_repairs.append(_repair("exercise", rec_id, "parent_id", "type_mismatch", f"{rec_id}.parent_id must be a string or null", "Set parent_id to an existing exercise_id or null."))
            elif parent_id.strip() not in raw_ex_id_set:
                item_repairs.append(_repair("exercise", rec_id, "parent_id", "unknown_local_ref", f"{rec_id}.parent_id {parent_id!r} not found in batch exercises", "Fix parent_id reference."))

        if "source_locator" in item:
            item_repairs.extend(
                _validate_span_or_locator(
                    item.get("source_locator"),
                    record_type="exercise",
                    record_id=rec_id,
                    field="source_locator",
                    assigned_sources=assigned_sources,
                )
            )
        else:
            item_repairs.append(_repair("exercise", rec_id, "source_locator", "missing_field", f"{rec_id}.source_locator is required", "Add source_locator."))

        printed_marks, pm_repairs = _validate_optional_mark(item.get("printed_marks"), record_type="exercise", record_id=rec_id, field="printed_marks")
        correction_marks, cm_repairs = _validate_optional_mark(item.get("correction_marks"), record_type="exercise", record_id=rec_id, field="correction_marks")
        item_repairs.extend(pm_repairs)
        item_repairs.extend(cm_repairs)

        subparts = item.get("subparts")
        if subparts is None:
            subparts = []
        elif not isinstance(subparts, list) or not all(_is_nonempty_str(sp) for sp in subparts):
            item_repairs.append(_repair("exercise", rec_id, "subparts", "type_mismatch", f"{rec_id}.subparts must be a list of subquestion IDs", "Provide a list of local subquestion_id strings."))
        else:
            for sp_id in subparts:
                if sp_id.strip() not in raw_sq_id_set:
                    item_repairs.append(_repair("exercise", rec_id, "subparts", "unknown_local_ref", f"{rec_id}.subparts references unknown local subquestion_id {sp_id!r}", f"Include subquestion {sp_id!r} or remove it from {rec_id}.subparts."))

        if item_repairs:
            repairs.extend(item_repairs)
            continue

        clean = copy.deepcopy(item)
        clean["exercise_id"] = rec_id
        clean["printed_marks"] = printed_marks
        clean["correction_marks"] = correction_marks
        clean["subparts"] = [sp.strip() for sp in subparts]
        if printed_marks is None and correction_marks is None:
            unknown_marks.append({"record_type": "exercise", "record_id": rec_id, "field": "printed_marks"})
        if printed_marks is not None and correction_marks is not None and float(printed_marks) != float(correction_marks):
            clean["mark_conflict"] = True
            mark_conflicts.append({
                "record_type": "exercise",
                "target_id": rec_id,
                "statement_marks": printed_marks,
                "correction_marks": correction_marks,
                "status": "conflict",
            })
        exercise_ids.add(rec_id)
        accepted_exercises.append(clean)

    # Pass 3: subquestions
    for idx, item in enumerate(raw_subquestions):
        rec_id = f"subquestions[{idx}]"
        if not isinstance(item, dict):
            repairs.append(_repair("subquestion", rec_id, rec_id, "type_mismatch", f"{rec_id} must be an object", "Supply a subquestion dict."))
            continue
        item_repairs = []
        sqid = item.get("subquestion_id")
        if not _is_nonempty_str(sqid):
            item_repairs.append(_repair("subquestion", rec_id, "subquestion_id", "missing_local_id", f"{rec_id}.subquestion_id is required", "Add a batch-local subquestion_id."))
        else:
            rec_id = sqid.strip()
            if rec_id in subquestion_ids:
                item_repairs.append(_repair("subquestion", rec_id, "subquestion_id", "duplicate_local_id", f"Duplicate subquestion_id: {rec_id}", "Make subquestion_id unique within the batch."))

        eid = item.get("exercise_id")
        if not _is_nonempty_str(eid):
            item_repairs.append(_repair("subquestion", rec_id, "exercise_id", "missing_local_id", f"{rec_id}.exercise_id is required", "Link subquestion to a local exercise_id."))
        elif eid.strip() not in exercise_ids:
            item_repairs.append(_repair("subquestion", rec_id, "exercise_id", "unknown_local_ref", f"{rec_id}.exercise_id {eid!r} not found in accepted batch exercises", f"Fix {rec_id}.exercise_id or repair exercise {eid!r}."))

        loc_val = item.get("source_locator", item.get("source"))
        if loc_val is None:
            item_repairs.append(_repair("subquestion", rec_id, "source_locator", "missing_field", f"{rec_id}.source_locator is required", "Add source_locator."))
        else:
            item_repairs.extend(
                _validate_span_or_locator(
                    loc_val,
                    record_type="subquestion",
                    record_id=rec_id,
                    field="source_locator",
                    assigned_sources=assigned_sources,
                )
            )

        constraints = item.get("constraints")
        if constraints is not None and not isinstance(constraints, list):
            item_repairs.append(_repair("subquestion", rec_id, "constraints", "type_mismatch", f"{rec_id}.constraints must be a list", "Provide a list of constraints."))

        scope = item.get("provisional_scope")
        if scope is not None:
            if not isinstance(scope, str) or scope.strip().casefold() not in VALID_SCOPE_VALUES:
                item_repairs.append(_repair("subquestion", rec_id, "provisional_scope", "invalid_value", f"{rec_id}.provisional_scope {scope!r} is invalid", f"Use one of {sorted(VALID_SCOPE_VALUES)}."))

        if "confidence" in item and not _validate_confidence(item.get("confidence")):
            item_repairs.append(_repair("subquestion", rec_id, "confidence", "type_mismatch", f"{rec_id}.confidence {item.get('confidence')!r} is invalid", "Use high/medium/low/unknown or float in [0, 1]."))

        sq_marks, sqm_repairs = _validate_optional_mark(item.get("printed_marks"), record_type="subquestion", record_id=rec_id, field="printed_marks")
        sq_corr_marks, sqcm_repairs = _validate_optional_mark(item.get("correction_marks"), record_type="subquestion", record_id=rec_id, field="correction_marks")
        item_repairs.extend(sqm_repairs)
        item_repairs.extend(sqcm_repairs)

        if item_repairs:
            repairs.extend(item_repairs)
            continue

        clean = copy.deepcopy(item)
        clean["subquestion_id"] = rec_id
        clean["exercise_id"] = eid.strip()
        if "printed_marks" in item:
            clean["printed_marks"] = sq_marks
        if "correction_marks" in item:
            clean["correction_marks"] = sq_corr_marks
        if "provisional_scope" in item and isinstance(scope, str):
            clean["provisional_scope"] = scope.strip().casefold()
        clean.setdefault("granularity", "question_level" if clean.get("subpart") is None else "subpart")
        if sq_marks is not None and sq_corr_marks is not None and float(sq_marks) != float(sq_corr_marks):
            clean["mark_conflict"] = True
            mark_conflicts.append({
                "record_type": "subquestion",
                "target_id": rec_id,
                "statement_marks": sq_marks,
                "correction_marks": sq_corr_marks,
                "status": "conflict",
            })
        subquestion_ids.add(rec_id)
        accepted_subquestions.append(clean)

    # Undivided exercises (no printed subdivisions and no accepted subquestion rows)
    # receive a single question-level record without fabricating subpart labels or weights.
    exercises_with_sqs = {sq["exercise_id"] for sq in accepted_subquestions}
    for ex in accepted_exercises:
        ex_id = ex["exercise_id"]
        if not ex.get("subparts") and ex_id not in exercises_with_sqs:
            gen_id = f"{ex_id}__Q"
            suffix = 2
            while gen_id in subquestion_ids:
                gen_id = f"{ex_id}__Q{suffix}"
                suffix += 1
            q_rec: dict[str, Any] = {
                "subquestion_id": gen_id,
                "exercise_id": ex_id,
                "source_locator": copy.deepcopy(ex.get("source_locator")),
                "subpart": None,
                "granularity": "question_level",
                "auto_emitted_question_level": True,
                "topic_ids": copy.deepcopy(ex.get("topic_ids") or []),
                "prompt": ex.get("prompt") or ex.get("description") or "",
                "action": ex.get("action") or "",
                "technique": ex.get("technique") or "",
                "constraints": copy.deepcopy(ex.get("constraints")) if isinstance(ex.get("constraints"), list) else [],
                "printed_marks": ex.get("printed_marks"),
                "correction_marks": ex.get("correction_marks"),
                "provisional_scope": str(ex.get("provisional_scope") or "unresolved").strip().casefold()
                if ex.get("provisional_scope") is not None
                else "unresolved",
                "scope_reason": ex.get("scope_reason") or "inherited from undivided exercise",
                "confidence": ex.get("confidence", "unknown"),
            }
            if ex.get("mark_conflict"):
                q_rec["mark_conflict"] = True
            subquestion_ids.add(gen_id)
            accepted_subquestions.append(q_rec)

    all_local_ids = assessment_ids | exercise_ids | subquestion_ids

    # Pass 4: grading
    grading_ids: set[str] = set()
    for idx, item in enumerate(raw_grading):
        rec_id = f"grading[{idx}]"
        if not isinstance(item, dict):
            repairs.append(_repair("grading", rec_id, rec_id, "type_mismatch", f"{rec_id} must be an object", "Supply a grading dict."))
            continue
        item_repairs = []
        gid = item.get("grading_id")
        if not _is_nonempty_str(gid):
            item_repairs.append(_repair("grading", rec_id, "grading_id", "missing_local_id", f"{rec_id}.grading_id is required", "Add a batch-local grading_id."))
        else:
            rec_id = gid.strip()
            if rec_id in grading_ids:
                item_repairs.append(_repair("grading", rec_id, "grading_id", "duplicate_local_id", f"Duplicate grading_id: {rec_id}", "Make grading_id unique."))

        tid = item.get("target_id")
        if not _is_nonempty_str(tid):
            item_repairs.append(_repair("grading", rec_id, "target_id", "missing_local_id", f"{rec_id}.target_id is required", "Link grading record to a local ID."))
        elif tid.strip() not in all_local_ids:
            item_repairs.append(_repair("grading", rec_id, "target_id", "unknown_local_ref", f"{rec_id}.target_id {tid!r} not found locally", f"Fix {rec_id}.target_id."))

        pm, pm_repairs = _validate_optional_mark(item.get("printed_marks"), record_type="grading", record_id=rec_id, field="printed_marks")
        rm, rm_repairs = _validate_optional_mark(item.get("rubric_marks"), record_type="grading", record_id=rec_id, field="rubric_marks")
        cm, cm_repairs = _validate_optional_mark(item.get("correction_marks"), record_type="grading", record_id=rec_id, field="correction_marks")
        item_repairs.extend(pm_repairs)
        item_repairs.extend(rm_repairs)
        item_repairs.extend(cm_repairs)

        ev_locs = item.get("evidence_locations")
        if ev_locs is not None:
            if not isinstance(ev_locs, list):
                item_repairs.append(_repair("grading", rec_id, "evidence_locations", "type_mismatch", f"{rec_id}.evidence_locations must be a list", "Provide a list of locators."))
            else:
                for lidx, loc in enumerate(ev_locs):
                    item_repairs.extend(
                        _validate_span_or_locator(
                            loc,
                            record_type="grading",
                            record_id=rec_id,
                            field=f"evidence_locations[{lidx}]",
                            assigned_sources=assigned_sources,
                        )
                    )

        if item_repairs:
            repairs.extend(item_repairs)
            continue

        clean = copy.deepcopy(item)
        clean["grading_id"] = rec_id
        clean["printed_marks"] = pm
        clean["rubric_marks"] = rm
        if "correction_marks" in item:
            clean["correction_marks"] = cm
        if pm is None and rm is None and cm is None:
            unknown_marks.append({"record_type": "grading", "record_id": rec_id, "field": "printed_marks"})
        if pm is not None and cm is not None and float(pm) != float(cm):
            clean["mark_conflict"] = True
            mark_conflicts.append({
                "record_type": "grading",
                "target_id": tid.strip(),
                "statement_marks": pm,
                "correction_marks": cm,
                "status": "conflict",
            })
        elif pm is not None and rm is not None and float(pm) != float(rm):
            clean["mark_conflict"] = True
            mark_conflicts.append({
                "record_type": "grading",
                "target_id": tid.strip(),
                "statement_marks": pm,
                "correction_marks": rm,
                "status": "conflict",
            })
        grading_ids.add(rec_id)
        accepted_grading.append(clean)

    # Pass 5: answers
    answer_ids: set[str] = set()
    for idx, item in enumerate(raw_answers):
        rec_id = f"answers[{idx}]"
        if not isinstance(item, dict):
            repairs.append(_repair("answer", rec_id, rec_id, "type_mismatch", f"{rec_id} must be an object", "Supply an answer dict."))
            continue
        item_repairs = []
        ans_id = item.get("answer_id")
        if not _is_nonempty_str(ans_id):
            item_repairs.append(_repair("answer", rec_id, "answer_id", "missing_local_id", f"{rec_id}.answer_id is required", "Add a batch-local answer_id."))
        else:
            rec_id = ans_id.strip()
            if rec_id in answer_ids:
                item_repairs.append(_repair("answer", rec_id, "answer_id", "duplicate_local_id", f"Duplicate answer_id: {rec_id}", "Make answer_id unique."))

        tid = item.get("target_id")
        if not _is_nonempty_str(tid):
            item_repairs.append(_repair("answer", rec_id, "target_id", "missing_local_id", f"{rec_id}.target_id is required", "Link answer record to a local exercise/subquestion ID."))
        elif tid.strip() not in (exercise_ids | subquestion_ids):
            item_repairs.append(_repair("answer", rec_id, "target_id", "unknown_local_ref", f"{rec_id}.target_id {tid!r} not found locally", f"Fix {rec_id}.target_id."))

        if "official_present" in item and not isinstance(item.get("official_present"), bool):
            item_repairs.append(_repair("answer", rec_id, "official_present", "type_mismatch", f"{rec_id}.official_present must be a boolean", "Set official_present to true or false."))

        if item.get("official_locator") is not None:
            item_repairs.extend(
                _validate_span_or_locator(
                    item.get("official_locator"),
                    record_type="answer",
                    record_id=rec_id,
                    field="official_locator",
                    assigned_sources=assigned_sources,
                )
            )

        if "confidence" in item and not _validate_confidence(item.get("confidence")):
            item_repairs.append(_repair("answer", rec_id, "confidence", "type_mismatch", f"{rec_id}.confidence {item.get('confidence')!r} is invalid", "Use high/medium/low/unknown or float in [0, 1]."))

        if item_repairs:
            repairs.extend(item_repairs)
            continue
        clean = copy.deepcopy(item)
        clean["answer_id"] = rec_id
        answer_ids.add(rec_id)
        accepted_answers.append(clean)

    # Pass 6: relationships
    rel_ids: set[str] = set()
    for idx, item in enumerate(raw_relationships):
        rec_id = f"relationships[{idx}]"
        if not isinstance(item, dict):
            repairs.append(_repair("relationship", rec_id, rec_id, "type_mismatch", f"{rec_id} must be an object", "Supply a relationship dict."))
            continue
        item_repairs = []
        rid = item.get("relationship_id")
        if not _is_nonempty_str(rid):
            item_repairs.append(_repair("relationship", rec_id, "relationship_id", "missing_local_id", f"{rec_id}.relationship_id is required", "Add a batch-local relationship_id."))
        else:
            rec_id = rid.strip()
            if rec_id in rel_ids:
                item_repairs.append(_repair("relationship", rec_id, "relationship_id", "duplicate_local_id", f"Duplicate relationship_id: {rec_id}", "Make relationship_id unique."))

        kind = item.get("kind")
        if not _is_nonempty_str(kind):
            item_repairs.append(_repair("relationship", rec_id, "kind", "missing_field", f"{rec_id}.kind is required", "Specify relationship kind."))

        from_id = item.get("from_id")
        to_id = item.get("to_id")
        if not _is_nonempty_str(from_id):
            item_repairs.append(_repair("relationship", rec_id, "from_id", "missing_field", f"{rec_id}.from_id is required", "Specify from_id."))
        if not _is_nonempty_str(to_id):
            item_repairs.append(_repair("relationship", rec_id, "to_id", "missing_field", f"{rec_id}.to_id is required", "Specify to_id."))

        is_external = (
            item.get("external") is True
            or str(item.get("target_scope") or "").strip().casefold() == "external"
            or item.get("unresolved_ref") is True
        )
        if not is_external:
            if _is_nonempty_str(from_id) and from_id.strip() not in all_local_ids:
                item_repairs.append(_repair("relationship", rec_id, "from_id", "unknown_local_ref", f"{rec_id}.from_id {from_id!r} not found locally", "Mark target_scope='external' for cross-batch candidates or fix from_id."))
            if _is_nonempty_str(to_id) and to_id.strip() not in all_local_ids:
                item_repairs.append(_repair("relationship", rec_id, "to_id", "unknown_local_ref", f"{rec_id}.to_id {to_id!r} not found locally", "Mark target_scope='external' for cross-batch candidates or fix to_id."))

        if item_repairs:
            repairs.extend(item_repairs)
            continue
        clean = copy.deepcopy(item)
        clean["relationship_id"] = rec_id
        rel_ids.add(rec_id)
        accepted_relationships.append(clean)

    # Pass 7: chunks (reuse checkpoints.validate_chunk to preserve valid chunks verbatim)
    for idx, chunk in enumerate(raw_chunks):
        cid = chunk.get("chunk_id") if isinstance(chunk, dict) and _is_nonempty_str(chunk.get("chunk_id")) else f"chunks[{idx}]"
        ok, ch_errors = checkpoints.validate_chunk(
            chunk,
            expected_attempt_id=attempt_id or "",
            expected_batch_id=batch_id,
            expected_source_versions=effective_versions,
            assigned_spans=assigned_spans,
        )
        if ok:
            accepted_chunks.append(copy.deepcopy(chunk))
            preserved_chunk_ids.append(str(cid))
        else:
            rejected_chunk_ids.append(str(cid))
            repairs.append(
                _repair(
                    "chunk",
                    str(cid),
                    "chunk",
                    "chunk_invalid",
                    f"Chunk {cid} failed validation: {'; '.join(ch_errors)}",
                    f"Repair chunk {cid} only; keep valid chunks intact.",
                )
            )

    has_any_valid = bool(
        accepted_batch is not None
        or accepted_assessments
        or accepted_exercises
        or accepted_subquestions
        or accepted_grading
        or accepted_answers
        or accepted_relationships
        or accepted_chunks
    )
    if not repairs:
        status = "accepted"
    elif accepted_batch is not None or has_any_valid:
        status = "partial_repair_required"
    else:
        status = "rejected"
    if accepted_batch is None and not has_any_valid:
        status = "rejected"

    return {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "stage": 1,
        "batch_id": batch_id,
        "attempt_id": attempt_id,
        "status": status,
        "valid": len(repairs) == 0,
        "accepted": {
            "batch": accepted_batch,
            "assessments": accepted_assessments,
            "exercises": accepted_exercises,
            "subquestions": accepted_subquestions,
            "grading": accepted_grading,
            "answers": accepted_answers,
            "relationships": accepted_relationships,
            "chunks": accepted_chunks,
        },
        "repairs": repairs,
        "mark_conflicts": mark_conflicts,
        "unknown_marks": unknown_marks,
        "preserved_chunk_ids": preserved_chunk_ids,
        "rejected_chunk_ids": rejected_chunk_ids,
        "provisional": True,
    }


def _safe_id(value: str, fallback: str = "batch") -> str:
    cleaned = "".join(c if (c.isalnum() or c in "_-.") else "_" for c in str(value or "").strip())
    return cleaned or fallback


def _span_source(span: dict[str, Any]) -> str:
    return str(span.get("source") or span.get("source_id") or span.get("locator") or "").strip()


def _span_pages(span: dict[str, Any]) -> set[int] | None:
    pages = span.get("pages")
    if isinstance(pages, list) and len(pages) == 2 and _is_int(pages[0]) and _is_int(pages[1]) and 1 <= pages[0] <= pages[1]:
        return set(range(pages[0], pages[1] + 1))
    return None


def _collect_reserved_secrets(answers: list[dict[str, Any]], reserved_ids: set[str]) -> list[str]:
    secrets: list[str] = []
    for ans in answers:
        if not isinstance(ans, dict):
            continue
        is_reserved = bool(ans.get("reserved")) or str(ans.get("target_id") or "") in reserved_ids or str(ans.get("answer_id") or "") in reserved_ids
        if not is_reserved:
            continue
        for field in ("extracted_answer", "generated_alternative", "derivation", "counterexample", "method"):
            val = ans.get(field)
            if isinstance(val, str) and val.strip():
                secrets.append(val.strip())
    # Scrub longest strings first so partial overlaps don't leave fragments.
    secrets.sort(key=len, reverse=True)
    return secrets


def _scrub_secrets(text: str, secrets: list[str]) -> str:
    out = text
    for secret in secrets:
        if secret and secret in out:
            out = out.replace(secret, "[redacted: reserved]")
    return out


_AUDITED_STATUSES: frozenset[str] = frozenset({
    "verified_correct",
    "instructor_convention",
    "math_error",
    "mathematical_error",
    "logic_error",
    "logical_error",
    "incomplete_correction",
    "disputed",
})


def format_batch_receipt(
    stage1_result: dict[str, Any],
    *,
    reserved_ids: set[str] | frozenset[str] | None = None,
) -> str:
    """Format a concise Stage 1 receipt that never exposes reserved answers."""
    result = stage1_result if "accepted" in stage1_result else validate_stage1_return(stage1_result)
    accepted = result.get("accepted") or {}
    batch = accepted.get("batch") or {}
    repairs = list(result.get("repairs") or ())
    mark_conflicts = list(result.get("mark_conflicts") or ())
    subquestions = list(accepted.get("subquestions") or ())
    answers = list(accepted.get("answers") or ())

    batch_id = result.get("batch_id") or batch.get("batch_id") or "unknown"
    attempt_id = result.get("attempt_id") or batch.get("attempt_id") or "unknown"
    status = result.get("status") or "unknown"

    assigned_spans = [s for s in (batch.get("assigned_spans") or ()) if isinstance(s, dict)]
    completed_spans = [s for s in (batch.get("completed_spans") or ()) if isinstance(s, dict)]

    assigned_by_file: dict[str, set[int] | None] = {}
    for sp in assigned_spans:
        src = _span_source(sp)
        if not src:
            continue
        pages = _span_pages(sp)
        if pages is None:
            assigned_by_file.setdefault(src, None)
        else:
            existing = assigned_by_file.get(src)
            if existing is None and src in assigned_by_file:
                continue
            assigned_by_file.setdefault(src, set()).update(pages)

    covered_by_file: dict[str, set[int]] = {}
    covered_whole_files: set[str] = set()
    unreadable_count = 0
    for sp in completed_spans:
        src = _span_source(sp)
        disp = str(sp.get("disposition") or "").strip().casefold()
        if disp == "unreadable":
            unreadable_count += 1
        if disp in {"extracted", "covered"} and src:
            pages = _span_pages(sp)
            if pages is None:
                covered_whole_files.add(src)
            else:
                covered_by_file.setdefault(src, set()).update(pages)

    total_files = len(assigned_by_file)
    covered_files = 0
    total_pages = 0
    covered_pages = 0
    for src, req_pages in assigned_by_file.items():
        if req_pages is None:
            if src in covered_whole_files:
                covered_files += 1
        else:
            total_pages += len(req_pages)
            got = covered_by_file.get(src, set()) & req_pages
            covered_pages += len(got)
            if src in covered_whole_files or got == req_pages:
                covered_files += 1

    patterns = {
        str(sq.get("technique")).strip().casefold()
        for sq in subquestions
        if isinstance(sq, dict) and _is_nonempty_str(sq.get("technique"))
    }
    audited_corrections = sum(
        1
        for ans in answers
        if isinstance(ans, dict) and str(ans.get("audit_status") or "").strip().casefold() in _AUDITED_STATUSES
    )
    unresolved_scopes = sum(
        1
        for sq in subquestions
        if isinstance(sq, dict) and str(sq.get("provisional_scope") or "").strip().casefold() == "unresolved"
    )
    gaps = list(batch.get("gaps") or ())
    uncertainty = list(batch.get("uncertainty") or ())
    unresolved_total = len(gaps) + len(repairs) + unresolved_scopes + len(mark_conflicts) + unreadable_count

    ret_loc = batch.get("return_location")
    if isinstance(ret_loc, dict) and ret_loc.get("unknown"):
        ref_str = "unknown"
    else:
        ref_str = str(ret_loc or "unknown")

    reserved_set = {str(x) for x in (reserved_ids or ())}
    secrets = _collect_reserved_secrets(answers, reserved_set)

    exception_msg: str | None = None
    if mark_conflicts:
        c = mark_conflicts[0]
        exception_msg = (
            f"mark conflict on {c['target_id']} "
            f"(statement={c['statement_marks']} vs correction={c['correction_marks']})"
        )
    elif unreadable_count:
        exception_msg = f"{unreadable_count} unreadable span(s) reported"
    elif repairs:
        exception_msg = f"{len(repairs)} repair(s) required (first: {repairs[0]['code']} on {repairs[0]['record_id']})"
    elif uncertainty:
        exception_msg = str(uncertainty[0])

    lines = [
        f"Batch {batch_id} (attempt {attempt_id}) — {status}",
        f"Coverage: files: {covered_files}/{total_files} | pages: {covered_pages}/{total_pages}",
        f"Counts: questions: {len(subquestions)} | patterns: {len(patterns)} | audited_corrections: {audited_corrections} | unresolved: {unresolved_total}",
        f"Report: {_scrub_secrets(ref_str, secrets)}",
    ]
    if exception_msg:
        lines.append(f"exception: {_scrub_secrets(exception_msg, secrets)}")
    return "\n".join(lines)


def persist_stage1_return(
    root: str | Path,
    payload: dict[str, Any],
    *,
    owner_role: str = "parent",
) -> Path:
    """Persist a Stage 1 return under .exam-prep/evidence/raw/ (parent sole-writer)."""
    checkpoints.require_parent_writer(owner_role, "evidence raw returns")
    canonical = subject_state.resolve_subject_root(root)
    state_dir = subject_state.ensure_state_dir(canonical)
    raw_dir = state_dir / "evidence" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    bid = payload.get("batch_id")
    if not _is_nonempty_str(bid) and isinstance(payload.get("batch"), dict):
        bid = payload["batch"].get("batch_id")
    safe_bid = _safe_id(str(bid or "batch"))
    out_path = raw_dir / f"{safe_bid}.json"
    return subject_state.atomic_write_json(out_path, copy.deepcopy(payload))


_TOKEN_RE = re.compile(r"[a-z0-9]+", re.ASCII)
_STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "into", "onto", "let", "find", "show", "using", "given", "where", "when",
    "then", "each", "all", "one", "two", "can", "not", "but", "has", "have",
})


def _tokenize_text(text: str) -> set[str]:
    if not isinstance(text, str) or not text:
        return set()
    return {
        tok
        for tok in _TOKEN_RE.findall(text.casefold())
        if len(tok) >= 2 and tok not in _STOPWORDS
    }


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def flatten_alias_map(
    raw_aliases: dict[str, str],
    *,
    valid_canonical_ids: set[str] | frozenset[str] | None = None,
) -> dict[str, str]:
    """Flatten alias chains into alias -> canonical, rejecting cycles and missing targets."""
    flattened: dict[str, str] = {}
    for alias in sorted(raw_aliases):
        seen: list[str] = [alias]
        seen_set: set[str] = {alias}
        cur = alias
        while cur in raw_aliases:
            nxt = raw_aliases[cur]
            if not _is_nonempty_str(nxt):
                raise AliasCycleError(f"Alias {cur!r} maps to invalid canonical target {nxt!r}")
            nxt = nxt.strip()
            if nxt in seen_set:
                cycle = " -> ".join(seen + [nxt])
                raise AliasCycleError(f"Alias cycle detected: {cycle}")
            seen.append(nxt)
            seen_set.add(nxt)
            cur = nxt
        if valid_canonical_ids is not None and cur not in valid_canonical_ids:
            raise AliasCycleError(f"Alias {alias!r} resolves to missing canonical ID {cur!r}")
        flattened[alias] = cur
    return flattened


def _sha256_bytes_or_str(content: bytes | str) -> str:
    raw = content if isinstance(content, bytes) else content.encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _source_sort_key(locator: str, inv_files: dict[str, dict[str, Any]]) -> tuple[int, int, str]:
    meta = inv_files.get(locator) or {}
    is_dup = 1 if meta.get("duplicate_of") else 0
    sid = str(meta.get("source_id") or "")
    m = re.match(r"^S(\d+)$", sid)
    sid_num = int(m.group(1)) if m else 999999
    return (is_dup, sid_num, locator)


def _normalize_stage1_input(item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (raw_copy, validated_stage1_result)."""
    raw_copy = copy.deepcopy(item)
    if "accepted" in item and isinstance(item.get("accepted"), dict) and "stage" in item:
        return (raw_copy, copy.deepcopy(item))
    return (raw_copy, validate_stage1_return(item))


def _extract_locator_str(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return str(value.get("source") or value.get("source_id") or value.get("locator") or "").strip()
    return ""


def _extract_pages(value: Any) -> list[int] | None:
    if isinstance(value, dict):
        pages = value.get("pages")
        if isinstance(pages, list) and len(pages) == 2 and _is_int(pages[0]) and _is_int(pages[1]) and 1 <= pages[0] <= pages[1]:
            return [int(pages[0]), int(pages[1])]
    return None


def _marks_signature(marks: list[float | int | None]) -> tuple[float, ...]:
    return tuple(sorted(float(m) for m in marks if _is_number(m)))


def _build_source_profile(
    locator: str,
    inv_meta: dict[str, Any],
    assessments: list[dict[str, Any]],
    exercises: list[dict[str, Any]],
    subquestions: list[dict[str, Any]],
) -> dict[str, Any]:
    tokens: set[str] = set()
    years: set[int] = set()
    sessions: set[str] = set()
    types: set[str] = set()
    total_marks: set[float] = set()
    ex_marks: list[float | int | None] = []
    ex_count = 0
    for a in assessments:
        if locator in (a.get("statement_sources") or ()) or locator in (a.get("correction_sources") or ()):
            if _is_int(a.get("year")):
                years.add(int(a["year"]))
            if _is_nonempty_str(a.get("session")):
                sessions.add(str(a["session"]).strip().casefold())
            if _is_nonempty_str(a.get("type")):
                types.add(str(a["type"]).strip().casefold())
            if _is_number(a.get("total_marks")):
                total_marks.add(float(a["total_marks"]))
    for ex in exercises:
        if _extract_locator_str(ex.get("source_locator")) == locator:
            ex_count += 1
            tokens |= _tokenize_text(str(ex.get("description") or ""))
            tokens |= _tokenize_text(str(ex.get("context") or ""))
            ex_marks.append(ex.get("printed_marks"))
    for sq in subquestions:
        if _extract_locator_str(sq.get("source_locator", sq.get("source"))) == locator:
            tokens |= _tokenize_text(str(sq.get("prompt") or ""))
            tokens |= _tokenize_text(str(sq.get("technique") or ""))
            tokens |= _tokenize_text(str(sq.get("action") or ""))
    return {
        "locator": locator,
        "role": str(inv_meta.get("role") or "unknown").strip().casefold(),
        "pages": inv_meta.get("pages") if _is_int(inv_meta.get("pages")) else None,
        "tokens": tokens,
        "years": years,
        "sessions": sessions,
        "types": types,
        "total_marks": total_marks,
        "marks_sig": _marks_signature(ex_marks),
        "ex_count": ex_count,
    }


def _scan_match_score(p1: dict[str, Any], p2: dict[str, Any]) -> tuple[float, list[str]]:
    # Disjoint known sitting identity (year, session, or type) rules out a scan match of the same sitting.
    if p1["years"] and p2["years"] and not (p1["years"] & p2["years"]):
        return (0.0, [])
    if p1["sessions"] and p2["sessions"] and not (p1["sessions"] & p2["sessions"]):
        return (0.0, [])
    if p1["types"] and p2["types"] and not (p1["types"] & p2["types"]):
        return (0.0, [])

    score = 0.0
    reasons: list[str] = []
    if p1["tokens"] and p2["tokens"]:
        jac = _jaccard(p1["tokens"], p2["tokens"])
        if jac >= 0.45:
            score += 0.55 * jac + 0.25
            reasons.append(f"shared prompt/content tokens (jaccard={jac:.2f})")
    if p1["years"] and p2["years"] and (p1["years"] & p2["years"]):
        score += 0.20
        reasons.append(f"matching year {sorted(p1['years'] & p2['years'])[0]}")
    if p1["sessions"] and p2["sessions"] and (p1["sessions"] & p2["sessions"]):
        score += 0.05
        reasons.append(f"matching session {sorted(p1['sessions'] & p2['sessions'])[0]}")
    if p1["types"] and p2["types"] and (p1["types"] & p2["types"]):
        score += 0.05
        reasons.append(f"matching type {sorted(p1['types'] & p2['types'])[0]}")
    if p1["total_marks"] and p2["total_marks"] and (p1["total_marks"] & p2["total_marks"]):
        score += 0.10
        reasons.append("matching total marks")
    if p1["marks_sig"] and p2["marks_sig"] and p1["marks_sig"] == p2["marks_sig"]:
        score += 0.15
        reasons.append("matching exercise marks signature")
    if p1["ex_count"] > 0 and p1["ex_count"] == p2["ex_count"]:
        score += 0.05
        reasons.append(f"matching exercise count ({p1['ex_count']})")
    if p1["pages"] is not None and p2["pages"] is not None and p1["pages"] == p2["pages"]:
        score += 0.05
        reasons.append(f"matching page count ({p1['pages']})")
    return (min(score, 1.0), reasons)


def _prompt_fingerprint(sq: dict[str, Any]) -> tuple[str, str, str]:
    tokens = sorted(_tokenize_text(str(sq.get("prompt") or "")))
    tech = str(sq.get("technique") or "").strip().casefold()
    action = str(sq.get("action") or "").strip().casefold()
    return (" ".join(tokens), tech, action)


def evidence_schema_digest() -> str:
    """Fingerprint the versioned Stage 1 contract used by evidence extraction."""
    contract = {
        "version": EVIDENCE_SCHEMA_VERSION,
        "records": STAGE1_RECORD_TYPES,
        "dispositions": sorted(VALID_SPAN_DISPOSITIONS),
        "scope": sorted(VALID_SCOPE_VALUES),
        "exposure": sorted(VALID_EXPOSURE_STATES),
        "confidence": sorted(VALID_CONFIDENCE_LABELS),
        "audit": sorted(VALID_AUDIT_STATUSES),
        "relationships": sorted(DOCUMENT_RELATIONSHIP_KINDS),
        "similarity": sorted(QUESTION_SIMILARITY_KINDS),
    }
    encoded = json.dumps(contract, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _question_overlaps_bounds(question: dict[str, Any], bounds: list[int]) -> bool:
    if not bounds:
        return True
    q_pages = _extract_pages(question)
    if q_pages is None:
        return True
    return not (q_pages[1] < bounds[0] or q_pages[0] > bounds[1])


def _evidence_slices(coverage, byte_hashes, question_bank):
    schema = evidence_schema_digest()
    slices: dict[str, dict[str, Any]] = {}
    for span in coverage["span_dispositions"]:
        locator = span["source"]
        if not locator:
            continue
        pages = _span_pages(span)
        bounds = [min(pages), max(pages)] if pages else []
        sid = f"{locator}#p{bounds[0]}-{bounds[1]}" if bounds else f"{locator}#full"
        topics = {
            topic
            for question in question_bank
            if question.get("source_locator") == locator and _question_overlaps_bounds(question, bounds)
            for topic in question.get("topic_ids") or []
        }
        cur_verified = bool(span["verified"] and byte_hashes.get(locator))
        existing = slices.get(sid)
        if existing is not None:
            existing["verified"] = bool(existing["verified"] and cur_verified)
            existing["topic_ids"] = sorted(set(existing["topic_ids"]) | topics)
        else:
            slices[sid] = {
                "slice_id": sid, "locator": locator, "page_range": bounds,
                "content_hash": byte_hashes.get(locator), "schema_digest": schema,
                "verified": cur_verified,
                "topic_ids": sorted(topics),
            }
    return list(slices.values())


def reconcile_stage2(
    stage1_returns: list[dict[str, Any]],
    *,
    inventory: dict[str, Any] | None = None,
    course_map: dict[str, Any] | None = None,
    source_contents: dict[str, bytes | str] | None = None,
    held_ids: set[str] | frozenset[str] | None = None,
    exposure_records: dict[str, str] | None = None,
    explicit_aliases: dict[str, str] | None = None,
    root: str | Path | None = None,
    write: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Reconcile Stage 1 returns globally across batches (D06, D07)."""
    if write:
        checkpoints.require_parent_writer(owner_role, "reconciled evidence")
        if root is None:
            raise ValueError("root is required when write=True")

    inv_files: dict[str, dict[str, Any]] = {}
    if isinstance(inventory, dict) and isinstance(inventory.get("files"), dict):
        inv_files = {str(k): dict(v) for k, v in inventory["files"].items() if isinstance(v, dict)}

    raw_returns: list[dict[str, Any]] = []
    batch_results: list[dict[str, Any]] = []
    all_assessments: list[dict[str, Any]] = []
    all_exercises: list[dict[str, Any]] = []
    all_subquestions: list[dict[str, Any]] = []
    all_grading: list[dict[str, Any]] = []
    all_answers: list[dict[str, Any]] = []
    all_relationships: list[dict[str, Any]] = []
    provisional_gaps: list[dict[str, Any]] = []
    mark_conflicts: list[dict[str, Any]] = []
    all_locators: set[str] = set(inv_files.keys())
    version_hashes: dict[str, str] = {}
    assigned_span_records: list[dict[str, Any]] = []
    completed_span_records: list[dict[str, Any]] = []

    for idx, item in enumerate(stage1_returns):
        raw_copy, res = _normalize_stage1_input(item)
        raw_returns.append(raw_copy)
        batch_results.append(res)
        acc = res.get("accepted") or {}
        batch = acc.get("batch") or {}
        bid = str(res.get("batch_id") or batch.get("batch_id") or f"B{idx + 1:02d}")
        src_vers = batch.get("source_versions") if isinstance(batch.get("source_versions"), dict) else {}
        for src, ver in src_vers.items():
            s = str(src).strip()
            if s:
                all_locators.add(s)
                if _is_nonempty_str(ver):
                    version_hashes.setdefault(s, str(ver).strip())
        for sp in batch.get("assigned_spans") or ():
            if isinstance(sp, dict):
                s = _extract_locator_str(sp)
                if s:
                    all_locators.add(s)
                assigned_span_records.append({**copy.deepcopy(sp), "batch_id": bid})
        for sp in batch.get("completed_spans") or ():
            if isinstance(sp, dict):
                s = _extract_locator_str(sp)
                if s:
                    all_locators.add(s)
                completed_span_records.append({**copy.deepcopy(sp), "batch_id": bid})
        for gap in batch.get("gaps") or ():
            g_entry = copy.deepcopy(gap) if isinstance(gap, dict) else {"reason": str(gap)}
            g_entry.setdefault("batch_id", bid)
            provisional_gaps.append(g_entry)
        for mc in res.get("mark_conflicts") or ():
            mark_conflicts.append({**copy.deepcopy(mc), "batch_id": bid})

        for a in acc.get("assessments") or ():
            a_rec = {**copy.deepcopy(a), "_batch_id": bid, "_qkey": f"{bid}::{a['assessment_id']}"}
            for s in (a.get("statement_sources") or ()):
                all_locators.add(str(s).strip())
            for s in (a.get("correction_sources") or ()):
                all_locators.add(str(s).strip())
            a_rec["type"] = a.get("type") or a.get("assessment_type")
            all_assessments.append(a_rec)
        for ex in acc.get("exercises") or ():
            s = _extract_locator_str(ex.get("source_locator"))
            if s:
                all_locators.add(s)
            all_exercises.append({**copy.deepcopy(ex), "_batch_id": bid, "_qkey": f"{bid}::{ex['exercise_id']}", "_akey": f"{bid}::{ex['assessment_id']}"})
        for sq in acc.get("subquestions") or ():
            s = _extract_locator_str(sq.get("source_locator", sq.get("source")))
            if s:
                all_locators.add(s)
            all_subquestions.append({**copy.deepcopy(sq), "_batch_id": bid, "_qkey": f"{bid}::{sq['subquestion_id']}", "_ekey": f"{bid}::{sq['exercise_id']}"})
        for g in acc.get("grading") or ():
            all_grading.append({**copy.deepcopy(g), "_batch_id": bid})
        for ans in acc.get("answers") or ():
            all_answers.append({**copy.deepcopy(ans), "_batch_id": bid})
        for rel in acc.get("relationships") or ():
            all_relationships.append({**copy.deepcopy(rel), "_batch_id": bid})

    # Compute source byte hashes (inventory SHA-256 first, then source_contents)
    byte_hashes: dict[str, str] = {}
    for loc in sorted(all_locators):
        meta = inv_files.get(loc) or {}
        if _is_nonempty_str(meta.get("sha256")):
            byte_hashes[loc] = str(meta["sha256"]).strip()
        elif source_contents and loc in source_contents:
            byte_hashes[loc] = _sha256_bytes_or_str(source_contents[loc])

    # Pass 1: Exact byte duplicates (always resolved before scan heuristics)
    raw_source_aliases: dict[str, str] = {}
    pairings: list[dict[str, Any]] = []
    ambiguous_matches: list[dict[str, Any]] = []
    sorted_locators = sorted(all_locators, key=lambda l: _source_sort_key(l, inv_files))

    by_sha: dict[str, str] = {}
    for loc in sorted_locators:
        sha = byte_hashes.get(loc)
        if sha:
            if sha in by_sha:
                canon = by_sha[sha]
                raw_source_aliases[loc] = canon
                pairings.append({
                    "kind": "exact_duplicate",
                    "alias": loc,
                    "canonical": canon,
                    "confidence": "certain",
                    "rationale": f"identical SHA-256 byte fingerprint ({sha[:12]}...)",
                })
            else:
                by_sha[sha] = loc
        else:
            dup_of = (inv_files.get(loc) or {}).get("duplicate_of")
            if _is_nonempty_str(dup_of) and dup_of.strip() in all_locators and dup_of.strip() != loc:
                canon = dup_of.strip()
                raw_source_aliases[loc] = canon
                pairings.append({
                    "kind": "exact_duplicate",
                    "alias": loc,
                    "canonical": canon,
                    "confidence": "certain",
                    "rationale": "inventory duplicate_of exact match",
                })

    if explicit_aliases:
        for alias, target in explicit_aliases.items():
            raw_source_aliases[str(alias)] = str(target)

    # Validate explicit aliases early (raises AliasCycleError on cycles or missing canonical IDs)
    valid_source_nodes = set(all_locators)
    source_alias_map = flatten_alias_map(raw_source_aliases, valid_canonical_ids=valid_source_nodes)

    # Pass 2: Probable scan matches (among canonical non-exact-duplicate sources)
    profiles: dict[str, dict[str, Any]] = {
        loc: _build_source_profile(loc, inv_files.get(loc) or {}, all_assessments, all_exercises, all_subquestions)
        for loc in sorted_locators
    }
    canon_sources = [loc for loc in sorted_locators if loc not in source_alias_map]
    # Only compare non-correction primary sources with content against earlier canonical sources
    for idx, loc in enumerate(canon_sources):
        prof = profiles[loc]
        if not prof["tokens"] or prof["role"] == "correction":
            continue
        candidates: list[tuple[float, str, list[str]]] = []
        for prev in canon_sources[:idx]:
            if prev in raw_source_aliases:
                continue
            prev_prof = profiles[prev]
            if not prev_prof["tokens"] or prev_prof["role"] == "correction":
                continue
            score, reasons = _scan_match_score(prof, prev_prof)
            if score >= 0.65:
                candidates.append((score, prev, reasons))
        if not candidates:
            continue
        candidates.sort(key=lambda item: (-item[0], item[1]))
        best_score, best_canon, best_reasons = candidates[0]
        if len(candidates) >= 2 and (best_score - candidates[1][0]) < 0.12:
            ambiguous_matches.append({
                "kind": "ambiguous_scan_match",
                "source": loc,
                "candidates": [
                    {"target": c_loc, "score": round(c_sc, 3), "rationale": "; ".join(c_rs)}
                    for c_sc, c_loc, c_rs in candidates
                ],
                "counted_as_extra_sitting": False,
                "status": "needs_review",
            })
        else:
            raw_source_aliases[loc] = best_canon
            pairings.append({
                "kind": "probable_scan_match",
                "alias": loc,
                "canonical": best_canon,
                "score": round(best_score, 3),
                "confidence": "high" if best_score >= 0.85 else "medium",
                "rationale": "; ".join(best_reasons),
            })

    source_alias_map = flatten_alias_map(raw_source_aliases, valid_canonical_ids=valid_source_nodes)

    # Canonical source groups
    canonical_locators = [loc for loc in sorted_locators if loc not in source_alias_map]
    loc_to_sid: dict[str, str] = {}
    used_sids: set[str] = set()
    next_s_num = 1
    for loc in canonical_locators:
        inv_sid = (inv_files.get(loc) or {}).get("source_id")
        if _is_nonempty_str(inv_sid) and str(inv_sid).strip() not in used_sids:
            sid = str(inv_sid).strip()
            used_sids.add(sid)
            m = re.match(r"^S(\d+)$", sid)
            if m:
                next_s_num = max(next_s_num, int(m.group(1)) + 1)
            loc_to_sid[loc] = sid
    for loc in canonical_locators:
        if loc not in loc_to_sid:
            while f"S{next_s_num:03d}" in used_sids:
                next_s_num += 1
            sid = f"S{next_s_num:03d}"
            used_sids.add(sid)
            next_s_num += 1
            loc_to_sid[loc] = sid

    def _canon_loc(loc: str) -> str:
        return source_alias_map.get(loc, loc)

    source_groups: dict[str, dict[str, Any]] = {}
    for loc in canonical_locators:
        sid = loc_to_sid[loc]
        meta = inv_files.get(loc) or {}
        aliases = [a for a, c in sorted(source_alias_map.items()) if c == loc]
        source_groups[sid] = {
            "canonical_source_id": sid,
            "canonical_locator": loc,
            "aliases": aliases,
            "sha256": byte_hashes.get(loc),
            "pages": meta.get("pages") if _is_int(meta.get("pages")) else None,
            "original_role": str(meta.get("role") or "unknown"),
            "effective_role": str(meta.get("role") or "unknown"),
        }

    # Detect mislabeled files from assessment role evidence vs inventory role
    for grp in source_groups.values():
        loc = grp["canonical_locator"]
        orig = grp["original_role"].strip().casefold()
        for a in all_assessments:
            corr_srcs = [str(s).strip() for s in (a.get("correction_sources") or ())]
            stmt_srcs = [str(s).strip() for s in (a.get("statement_sources") or ())]
            in_corr = loc in corr_srcs or any(_canon_loc(s) == loc for s in corr_srcs)
            in_stmt = loc in stmt_srcs or any(_canon_loc(s) == loc for s in stmt_srcs)
            det_role = str(a.get("detected_role") or "").strip().casefold()
            frag_kind = str(a.get("fragment_kind") or "").strip().casefold()
            if in_corr and (det_role == "correction" or frag_kind == "correction_only") and orig not in {"correction"}:
                grp["effective_role"] = "correction"
                pairings.append({
                    "kind": "mislabeled_file",
                    "source": loc,
                    "original_role": grp["original_role"],
                    "effective_role": "correction",
                    "rationale": f"inventory role was {grp['original_role']!r}, but extracted content is a correction fragment",
                })
                break
            if in_stmt and orig not in {"exam", "correction"} and frag_kind != "continuation" and _is_nonempty_str(a.get("type")):
                grp["effective_role"] = "exam"
                pairings.append({
                    "kind": "mislabeled_file",
                    "source": loc,
                    "original_role": grp["original_role"],
                    "effective_role": "exam",
                    "rationale": f"inventory role was {grp['original_role']!r}, but extracted content is an exam statement ({a.get('type')})",
                })
                break

    # Separate question-similarity links strictly from alias_map
    question_similarity_links: list[dict[str, Any]] = []
    explicit_pair_rels: list[dict[str, Any]] = []
    explicit_same_sitting_rels: list[dict[str, Any]] = []
    for rel in all_relationships:
        kind = str(rel.get("kind") or "").strip().casefold()
        if kind in QUESTION_SIMILARITY_KINDS:
            sim_entry: dict[str, Any] = {
                "relationship_id": f"{rel['_batch_id']}::{rel['relationship_id']}",
                "kind": kind,
                "from_id": f"{rel['_batch_id']}::{rel['from_id']}",
                "to_id": (
                    str(rel["to_id"])
                    if (rel.get("external") or str(rel.get("target_scope") or "").casefold() == "external")
                    else f"{rel['_batch_id']}::{rel['to_id']}"
                ),
                "evidence": rel.get("evidence", ""),
                "uncertainty": rel.get("uncertainty", "unknown"),
            }
            for opt_key in ("changes", "component_ids", "component_families", "combined_family_id", "confidence"):
                if opt_key in rel and rel[opt_key] is not None:
                    sim_entry[opt_key] = copy.deepcopy(rel[opt_key])
            question_similarity_links.append(sim_entry)
        elif kind in {"continuation_pair", "correction_pair"}:
            explicit_pair_rels.append(rel)
        elif kind in {"same_sitting", "alias", "exact_duplicate", "probable_scan_match"}:
            explicit_same_sitting_rels.append(rel)

    # Classify assessments: primary statements vs detached continuations vs correction-only fragments
    ex_by_akey: dict[str, list[dict[str, Any]]] = {}
    for ex in all_exercises:
        ex_by_akey.setdefault(ex["_akey"], []).append(ex)
    sq_by_ekey: dict[str, list[dict[str, Any]]] = {}
    for sq in all_subquestions:
        sq_by_ekey.setdefault(sq["_ekey"], []).append(sq)

    primary_candidates: list[dict[str, Any]] = []
    fragment_assessments: list[tuple[str, dict[str, Any]]] = []
    cont_rel_from = {f"{r['_batch_id']}::{r['from_id']}" for r in explicit_pair_rels if str(r.get("kind") or "").casefold() == "continuation_pair"}
    corr_rel_from = {f"{r['_batch_id']}::{r['from_id']}" for r in explicit_pair_rels if str(r.get("kind") or "").casefold() == "correction_pair"}

    for a in all_assessments:
        akey = a["_qkey"]
        frag_kind = str(a.get("fragment_kind") or "").strip().casefold()
        stmt_srcs = [str(s).strip() for s in (a.get("statement_sources") or ()) if str(s).strip()]
        corr_srcs = [str(s).strip() for s in (a.get("correction_sources") or ()) if str(s).strip()]
        a_exs = ex_by_akey.get(akey, [])
        has_cont_ex = any(_is_nonempty_str(ex.get("continues_from")) for ex in a_exs)
        if frag_kind == "continuation" or has_cont_ex or akey in cont_rel_from:
            fragment_assessments.append(("continuation", a))
        elif frag_kind == "correction_only" or (not stmt_srcs and corr_srcs) or (akey in corr_rel_from and not stmt_srcs):
            fragment_assessments.append(("correction_only", a))
        else:
            primary_candidates.append(a)

    # Collapse primary assessments sharing canonical primary statement source (exact dupes / scan matches / retake copies)
    raw_assessment_aliases: dict[str, str] = {}
    primary_assessment_by_canon_src: dict[str, str] = {}
    canonical_assessment_records: list[dict[str, Any]] = []
    akey_to_cid: dict[str, str] = {}
    retake_copies_collapsed = 0

    for a in primary_candidates:
        akey = a["_qkey"]
        stmt_srcs = [_canon_loc(str(s).strip()) for s in (a.get("statement_sources") or ()) if str(s).strip()]
        primary_src = stmt_srcs[0] if stmt_srcs else ""
        if primary_src and primary_src in primary_assessment_by_canon_src:
            raw_assessment_aliases[akey] = primary_assessment_by_canon_src[primary_src]
            if a.get("is_retake_copy"):
                retake_copies_collapsed += 1
                pairings.append({
                    "kind": "same_sitting",
                    "alias": akey,
                    "canonical": primary_assessment_by_canon_src[primary_src],
                    "confidence": "high",
                    "rationale": "retake copy matches an already-established sitting",
                })
        else:
            if primary_src:
                primary_assessment_by_canon_src[primary_src] = akey
            canonical_assessment_records.append(a)

    # Helper to compute token/metadata similarity between a fragment and a primary assessment
    def _assessment_tokens(a_obj: dict[str, Any]) -> set[str]:
        toks: set[str] = set()
        for hint_field in ("continues_prompt_hint", "content_hint", "description"):
            if _is_nonempty_str(a_obj.get(hint_field)):
                toks |= _tokenize_text(str(a_obj[hint_field]))
        for ex in ex_by_akey.get(a_obj["_qkey"], []):
            toks |= _tokenize_text(str(ex.get("description") or ""))
            toks |= _tokenize_text(str(ex.get("context") or ""))
            for sq in sq_by_ekey.get(ex["_qkey"], []):
                toks |= _tokenize_text(str(sq.get("prompt") or ""))
        return toks

    def _pair_score(frag: dict[str, Any], target: dict[str, Any], frag_kind: str) -> tuple[float, list[str]]:
        score = 0.0
        reasons: list[str] = []
        fkey = frag["_qkey"]
        tkey = target["_qkey"]
        t_local = target["assessment_id"]
        t_stmt_raw = {str(s).strip() for s in (target.get("statement_sources") or ()) if str(s).strip()}
        t_stmt_canon = {_canon_loc(s) for s in t_stmt_raw}

        # Explicit worker relationship candidate
        for rel in explicit_pair_rels:
            rk = str(rel.get("kind") or "").casefold()
            if frag_kind == "continuation" and rk != "continuation_pair":
                continue
            if frag_kind == "correction_only" and rk != "correction_pair":
                continue
            if f"{rel['_batch_id']}::{rel['from_id']}" != fkey:
                continue
            to_val = str(rel.get("to_id") or "").strip()
            if to_val == t_local or to_val == tkey or to_val in t_stmt_raw or _canon_loc(to_val) in t_stmt_canon:
                score += 0.65
                ev = str(rel.get("evidence") or "").strip()
                reasons.append(f"explicit {rk} link ({ev})" if ev else f"explicit {rk} link")

        # Exercise continues_from reference
        for ex in ex_by_akey.get(fkey, []):
            cf = str(ex.get("continues_from") or "").strip()
            if cf and (cf.startswith(f"{t_local}/") or cf == t_local or cf == tkey):
                score += 0.35
                reasons.append(f"continues_from={cf}")

        # Year / session / type / instructor / total_marks metadata
        if _is_int(frag.get("year")) and _is_int(target.get("year")):
            if int(frag["year"]) == int(target["year"]):
                score += 0.25
                reasons.append(f"matching year {target['year']}")
            else:
                score -= 0.40
        if _is_nonempty_str(frag.get("session")) and _is_nonempty_str(target.get("session")):
            if str(frag["session"]).casefold() == str(target["session"]).casefold():
                score += 0.10
                reasons.append(f"matching session {target['session']}")
        if _is_nonempty_str(frag.get("type")) and _is_nonempty_str(target.get("type")):
            if str(frag["type"]).casefold() == str(target["type"]).casefold():
                score += 0.08
                reasons.append(f"matching type {target['type']}")
        if _is_nonempty_str(frag.get("instructor")) and _is_nonempty_str(target.get("instructor")):
            if str(frag["instructor"]).casefold() == str(target["instructor"]).casefold():
                score += 0.10
                reasons.append(f"matching instructor {target['instructor']}")
        if _is_number(frag.get("total_marks")) and _is_number(target.get("total_marks")):
            if float(frag["total_marks"]) == float(target["total_marks"]):
                score += 0.12
                reasons.append(f"matching total marks ({target['total_marks']})")

        ftoks = _assessment_tokens(frag)
        ttoks = _assessment_tokens(target)
        if ftoks and ttoks:
            overlap = ftoks & ttoks
            if overlap:
                frac = len(overlap) / min(len(ftoks), len(ttoks))
                if frac >= 0.25:
                    score += 0.30 * frac
                    reasons.append(f"shared distinctive terms ({', '.join(sorted(overlap)[:4])})")

        return (max(0.0, min(score, 1.0)), reasons)

    # Cross-batch pairing of detached continuations and correction-only fragments
    paired_correction_targets: set[str] = set()
    paired_continuation_targets: set[str] = set()
    extra_stmt_sources: dict[str, set[str]] = {}
    extra_corr_sources: dict[str, set[str]] = {}
    unmatched_fragments: list[dict[str, Any]] = []

    # Reconcile explicit same_sitting / alias / duplicate relationships between primary assessments
    def _resolve_primary_target(ref: str, *, exclude_qkey: str = "") -> dict[str, Any] | None:
        cleaned = str(ref or "").strip()
        if not cleaned:
            return None
        canon_ref = _canon_loc(cleaned)
        for cand in canonical_assessment_records:
            ckey = cand["_qkey"]
            if ckey == exclude_qkey:
                continue
            stmt_raw = {str(s).strip() for s in (cand.get("statement_sources") or ()) if str(s).strip()}
            stmt_canon = {_canon_loc(s) for s in stmt_raw}
            if cleaned in {ckey, cand["assessment_id"]} or cleaned in stmt_raw or canon_ref in stmt_canon:
                return cand
        return None

    def _follow_alias(key: str) -> str:
        cur = key
        seen: set[str] = set()
        while cur in raw_assessment_aliases and cur not in seen:
            seen.add(cur)
            cur = raw_assessment_aliases[cur]
        return cur

    def _metadata_conflicts(src_a: dict[str, Any], tgt_a: dict[str, Any]) -> str | None:
        if _is_int(src_a.get("year")) and _is_int(tgt_a.get("year")) and int(src_a["year"]) != int(tgt_a["year"]):
            return f"conflicting years ({src_a['year']} vs {tgt_a['year']})"
        if _is_nonempty_str(src_a.get("type")) and _is_nonempty_str(tgt_a.get("type")):
            if str(src_a["type"]).strip().casefold() != str(tgt_a["type"]).strip().casefold():
                return f"conflicting assessment types ({src_a['type']} vs {tgt_a['type']})"
        return None

    for rel in explicit_same_sitting_rels:
        r_kind = str(rel.get("kind") or "").strip().casefold()
        r_bid = rel["_batch_id"]
        from_ref = str(rel.get("from_id") or "").strip()
        to_ref = str(rel.get("to_id") or "").strip()
        src_obj = _resolve_primary_target(f"{r_bid}::{from_ref}") or _resolve_primary_target(from_ref)
        if src_obj is None:
            continue
        skey = src_obj["_qkey"]
        tgt_obj = _resolve_primary_target(to_ref, exclude_qkey=skey) or _resolve_primary_target(f"{r_bid}::{to_ref}", exclude_qkey=skey)
        if tgt_obj is None:
            continue
        tkey = _follow_alias(tgt_obj["_qkey"])
        if tkey == skey:
            continue
        tgt_canon = next((c for c in canonical_assessment_records if c["_qkey"] == tkey), tgt_obj)
        conflict = _metadata_conflicts(src_obj, tgt_canon)
        src_files = [str(s).strip() for s in (src_obj.get("statement_sources") or ()) if str(s).strip()]
        src_label = src_files[0] if src_files else skey
        if conflict is not None:
            ambiguous_matches.append({
                "kind": f"conflicting_{r_kind}",
                "source": src_label,
                "assessment_ref": skey,
                "target": tkey,
                "counted_as_extra_sitting": False,
                "status": "needs_review",
                "reason": conflict,
            })
            continue
        raw_assessment_aliases[skey] = tkey
        canonical_assessment_records = [c for c in canonical_assessment_records if c["_qkey"] != skey]
        for s in src_files:
            extra_stmt_sources.setdefault(tkey, set()).add(_canon_loc(s))
        for s in (src_obj.get("correction_sources") or ()):
            s_str = str(s).strip()
            if s_str:
                extra_corr_sources.setdefault(tkey, set()).add(_canon_loc(s_str))
        pairings.append({
            "kind": r_kind,
            "source": src_label,
            "alias": skey,
            "canonical": tkey,
            "target": tkey,
            "confidence": str(rel.get("confidence") or "high"),
            "rationale": str(rel.get("evidence") or f"explicit {r_kind} relationship"),
        })

    for frag_kind, frag in fragment_assessments:
        fkey = frag["_qkey"]
        frag_srcs = [str(s).strip() for s in ((frag.get("statement_sources") or []) + (frag.get("correction_sources") or [])) if str(s).strip()]
        frag_src = frag_srcs[0] if frag_srcs else fkey
        cands: list[tuple[float, dict[str, Any], list[str]]] = []
        for target in canonical_assessment_records:
            sc, rsn = _pair_score(frag, target, frag_kind)
            if sc >= 0.30:
                cands.append((sc, target, rsn))
        cands.sort(key=lambda item: (-item[0], item[1]["_qkey"]))
        if not cands:
            unmatched_fragments.append({
                "kind": f"unmatched_{frag_kind}",
                "source": frag_src,
                "assessment_ref": fkey,
                "counted_as_extra_sitting": False,
                "reason": f"{frag_kind} fragment had no matching primary assessment",
            })
            continue
        best_sc, best_tgt, best_rsn = cands[0]
        if len(cands) >= 2 and (best_sc - cands[1][0]) < 0.12:
            ambiguous_matches.append({
                "kind": f"ambiguous_{frag_kind}_match",
                "source": frag_src,
                "assessment_ref": fkey,
                "candidates": [
                    {
                        "target": c_tgt["_qkey"],
                        "score": round(c_sc, 3),
                        "rationale": "; ".join(c_rsn),
                    }
                    for c_sc, c_tgt, c_rsn in cands
                ],
                "counted_as_extra_sitting": False,
                "status": "needs_review",
            })
            continue

        tkey = best_tgt["_qkey"]
        raw_assessment_aliases[fkey] = tkey
        pair_kind = "continuation_pair" if frag_kind == "continuation" else "correction_pair"
        if frag_kind == "continuation":
            paired_continuation_targets.add(tkey)
            paired_continuation_targets.add(best_tgt["assessment_id"])
            for s in (frag.get("statement_sources") or ()):
                extra_stmt_sources.setdefault(tkey, set()).add(_canon_loc(str(s).strip()))
        else:
            paired_correction_targets.add(tkey)
            paired_correction_targets.add(best_tgt["assessment_id"])
            for s in (frag.get("correction_sources") or ()):
                extra_corr_sources.setdefault(tkey, set()).add(_canon_loc(str(s).strip()))
        pairings.append({
            "kind": pair_kind,
            "source": frag_src,
            "target": tkey,
            "score": round(best_sc, 3),
            "confidence": "high" if best_sc >= 0.70 else "medium",
            "rationale": "; ".join(best_rsn),
        })

    # Repair provisional worker gaps solved by cross-batch pairing
    repaired_gaps: list[dict[str, Any]] = []
    unresolved_gaps: list[dict[str, Any]] = []
    for gap in provisional_gaps:
        g_kind = str(gap.get("kind") or "").casefold()
        g_reason = str(gap.get("reason") or "").casefold()
        g_aid = str(gap.get("assessment_id") or "").strip()
        g_bid = str(gap.get("batch_id") or "").strip()
        g_keys = {g_aid, f"{g_bid}::{g_aid}"} if g_aid else set()
        repaired_by: str | None = None
        if (g_kind == "missing_continuation" or "continuation" in g_reason or "page 2" in g_reason) and (g_keys & paired_continuation_targets):
            repaired_by = "continuation_pair"
        elif (g_kind == "missing_correction" or "correction" in g_reason) and (g_keys & paired_correction_targets):
            repaired_by = "correction_pair"
        if repaired_by:
            repaired_gaps.append({**gap, "repaired_by": repaired_by, "status": "repaired"})
        else:
            unresolved_gaps.append(gap)

    all_akeys = {a["_qkey"] for a in all_assessments}
    assessment_aliases_qkey = flatten_alias_map(raw_assessment_aliases, valid_canonical_ids=all_akeys)

    canonical_assessments: list[dict[str, Any]] = []
    canonical_assessment_records.sort(
        key=lambda a: (
            a.get("year") if _is_int(a.get("year")) else 9999,
            str(a.get("session") or ""),
            str(a.get("type") or ""),
            a["_qkey"],
        )
    )
    for idx, a in enumerate(canonical_assessment_records, start=1):
        cid = f"A{idx:03d}"
        sitting_id = f"SIT{idx:03d}"
        akey_to_cid[a["_qkey"]] = cid
        aliases = [k for k, v in sorted(assessment_aliases_qkey.items()) if v == a["_qkey"]]
        stmt_srcs = sorted(
            {_canon_loc(str(s).strip()) for s in (a.get("statement_sources") or ()) if str(s).strip()}
            | extra_stmt_sources.get(a["_qkey"], set())
        )
        corr_srcs = sorted(
            {_canon_loc(str(s).strip()) for s in (a.get("correction_sources") or ()) if str(s).strip()}
            | extra_corr_sources.get(a["_qkey"], set())
        )
        canonical_assessments.append({
            "canonical_assessment_id": cid,
            "sitting_id": sitting_id,
            "year": a.get("year"),
            "session": a.get("session"),
            "type": a.get("type"),
            "duration_minutes": a.get("duration_minutes", a.get("duration")),
            "instructor": a.get("instructor"),
            "course_edition": a.get("course_edition"),
            "syllabus_period": a.get("syllabus_period"),
            "total_marks": a.get("total_marks"),
            "statement_sources": stmt_srcs,
            "correction_sources": corr_srcs,
            "aliases": aliases,
            "counted_as_sitting": True,
            "raw_refs": [a["_qkey"]],
        })

    for alias_key, target_key in assessment_aliases_qkey.items():
        akey_to_cid[alias_key] = akey_to_cid[target_key]

    assessment_alias_map = {
        alias_k: akey_to_cid[target_k]
        for alias_k, target_k in sorted(assessment_aliases_qkey.items())
    }
    by_canon_aid = {a["canonical_assessment_id"]: a for a in canonical_assessments}

    # Collapse duplicate exercises & subquestions within the same canonical assessment
    ex_by_qkey = {ex["_qkey"]: ex for ex in all_exercises}
    raw_question_aliases: dict[str, str] = {}
    seen_sq_per_assessment: dict[tuple[str, tuple[str, str, str], str], str] = {}
    seen_sq_by_subpart: dict[tuple[str, str], list[tuple[str, str, str, str, set[str]]]] = {}
    canonical_sq_records: list[dict[str, Any]] = []
    sq_qkey_to_cid: dict[str, str] = {}
    all_sq_qkeys = {sq["_qkey"] for sq in all_subquestions}

    for sq in all_subquestions:
        qkey = sq["_qkey"]
        ex = ex_by_qkey.get(sq["_ekey"])
        akey = ex["_akey"] if ex else ""
        canon_aid = akey_to_cid.get(akey, "")
        fp = _prompt_fingerprint(sq)
        subp = str(sq.get("subpart") or "").strip().casefold()
        raw_src = _extract_locator_str(sq.get("source_locator", sq.get("source")))
        tech_norm = _norm_method(str(sq.get("technique") or ""))
        modality = canonical_action_modality(str(sq.get("action") or ""))
        toks = _tokenize_text(str(sq.get("prompt") or ""))
        dedup_key = (canon_aid, fp, subp)
        dup_target: str | None = None
        if canon_aid and fp[0] and dedup_key in seen_sq_per_assessment:
            dup_target = seen_sq_per_assessment[dedup_key]
        elif canon_aid and subp and toks and tech_norm:
            for prev_qkey, prev_src, prev_tech, prev_mod, prev_toks in seen_sq_by_subpart.get((canon_aid, subp), ()):
                if prev_src != raw_src and prev_tech == tech_norm and prev_mod == modality and _jaccard(toks, prev_toks) >= 0.70:
                    dup_target = prev_qkey
                    break
        if dup_target is not None:
            raw_question_aliases[qkey] = dup_target
        else:
            if canon_aid and fp[0]:
                seen_sq_per_assessment[dedup_key] = qkey
            if canon_aid and subp and toks and tech_norm:
                seen_sq_by_subpart.setdefault((canon_aid, subp), []).append((qkey, raw_src, tech_norm, modality, toks))
            canonical_sq_records.append(sq)

    sq_aliases_qkey = flatten_alias_map(raw_question_aliases, valid_canonical_ids=all_sq_qkeys)

    question_bank: list[dict[str, Any]] = []
    canonical_exercises: list[dict[str, Any]] = []
    ekey_to_cid: dict[str, str] = {}
    for idx, ex in enumerate(all_exercises, start=1):
        ekey_to_cid[ex["_qkey"]] = f"E{idx:03d}"
        canonical_exercises.append({
            "canonical_exercise_id": f"E{idx:03d}",
            "canonical_assessment_id": akey_to_cid.get(ex["_akey"]),
            "source_locator": _canon_loc(_extract_locator_str(ex.get("source_locator"))),
            "description": ex.get("description", ""),
            "printed_marks": ex.get("printed_marks"),
            "correction_marks": ex.get("correction_marks"),
            "mark_conflict": bool(ex.get("mark_conflict")),
            "raw_ref": ex["_qkey"],
        })

    held_set = {str(x) for x in (held_ids or ())}
    exp_map = dict(exposure_records or {})
    for idx, sq in enumerate(canonical_sq_records, start=1):
        cid = f"Q{idx:03d}"
        qkey = sq["_qkey"]
        sq_qkey_to_cid[qkey] = cid
        aliases = [k for k, v in sorted(sq_aliases_qkey.items()) if v == qkey]
        ex = ex_by_qkey.get(sq["_ekey"])
        canon_aid = akey_to_cid.get(ex["_akey"], "") if ex else ""
        a_obj = by_canon_aid.get(canon_aid)
        raw_loc = _extract_locator_str(sq.get("source_locator", sq.get("source")))
        canon_loc = _canon_loc(raw_loc)
        canon_sid = loc_to_sid.get(canon_loc, "")
        pages = _extract_pages(sq.get("source_locator", sq.get("source")))
        check_ids = {qkey, sq["subquestion_id"], cid, *aliases}
        if check_ids & held_set:
            exposure_state = "held"
        else:
            found_exp = [str(exp_map[k]).strip().casefold() for k in check_ids if k in exp_map]
            if not found_exp:
                exposure_state = "unknown"
            else:
                precedence = {"held": 5, "attempted": 4, "exposed": 3, "unseen": 2, "unknown": 1}
                exposure_state = max(found_exp, key=lambda st: precedence.get(st, 0))
        question_bank.append({
            "canonical_id": cid,
            "canonical_source_id": canon_sid,
            "canonical_assessment_id": canon_aid or None,
            "canonical_exercise_id": ekey_to_cid.get(sq["_ekey"]),
            "sitting_id": a_obj["sitting_id"] if a_obj else None,
            "source_locator": canon_loc,
            "pages": pages,
            "subpart": sq.get("subpart"),
            "granularity": sq.get("granularity", "question_level" if sq.get("subpart") is None else "subpart"),
            "prompt": sq.get("prompt", ""),
            "action": sq.get("action", ""),
            "technique": sq.get("technique", ""),
            "constraints": copy.deepcopy(sq.get("constraints") or []),
            "printed_marks": sq.get("printed_marks"),
            "correction_marks": sq.get("correction_marks"),
            "mark_conflict": bool(sq.get("mark_conflict")),
            "confidence": sq.get("confidence", "unknown"),
            "aliases": aliases,
            "exposure_state": exposure_state,
            "provisional_scope": sq.get("provisional_scope", "unresolved"),
            "final_scope": "unresolved",
            "scope_reason": sq.get("scope_reason", "awaiting final course_map"),
            "topic_ids": copy.deepcopy(sq["topic_ids"]) if isinstance(sq.get("topic_ids"), list) else [],
            "family_id": None,
            "variant_id": None,
            "prerequisites": [],
            "td_tp_links": [],
            "answers": [],
            "grading": [],
            "raw_refs": [qkey, *aliases],
        })

    for alias_q, target_q in sq_aliases_qkey.items():
        sq_qkey_to_cid[alias_q] = sq_qkey_to_cid[target_q]

    question_alias_map = {
        alias_q: sq_qkey_to_cid[target_q]
        for alias_q, target_q in sorted(sq_aliases_qkey.items())
    }

    # Attach answers and grading records to canonical question_bank entries
    q_by_cid = {q["canonical_id"]: q for q in question_bank}
    for ans in all_answers:
        t_qkey = f"{ans['_batch_id']}::{ans['target_id']}"
        cid = sq_qkey_to_cid.get(t_qkey)
        if cid and cid in q_by_cid:
            q_by_cid[cid]["answers"].append({k: v for k, v in ans.items() if not k.startswith("_")})
    for g in all_grading:
        t_qkey = f"{g['_batch_id']}::{g['target_id']}"
        cid = sq_qkey_to_cid.get(t_qkey)
        if cid and cid in q_by_cid:
            q_by_cid[cid]["grading"].append({k: v for k, v in g.items() if not k.startswith("_")})

    # Reclassify every subquestion against the finalized course_map (B07 / D06 / D07)
    exclusions_log: list[dict[str, Any]] = []
    if course_map is not None:
        _reclassify_against_course_map(question_bank, course_map, exclusions_log)

    # Recompute recurrence_by_sitting using final family_ids (counted once per distinct sitting)
    recurrence_by_sitting: dict[str, list[str]] = {}
    for q in question_bank:
        if q.get("final_scope") == "excluded" and not q.get("excluded_by_guidance"):
            continue
        sit = q.get("sitting_id")
        if not sit:
            continue
        act = str(q.get("action") or "").strip().casefold()
        tech = str(q.get("technique") or "").strip().casefold()
        fam_key = str(q.get("family_id") or q.get("historical_family_id") or "") or (f"{act}:{tech}" if act and tech else tech or q["canonical_id"])
        sits = recurrence_by_sitting.setdefault(fam_key, [])
        if sit not in sits:
            sits.append(sit)
    for sits in recurrence_by_sitting.values():
        sits.sort()

    # Check Stage 2 planning readiness blockers
    planning_blockers = _compute_planning_blockers(question_bank, course_map)
    planning_blocked = len(planning_blockers) > 0

    # Three-unit coverage reconciliation distinguishing accounted vs readable vs verified
    coverage, quarantined_gaps = _reconcile_three_unit_coverage(
        source_groups=source_groups,
        source_alias_map=source_alias_map,
        all_locators=all_locators,
        assigned_span_records=assigned_span_records,
        completed_span_records=completed_span_records,
        all_assessments=all_assessments,
        canonical_assessments=canonical_assessments,
        all_subquestions=all_subquestions,
        question_bank=question_bank,
        ambiguous_matches=ambiguous_matches,
        unmatched_fragments=unmatched_fragments,
        unresolved_gaps=unresolved_gaps,
        paired_correction_count=len(paired_correction_targets & {a["_qkey"] for a in canonical_assessment_records}),
        retake_copies_collapsed=retake_copies_collapsed,
        planning_blocked=planning_blocked,
    )

    reconciled: dict[str, Any] = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "stage": 2,
        "raw_returns": raw_returns,
        "evidence_slices": _evidence_slices(coverage, byte_hashes, question_bank),
        "source_groups": source_groups,
        "assessments": canonical_assessments,
        "exercises": canonical_exercises,
        "question_bank": question_bank,
        "alias_map": {
            "sources": source_alias_map,
            "assessments": assessment_alias_map,
            "questions": question_alias_map,
        },
        "question_similarity_links": question_similarity_links,
        "pairings": pairings,
        "ambiguous_matches": ambiguous_matches,
        "unmatched_fragments": unmatched_fragments,
        "provisional_gaps": provisional_gaps,
        "repaired_gaps": repaired_gaps,
        "unresolved_gaps": unresolved_gaps,
        "quarantined_gaps": quarantined_gaps,
        "mark_conflicts": mark_conflicts,
        "exclusions": exclusions_log,
        "recurrence_by_sitting": recurrence_by_sitting,
        "coverage": coverage,
        "planning_blocked": planning_blocked,
        "planning_blockers": planning_blockers,
    }

    if write and root is not None:
        canonical_root = subject_state.resolve_subject_root(root)
        state_dir = subject_state.ensure_state_dir(canonical_root)
        raw_dir = state_dir / "evidence" / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        for idx, raw in enumerate(raw_returns):
            bid = raw.get("batch_id")
            if not _is_nonempty_str(bid) and isinstance(raw.get("batch"), dict):
                bid = raw["batch"].get("batch_id")
            safe_bid = _safe_id(str(bid or f"B{idx + 1:02d}"))
            subject_state.atomic_write_json(raw_dir / f"{safe_bid}.json", raw)
        subject_state.atomic_write_json(state_dir / "evidence" / "reconciled.json", reconciled)

    return reconciled


def _norm_method(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.strip().casefold()).strip("_")


def _slug_id(value: str, fallback: str = "general") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().casefold()).strip("-")
    return slug or fallback


def _reclassify_against_course_map(
    question_bank: list[dict[str, Any]],
    course_map: dict[str, Any],
    exclusions_log: list[dict[str, Any]],
) -> None:
    topics = [t for t in (course_map.get("topics") or ()) if isinstance(t, dict)]
    topics_by_id = {str(t["topic_id"]): t for t in topics if _is_nonempty_str(t.get("topic_id"))}
    in_scope_topics = [t for t in topics if not t.get("excluded")]
    excluded_topics = [t for t in topics if t.get("excluded")]
    explicit_exclusions = [e for e in (course_map.get("exclusions") or ()) if isinstance(e, dict)]
    global_td_tp = [l for l in (course_map.get("td_tp_links") or ()) if isinstance(l, dict)]

    # Index supporting techniques declared on in-scope topics
    supporting_index: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for t in in_scope_topics:
        for st in (t.get("supporting_techniques") or ()):
            if isinstance(st, str) and st.strip():
                supporting_index[_norm_method(st)] = (t, {"technique": st, "reason": f"supporting technique for {t['topic_id']}"})
            elif isinstance(st, dict) and _is_nonempty_str(st.get("technique")):
                supporting_index[_norm_method(str(st["technique"]))] = (t, st)

    for q in question_bank:
        tech_raw = str(q.get("technique") or "").strip()
        tech_norm = _norm_method(tech_raw)
        action_raw = str(q.get("action") or "").strip()
        prompt_text = str(q.get("prompt") or "")
        q_tokens = _tokenize_text(f"{prompt_text} {tech_raw.replace('_', ' ')} {action_raw.replace('_', ' ')}")

        # 1. Check narrow supporting technique first (survives even if parent topic is excluded)
        if tech_norm and tech_norm in supporting_index:
            owner_topic, st_meta = supporting_index[tech_norm]
            tid = str(owner_topic["topic_id"])
            parent_excl_id = st_meta.get("parent_excluded_topic")
            parent_excl_reason = ""
            if parent_excl_id and str(parent_excl_id) in topics_by_id:
                parent_excl_reason = str(topics_by_id[str(parent_excl_id)].get("exclusion_reason") or "parent topic excluded")
            base_reason = str(st_meta.get("reason") or f"required by {tid}")
            scope_reason = f"retained narrowly as supporting technique for {tid}: {base_reason}"
            if parent_excl_reason:
                scope_reason = f"{scope_reason} (parent {parent_excl_id} excluded: {parent_excl_reason})"
            links = _matching_td_tp_links(owner_topic, global_td_tp, tech_norm)
            q["final_scope"] = "supporting_technique"
            q["excluded_by_course_map"] = False
            q["scope_reason"] = scope_reason
            q["topic_ids"] = [tid]
            q["prerequisites"] = sorted({str(p) for p in (owner_topic.get("prerequisites") or ())})
            q["td_tp_links"] = links
            q["family_id"] = q.get("family_id") or f"FAM-{canonical_action_modality(action_raw)}-{_slug_id(tech_raw)}"
            q["variant_id"] = q.get("variant_id") or _derive_variant_id(q)
            q["mark_reassignment"] = "none"
            exclusions_log.append({
                "canonical_id": q["canonical_id"],
                "disposition": "supporting_technique",
                "reason": scope_reason,
                "parent_excluded_topic": parent_excl_id,
                "printed_marks": q.get("printed_marks"),
                "mark_reassignment": "none",
            })
            continue

        # 2. Check explicit exclusions and excluded topics (overrides worker provisional in_scope)
        assigned = {
            tid.strip() for tid in q["topic_ids"] if _is_nonempty_str(tid) and tid.strip() in topics_by_id
        }
        excl_detail = _match_exclusion_detail(q_tokens, tech_norm, excluded_topics, explicit_exclusions, assigned)
        if excl_detail is not None:
            excl_reason = excl_detail["reason"]
            excl_source = excl_detail["exclusion_source"]
            excl_by_guidance = bool(excl_detail["excluded_by_guidance"])
            hist_tids = [excl_detail["topic_id"]] if excl_detail["topic_id"] else []
            hist_fid = q.get("family_id") or (
                f"FAM-{canonical_action_modality(action_raw)}-{_slug_id(tech_raw)}"
                if (action_raw or tech_raw)
                else None
            )
            q["final_scope"] = "excluded"
            q["excluded_by_course_map"] = True
            q["exclusion_source"] = excl_source
            q["excluded_by_guidance"] = excl_by_guidance
            q["historical_topic_ids"] = hist_tids
            q["historical_family_id"] = hist_fid
            q["historical_variant_id"] = q.get("variant_id") or _derive_variant_id(q)
            q["scope_reason"] = f"excluded by finalized course map: {excl_reason}"
            q["topic_ids"] = []
            q["prerequisites"] = []
            q["td_tp_links"] = []
            q["mark_reassignment"] = "none"
            exclusions_log.append({
                "canonical_id": q["canonical_id"],
                "disposition": "excluded",
                "reason": q["scope_reason"],
                "exclusion_source": excl_source,
                "excluded_by_guidance": excl_by_guidance,
                "historical_topic_ids": hist_tids,
                "historical_family_id": hist_fid,
                "printed_marks": q.get("printed_marks"),
                "mark_reassignment": "none",
            })
            continue

        # 3. Prefer known question assignments over shared methods or title words.
        matched_topics = [t for t in in_scope_topics if t.get("topic_id") in assigned]
        if not matched_topics:
            for t in in_scope_topics:
                req_methods = {_norm_method(str(m)) for m in (t.get("required_methods") or ()) if _is_nonempty_str(m)}
                if tech_norm and tech_norm in req_methods:
                    matched_topics.append(t)
        if not matched_topics:
            for t in in_scope_topics:
                title_toks = _tokenize_text(str(t.get("title") or ""))
                if title_toks and len(title_toks & q_tokens) >= min(2, len(title_toks)):
                    matched_topics.append(t)

        if matched_topics:
            tids = sorted({str(t["topic_id"]) for t in matched_topics})
            prereqs = sorted({str(p) for t in matched_topics for p in (t.get("prerequisites") or ())})
            links: list[dict[str, Any]] = []
            seen_link_keys: set[str] = set()
            for t in matched_topics:
                for lnk in _matching_td_tp_links(t, global_td_tp, tech_norm):
                    lk = str(lnk.get("td_id") or lnk.get("tp_id") or lnk.get("locator") or "")
                    if lk not in seen_link_keys:
                        seen_link_keys.add(lk)
                        links.append(lnk)
            q["final_scope"] = "in_scope"
            q["excluded_by_course_map"] = False
            q["scope_reason"] = f"matched finalized course map topic(s): {', '.join(tids)}"
            q["topic_ids"] = tids
            q["prerequisites"] = prereqs
            q["td_tp_links"] = links
            q["family_id"] = q.get("family_id") or f"FAM-{canonical_action_modality(action_raw)}-{_slug_id(tech_raw)}"
            q["variant_id"] = q.get("variant_id") or _derive_variant_id(q)
            if not links:
                q["td_tp_unmatched_reason"] = "no matching TD/TP link in course map"
        else:
            q["final_scope"] = "unresolved"
            q["excluded_by_course_map"] = False
            q["scope_reason"] = "no matching topic or exclusion rule in finalized course map"
            q["topic_ids"] = []
            q["prerequisites"] = []
            q["td_tp_links"] = []
            q["unmatched_reason"] = "requires parent classification or explicit exclusion"


def _is_guidance_rule(rule: dict[str, Any]) -> bool:
    if rule.get("excluded_by_guidance") is True:
        return True
    src = str(rule.get("exclusion_source") or "").strip().casefold()
    return src == "exam_guidance"


def _match_exclusion_detail(
    q_tokens: set[str],
    tech_norm: str,
    excluded_topics: list[dict[str, Any]],
    explicit_exclusions: list[dict[str, Any]],
    assigned: set[str] | None = None,
) -> dict[str, Any] | None:
    for t in excluded_topics:
        req = {_norm_method(str(m)) for m in (t.get("required_methods") or ()) if _is_nonempty_str(m)}
        title_toks = _tokenize_text(str(t.get("title") or ""))
        if assigned:
            matches = t.get("topic_id") in assigned
        else:
            matches = (tech_norm and tech_norm in req) or (title_toks and title_toks.issubset(q_tokens))
        if matches:
            by_guidance = _is_guidance_rule(t)
            return {
                "reason": str(t.get("exclusion_reason") or f"excluded topic {t.get('topic_id')}"),
                "topic_id": str(t.get("topic_id") or "").strip() or None,
                "exclusion_source": "exam_guidance" if by_guidance else "course_map",
                "excluded_by_guidance": by_guidance,
            }
    for ex in explicit_exclusions:
        reason = str(ex.get("reason") or f"excluded target {ex.get('target')}")
        target_toks = _tokenize_text(str(ex.get("target") or ""))
        matched = bool(target_toks and target_toks.issubset(q_tokens))
        if not matched:
            for kw in (ex.get("keywords") or ()):
                kw_toks = _tokenize_text(str(kw))
                if kw_toks and kw_toks.issubset(q_tokens):
                    matched = True
                    break
        if matched:
            by_guidance = _is_guidance_rule(ex)
            return {
                "reason": reason,
                "topic_id": str(ex.get("topic_id") or "").strip() or None,
                "exclusion_source": "exam_guidance" if by_guidance else "course_map",
                "excluded_by_guidance": by_guidance,
            }
    return None


def _match_exclusion(
    q_tokens: set[str],
    tech_norm: str,
    excluded_topics: list[dict[str, Any]],
    explicit_exclusions: list[dict[str, Any]],
) -> str | None:
    detail = _match_exclusion_detail(q_tokens, tech_norm, excluded_topics, explicit_exclusions)
    return detail["reason"] if detail is not None else None


def _matching_td_tp_links(
    topic: dict[str, Any],
    global_td_tp: list[dict[str, Any]],
    tech_norm: str,
) -> list[dict[str, Any]]:
    tid = str(topic.get("topic_id") or "")
    candidates: list[dict[str, Any]] = []
    for lnk in (topic.get("td_links") or ()):
        if isinstance(lnk, dict):
            candidates.append(copy.deepcopy(lnk))
    for lnk in (topic.get("tp_links") or ()):
        if isinstance(lnk, dict):
            candidates.append(copy.deepcopy(lnk))
    for lnk in global_td_tp:
        if str(lnk.get("topic_id") or "") == tid:
            candidates.append(copy.deepcopy(lnk))
    if tech_norm:
        narrow = [
            lnk
            for lnk in candidates
            if tech_norm in {_norm_method(str(m)) for m in (lnk.get("methods") or ()) if _is_nonempty_str(m)}
        ]
        if narrow:
            return narrow
    return candidates


def _derive_variant_id(q: dict[str, Any]) -> str:
    constraints = [str(c).strip() for c in (q.get("constraints") or ()) if str(c).strip()]
    if constraints:
        return f"VAR-{_slug_id('-'.join(constraints[:2]))}"
    return "VAR-base"


def _compute_planning_blockers(
    question_bank: list[dict[str, Any]],
    course_map: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    blockers: list[dict[str, Any]] = []
    if course_map is None:
        blockers.append({
            "code": "missing_course_map",
            "message": "Finalized course_map is required for Stage 2 reclassification before planning.",
        })
        return blockers

    required_fields = (
        "canonical_id",
        "canonical_source_id",
        "exposure_state",
        "final_scope",
        "scope_reason",
        "topic_ids",
        "family_id",
        "variant_id",
        "prerequisites",
        "td_tp_links",
    )
    for q in question_bank:
        scope = q.get("final_scope")
        if scope == "excluded":
            continue
        if scope == "unresolved":
            blockers.append({
                "code": "unresolved_eligible_item",
                "canonical_id": q.get("canonical_id"),
                "message": f"Eligible item {q.get('canonical_id')} remains unresolved after course-map reclassification.",
            })
            continue
        missing = [
            f
            for f in required_fields
            if q.get(f) is None or (isinstance(q.get(f), str) and not q.get(f).strip())
        ]
        if missing:
            blockers.append({
                "code": "incomplete_stage2_fields",
                "canonical_id": q.get("canonical_id"),
                "fields": missing,
                "message": f"Eligible item {q.get('canonical_id')} missing required Stage 2 fields: {', '.join(missing)}.",
            })
    return blockers


def assert_planning_ready(reconciled: dict[str, Any]) -> None:
    """Raise ReconciliationBlockedError if required Stage 2 reconciliation is incomplete."""
    blockers = list(reconciled.get("planning_blockers") or ())
    if reconciled.get("planning_blocked") or blockers:
        raise ReconciliationBlockedError(blockers)


def _reconcile_three_unit_coverage(
    *,
    source_groups: dict[str, dict[str, Any]],
    source_alias_map: dict[str, str],
    all_locators: set[str],
    assigned_span_records: list[dict[str, Any]],
    completed_span_records: list[dict[str, Any]],
    all_assessments: list[dict[str, Any]],
    canonical_assessments: list[dict[str, Any]],
    all_subquestions: list[dict[str, Any]],
    question_bank: list[dict[str, Any]],
    ambiguous_matches: list[dict[str, Any]],
    unmatched_fragments: list[dict[str, Any]],
    unresolved_gaps: list[dict[str, Any]],
    paired_correction_count: int,
    retake_copies_collapsed: int,
    planning_blocked: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    def _canon(loc: str) -> str:
        return source_alias_map.get(loc, loc)

    # Track per-canonical-source page dispositions
    assigned_pages: dict[str, set[int]] = {}
    for sp in assigned_span_records:
        src = _canon(_extract_locator_str(sp))
        if not src:
            continue
        pages = _span_pages(sp)
        if pages:
            assigned_pages.setdefault(src, set()).update(pages)
    for grp in source_groups.values():
        loc = grp["canonical_locator"]
        pg_cnt = grp.get("pages")
        if _is_int(pg_cnt) and pg_cnt >= 1:
            assigned_pages.setdefault(loc, set()).update(range(1, int(pg_cnt) + 1))

    disp_by_page: dict[tuple[str, int], str] = {}
    disp_by_file: dict[str, str] = {}
    span_dispositions: list[dict[str, Any]] = []
    quarantined_gaps: list[dict[str, Any]] = []

    for sp in completed_span_records:
        src = _canon(_extract_locator_str(sp))
        disp = str(sp.get("disposition") or "gap").strip().casefold()
        pages = _span_pages(sp)
        entry = {
            "source": src,
            "pages": sp.get("pages"),
            "disposition": disp,
            "accounted_for": disp in VALID_SPAN_DISPOSITIONS,
            "readable": disp in {"extracted", "covered"},
            "verified": disp in {"extracted", "covered"} and not planning_blocked,
        }
        span_dispositions.append(entry)
        if pages:
            for p in pages:
                disp_by_page[(src, p)] = disp
        elif src:
            disp_by_file[src] = disp
        if disp in {"unreadable", "gap"}:
            quarantined_gaps.append({
                "source": src,
                "pages": sp.get("pages"),
                "disposition": disp,
                "coverage_impact": "cannot verify presence or absence on affected span",
            })

    total_pages = 0
    accounted_pages = 0
    readable_pages = 0
    verified_pages = 0
    unreadable_pages = 0
    excluded_pages = 0
    duplicate_pages = 0
    gap_pages = 0
    unaccounted_pages = 0

    accounted_files = 0
    readable_files = 0
    verified_files = 0
    unreadable_files = 0
    unaccounted_files = 0

    for grp in source_groups.values():
        loc = grp["canonical_locator"]
        pgs = sorted(assigned_pages.get(loc, set()))
        if not pgs:
            d = disp_by_file.get(loc)
            if d in VALID_SPAN_DISPOSITIONS:
                accounted_files += 1
                if d in {"extracted", "covered"}:
                    readable_files += 1
                    if not planning_blocked:
                        verified_files += 1
                elif d == "unreadable":
                    unreadable_files += 1
            else:
                unaccounted_files += 1
            continue
        total_pages += len(pgs)
        f_accounted = bool(pgs)
        f_readable = bool(pgs)
        f_verified = bool(pgs)
        f_has_unreadable = False
        for p in pgs:
            d = disp_by_page.get((loc, p))
            if d is None:
                unaccounted_pages += 1
                f_accounted = False
                f_readable = False
                f_verified = False
            elif d in VALID_SPAN_DISPOSITIONS:
                accounted_pages += 1
                if d in {"extracted", "covered"}:
                    readable_pages += 1
                    if not planning_blocked:
                        verified_pages += 1
                    else:
                        f_verified = False
                elif d == "unreadable":
                    unreadable_pages += 1
                    f_readable = False
                    f_verified = False
                    f_has_unreadable = True
                elif d == "excluded":
                    excluded_pages += 1
                    f_readable = False
                    f_verified = False
                elif d == "duplicate":
                    duplicate_pages += 1
                    f_readable = False
                    f_verified = False
                elif d == "gap":
                    gap_pages += 1
                    f_readable = False
                    f_verified = False
        if f_accounted:
            accounted_files += 1
        else:
            unaccounted_files += 1
        if f_readable:
            readable_files += 1
        if f_verified:
            verified_files += 1
        if f_has_unreadable:
            unreadable_files += 1

    for ug in unresolved_gaps:
        quarantined_gaps.append({
            **ug,
            "disposition": str(ug.get("disposition") or "gap"),
            "coverage_impact": "unresolved gap disclosed; affects coverage completeness",
        })

    is_complete = (
        unaccounted_files == 0
        and unaccounted_pages == 0
        and unreadable_pages == 0
        and gap_pages == 0
        and not unresolved_gaps
        and not ambiguous_matches
        and not unmatched_fragments
        and not planning_blocked
    )

    by_type: dict[str, int] = {}
    for a in canonical_assessments:
        t = str(a.get("type") or "unknown").strip().casefold()
        by_type[t] = by_type.get(t, 0) + 1

    coverage = {
        "sources": {
            "total_files": len(source_groups),
            "total_raw_files": len(all_locators),
            "duplicate_files": len(source_alias_map),
            "accounted_files": accounted_files,
            "readable_files": readable_files,
            "verified_files": verified_files,
            "unreadable_files": unreadable_files,
            "unaccounted_files": unaccounted_files,
            "total_pages": total_pages,
            "accounted_pages": accounted_pages,
            "readable_pages": readable_pages,
            "verified_pages": verified_pages,
            "unreadable_pages": unreadable_pages,
            "excluded_pages": excluded_pages,
            "duplicate_pages": duplicate_pages,
            "gap_pages": gap_pages,
            "unaccounted_pages": unaccounted_pages,
        },
        "assessments": {
            "total_raw_records": len(all_assessments),
            "distinct_assessments": len(canonical_assessments),
            "ambiguous_uncounted": len(ambiguous_matches),
            "correction_only_paired": paired_correction_count,
            "retake_copies_collapsed": retake_copies_collapsed,
            "by_type": by_type,
        },
        "subquestions": {
            "total_raw_records": len(all_subquestions),
            "distinct_subquestions": len(question_bank),
            "in_scope": sum(1 for q in question_bank if q.get("final_scope") == "in_scope"),
            "supporting_technique": sum(1 for q in question_bank if q.get("final_scope") == "supporting_technique"),
            "excluded": sum(1 for q in question_bank if q.get("final_scope") == "excluded"),
            "unresolved": sum(1 for q in question_bank if q.get("final_scope") == "unresolved"),
            "unknown_marks_count": sum(1 for q in question_bank if q.get("printed_marks") is None),
        },
        "span_dispositions": span_dispositions,
        "status": "complete" if is_complete else "partial",
    }
    return (coverage, quarantined_gaps)


def _load_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Two-stage evidence validation and reconciliation (D06, D07).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_s1 = sub.add_parser("validate-stage1", help="Validate a single Stage 1 worker return.")
    p_s1.add_argument("--input", required=True, help="Path to Stage 1 JSON payload.")
    p_s1.add_argument("--root", default=None, help="Optional explicit subject root.")
    p_s1.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_rc = sub.add_parser("receipt", help="Format a compact spoiler-safe batch receipt.")
    p_rc.add_argument("--input", required=True, help="Path to Stage 1 payload or validation result JSON.")
    p_rc.add_argument("--reserved", default=None, help="Optional JSON list of reserved question/answer IDs.")
    p_rc.add_argument("--root", default=None, help="Optional explicit subject root.")

    p_rec = sub.add_parser("reconcile", help="Run global Stage 2 reconciliation across batches.")
    p_rec.add_argument("--inputs", nargs="+", required=True, help="Stage 1 JSON files.")
    p_rec.add_argument("--inventory", default=None, help="Path to inventory.json.")
    p_rec.add_argument("--course-map", default=None, dest="course_map", help="Path to course-map.json.")
    p_rec.add_argument("--root", default=None, help="Optional explicit subject root.")
    p_rec.add_argument("--write", action="store_true", help="Persist raw returns and reconciled.json.")
    p_rec.add_argument("--owner-role", default="parent", dest="owner_role", help="Caller role for sole-writer check.")
    p_rec.add_argument("--json", action="store_true", help="Emit JSON output.")

    p_cr = sub.add_parser("check-ready", help="Check whether reconciled evidence satisfies Stage 2 planning gate.")
    p_cr.add_argument("--input", default=None, help="Path to reconciled.json (defaults to <root>/.exam-prep/evidence/reconciled.json).")
    p_cr.add_argument("--root", default=None, help="Optional explicit subject root.")
    p_cr.add_argument("--json", action="store_true", help="Emit JSON output.")

    args = parser.parse_args(argv)

    if args.command == "validate-stage1":
        if args.root is not None:
            subject_state.resolve_subject_root(args.root)
        res = validate_stage1_return(_load_json(args.input))
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"{res['batch_id']}: {res['status']} ({len(res['repairs'])} repair(s))")
        return 0 if res["valid"] else 1

    if args.command == "receipt":
        if args.root is not None:
            subject_state.resolve_subject_root(args.root)
        reserved = set(_load_json(args.reserved)) if args.reserved else None
        print(format_batch_receipt(_load_json(args.input), reserved_ids=reserved))
        return 0

    if args.command == "reconcile":
        canonical_root = subject_state.resolve_subject_root(args.root) if args.root is not None or args.write else None
        inputs = [_load_json(p) for p in args.inputs]
        inv = _load_json(args.inventory) if args.inventory else None
        cm = _load_json(args.course_map) if args.course_map else None
        rec = reconcile_stage2(
            inputs,
            inventory=inv,
            course_map=cm,
            root=canonical_root,
            write=bool(args.write),
            owner_role=args.owner_role,
        )
        if args.json:
            print(json.dumps(rec, ensure_ascii=False, indent=2))
        else:
            print(f"Stage 2 reconciliation: coverage={rec['coverage']['status']} planning_blocked={rec['planning_blocked']}")
        return 0 if not rec["planning_blocked"] else 2

    if args.command == "check-ready":
        if args.input:
            in_path = Path(args.input)
        else:
            canonical_root = subject_state.resolve_subject_root(args.root)
            in_path = canonical_root / RECONCILED_REL
        rec = _load_json(in_path)
        ready = not bool(rec.get("planning_blocked")) and not bool(rec.get("planning_blockers"))
        payload = {"ready": ready, "blockers": list(rec.get("planning_blockers") or ())}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("ready" if ready else f"blocked ({len(payload['blockers'])} blocker(s))")
        return 0 if ready else 2

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
