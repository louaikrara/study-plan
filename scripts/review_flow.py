"""Fresh planner matching, independent review challenge, adjudication, and final-check routing (D13)."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

try:
    from scripts import checkpoints, intake, subject_state, synthesis
except ImportError:
    import checkpoints
    import intake
    import subject_state
    import synthesis

REVIEW_FLOW_SCHEMA_VERSION = "1.2.0"
SEMANTIC_DIGEST_SCHEMA_VERSION = "1.0.0"
PLANNING_PROFILE_FIELDS: tuple[str, ...] = (
    "exam_guidance",
    "scope_topics",
    "exam_format",
    "professor_messages",
    "instructor_continuity",
    "excluded",
    "exclusions",
    "mastered_topics",
    "output_language",
    "language_mix_instructions",
)
NON_SEMANTIC_KEYS: frozenset[str] = frozenset({
    "recorded_at",
    "created_at",
    "updated_at",
    "modified_at",
    "generated_at",
    "built_at",
    "applied_at",
    "validated_at",
    "reviewed_at",
    "verified_at",
    "cleaned_at",
    "started_at",
    "finished_at",
    "completed_at",
    "last_checked_at",
    "timestamp",
    "timestamps",
    "run_id",
    "attempt_id",
    "context_id",
    "planner_context_id",
    "reviewer_context_id",
    "lineage_id",
    "worker_id",
    "elapsed_s",
    "elapsed_seconds",
    "duration_s",
    "duration_seconds",
    "wall_time_s",
    "measured_elapsed",
    "run_metadata",
    "bookkeeping",
    "host_metadata",
    "provider_usage",
    "recorded_by",
    "generated_by",
    "owner_role",
})
TASK_PROGRESS_KEYS: frozenset[str] = frozenset({"checked", "notes"})
LOCATOR_STR_KEYS: frozenset[str] = frozenset({"file", "locator", "source_locator"})
LOCATOR_LIST_KEYS: frozenset[str] = frozenset({"statement_sources", "source_locators", "unreadable_sources"})
SEMANTIC_ARTIFACT_KEYS: tuple[str, ...] = (
    "study_plan",
    "prerequisite_graph",
    "selection_rationale",
    "synthesis",
    "profile",
)
PLANNING_DIR_REL = ".exam-prep/planning"
PLANNER_DISPATCH_REL = f"{PLANNING_DIR_REL}/planner-dispatch.json"
REVIEWER_BUNDLE_REL = f"{PLANNING_DIR_REL}/reviewer-bundle.json"
REVIEW_FINDINGS_REL = f"{PLANNING_DIR_REL}/review.json"
DECISIONS_REL = f"{PLANNING_DIR_REL}/decisions.json"
DECISIONS_MD_REL = f"{PLANNING_DIR_REL}/decisions.md"
FINAL_CHECK_REL = f"{PLANNING_DIR_REL}/final-check.json"

FINDING_REQUIRED_FIELDS: tuple[str, ...] = (
    "id",
    "impact",
    "location",
    "evidence",
    "smallest_fix",
    "time_cut",
)
SIMPLIFIED_FINDING_REQUIRED_FIELDS: tuple[str, ...] = (
    "id",
    "impact",
    "location",
    "evidence",
    "smallest_fix",
)
CHALLENGE_AREAS: tuple[str, ...] = (
    "priority_evidence",
    "missing_combinations",
    "eligibility_denominators",
    "duplicate_handling",
    "prerequisites",
    "workload_feasibility",
    "math_correctness",
    "method_restrictions",
    "td_tp_transfer",
    "source_locations",
    "mock_leakage",
    "mark_totals",
    "strategy_fit",
)
SIMPLIFIED_CHALLENGE_AREAS: tuple[str, ...] = (
    "priority_evidence",
    "missing_combinations",
    "eligibility_denominators",
    "duplicate_handling",
    "prerequisites",
    "guidance_and_exclusions",
    "task_selection_and_locators",
    "math_correctness",
    "method_restrictions",
    "td_tp_transfer",
    "source_locations",
    "evidence_gaps",
    "reading_minimality",
)
READING_MINIMALITY_CHECKS: tuple[str, ...] = (
    "shorten_passage",
    "remove_unneeded_reading",
    "replace_with_tighter_passage",
)
REVIEW_AUDITS: tuple[str, ...] = (
    "evidence",
    "foundations",
    "minimality",
    "coverage",
    "progression",
)
AUDIT_STATUSES: tuple[str, ...] = ("pass", "fail")
AUDIT_SUBCHECKS: dict[str, tuple[str, ...]] = {
    "evidence": (
        "recurrence_counts",
        "question_type_merges",
        "denominators",
        "old_syllabus_weighting",
        "source_citations",
    ),
    "foundations": (
        "beginner_reachability",
        "mastered_topics",
        "inline_evidence_gaps",
    ),
    "minimality": READING_MINIMALITY_CHECKS,
    "coverage": (
        "important_skills",
        "missed_variants",
        "td_tp_transformations",
        "distinct_learning_value",
        "repetitive_drills_excluded",
    ),
    "progression": (
        "essential_to_excellence_order",
        "prerequisites_before_dependents",
        "cleanest_learning_order",
    ),
}
AUDIT_DESCRIPTIONS: dict[str, str] = {
    "evidence": (
        "Verify recurrence counts, question type merges, readable denominators, "
        "old-syllabus weighting exclusions, and source citations against raw, excluded, and merged subparts."
    ),
    "foundations": (
        "Verify a complete beginner can reach every study task using only preceding material, "
        "declared mastered topics, or inline missing-foundation evidence gaps."
    ),
    "minimality": (
        "Verify every assigned reading is as short as sufficient without redundancy, "
        "covering shorten_passage, remove_unneeded_reading, and replace_with_tighter_passage."
    ),
    "coverage": (
        "Verify no important skills, meaningful variants, TD/TP transformations, or distinct-learning-value "
        "exercises are missing and unexcused repetitive drills are excluded."
    ),
    "progression": (
        "Verify the cleanest learning order across Essential (80/20) and Road to Excellence "
        "with prerequisites placed before dependent study tasks."
    ),
}
RETIRED_PLANNING_TASK_KINDS: frozenset[str] = frozenset({
    "diagnostic",
    "mock",
    "solution",
    "marking_guide",
    "reserved_mock",
})
RETIRED_PLANNING_DRAFT_KEYS: frozenset[str] = frozenset({
    "daily_totals",
    "budget_by_day",
    "availability_windows",
    "mocks",
    "reserved_questions",
    "protected_ids",
    "solutions",
    "diagnostics",
})
FAMILY_AUDIT_CHECKS: tuple[str, ...] = (
    "false_merges",
    "missed_variants",
    "old_syllabus_weighting",
    "denominator_membership",
    "td_tp_transformations",
)
ADJUDICATION_DISPOSITIONS: tuple[str, ...] = ("accept", "modify", "reject")
FINAL_CHECK_POLICIES: tuple[str, ...] = ("automatic", "always", "scripts_only")
HIGH_RISK_CONDITIONS: tuple[str, ...] = (
    "disputed_math",
    "difficult_math",
    "major_revision",
    "uncertain_coverage",
    "complex_mock",
)
FINAL_CHECK_OUTCOMES: frozenset[str] = frozenset({
    "passed",
    "findings_reported",
    "failed",
    "unavailable",
    "timed_out",
    "retry_approved",
})
FINAL_CHECK_BUNDLE_KEYS: tuple[str, ...] = (
    "effective_profile",
    "ranked_families",
    "decisions",
    "staged_plan",
    "checklists",
    "source_refs",
    "deterministic_results",
)
ACTION_TO_STAGE: dict[str, str] = {
    "build_checklist": "adjudicated_plan",
    "checklist_build": "adjudicated_plan",
    "publish": "checklists",
    "publish_outputs": "checklists",
}
_SELF_EVAL_KEYS: frozenset[str] = frozenset({
    "self_evaluation",
    "self_eval",
    "self_assessment",
    "self_review",
    "self_critique",
    "self_rating",
    "planner_self_check",
    "planner_self_evaluation",
    "planner_confidence",
    "planner_notes",
    "confidence_score",
    "quality_score",
})
_SELF_EVAL_HEADING_RE = re.compile(
    r"(?im)^(#{1,6})\s+(?:planner\s+)?self[\s_-]*(?:evaluation|eval|assessment|review|check|critique)\b[^\n]*$"
)
_VAGUE_EVIDENCE_TOKENS: frozenset[str] = frozenset({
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
    "tbd",
})
_AUDIT_VAGUE_TOKENS: frozenset[str] = _VAGUE_EVIDENCE_TOKENS | frozenset({
    "looks fine",
    "looks ok",
    "looks okay",
    "looks good to me",
    "all good",
    "fine",
    "good",
    "seems good",
    "seems fine",
    "verified",
    "all verified",
    "done",
    "yes",
    "approved",
    "no problem",
    "no problems",
    "works",
    "correct",
    "placeholder",
    "todo",
    "xxx",
    "same as above",
    "ditto",
})
_AUDIT_FILLER_WORDS: frozenset[str] = frozenset({
    "ok", "okay", "good", "fine", "pass", "passed", "clean", "checked",
    "verified", "done", "yes", "none", "na", "nil", "lgtm", "tbd", "todo", "xxx",
})
_AUDIT_PLACEHOLDER_PREFIX_RE = re.compile(r"(?i)^(?:todo|tbd|placeholder|xxx)(?:\s*[:\-]|\s+check\b|\s*$)")


class _AuditValidationResult(NamedTuple):
    audits: dict[str, Any]
    missing_audits: list[str]
    missing_subchecks: dict[str, list[str]]
    failing_audits: list[str]
    all_passed: bool | None


def _load_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _load_json_strict(path: Path, rel_label: str) -> Any:
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid JSON in {rel_label}: {exc}") from exc
    if not isinstance(loaded, (dict, list)):
        raise ValueError(f"Semantic artifact {rel_label} must be a JSON object or array.")
    return loaded


def _normalize_semantic_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): _normalize_semantic_value(v)
            for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
            if str(k).strip().casefold() not in NON_SEMANTIC_KEYS
        }
    if isinstance(value, list):
        return [_normalize_semantic_value(item) for item in value]
    if isinstance(value, tuple):
        return [_normalize_semantic_value(item) for item in value]
    return value


def canonical_semantic_json(payload: Any) -> str:
    """Serialize payload canonically with timestamps and run-bookkeeping metadata removed."""
    return json.dumps(
        _normalize_semantic_value(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def semantic_sha256(payload: Any) -> str:
    """Return canonical SHA-256 hex digest of payload after non-semantic normalization."""
    return hashlib.sha256(canonical_semantic_json(payload).encode("utf-8")).hexdigest()


def _extract_planning_profile(profile: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(profile, dict):
        return {}
    return {
        key: profile[key]
        for key in PLANNING_PROFILE_FIELDS
        if key in profile and profile[key] is not None
    }


def _strip_study_plan_progress(value: Any) -> Any:
    """Remove student-progress fields (checked, notes) from study-plan task objects only."""
    if not isinstance(value, dict):
        return value
    cleaned = dict(value)
    for list_key in ("tasks", "optional_tasks"):
        if isinstance(cleaned.get(list_key), list):
            cleaned[list_key] = [
                {k: v for k, v in item.items() if k not in TASK_PROGRESS_KEYS}
                if isinstance(item, dict)
                else item
                for item in cleaned[list_key]
            ]
    for group_key in ("core_topics", "optional_topics"):
        if isinstance(cleaned.get(group_key), list):
            cleaned[group_key] = [
                _strip_study_plan_progress(group) if isinstance(group, dict) else group
                for group in cleaned[group_key]
            ]
    return cleaned


def _unwrap_study_plan_payload(study_plan: dict[str, Any]) -> dict[str, Any]:
    nested = study_plan.get("study_plan")
    return nested if isinstance(nested, dict) else study_plan


def _combined_digest(artifacts: dict[str, str | None], synthesis_files: dict[str, str]) -> str:
    return semantic_sha256({
        "artifacts": artifacts,
        "synthesis_files": synthesis_files,
    })


def relink_mapping(relinks: list[dict[str, Any]]) -> dict[str, str]:
    return {
        str(r.get("from")): str(r.get("to"))
        for r in relinks
        if isinstance(r, dict) and r.get("from") and r.get("to")
    }


def replace_locators_in_obj(obj: Any, mapping: dict[str, str]) -> bool:
    """In-place replace source locators in a JSON-like structure; return True if any changed."""
    changed = False
    if isinstance(obj, dict):
        for key, val in list(obj.items()):
            if key in LOCATOR_STR_KEYS and isinstance(val, str) and val in mapping:
                obj[key] = mapping[val]
                changed = True
            elif key in LOCATOR_LIST_KEYS and isinstance(val, list):
                new_list = []
                for item in val:
                    if isinstance(item, str) and item in mapping:
                        new_list.append(mapping[item])
                        changed = True
                    else:
                        if replace_locators_in_obj(item, mapping):
                            changed = True
                        new_list.append(item)
                obj[key] = new_list
            else:
                if replace_locators_in_obj(val, mapping):
                    changed = True
    elif isinstance(obj, list):
        for item in obj:
            if replace_locators_in_obj(item, mapping):
                changed = True
    return changed


def _digest_single_artifact(
    path: Path,
    rel_label: str,
    *,
    inline_value: Any = None,
    transform: Any = None,
    empty_as_digest: bool = False,
) -> tuple[str | None, str, bool]:
    disk_raw = _load_json_strict(path, rel_label)
    disk_exists = disk_raw is not None
    norm_disk = transform(disk_raw) if (transform and disk_raw is not None) else disk_raw
    if inline_value is not None:
        if not isinstance(inline_value, dict):
            raise ValueError(f"{rel_label} inline value must be a dict.")
        norm_inline = transform(inline_value) if transform else inline_value
        digest: str | None = semantic_sha256(norm_inline)
        source = "disk" if (disk_exists and semantic_sha256(norm_disk) == digest) else "inline"
        return (digest, source, disk_exists)
    if disk_exists:
        return (semantic_sha256(norm_disk), "disk", True)
    if empty_as_digest:
        return (semantic_sha256({}), "absent", False)
    return (None, "absent", False)


def _format_drift_artifacts(drift: list[dict[str, Any]]) -> str:
    return ", ".join(dict.fromkeys(str(d.get("artifact") or "unknown") for d in drift))


class ReviewDocs(NamedTuple):
    decisions: dict[str, Any]
    bundle: dict[str, Any]
    directory: Path

    def baseline(self, stage: str) -> dict[str, Any] | None:
        decisions = self.decisions
        if stage != "checklists" and decisions.get("requires_rereview"):
            decisions = {}
        priority = (self.bundle, decisions) if stage == "adjudication" else (decisions, self.bundle)
        return next((doc["reviewed_digests"] for doc in priority if "reviewed_digests" in doc), None)


def _load_matching_review_docs(canonical_root: Path, revision: int | None) -> ReviewDocs:
    directory = canonical_root / subject_state.STATE_DIR_NAME / "planning"

    def matching(filename: str) -> dict[str, Any]:
        doc = _load_json_dict(directory / filename) or {}
        return doc if revision is None or doc.get("revision") == revision else {}

    return ReviewDocs(matching("decisions.json"), matching("reviewer-bundle.json"), directory)


def _requires_digests(*documents: dict[str, Any]) -> bool:
    return any(
        doc.get("requires_semantic_digests") or doc.get("requires_five_audits") or "reviewed_digests" in doc
        for doc in documents
    )


def _read_tracked_artifacts(canonical_root: Path) -> dict[str, Any]:
    state_dir = canonical_root / subject_state.STATE_DIR_NAME
    out: dict[str, Any] = {}
    for rel in (
        "planning/study-plan.json",
        "planning/prerequisite-graph.json",
        "planning/selection-rationale.json",
        "student-profile.json",
    ):
        loaded = _load_json_strict(state_dir / rel, f"{subject_state.STATE_DIR_NAME}/{rel}")
        if loaded is not None:
            out[f"{subject_state.STATE_DIR_NAME}/{rel}"] = loaded
    syn_dir = state_dir / "synthesis"
    if syn_dir.is_dir():
        for path in sorted(syn_dir.glob("*.json"), key=lambda p: p.name):
            rel = f"{subject_state.STATE_DIR_NAME}/synthesis/{path.name}"
            out[rel] = _load_json_strict(path, rel)
    return out


def compute_semantic_digests(
    root: str | Path,
    *,
    study_plan: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    synthesis_artifacts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute canonical SHA-256 semantic digests over all planning-relevant artifacts (ADR-0005)."""
    canonical_root = subject_state.resolve_subject_root(root)
    state_dir = canonical_root / subject_state.STATE_DIR_NAME
    sources: dict[str, str] = {}
    disk_presence: dict[str, bool] = {}

    plan_digest, sources["study_plan"], disk_presence["study_plan"] = _digest_single_artifact(
        state_dir / "planning" / "study-plan.json",
        ".exam-prep/planning/study-plan.json",
        inline_value=study_plan,
        transform=lambda d: _strip_study_plan_progress(_unwrap_study_plan_payload(d)),
    )
    prereq_digest, sources["prerequisite_graph"], disk_presence["prerequisite_graph"] = _digest_single_artifact(
        canonical_root / synthesis.PREREQUISITE_GRAPH_REL,
        synthesis.PREREQUISITE_GRAPH_REL,
    )
    sel_digest, sources["selection_rationale"], disk_presence["selection_rationale"] = _digest_single_artifact(
        canonical_root / synthesis.SELECTION_RATIONALE_REL,
        synthesis.SELECTION_RATIONALE_REL,
    )

    synthesis_files: dict[str, str] = {}
    syn_dir = state_dir / "synthesis"
    disk_syn_paths = sorted(syn_dir.glob("*.json"), key=lambda p: p.name) if syn_dir.is_dir() else []
    disk_presence["synthesis"] = bool(disk_syn_paths)
    if synthesis_artifacts is not None:
        for rel_key, payload in sorted(synthesis_artifacts.items()):
            synthesis_files[str(rel_key)] = semantic_sha256(payload)
        sources["synthesis"] = "inline"
    else:
        for path in disk_syn_paths:
            rel = f"{subject_state.STATE_DIR_NAME}/synthesis/{path.name}"
            synthesis_files[rel] = semantic_sha256(_load_json_strict(path, rel))
        sources["synthesis"] = "disk" if synthesis_files else "absent"

    profile_digest, sources["profile"], disk_presence["profile"] = _digest_single_artifact(
        state_dir / "student-profile.json",
        ".exam-prep/student-profile.json",
        inline_value=profile,
        transform=_extract_planning_profile,
        empty_as_digest=True,
    )

    artifacts: dict[str, str | None] = {
        "study_plan": plan_digest,
        "prerequisite_graph": prereq_digest,
        "selection_rationale": sel_digest,
        "synthesis": semantic_sha256(synthesis_files),
        "profile": profile_digest,
    }
    return {
        "schema_version": SEMANTIC_DIGEST_SCHEMA_VERSION,
        "algorithm": "sha256",
        "artifacts": artifacts,
        "synthesis_files": synthesis_files,
        "profile_fields": list(PLANNING_PROFILE_FIELDS),
        "sources": sources,
        "disk_presence": disk_presence,
        "combined_sha256": _combined_digest(artifacts, synthesis_files),
    }


def _dedup_drift(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for entry in entries:
        key = str(entry.get("artifact") or "")
        if key not in seen:
            seen.add(key)
            out.append(entry)
    return out


def _digest_sources(digests: dict[str, Any]) -> dict[str, str]:
    sources = digests.get("sources")
    return sources if isinstance(sources, dict) else {}


def _check_disk_artifact_drift(
    expected: dict[str, Any],
    *,
    disk_digests: dict[str, Any],
    keys: tuple[str, ...] = ("study_plan", "profile"),
) -> list[dict[str, Any]]:
    structural = _validate_digest_bundle(expected)
    if structural:
        return structural
    exp_artifacts = expected["artifacts"]
    exp_sources = _digest_sources(expected)
    disk_artifacts = disk_digests["artifacts"]
    disk_sources = _digest_sources(disk_digests)
    drift: list[dict[str, Any]] = []
    for key in keys:
        if exp_sources.get(key) == "disk" or disk_sources.get(key) == "disk":
            if exp_artifacts.get(key) != disk_artifacts.get(key):
                drift.append({
                    "artifact": key,
                    "expected": exp_artifacts.get(key),
                    "actual": disk_artifacts.get(key),
                })
    return drift


def _verify_reviewed_digests_against_root(
    canonical_root: Path,
    *,
    expected: dict[str, Any],
    revision: int | None,
    study_plan: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    synthesis_artifacts: dict[str, Any] | None = None,
    skip_inline_keys: frozenset[str] = frozenset(),
    cross_check_bundle: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    current_digests = compute_semantic_digests(
        canonical_root,
        study_plan=study_plan,
        profile=profile,
        synthesis_artifacts=synthesis_artifacts,
    )
    needs_disk_pass = any(val is not None for val in (study_plan, profile, synthesis_artifacts))
    disk_digests = compute_semantic_digests(canonical_root) if needs_disk_pass else current_digests
    drift = diff_semantic_digests(expected, current_digests, skip_inline_keys=skip_inline_keys)
    if needs_disk_pass:
        disk_keys = tuple(
            k for k, v in (
                ("study_plan", study_plan),
                ("profile", profile),
            ) if v is not None
        )
        if disk_keys:
            drift = drift + _check_disk_artifact_drift(expected, disk_digests=disk_digests, keys=disk_keys)
    if cross_check_bundle:
        bundle = _load_matching_review_docs(canonical_root, revision).bundle
        if _requires_digests(bundle):
            if "reviewed_digests" not in bundle:
                drift.append({"artifact": "bundle_mismatch:reviewed_digests", "reason": "missing_reviewed_digests"})
            elif not _validate_digest_bundle(expected):
                bundle_drift = diff_semantic_digests(bundle["reviewed_digests"], expected)
                drift = drift + [{**d, "artifact": f"bundle_mismatch:{d.get('artifact')}"} for d in bundle_drift]
    return (current_digests, _dedup_drift(drift))


def capture_relink_context(root: str | Path) -> dict[str, Any] | None:
    """Capture pre-relink semantic digests and artifact snapshots if a review binds this revision."""
    canonical_root = subject_state.resolve_subject_root(root)
    state = _load_json_dict(canonical_root / subject_state.STATE_DIR_NAME / "state.json") or {}
    revision = state.get("gate_revision", 1)
    docs = _load_matching_review_docs(canonical_root, revision)
    if docs.baseline("checklists") is None:
        return None
    return {
        "revision": revision,
        "pre_digests": compute_semantic_digests(canonical_root),
        "pre_artifacts": _read_tracked_artifacts(canonical_root),
    }


def refresh_digests_after_relink(
    root: str | Path,
    *,
    context: dict[str, Any],
    relinks: list[dict[str, Any]],
    owner_role: str = "parent",
) -> bool:
    """Rebind persisted reviewed semantic digests only if diffs match exact locator relinks."""
    checkpoints.require_parent_writer(owner_role, "reviewed semantic digests")
    canonical_root = subject_state.resolve_subject_root(root)
    if not isinstance(context, dict):
        return False
    revision = context.get("revision")
    pre_digests = context.get("pre_digests")
    pre_artifacts = context.get("pre_artifacts")
    if not isinstance(pre_digests, dict) or not isinstance(pre_artifacts, dict):
        return False
    docs = _load_matching_review_docs(canonical_root, revision)
    records = [
        (docs.directory / name, doc)
        for name, doc in (("decisions.json", docs.decisions), ("reviewer-bundle.json", docs.bundle))
        if "reviewed_digests" in doc
    ]
    if not records or any(diff_semantic_digests(doc["reviewed_digests"], pre_digests) for _, doc in records):
        return False
    mapping = relink_mapping(relinks)
    if not mapping:
        return False
    post_artifacts = _read_tracked_artifacts(canonical_root)
    if set(post_artifacts) != set(pre_artifacts):
        return False
    for rel, pre_doc in pre_artifacts.items():
        expected_doc = copy.deepcopy(pre_doc)
        replace_locators_in_obj(expected_doc, mapping)
        if semantic_sha256(expected_doc) != semantic_sha256(post_artifacts[rel]):
            return False
    new_digests = compute_semantic_digests(canonical_root)
    for path, doc in records:
        doc["reviewed_digests"] = new_digests
        subject_state.atomic_write_json(path, doc)
    return True


def _invalidate_for_digest_drift(
    canonical_root: Path,
    *,
    current_revision: int | None,
    drift: list[dict[str, Any]],
) -> str:
    reason = f"semantic digest drift detected in {_format_drift_artifacts(drift)}"
    manifest = subject_state.StateManifest(canonical_root, owner_role="parent")
    if manifest.exists():
        state = manifest.load()
        active_rev = state.get("gate_revision")
        base_rev = max(
            v for v in (current_revision, active_rev, 1)
            if isinstance(v, int) and not isinstance(v, bool)
        )
        invalidate_approvals_for_revision(
            canonical_root,
            new_revision=base_rev + 1,
            invalidate_from="adjudicated_plan",
            reason=f"Automatic semantic-digest invalidation: {reason}",
            owner_role="parent",
        )
    return reason


def _is_valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _validate_digest_bundle(expected: Any) -> list[dict[str, Any]]:
    if not isinstance(expected, dict):
        return [{"artifact": "reviewed_digests", "reason": "missing_or_invalid_bundle"}]
    artifacts = expected.get("artifacts")
    syn_files = expected.get("synthesis_files")
    combined = expected.get("combined_sha256")
    if (
        expected.get("algorithm") != "sha256"
        or not isinstance(artifacts, dict)
        or not isinstance(syn_files, dict)
        or not _is_valid_sha256(combined)
    ):
        return [{"artifact": "reviewed_digests", "reason": "malformed_bundle"}]
    for key in SEMANTIC_ARTIFACT_KEYS:
        if key not in artifacts:
            return [{"artifact": key, "reason": "missing_artifact_digest"}]
        val = artifacts[key]
        if key in {"synthesis", "profile"}:
            if not _is_valid_sha256(val):
                return [{"artifact": key, "reason": "invalid_artifact_digest"}]
        elif val is not None and not _is_valid_sha256(val):
            return [{"artifact": key, "reason": "invalid_artifact_digest"}]
    if any(not _is_valid_sha256(v) for v in syn_files.values()):
        return [{"artifact": "synthesis", "reason": "invalid_synthesis_file_digest"}]
    if _combined_digest(artifacts, syn_files) != combined:
        return [{"artifact": "reviewed_digests", "reason": "combined_sha256_mismatch"}]
    if semantic_sha256(syn_files) != artifacts["synthesis"]:
        return [{"artifact": "synthesis", "reason": "synthesis_digest_mismatch"}]
    return []


def diff_semantic_digests(
    expected: Any,
    current: dict[str, Any],
    *,
    skip_inline_keys: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Compare persisted reviewed semantic digests against current digests and return drift records."""
    structural = _validate_digest_bundle(expected)
    if structural:
        return structural
    exp_artifacts = expected["artifacts"]
    cur_artifacts = current["artifacts"]
    exp_syn = expected["synthesis_files"]
    cur_syn = current["synthesis_files"]
    exp_sources = _digest_sources(expected)
    cur_sources = _digest_sources(current)
    exp_disk_presence = expected.get("disk_presence") if isinstance(expected.get("disk_presence"), dict) else {}

    drift: list[dict[str, Any]] = []
    for key in SEMANTIC_ARTIFACT_KEYS:
        if (
            key in skip_inline_keys
            and exp_sources.get(key) == "inline"
            and cur_sources.get(key) == "absent"
            and not exp_disk_presence.get(key)
        ):
            continue
        if key == "synthesis":
            for rel in sorted(set(exp_syn) | set(cur_syn)):
                if exp_syn.get(rel) != cur_syn.get(rel):
                    drift.append({
                        "artifact": f"synthesis:{rel}",
                        "expected": exp_syn.get(rel),
                        "actual": cur_syn.get(rel),
                    })
            if exp_artifacts.get("synthesis") != cur_artifacts.get("synthesis") and not any(
                d["artifact"].startswith("synthesis:") for d in drift
            ):
                drift.append({
                    "artifact": "synthesis",
                    "expected": exp_artifacts.get("synthesis"),
                    "actual": cur_artifacts.get("synthesis"),
                })
            continue
        if exp_artifacts.get(key) != cur_artifacts.get(key):
            drift.append({
                "artifact": key,
                "expected": exp_artifacts.get(key),
                "actual": cur_artifacts.get(key),
            })
    return drift

GateBlockedError = intake.GateBlockedError


class PlannerMatchError(RuntimeError):
    """Raised when a planner dispatch violates fresh matching-planner rules."""


class ReviewerBundleError(ValueError):
    """Raised when reviewer bundle inputs violate completeness or independence rules."""


class ReviewerValidationError(ValueError):
    """Raised when reviewer output lacks required finding fields or checked evidence."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


class AdjudicationError(ValueError):
    """Raised when adjudication decisions are missing, malformed, or inconsistent."""


class FinalCheckError(RuntimeError):
    """Raised when final-check outcome handling violates approval or verification rules."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _existing_evidence_paths(root: Path) -> list[str]:
    candidates = [
        f"{PLANNING_DIR_REL}/planner-brief.json",
        f"{PLANNING_DIR_REL}/planner-brief.md",
        ".exam-prep/course-map.json",
        ".exam-prep/evidence/reconciled.json",
        ".exam-prep/synthesis/topic-priorities.json",
    ]
    return [rel for rel in candidates if (root / rel).exists()]


def _find_provider_entry(capabilities: dict[str, Any], provider: str, model_id: str) -> dict[str, Any] | None:
    providers = capabilities.get("providers")
    if not isinstance(providers, list):
        return None
    for entry in providers:
        if (
            isinstance(entry, dict)
            and str(entry.get("provider") or "") == provider
            and str(entry.get("model_id") or "") == model_id
        ):
            return entry
    return None


def _model_is_available(capabilities: dict[str, Any], provider: str, model_id: str) -> bool:
    providers = capabilities.get("providers")
    if not isinstance(providers, list) or not providers:
        return True
    entry = _find_provider_entry(capabilities, provider, model_id)
    if entry is None:
        return False
    return entry.get("available", True) is not False


def _resolve_supported_effort(entry: dict[str, Any] | None, requested_effort: Any) -> str | None:
    if entry is None:
        return str(requested_effort) if requested_effort is not None else None
    supported = [str(e) for e in (entry.get("supported_efforts") or [])]
    if not supported:
        return str(requested_effort) if requested_effort is not None else None
    if requested_effort is None:
        raise PlannerMatchError(
            f"Planner override model {entry.get('provider')}/{entry.get('model_id')} "
            f"requires a supported effort (supported: {supported})."
        )
    matched = intake.match_supported_effort(supported, str(requested_effort))
    if matched is None:
        raise PlannerMatchError(
            f"Effort {requested_effort!r} is not supported by planner override model "
            f"{entry.get('provider')}/{entry.get('model_id')} (supported: {supported})."
        )
    return matched


def _assert_fresh_context_flags(spec: dict[str, Any], label: str) -> None:
    if spec.get("fresh_context") is False or spec.get("share_parent_context") is True:
        raise PlannerMatchError(
            f"Fresh planner must run in an isolated fresh context without parent context ({label})."
        )


def _resolve_planner_target(
    *,
    capabilities: dict[str, Any],
    main: dict[str, Any],
    inheritance: str,
    requested_model: dict[str, Any] | None,
    approved_override: dict[str, Any] | None,
    grants: dict[str, Any] | None,
    consent: dict[str, Any] | None,
) -> tuple[bool, str, str, Any, str]:
    """Validate default matching or explicit override and return (is_override, provider, model_id, effort, display_name)."""
    main_provider = str(main.get("provider") or "").strip()
    main_model_id = str(main.get("model_id") or "").strip()
    main_effort = main.get("effort")
    is_override = False
    target_provider = main_provider
    target_model_id = main_model_id
    target_effort = main_effort
    target_display = str(main.get("display_name") or main_model_id)

    if approved_override is not None:
        if not isinstance(approved_override, dict):
            raise PlannerMatchError("approved_override must be a dict describing provider, model_id, and effort.")
        _assert_fresh_context_flags(approved_override, "approved_override")
        ov_provider = str(approved_override.get("provider") or "").strip()
        ov_model_id = str(approved_override.get("model_id") or "").strip()
        ov_effort = approved_override.get("effort")
        if approved_override.get("overridden") is True:
            if not ov_provider or not ov_model_id:
                raise PlannerMatchError("approved_override must specify both provider and model_id.")
            providers = capabilities.get("providers")
            if not isinstance(providers, list) or not providers:
                raise PlannerMatchError(
                    "Cannot validate planner override without runtime provider catalog in capabilities['providers']."
                )
            override_entry = _find_provider_entry(capabilities, ov_provider, ov_model_id)
            norm_grants = {str(k): intake.normalize_grant_status(v) for k, v in (grants or {}).items()}
            if not main_provider or ov_provider != main_provider:
                grant_state = norm_grants.get(ov_provider, "default_denied")
                if grant_state != "granted":
                    raise PlannerMatchError(
                        f"Cross-provider planner override to '{ov_provider}' requires an explicit sharing grant "
                        f"(current status: {grant_state})."
                    )
            consent_map = consent if isinstance(consent, dict) else {}
            if intake.requires_new_spending(approved_override, override_entry) and consent_map.get("new_spending") is not True:
                raise PlannerMatchError(
                    f"Planner override to '{ov_provider}/{ov_model_id}' requires explicit spending authorization."
                )
            is_override = True
            target_provider = ov_provider
            target_model_id = ov_model_id
            target_effort = _resolve_supported_effort(override_entry, ov_effort)
            target_display = str(
                approved_override.get("display_name")
                or (override_entry.get("display_name") if override_entry else None)
                or ov_model_id
            )
        else:
            if ov_provider != main_provider or ov_model_id != main_model_id:
                raise PlannerMatchError(
                    f"Fresh planner must match main agent {main_provider}/{main_model_id}; "
                    f"cannot substitute {ov_provider}/{ov_model_id} without an explicit intake override."
                )
            if (
                inheritance == "guaranteed_with_effort"
                and main_effort is not None
                and not intake.efforts_equal(ov_effort, main_effort)
            ):
                raise PlannerMatchError(
                    f"Fresh planner effort {ov_effort!r} does not match main agent effort {main_effort!r} "
                    "without an explicit intake override."
                )

    if requested_model is not None:
        if not isinstance(requested_model, dict):
            raise PlannerMatchError("requested_model must be a dict describing provider, model_id, and effort.")
        _assert_fresh_context_flags(requested_model, "requested_model")
        req_prov = str(requested_model.get("provider") or "").strip()
        req_model = str(requested_model.get("model_id") or "").strip()
        req_effort = requested_model.get("effort")
        if req_prov != target_provider or req_model != target_model_id:
            if is_override:
                raise PlannerMatchError(
                    f"Requested planner model {req_prov}/{req_model} does not match approved override "
                    f"{target_provider}/{target_model_id}."
                )
            raise PlannerMatchError(
                f"Fresh planner must match main agent {main_provider}/{main_model_id}; "
                f"cannot substitute {req_prov}/{req_model}."
            )
        if is_override:
            if target_effort is not None and req_effort is not None and not intake.efforts_equal(req_effort, target_effort):
                raise PlannerMatchError(
                    f"Requested planner effort {req_effort!r} does not match approved override effort {target_effort!r}."
                )
        elif (
            inheritance == "guaranteed_with_effort"
            and main_effort is not None
            and not intake.efforts_equal(req_effort, main_effort)
        ):
            raise PlannerMatchError(
                f"Fresh planner effort {req_effort!r} does not match main agent effort {main_effort!r}."
            )

    return (is_override, target_provider, target_model_id, target_effort, target_display)


def _manual_fallback_payload(
    *,
    root: Path,
    revision: int,
    reason: str,
    preserved_evidence: list[str],
    main: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
        "ok": False,
        "status": "manual_fallback_offered",
        "role": "fresh_planner",
        "revision": revision,
        "dispatch": None,
        "offer_manual_workflow": True,
        "evidence_preserved": True,
        "preserved_evidence": preserved_evidence,
        "self_drafting_allowed": False,
        "self_review_allowed": False,
        "reason": reason,
        "manual_route": {
            "mode": "guided_manual_workflow",
            "instructions": (
                "Preserve existing evidence and offer the guided manual drafting and "
                "external review route. Never substitute a parent-authored first draft "
                "or claim self-review as independent."
            ),
            "expected_main_model": {
                "provider": main.get("provider"),
                "model_id": main.get("model_id"),
                "effort": main.get("effort"),
            },
        },
        "recorded_at": _utc_now(),
    }


def prepare_planner_dispatch(
    root: str | Path,
    *,
    brief: dict[str, Any],
    capabilities: dict[str, Any],
    attempt_id: str | None = None,
    author_role: str = "fresh_planner",
    revision: int = 1,
    requested_model: dict[str, Any] | None = None,
    approved_override: dict[str, Any] | None = None,
    grants: dict[str, Any] | None = None,
    consent: dict[str, Any] | None = None,
    write: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Prepare a fresh planner dispatch defaulting to exact main-agent match unless overridden (D02, D13.1)."""
    if write:
        checkpoints.require_parent_writer(owner_role, "planner dispatch")

    canonical_root = subject_state.resolve_subject_root(root)
    norm_author = str(author_role or "").strip().casefold()
    if norm_author in {"parent", "main", "main_agent", "self"} or norm_author != "fresh_planner":
        raise PlannerMatchError(
            "First draft must be authored by a fresh matching planner, never by the parent agent."
        )

    if not isinstance(brief, dict) or not brief:
        raise ValueError("A non-empty compact planning brief is required before planner dispatch.")

    if not isinstance(capabilities, dict):
        raise ValueError("capabilities must be a dict.")

    main = capabilities.get("main_agent") if isinstance(capabilities.get("main_agent"), dict) else {}
    main_provider = str(main.get("provider") or "").strip()
    main_model_id = str(main.get("model_id") or "").strip()
    main_effort = main.get("effort")
    inheritance = str(capabilities.get("session_inheritance") or "unavailable").strip()
    cap = capabilities.get("concurrency_cap", 5)

    is_override, target_provider, target_model_id, target_effort, target_display = _resolve_planner_target(
        capabilities=capabilities,
        main=main,
        inheritance=inheritance,
        requested_model=requested_model,
        approved_override=approved_override,
        grants=grants,
        consent=consent,
    )

    preserved = _existing_evidence_paths(canonical_root)
    if not is_override and inheritance not in {"guaranteed_with_effort", "guaranteed_effort_unreported"}:
        result = _manual_fallback_payload(
            root=canonical_root,
            revision=revision,
            reason=(
                "Host cannot guarantee a fresh planner matching the main agent's provider, "
                "model, and effort."
            ),
            preserved_evidence=preserved,
            main=main,
        )
    elif not target_provider or not target_model_id:
        result = _manual_fallback_payload(
            root=canonical_root,
            revision=revision,
            reason="Main agent provider or model identity is unavailable for planner matching.",
            preserved_evidence=preserved,
            main=main,
        )
    elif isinstance(cap, int) and not isinstance(cap, bool) and cap <= 0:
        result = _manual_fallback_payload(
            root=canonical_root,
            revision=revision,
            reason="Host supports 0 delegated worker slots; cannot dispatch a fresh planner.",
            preserved_evidence=preserved,
            main=main,
        )
    elif not _model_is_available(capabilities, target_provider, target_model_id):
        result = _manual_fallback_payload(
            root=canonical_root,
            revision=revision,
            reason=(
                f"Planner model {target_provider}/{target_model_id} is unavailable; "
                "cannot substitute another model or parent-authored draft."
            ),
            preserved_evidence=preserved,
            main=main,
        )
    else:
        effective_inheritance = "explicit_override" if is_override else inheritance
        obs_effort = (
            main.get("observed_effort")
            if (not is_override and inheritance == "guaranteed_with_effort")
            else None
        )
        disclosed_limitation = (
            "Host guarantees session inheritance but does not report effort."
            if (not is_override and inheritance == "guaranteed_effort_unreported")
            else None
        )
        matches_main = (
            target_provider == main_provider
            and target_model_id == main_model_id
            and intake.efforts_equal(target_effort, main_effort)
        )
        aid = attempt_id or f"planner-rev{revision}-{uuid.uuid4().hex[:8]}"
        result = {
            "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
            "ok": True,
            "status": "ready_to_dispatch",
            "attempt_id": aid,
            "context_id": f"ctx-{aid}",
            "role": "fresh_planner",
            "revision": revision,
            "fresh_context": True,
            "share_parent_context": False,
            "parent_authored": False,
            "overridden": is_override,
            "matches_main_agent": matches_main,
            "inheritance_mode": effective_inheritance,
            "disclosed_limitation": disclosed_limitation,
            "requested": {
                "provider": target_provider,
                "model_id": target_model_id,
                "effort": target_effort,
            },
            "resolved": {
                "provider": target_provider,
                "model_id": target_model_id,
                "display_name": target_display,
                "effort": target_effort,
            },
            "observed": {
                "provider": target_provider,
                "model_id": target_model_id,
                "effort": obs_effort,
            },
            "brief": copy.deepcopy(brief),
            "offer_manual_workflow": False,
            "evidence_preserved": True,
            "preserved_evidence": preserved,
            "recorded_at": _utc_now(),
        }

    if write:
        plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
        plan_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_json(plan_dir / "planner-dispatch.json", result)

    return result


def assert_gate_approved(
    root: str | Path,
    stage: str | None = None,
    *,
    revision: int | None = None,
    action: str | None = None,
) -> None:
    """Enforce active revision and stage before gated transitions, preserving outputs on failure (D20)."""
    resolved_stage = stage
    if action is not None:
        mapped = ACTION_TO_STAGE.get(str(action).strip().casefold())
        if mapped is None:
            raise ValueError(f"Unknown gated action: {action!r}")
        if resolved_stage is None:
            resolved_stage = mapped
        elif resolved_stage != mapped:
            raise ValueError(f"Action {action!r} requires stage {mapped!r}, got {resolved_stage!r}")
    if resolved_stage is None:
        raise ValueError("Either stage or action must be provided.")
    if resolved_stage not in intake.APPROVAL_STAGES:
        raise ValueError(
            f"Unknown approval stage {resolved_stage!r}; expected one of {intake.APPROVAL_STAGES}"
        )

    canonical_root = subject_state.resolve_subject_root(root)
    manifest = subject_state.StateManifest(canonical_root, owner_role="parent")
    if not manifest.exists():
        raise GateBlockedError(resolved_stage, "state manifest not initialized")

    state = manifest.load()
    active_revision = state.get("gate_revision")
    expected_revision = revision if revision is not None else active_revision

    intake.assert_gate_approved(canonical_root, resolved_stage, revision=expected_revision)

    if state.get("execution", "interactive") == "interactive":
        if active_revision is not None and expected_revision != active_revision:
            raise GateBlockedError(
                resolved_stage,
                f"requested revision {expected_revision} does not match active revision {active_revision}",
            )
        approvals = state.get("approvals") or {}
        if resolved_stage == "checklists":
            plan_entry = approvals.get("adjudicated_plan")
            if isinstance(plan_entry, dict) and plan_entry.get("status") != "approved":
                raise GateBlockedError(
                    resolved_stage,
                    f"prerequisite stage 'adjudicated_plan' is '{plan_entry.get('status')}', expected 'approved'",
                )
            if (
                isinstance(plan_entry, dict)
                and expected_revision is not None
                and plan_entry.get("revision") != expected_revision
            ):
                raise GateBlockedError(
                    resolved_stage,
                    f"prerequisite stage 'adjudicated_plan' approved revision is "
                    f"{plan_entry.get('revision')}, expected {expected_revision}",
                )

    if resolved_stage in {"adjudicated_plan", "checklists"}:
        docs = _load_matching_review_docs(canonical_root, expected_revision)
        if _requires_digests(state, docs.decisions, docs.bundle):
            reason = _review_drift_reason(
                canonical_root, docs.baseline(resolved_stage), expected_revision,
                skip_inline_keys=frozenset({"study_plan", "profile", "synthesis"}),
            )
            if reason:
                raise GateBlockedError(resolved_stage, reason)


def _review_drift_reason(
    root: Path,
    baseline: dict[str, Any] | None,
    revision: int | None,
    **inputs: Any,
) -> str | None:
    """Invalidate approvals once and return a diagnostic for the calling gate."""
    detail = ""
    if baseline is None:
        drift = [{"artifact": "reviewed_digests", "reason": "missing_reviewed_digests"}]
    else:
        try:
            _, drift = _verify_reviewed_digests_against_root(root, expected=baseline, revision=revision, **inputs)
        except ValueError as exc:
            drift = [{"artifact": "semantic_artifact", "reason": str(exc)}]
            detail = f": {exc}"
    if not drift:
        return None
    return _invalidate_for_digest_drift(root, current_revision=revision, drift=drift) + detail


def _strip_self_eval_from_markdown(text: str) -> tuple[str, list[str]]:
    """Remove any clearly headed planner self-evaluation section from Markdown text."""
    stripped_labels: list[str] = []
    out = text
    while True:
        match = _SELF_EVAL_HEADING_RE.search(out)
        if not match:
            break
        level = len(match.group(1))
        heading_line = match.group(0).strip()
        start = match.start()
        next_heading = re.search(rf"(?m)^#{{1,{level}}}\s+", out[match.end():])
        end = match.end() + next_heading.start() if next_heading else len(out)
        stripped_labels.append(heading_line)
        out = (out[:start].rstrip() + ("\n\n" + out[end:].lstrip() if end < len(out) else "")).rstrip()
        if text.endswith("\n"):
            out += "\n"
    return (out, stripped_labels)


def _strip_self_evaluation(obj: Any, *, prefix: str = "") -> tuple[Any, list[str]]:
    stripped: list[str] = []
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for key, value in obj.items():
            key_path = f"{prefix}.{key}" if prefix else str(key)
            if str(key).strip().casefold() in _SELF_EVAL_KEYS:
                stripped.append(key_path)
                continue
            if isinstance(value, str) and key in {"content", "body", "plan_md", "markdown"}:
                new_val, removed_headings = _strip_self_eval_from_markdown(value)
                cleaned[key] = new_val
                for h in removed_headings:
                    stripped.append(f"{key_path}:{h}")
            else:
                new_val, child_stripped = _strip_self_evaluation(value, prefix=key_path)
                cleaned[key] = new_val
                stripped.extend(child_stripped)
        return (cleaned, stripped)
    if isinstance(obj, list):
        cleaned_list: list[Any] = []
        for idx, item in enumerate(obj):
            new_item, child_stripped = _strip_self_evaluation(item, prefix=f"{prefix}[{idx}]")
            cleaned_list.append(new_item)
            stripped.extend(child_stripped)
        return (cleaned_list, stripped)
    return (copy.deepcopy(obj), stripped)


def _validate_complete_draft(draft: Any, *, simplified_planning: bool = False) -> dict[str, Any]:
    if not isinstance(draft, dict) or not draft:
        raise ReviewerBundleError("Complete standalone draft dict is required before launching reviewer.")
    author = str(draft.get("author_role") or "").strip().casefold()
    if author in {"parent", "main", "main_agent", "self"}:
        raise ReviewerBundleError("Reviewer cannot run on a parent-authored first draft.")
    if draft.get("complete") is False or str(draft.get("status") or "").strip().casefold() in {
        "partial",
        "incomplete",
        "stub",
    }:
        raise ReviewerBundleError("Draft is marked incomplete; wait for a complete standalone draft before review.")

    is_simplified = bool(simplified_planning or str(draft.get("planning_mode") or "").strip().casefold() == "simplified")
    has_body = (
        any(isinstance(draft.get(k), str) and draft.get(k, "").strip() for k in ("content", "body", "plan_md", "markdown"))
        or bool(draft.get("sections"))
        or bool(draft.get("study_plan"))
        or bool(draft.get("core_topics"))
        or bool(draft.get("tasks"))
    )
    if not has_body:
        raise ReviewerBundleError("Draft lacks standalone plan content.")

    if is_simplified:
        sections = [draft]
        if isinstance(draft.get("study_plan"), dict):
            sections.append(draft["study_plan"])
        for plan in tuple(sections):
            for key in ("core_topics", "optional_topics"):
                sections.extend(topic for topic in plan.get(key) or () if isinstance(topic, dict))
        for section in sections:
            retired = sorted(k for k in RETIRED_PLANNING_DRAFT_KEYS if section.get(k) is not None)
            if retired:
                raise ReviewerBundleError(
                    "Simplified planning draft must drop retired features: " + ", ".join(retired)
                )
            for task in list(section.get("tasks") or ()) + list(section.get("optional_tasks") or ()):
                if isinstance(task, dict):
                    tkind = str(task.get("kind") or "").strip().casefold()
                    if tkind in RETIRED_PLANNING_TASK_KINDS:
                        raise ReviewerBundleError(
                            f"Simplified planning draft contains retired task kind {tkind!r} ({task.get('id') or 'unnamed'})."
                        )
        missing = [field for field in ("omissions", "tradeoffs") if draft.get(field) is None]
        if missing:
            raise ReviewerBundleError(
                "Complete simplified draft must include omissions and tradeoffs; missing: " + ", ".join(missing)
            )
    else:
        missing = [field for field in ("daily_totals", "omissions", "tradeoffs") if draft.get(field) is None]
        if missing:
            raise ReviewerBundleError(
                "Complete draft must include daily_totals, omissions, and tradeoffs; missing: "
                + ", ".join(missing)
            )
    return draft


def _draft_sources(draft: dict[str, Any]) -> list[dict[str, Any]]:
    plan = draft.get("study_plan")
    return [plan, draft] if isinstance(plan, dict) else [draft]


def _draft_tasks(source: dict[str, Any]) -> list[dict[str, Any]]:
    groups = [source] + list(source.get("core_topics") or ()) + list(source.get("optional_topics") or ())
    return [task for group in groups if isinstance(group, dict) for key in ("tasks", "optional_tasks")
            for task in group.get(key) or () if isinstance(task, dict)]


def _extract_reading_justifications(draft: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Collect private reading justifications from a draft/study_plan for independent review."""
    out: dict[str, dict[str, Any]] = {}
    for src in _draft_sources(draft):
        raw_map = src.get("reading_justifications")
        if isinstance(raw_map, dict):
            for tid, entry in raw_map.items():
                if isinstance(tid, str) and tid.strip() and isinstance(entry, dict):
                    key = tid.strip()
                    out.setdefault(key, {
                        "task_id": key,
                        "needed_by_task_ids": list(entry.get("needed_by_task_ids") or ()),
                        "without_it": str(entry.get("without_it") or "").strip(),
                    })
        for t in _draft_tasks(src):
            if str(t.get("kind") or "").strip().casefold() != "read":
                continue
            tid = str(t.get("id") or "").strip()
            just = t.get("justification") if isinstance(t.get("justification"), dict) else {}
            if not tid:
                raise ReviewerValidationError(["Every reading must have a task ID for the minimality audit"])
            needed = just.get("needed_by_task_ids")
            if needed is None:
                needed = t.get("needed_by_task_ids")
            if needed is None and tid in out:
                needed = out[tid].get("needed_by_task_ids")
            without_it = just.get("without_it")
            if without_it is None:
                without_it = t.get("without_it")
            if without_it is None and tid in out:
                without_it = out[tid].get("without_it")
            out[tid] = {
                "task_id": tid,
                "topic_id": t.get("topic_id"),
                "source_locator": t.get("source_locator"),
                "pages": copy.deepcopy(t.get("pages")),
                "passage_label": t.get("passage_label"),
                "needed_by_task_ids": list(needed or ()),
                "without_it": str(without_it or "").strip(),
            }
    return out


def _draft_requires_five_audits(draft_or_plan: dict[str, Any] | None) -> bool:
    if not isinstance(draft_or_plan, dict):
        return False
    for src in _draft_sources(draft_or_plan):
        if src.get("requires_five_audits") is True:
            return True
    return False


def _build_five_audit_instructions() -> dict[str, Any]:
    return {
        "enabled": True,
        "same_reviewer": True,
        "required_audits": list(REVIEW_AUDITS),
        "allowed_statuses": list(AUDIT_STATUSES),
        "require_concrete_evidence": True,
        "subchecks": {name: list(checks) for name, checks in AUDIT_SUBCHECKS.items()},
        "descriptions": dict(AUDIT_DESCRIPTIONS),
        "instructions": (
            "Return a top-level 'audits' object containing all five mandatory audits "
            "(evidence, foundations, minimality, coverage, progression) within this single "
            "independent reviewer role. Give every audit and every sub-check an explicit "
            "'status' ('pass' or 'fail') and concrete checked evidence (reject vague filler "
            "such as 'ok' or 'looks good'). Check question type merges, recurrence counts, "
            "denominators, and source citations under evidence; beginner reachability, mastered "
            "topics, and inline evidence gaps under foundations; reading-minimality checks under "
            "minimality; skills, variants, TD/TP transformations, distinct learning value, and "
            "repetitive-drill exclusion under coverage; and Essential (80/20) to Road to Excellence "
            "ordering with prerequisites before dependent study tasks under progression."
        ),
    }


_TRACK3_MARKER_KEYS: tuple[str, ...] = (
    "requires_five_audits",
    "requires_prerequisite_graph",
    "requires_selection_rationale",
    "prerequisite_graph_rel",
    "selection_rationale_rel",
)


def _is_legacy_v2_subject(root: Path | None, *, allow_decisions: bool = False) -> bool:
    """Return True only for pre-Track-3 v2.0.0 workspaces with unmarked persisted artifacts."""
    if root is None:
        return True
    canonical_root = subject_state.resolve_subject_root(root)
    if (canonical_root / synthesis.PREREQUISITE_GRAPH_REL).is_file():
        return False
    if (canonical_root / synthesis.SELECTION_RATIONALE_REL).is_file():
        return False
    state_dir = canonical_root / subject_state.STATE_DIR_NAME
    for rel in ("state.json", "planning/study-plan.json", "planning/reviewer-bundle.json", "planning/decisions.json"):
        doc = _load_json_dict(state_dir / rel)
        if doc is not None and any(bool(doc.get(k)) for k in _TRACK3_MARKER_KEYS):
            return False
    plan_doc = _load_json_dict(state_dir / "planning/study-plan.json")
    if plan_doc is not None:
        return True
    if allow_decisions:
        dec_doc = _load_json_dict(state_dir / "planning/decisions.json")
        if dec_doc is not None and "audits" not in dec_doc and not dec_doc.get("requires_five_audits"):
            return True
    return False


def _check_planning_artifact_gate(
    root: Path,
    draft_or_plan: dict[str, Any] | None,
    *,
    rel_path: str,
    label: str,
    require_key: str,
    rel_key: str,
    inline_key: str,
    loader: Any,
    validator: Any,
    require: bool = False,
) -> dict[str, Any] | None:
    """Enforce a valid persisted planning artifact on fresh runs while keeping legacy v2.0.0 readable."""
    canonical_root = subject_state.resolve_subject_root(root)
    artifact_path = canonical_root / rel_path

    sources: list[dict[str, Any]] = []
    if isinstance(draft_or_plan, dict):
        sources.append(draft_or_plan)
        if isinstance(draft_or_plan.get("study_plan"), dict):
            sources.append(draft_or_plan["study_plan"])

    saved_study_plan: dict[str, Any] | None = None
    for rel in ("planning/study-plan.json", "state.json"):
        loaded = _load_json_dict(canonical_root / subject_state.STATE_DIR_NAME / rel)
        if loaded is not None:
            sources.append(loaded)
            if rel == "planning/study-plan.json":
                saved_study_plan = loaded

    has_marker = any(
        src.get(require_key) is True
        or bool(src.get(rel_key))
        or bool(src.get(inline_key))
        for src in sources
    )
    if not require and not artifact_path.is_file() and not has_marker and _is_legacy_v2_subject(canonical_root):
        return None
    if not artifact_path.is_file():
        raise ValueError(f"Missing required {label} at {rel_path}.")

    study_plan: dict[str, Any] | None = saved_study_plan
    if isinstance(draft_or_plan, dict):
        nested = draft_or_plan.get("study_plan")
        if isinstance(nested, dict):
            study_plan = nested
        elif "tasks" in draft_or_plan or "core_topics" in draft_or_plan:
            study_plan = draft_or_plan

    doc = loader(canonical_root)
    validator(doc, study_plan=study_plan, raise_on_error=True)
    return doc


def _check_prerequisite_graph_gate(
    root: Path,
    draft_or_plan: dict[str, Any] | None,
    *,
    require: bool = False,
) -> dict[str, Any] | None:
    """Enforce a valid persisted prerequisite graph on fresh runs while keeping legacy v2.0.0 readable."""
    return _check_planning_artifact_gate(
        root,
        draft_or_plan,
        rel_path=synthesis.PREREQUISITE_GRAPH_REL,
        label="prerequisite graph",
        require_key="requires_prerequisite_graph",
        rel_key="prerequisite_graph_rel",
        inline_key="prerequisite_graph",
        loader=synthesis.load_prerequisite_graph,
        validator=synthesis.validate_prerequisite_graph,
        require=require,
    )


def _check_selection_rationale_gate(
    root: Path,
    draft_or_plan: dict[str, Any] | None,
    *,
    require: bool = False,
) -> dict[str, Any] | None:
    """Enforce a valid persisted selection-rationale artifact on fresh runs while keeping legacy v2.0.0 readable."""
    return _check_planning_artifact_gate(
        root,
        draft_or_plan,
        rel_path=synthesis.SELECTION_RATIONALE_REL,
        label="selection rationale",
        require_key="requires_selection_rationale",
        rel_key="selection_rationale_rel",
        inline_key="selection_rationale",
        loader=synthesis.load_selection_rationale,
        validator=synthesis.validate_selection_rationale,
        require=require,
    )


def _persisted_review_inputs(root: Path) -> tuple[bool, bool]:
    state_dir = root / subject_state.STATE_DIR_NAME
    return (state_dir / "student-profile.json").is_file(), any((state_dir / "synthesis").glob("*.json"))


def prepare_reviewer_bundle(
    root: str | Path,
    *,
    draft: dict[str, Any],
    student_requirements: dict[str, Any],
    course_map: dict[str, Any],
    evidence_products: dict[str, Any],
    raw_subparts: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    excluded_subparts: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    merged_subparts: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    source_access_refs: list[Any] | tuple[Any, ...] = (),
    mock: dict[str, Any] | None = None,
    rubric: dict[str, Any] | None = None,
    revision: int = 1,
    planner_context_id: str | None = None,
    reviewer_config: dict[str, Any] | None = None,
    reviewer_context_id: str | None = None,
    simplified_planning: bool = False,
    require_prerequisite_graph: bool = False,
    require_selection_rationale: bool = False,
    require_five_audits: bool = False,
    write: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Assemble the fresh independent reviewer bundle without planner self-evaluation (D12, D13.2-3, #22)."""
    if write:
        checkpoints.require_parent_writer(owner_role, "reviewer bundle")

    canonical_root = subject_state.resolve_subject_root(root)
    assert_gate_approved(canonical_root, "draft", revision=revision)
    is_simplified = bool(
        simplified_planning
        or (isinstance(draft, dict) and str(draft.get("planning_mode") or "").strip().casefold() == "simplified")
    )
    if is_simplified and mock is not None:
        raise ReviewerBundleError("Mocks are dropped from simplified planning and cannot be included in the reviewer bundle.")
    _validate_complete_draft(draft, simplified_planning=is_simplified)
    try:
        prereq_graph = _check_prerequisite_graph_gate(
            canonical_root,
            draft,
            require=require_prerequisite_graph,
        )
        selection_rationale = _check_selection_rationale_gate(
            canonical_root,
            draft,
            require=require_selection_rationale,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ReviewerBundleError(str(exc)) from exc

    if not isinstance(student_requirements, dict) or not isinstance(course_map, dict) or not isinstance(evidence_products, dict):
        raise ReviewerBundleError(
            "student_requirements, course_map, and evidence_products must be dicts."
        )

    if isinstance(reviewer_config, dict):
        if reviewer_config.get("same_context") is True or reviewer_config.get("fresh_context") is False:
            raise ReviewerBundleError("Independent reviewer must run in a fresh context.")

    rev_ctx = reviewer_context_id or f"ctx-reviewer-rev{revision}-{uuid.uuid4().hex[:8]}"
    if planner_context_id and rev_ctx == planner_context_id:
        raise ReviewerBundleError("Independent reviewer cannot share the planner's context.")

    sanitized_draft, stripped_fields = _strip_self_evaluation(draft)
    reading_justifications = _extract_reading_justifications(sanitized_draft)
    five_audits_required = _requires_five_audits(
        canonical_root,
        draft,
        explicit=require_five_audits,
        include_bundle=False,
    )

    review_instructions: dict[str, Any] = {
        "challenge_areas": list(SIMPLIFIED_CHALLENGE_AREAS if is_simplified else CHALLENGE_AREAS),
        "finding_schema": list(SIMPLIFIED_FINDING_REQUIRED_FIELDS if is_simplified else FINDING_REQUIRED_FIELDS),
        "require_checked_evidence_on_clean_review": True,
        "preserve_instructor_conventions": True,
        "do_not_rewrite_plan": True,
    }
    if five_audits_required:
        review_instructions["audits"] = _build_five_audit_instructions()
    else:
        review_instructions["family_formation_audit"] = {
            "enabled": True,
            "same_reviewer": True,
            "required_checks": list(FAMILY_AUDIT_CHECKS),
            "trace_core_families_to_task_or_gap": True,
            "sample_excluded_and_merged_evidence": True,
            "instructions": (
                "Independently audit family formation against raw, excluded, and merged source "
                "subparts. Check for false merges, missed variants, old-syllabus weighting, "
                "denominator membership errors, and missed TD/TP transformations. Do not spawn "
                "a separate agent for this audit."
            ),
        }
    if is_simplified:
        rm_instructions: dict[str, Any] = {
            "enabled": True,
            "same_reviewer": True,
            "required_checks": list(READING_MINIMALITY_CHECKS),
            "instructions": (
                "Challenge every reading task justification (needed_by_task_ids and without_it). "
                "Test whether each reading can be shortened, removed, or replaced with a tighter "
                "passage or worked example while still teaching every required step."
            ),
        }
        if five_audits_required:
            rm_instructions["folded_into"] = "audits.minimality"
        review_instructions["reading_minimality_audit"] = rm_instructions

    has_disk_profile, has_disk_synthesis = _persisted_review_inputs(canonical_root)
    state_dir = canonical_root / subject_state.STATE_DIR_NAME
    try:
        if has_disk_profile:
            student_requirements = _load_json_strict(state_dir / "student-profile.json", ".exam-prep/student-profile.json")
            if not isinstance(student_requirements, dict):
                raise ReviewerBundleError("Invalid persisted student profile.")
        digest_products = evidence_products
        if has_disk_synthesis:
            digest_products = {
                path.relative_to(canonical_root).as_posix(): _load_json_strict(
                    path, path.relative_to(canonical_root).as_posix()
                )
                for path in sorted((state_dir / "synthesis").glob("*.json"))
            }
            names = {filename: name for name, filename in synthesis.SYNTHESIS_FILENAMES.items()}
            evidence_products = {
                names.get(Path(rel).name, rel): value for rel, value in digest_products.items()
            }
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ReviewerBundleError(str(exc)) from exc
    reviewed_digests = compute_semantic_digests(
        canonical_root, study_plan=sanitized_draft,
        profile=student_requirements, synthesis_artifacts=digest_products,
    )
    if has_disk_profile:
        reviewed_digests["sources"]["profile"] = "disk"
    if has_disk_synthesis:
        reviewed_digests["sources"]["synthesis"] = "disk"

    bundle: dict[str, Any] = {
        "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
        "planning_mode": "simplified" if is_simplified else "legacy",
        "status": "ready_to_dispatch",
        "role": "reviewer",
        "revision": revision,
        "fresh_context": True,
        "planner_context_id": planner_context_id,
        "reviewer_context_id": rev_ctx,
        "reviewer_config": copy.deepcopy(reviewer_config or {}),
        "stripped_fields": stripped_fields,
        "student_requirements": copy.deepcopy(student_requirements),
        "course_map": copy.deepcopy(course_map),
        "evidence_products": copy.deepcopy(evidence_products),
        "raw_subparts": copy.deepcopy(list(raw_subparts)),
        "excluded_subparts": copy.deepcopy(list(excluded_subparts)),
        "merged_subparts": copy.deepcopy(list(merged_subparts)),
        "source_access_refs": copy.deepcopy(list(source_access_refs)),
        "draft": sanitized_draft,
        "mock": None if is_simplified else (copy.deepcopy(mock) if mock is not None else None),
        "rubric": copy.deepcopy(rubric) if rubric is not None else None,
        "review_instructions": review_instructions,
        "reviewed_digests": reviewed_digests,
        "recorded_at": _utc_now(),
    }
    if five_audits_required:
        bundle["requires_five_audits"] = True
        bundle["requires_semantic_digests"] = True
    if is_simplified or reading_justifications:
        bundle["reading_justifications"] = reading_justifications
    if prereq_graph is not None:
        bundle["prerequisite_graph_rel"] = synthesis.PREREQUISITE_GRAPH_REL
        bundle["prerequisite_graph"] = copy.deepcopy(prereq_graph)
    if selection_rationale is not None:
        bundle["selection_rationale_rel"] = synthesis.SELECTION_RATIONALE_REL
        bundle["selection_rationale"] = copy.deepcopy(selection_rationale)

    if write:
        plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
        plan_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_json(plan_dir / "reviewer-bundle.json", bundle)

    return bundle


def _is_concrete_text(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    cleaned = " ".join(value.strip().split())
    if not cleaned or not any(ch.isalnum() for ch in cleaned):
        return False
    if cleaned.casefold().rstrip(".!?") in _VAGUE_EVIDENCE_TOKENS:
        return False
    return True


def _is_concrete_audit_text(value: Any, *, min_len: int = 8, require_alpha: bool = True) -> bool:
    if not _is_concrete_text(value):
        return False
    cleaned = " ".join(value.strip().split())
    if len(cleaned) < min_len:
        return False
    if require_alpha and not any(ch.isalpha() for ch in cleaned):
        return False
    normalized = cleaned.casefold().rstrip(".!?")
    if normalized in _AUDIT_VAGUE_TOKENS or _AUDIT_PLACEHOLDER_PREFIX_RE.match(cleaned):
        return False
    words = [w.strip(".!?,;:") for w in normalized.split() if w.strip(".!?,;:")]
    if words and all(w in _AUDIT_FILLER_WORDS for w in words):
        return False
    return True


def _validate_evidence_item(item: Any) -> bool:
    if isinstance(item, str):
        return _is_concrete_text(item) and len(item.strip()) >= 8
    if isinstance(item, dict):
        has_target = any(
            _is_concrete_text(item.get(k))
            for k in ("target", "ref", "locator", "source_id", "question_type_id", "family_id", "item", "id")
        )
        has_detail = any(
            _is_concrete_text(item.get(k))
            for k in ("check", "result", "note", "evidence", "observation", "detail")
        )
        return has_target and has_detail
    return False


def _validate_audit_evidence_item(item: Any) -> bool:
    if isinstance(item, str):
        return _is_concrete_audit_text(item, min_len=8, require_alpha=True)
    if isinstance(item, dict):
        has_target = any(
            _is_concrete_audit_text(item.get(k), min_len=2, require_alpha=False)
            for k in ("target", "ref", "locator", "source_id", "question_type_id", "family_id", "item", "id")
        )
        has_detail = any(
            _is_concrete_audit_text(item.get(k), min_len=8, require_alpha=True)
            for k in ("check", "result", "note", "evidence", "observation", "detail")
        )
        return has_target and has_detail
    return False


def _validate_audit_evidence(value: Any) -> bool:
    if isinstance(value, list):
        return bool(value) and all(_validate_audit_evidence_item(item) for item in value)
    return _validate_audit_evidence_item(value)


def _normalize_audit_status(raw_status: Any) -> str | None:
    if not isinstance(raw_status, str):
        return None
    norm = raw_status.strip().casefold()
    return norm if norm in AUDIT_STATUSES else None


def _validate_audit_status_and_evidence(label: str, entry: dict[str, Any], errors: list[str]) -> str | None:
    status = _normalize_audit_status(entry.get("status"))
    if status is None:
        errors.append(f"{label}.status must be 'pass' or 'fail' (got {entry.get('status')!r}).")
    if not _validate_audit_evidence(entry.get("evidence")):
        errors.append(
            f"{label}.evidence must contain concrete checked evidence (not empty or vague filler)."
        )
    return status


def _validate_five_audits(
    raw_audits: Any,
    *,
    required: bool,
    errors: list[str],
) -> _AuditValidationResult:
    """Validate the unified five mandatory top-level audits and folded sub-checks (ADR-0005)."""
    all_missing_subchecks = {name: list(checks) for name, checks in AUDIT_SUBCHECKS.items()}
    if raw_audits is None:
        if required:
            errors.append(
                "Missing required top-level 'audits' object containing: " + ", ".join(REVIEW_AUDITS) + "."
            )
            return _AuditValidationResult({}, list(REVIEW_AUDITS), all_missing_subchecks, [], False)
        return _AuditValidationResult({}, list(REVIEW_AUDITS), all_missing_subchecks, [], None)

    if not isinstance(raw_audits, dict):
        errors.append(
            "'audits' must be an object mapping the five mandatory audits "
            f"({', '.join(REVIEW_AUDITS)}) to {{status, evidence, checks}}."
        )
        return _AuditValidationResult({}, list(REVIEW_AUDITS), all_missing_subchecks, [], False)

    schema_error_start = len(errors)
    unknown = sorted(str(k) for k in raw_audits if k not in REVIEW_AUDITS)
    if unknown:
        errors.append(
            f"Unknown top-level audit(s) in 'audits': {', '.join(unknown)}; "
            f"expected only {', '.join(REVIEW_AUDITS)}."
        )

    normalized: dict[str, Any] = {}
    missing_audits: list[str] = []
    missing_subchecks: dict[str, list[str]] = {}
    failing_audits: list[str] = []

    for audit_name in REVIEW_AUDITS:
        req_checks = AUDIT_SUBCHECKS[audit_name]
        entry = raw_audits.get(audit_name)
        if entry is None:
            missing_audits.append(audit_name)
            missing_subchecks[audit_name] = list(req_checks)
            errors.append(f"Missing required audit: audits.{audit_name}.")
            continue
        if not isinstance(entry, dict):
            missing_subchecks[audit_name] = list(req_checks)
            errors.append(f"audits.{audit_name} must be an object with 'status', 'evidence', and 'checks'.")
            continue

        status = _validate_audit_status_and_evidence(f"audits.{audit_name}", entry, errors)
        raw_checks = entry.get("checks")
        norm_checks: dict[str, Any] = {}
        sub_missing: list[str] = []
        sub_fails: list[str] = []
        if not isinstance(raw_checks, dict):
            sub_missing = list(req_checks)
            errors.append(
                f"audits.{audit_name}.checks must be an object containing: {', '.join(req_checks)}."
            )
        else:
            for check_name in req_checks:
                if raw_checks.get(check_name) is None:
                    sub_missing.append(check_name)
                    errors.append(f"Missing required sub-check: audits.{audit_name}.checks.{check_name}.")
            for check_name, sub_entry in raw_checks.items():
                if sub_entry is None:
                    continue
                if not isinstance(sub_entry, dict):
                    errors.append(
                        f"audits.{audit_name}.checks.{check_name} must be an object with 'status' and 'evidence'."
                    )
                    continue
                sub_status = _validate_audit_status_and_evidence(
                    f"audits.{audit_name}.checks.{check_name}", sub_entry, errors
                )
                if sub_status == "fail":
                    sub_fails.append(str(check_name))
                norm_checks[str(check_name)] = {
                    **copy.deepcopy(sub_entry),
                    "status": sub_status if sub_status is not None else sub_entry.get("status"),
                }
            if status == "pass" and sub_fails:
                errors.append(
                    f"audits.{audit_name} cannot report status 'pass' while sub-check(s) failed: "
                    + ", ".join(sub_fails) + "."
                )

        if sub_missing:
            missing_subchecks[audit_name] = sub_missing
        if status == "fail" or sub_fails:
            failing_audits.append(audit_name)
        normalized[audit_name] = {
            **copy.deepcopy(entry),
            "status": status if status is not None else entry.get("status"),
            "checks": norm_checks,
        }

    has_schema_errors = len(errors) > schema_error_start
    all_passed = not has_schema_errors and not missing_audits and not failing_audits
    return _AuditValidationResult(normalized, missing_audits, missing_subchecks, failing_audits, all_passed)


def _fold_minimality_evidence(audits: dict[str, Any]) -> dict[str, Any] | None:
    minimality = audits.get("minimality")
    if not isinstance(minimality, dict):
        return None
    checks = minimality.get("checks")
    if not isinstance(checks, dict):
        return None
    folded: dict[str, Any] = {}
    for check_name in READING_MINIMALITY_CHECKS:
        sub = checks.get(check_name)
        if isinstance(sub, dict) and sub.get("evidence") is not None:
            folded[check_name] = copy.deepcopy(sub["evidence"])
    return folded if folded else None


def _requires_five_audits(
    root: Path | None,
    draft_or_plan: dict[str, Any] | None,
    *,
    explicit: bool = False,
    include_planning_files: bool = True,
    include_bundle: bool = True,
    include_decisions: bool = False,
) -> bool:
    if explicit or _draft_requires_five_audits(draft_or_plan):
        return True
    if root is None:
        return False
    state_dir = root / subject_state.STATE_DIR_NAME
    rels: list[str] = ["state.json"]
    if include_planning_files:
        rels.append("planning/study-plan.json")
    if include_bundle:
        rels.append("planning/reviewer-bundle.json")
    if include_decisions:
        rels.append("planning/decisions.json")
    for rel in rels:
        loaded = _load_json_dict(state_dir / rel)
        if loaded is not None and loaded.get("requires_five_audits") is True:
            return True
    return not _is_legacy_v2_subject(root, allow_decisions=include_decisions)


def _require_reading_evidence(draft: dict[str, Any]) -> None:
    sources = _draft_sources(draft)
    tasks = [task for source in sources for task in _draft_tasks(source)]
    ids = {task["id"] for task in tasks if task.get("id")}
    evidence = _extract_reading_justifications(draft)
    missing = {tid for tid, entry in evidence.items() if not synthesis.reading_evidence_complete(tid, entry, ids)}
    # JSON stores separate copies of each reading in the index, task list and topic blocks.
    for source in sources:
        for tid, entry in (source.get("reading_justifications") or {}).items():
            if not isinstance(entry, dict) or not synthesis.reading_evidence_complete(tid, entry, ids):
                missing.add(tid)
    for task in tasks:
        tid = task.get("id")
        if tid in evidence and isinstance(task.get("justification"), dict):
            if not synthesis.reading_evidence_complete(tid, task["justification"], ids):
                missing.add(tid)
    if missing:
        raise ReviewerValidationError([
            "Resolve passage-specific without_it and needed_by_task_ids before approval: " + ", ".join(sorted(missing))
        ])


def _audit_checks(
    name: str,
    raw: Any,
    checks: tuple[str, ...],
    required: bool,
    errors: list[str],
    *,
    strict_audit: bool = False,
) -> list[str]:
    if raw is None:
        if required:
            errors.append(f"Missing required {name} checks: " + ", ".join(checks))
        return list(checks)
    if not isinstance(raw, dict):
        errors.append(f"'{name}' must be an object mapping audit checks to concrete notes.")
        return list(checks)
    validator = _validate_audit_evidence if strict_audit else _validate_evidence_item
    missing = []
    for check in checks:
        if not validator(raw.get(check)):
            missing.append(check)
            if required or check in raw:
                errors.append(f"{name}.{check} must contain concrete evidence.")
    return missing


def _review_draft(root: Path, draft: dict[str, Any] | None) -> dict[str, Any]:
    if draft is not None:
        if not isinstance(draft, dict):
            raise ValueError("Review draft must be an object")
        return draft
    planning = root / subject_state.STATE_DIR_NAME / "planning"
    for name in ("reviewer-bundle.json", "study-plan.json"):
        path = planning / name
        if path.is_file():
            doc = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError(f"Invalid review context in {name}")
            if name == "reviewer-bundle.json":
                context = doc.get("draft")
                if not isinstance(context, dict):
                    raise ValueError("Saved reviewer bundle lacks a draft")
                merged = dict(context)
                if doc.get("planning_mode") == "simplified":
                    merged["planning_mode"] = "simplified"
                if doc.get("requires_five_audits") is True:
                    merged["requires_five_audits"] = True
                return merged
            return doc
    return {}


def _simplified(draft: dict[str, Any]) -> bool:
    return any(str(doc.get("planning_mode")).strip().casefold() == "simplified" for doc in _draft_sources(draft))


def validate_reviewer_output(
    output: dict[str, Any],
    *,
    require_family_audit: bool = False,
    required_family_checks: tuple[str, ...] | list[str] | None = None,
    require_reading_minimality: bool = False,
    require_five_audits: bool = False,
    draft: dict[str, Any] | None = None,
    budget_free: bool = False,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate structured reviewer findings, concrete checked_evidence, and five mandatory audits (D12, D13.3, #22, #67)."""
    errors: list[str] = []
    if not isinstance(output, dict):
        errors.append("Reviewer output must be a JSON object.")
        res: dict[str, Any] = {
            "ok": False,
            "errors": errors,
            "clean_review": False,
            "findings": [],
            "checked_evidence": [],
            "missing_family_checks": list(required_family_checks or FAMILY_AUDIT_CHECKS),
            "missing_reading_minimality_checks": list(READING_MINIMALITY_CHECKS),
            "audits": {},
            "missing_audits": list(REVIEW_AUDITS),
            "missing_audit_subchecks": {k: list(v) for k, v in AUDIT_SUBCHECKS.items()},
            "failing_audits": [],
            "all_audits_passed": False if require_five_audits else None,
            "stated_limits": [],
        }
        if raise_on_error:
            raise ReviewerValidationError(errors)
        return res

    if draft:
        budget_free = budget_free or _simplified(draft)
        require_reading_minimality |= budget_free and bool(_extract_reading_justifications(draft))
    five_audits_required = bool(require_five_audits or _draft_requires_five_audits(draft))
    req_fields = SIMPLIFIED_FINDING_REQUIRED_FIELDS if budget_free else FINDING_REQUIRED_FIELDS
    raw_findings = output.get("findings")
    norm_findings: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    if not isinstance(raw_findings, list):
        errors.append("'findings' must be a list (empty list allowed for a clean review).")
    else:
        for idx, item in enumerate(raw_findings):
            if not isinstance(item, dict):
                errors.append(f"findings[{idx}] must be an object.")
                continue
            missing_fields = [
                f for f in req_fields if not isinstance(item.get(f), str) or not item[f].strip()
            ]
            if missing_fields:
                errors.append(
                    f"findings[{idx}] ({item.get('id') or 'no-id'}) missing required non-empty field(s): "
                    + ", ".join(missing_fields)
                )
            fid = str(item.get("id") or "").strip()
            if fid:
                if fid in seen_ids:
                    errors.append(f"Duplicate finding id: {fid!r}.")
                else:
                    seen_ids.add(fid)
            if budget_free and str(item.get("area") or "").strip().casefold() == "strategy_fit":
                errors.append(
                    f"findings[{idx}] ({fid or 'no-id'}) uses retired area 'strategy_fit'; use 'reading_minimality'."
                )
            norm_findings.append(copy.deepcopy(item))

    raw_evidence = output.get("checked_evidence")
    norm_evidence: list[Any] = []
    if not isinstance(raw_evidence, list) or not raw_evidence:
        errors.append(
            "'checked_evidence' must be a non-empty list of concrete checked evidence even on a clean review."
        )
    else:
        for idx, ev in enumerate(raw_evidence):
            if not _validate_evidence_item(ev):
                errors.append(
                    f"checked_evidence[{idx}] must name concrete evidence (target/ref + check/note), not a vague placeholder."
                )
            else:
                norm_evidence.append(copy.deepcopy(ev))

    checks_to_verify = tuple(required_family_checks) if required_family_checks is not None else FAMILY_AUDIT_CHECKS
    raw_fa = output.get("family_audit")
    missing_family_checks = _audit_checks("family_audit", raw_fa, checks_to_verify, require_family_audit, errors)

    audit_res = _validate_five_audits(
        output.get("audits"),
        required=five_audits_required,
        errors=errors,
    )
    norm_audits = audit_res.audits
    missing_audits = audit_res.missing_audits
    missing_audit_subchecks = audit_res.missing_subchecks
    failing_audits = audit_res.failing_audits
    all_audits_passed = audit_res.all_passed

    raw_rm = output.get("reading_minimality_audit")
    folded_rm = _fold_minimality_evidence(norm_audits) if raw_rm is None else None
    use_folded = raw_rm is None and folded_rm is not None and not missing_audit_subchecks.get("minimality")
    effective_rm = folded_rm if use_folded else raw_rm
    missing_rm_checks = _audit_checks(
        "reading_minimality_audit",
        effective_rm,
        READING_MINIMALITY_CHECKS,
        False if use_folded else require_reading_minimality,
        errors,
        strict_audit=bool(five_audits_required or norm_audits),
    )

    if draft and require_reading_minimality and not raw_findings:
        try:
            _require_reading_evidence(draft)
        except ReviewerValidationError as exc:
            errors.extend(exc.errors)

    raw_limits = output.get("limits")
    if isinstance(raw_limits, str) and raw_limits.strip():
        stated_limits = [raw_limits.strip()]
    elif isinstance(raw_limits, list):
        stated_limits = [str(x).strip() for x in raw_limits if str(x).strip()]
    else:
        stated_limits = []

    res = {
        "ok": len(errors) == 0,
        "errors": errors,
        "clean_review": len(errors) == 0 and len(norm_findings) == 0 and (all_audits_passed is not False),
        "findings": norm_findings,
        "checked_evidence": norm_evidence,
        "family_audit": copy.deepcopy(raw_fa) if isinstance(raw_fa, dict) else {},
        "missing_family_checks": missing_family_checks,
        "reading_minimality_audit": copy.deepcopy(effective_rm) if isinstance(effective_rm, dict) else {},
        "missing_reading_minimality_checks": missing_rm_checks,
        "audits": norm_audits,
        "missing_audits": missing_audits,
        "missing_audit_subchecks": missing_audit_subchecks,
        "failing_audits": failing_audits,
        "all_audits_passed": all_audits_passed,
        "stated_limits": stated_limits,
    }
    if raise_on_error and errors:
        raise ReviewerValidationError(errors)
    return res


def invalidate_approvals_for_revision(
    root: str | Path,
    *,
    new_revision: int,
    invalidate_from: str = "adjudicated_plan",
    reason: str = "",
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Bump gate_revision and reopen approval from invalidate_from onward without touching deliverables."""
    checkpoints.require_parent_writer(owner_role, "state manifest approvals")
    if invalidate_from not in intake.APPROVAL_STAGES:
        raise ValueError(
            f"Unknown approval stage {invalidate_from!r}; expected one of {intake.APPROVAL_STAGES}"
        )
    if not isinstance(new_revision, int) or isinstance(new_revision, bool) or new_revision < 1:
        raise ValueError(f"new_revision must be a positive integer (got {new_revision!r})")

    canonical_root = subject_state.resolve_subject_root(root)
    manifest = subject_state.StateManifest(canonical_root, owner_role=owner_role)
    state = manifest.load()
    if state.get("execution", "interactive") == "interactive":
        idx = intake.APPROVAL_STAGES.index(invalidate_from)
        approvals = dict(state.get("approvals") or {})
        approvals[invalidate_from] = {
            "revision": new_revision,
            "status": "pending",
            "note": reason,
        }
        for downstream in intake.APPROVAL_STAGES[idx + 1:]:
            approvals[downstream] = {
                "revision": new_revision,
                "status": "invalidated",
                "note": reason,
            }
        state["approvals"] = approvals
        state["current_gate"] = invalidate_from
        state["phase"] = invalidate_from
    state["gate_revision"] = new_revision
    return manifest.save(state)


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clean_num(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(float(value), 4)


def _recompute_numeric_map(
    base_totals: dict[str, Any],
    decisions: list[dict[str, Any]],
    *,
    delta_key: str,
    capacities: dict[str, int | float] | None = None,
) -> dict[str, Any]:
    before: dict[str, int | float] = {}
    after: dict[str, int | float] = {}
    caps: dict[str, int | float] = dict(capacities or {})
    for key, val in base_totals.items():
        k = str(key)
        if isinstance(val, dict):
            num = val.get("scheduled_min", val.get("minutes", val.get("total", 0)))
            if _is_num(val.get("capacity_min")):
                caps[k] = val["capacity_min"]
        else:
            num = val
        if not _is_num(num):
            raise AdjudicationError(f"Non-numeric total for {k!r}: {num!r}")
        before[k] = _clean_num(float(num))
        after[k] = _clean_num(float(num))

    affected_keys: set[str] = set()
    for dec in decisions:
        if dec["disposition"] == "reject":
            continue
        deltas = dec.get(delta_key)
        if not isinstance(deltas, dict):
            continue
        for raw_k, delta in deltas.items():
            k = str(raw_k)
            if not _is_num(delta):
                raise AdjudicationError(
                    f"Decision for {dec['finding_id']!r} has non-numeric {delta_key}[{k!r}]: {delta!r}"
                )
            before.setdefault(k, 0)
            after[k] = _clean_num(float(after.get(k, 0)) + float(delta))
            affected_keys.add(k)

    over_capacity = sorted(
        k for k, cap in caps.items() if k in after and float(after[k]) > float(cap)
    )
    total_before = _clean_num(sum(float(v) for v in before.values()))
    total_after = _clean_num(sum(float(v) for v in after.values()))
    return {
        "before": before,
        "after": after,
        "total_before": total_before,
        "total_after": total_after,
        "delta_total": _clean_num(float(total_after) - float(total_before)),
        "affected_keys": sorted(affected_keys),
        "over_capacity_days": over_capacity,
    }


def _render_decisions_md(record: dict[str, Any]) -> str:
    lines = [
        f"# Adjudication Decisions (Revision {record['revision']} -> {record['target_revision']})",
        "",
        f"- Next action: {record['next_action']}",
        f"- Requires matching planner rewrite: {'yes' if record['requires_planner_rewrite'] else 'no'}",
        f"- Requires independent re-review: {'yes' if record['requires_rereview'] else 'no'}",
        "",
        "## Decisions",
        "",
    ]
    for dec in record["decisions"]:
        tradeoff_part = f" | Tradeoff: {dec['time_tradeoff']}" if dec.get("time_tradeoff") else ""
        lines.append(
            f"- **{dec['finding_id']}** ({dec['disposition']}): {dec['reason']} | "
            f"Evidence: {dec['evidence']}{tradeoff_part}"
        )
    if not record["decisions"]:
        lines.append("- No findings reported (clean review).")
    if isinstance(record.get("audits"), dict) and record["audits"]:
        lines.extend(["", "## Five Audits", ""])
        for audit_name in REVIEW_AUDITS:
            entry = record["audits"].get(audit_name)
            if isinstance(entry, dict):
                lines.append(f"- **{audit_name}**: {entry.get('status')}")
    if record.get("digest_drift"):
        drifted = ", ".join(str(d.get("artifact") or "unknown") for d in record["digest_drift"])
        lines.extend([
            "",
            "## Semantic Digest Invalidation",
            f"- Auto-invalidated due to semantic digest drift in: {drifted}",
        ])
    if not record.get("budget_free"):
        lines.extend([
            "",
            "## Recomputed Totals",
            f"- Before total: {record['recomputed_totals']['total_before']} min",
            f"- After total: {record['recomputed_totals']['total_after']} min",
            f"- Delta: {record['recomputed_totals']['delta_total']} min",
        ])
    return "\n".join(lines) + "\n"


def record_adjudication(
    root: str | Path,
    *,
    review_output: dict[str, Any],
    decisions: list[dict[str, Any]],
    draft: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    daily_totals: dict[str, Any] | None = None,
    mark_totals: dict[str, Any] | None = None,
    capacities: dict[str, int | float] | None = None,
    topic_priorities: dict[str, Any] | None = None,
    tasks: list[dict[str, Any]] | None = None,
    omissions: dict[str, dict[str, Any]] | list[dict[str, Any]] | None = None,
    completed_evidence: dict[str, list[str]] | list[dict[str, Any]] | None = None,
    revision: int = 1,
    next_revision: int | None = None,
    force_major_rewrite: bool = False,
    budget_free: bool = False,
    require_prerequisite_graph: bool = False,
    require_selection_rationale: bool = False,
    require_five_audits: bool = False,
    write: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Record parent accept/modify/reject adjudication, recompute totals when applicable, and route follow-up (D13.4, #22)."""
    if write:
        checkpoints.require_parent_writer(owner_role, "adjudication decisions")

    canonical_root = subject_state.resolve_subject_root(root)
    context = _review_draft(canonical_root, draft)
    has_disk_profile, has_disk_synthesis = _persisted_review_inputs(canonical_root)
    eff_profile = profile
    eff_synthesis: dict[str, Any] | None = None
    docs = _load_matching_review_docs(canonical_root, revision)
    bundle_doc = docs.bundle
    if isinstance(bundle_doc.get("reviewed_digests"), dict):
        b_sources = _digest_sources(bundle_doc["reviewed_digests"])
        if eff_profile is None and not has_disk_profile and b_sources.get("profile") == "inline" and isinstance(bundle_doc.get("student_requirements"), dict):
            eff_profile = bundle_doc["student_requirements"]
        if not has_disk_synthesis and b_sources.get("synthesis") == "inline" and isinstance(bundle_doc.get("evidence_products"), dict):
            eff_synthesis = bundle_doc["evidence_products"]
    baseline_digests = docs.baseline("adjudication")
    try:
        if baseline_digests is not None:
            current_digests, digest_drift = _verify_reviewed_digests_against_root(
                canonical_root,
                expected=baseline_digests,
                revision=revision,
                study_plan=context,
                profile=eff_profile,
                synthesis_artifacts=eff_synthesis,
                cross_check_bundle=False,
            )
        else:
            current_digests = compute_semantic_digests(
                canonical_root,
                study_plan=context,
                profile=eff_profile,
                synthesis_artifacts=eff_synthesis,
            )
            digest_drift = []
    except ValueError as exc:
        if write and baseline_digests is not None:
            _invalidate_for_digest_drift(
                canonical_root, current_revision=revision,
                drift=[{"artifact": "semantic_artifact", "reason": str(exc)}],
            )
        raise ReviewerValidationError([str(exc)]) from exc
    strict_review = _requires_five_audits(canonical_root, context, explicit=require_five_audits)
    if (strict_review and baseline_digests is None) or (
        _requires_digests(bundle_doc) and bundle_doc.get("reviewed_digests") is None
    ):
        digest_drift.append({"artifact": "reviewed_digests", "reason": "missing_reviewed_digests"})
    auto_invalidated = bool(digest_drift)

    try:
        _check_prerequisite_graph_gate(
            canonical_root,
            context,
            require=require_prerequisite_graph,
        )
        _check_selection_rationale_gate(
            canonical_root,
            context,
            require=require_selection_rationale,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        if write and auto_invalidated:
            _invalidate_for_digest_drift(canonical_root, current_revision=revision, drift=digest_drift)
        raise ReviewerValidationError([str(exc)]) from exc
    is_budget_free = budget_free or _simplified(context)
    five_audits_required = strict_review
    validated = validate_reviewer_output(
        review_output,
        draft=context,
        budget_free=is_budget_free,
        require_five_audits=five_audits_required,
        raise_on_error=True,
    )
    finding_ids = [str(f["id"]).strip() for f in validated["findings"]]
    finding_set = set(finding_ids)

    if not isinstance(decisions, list):
        raise AdjudicationError("decisions must be a list.")

    seen_fids: set[str] = set()
    norm_decisions: list[dict[str, Any]] = []
    for idx, raw in enumerate(decisions):
        if not isinstance(raw, dict):
            raise AdjudicationError(f"decisions[{idx}] must be an object.")
        fid = str(raw.get("finding_id") or "").strip()
        if not fid:
            raise AdjudicationError(f"decisions[{idx}] missing finding_id.")
        if fid not in finding_set:
            raise AdjudicationError(f"Decision references unknown finding_id: {fid!r}.")
        if fid in seen_fids:
            raise AdjudicationError(f"Duplicate decision for finding_id: {fid!r}.")
        seen_fids.add(fid)

        disp = str(raw.get("disposition") or "").strip().casefold()
        if disp not in ADJUDICATION_DISPOSITIONS:
            raise AdjudicationError(
                f"Decision for {fid!r} has invalid disposition {raw.get('disposition')!r}; "
                f"expected one of {ADJUDICATION_DISPOSITIONS}."
            )
        req_dec_fields = ("reason", "evidence") if is_budget_free else ("reason", "evidence", "time_tradeoff")
        for req_field in req_dec_fields:
            val = raw.get(req_field)
            if not isinstance(val, str) or not val.strip():
                raise AdjudicationError(
                    f"Decision for {fid!r} missing required non-empty field {req_field!r}."
                )
        entry = copy.deepcopy(raw)
        entry["finding_id"] = fid
        entry["disposition"] = disp
        entry["reason"] = raw["reason"].strip()
        entry["evidence"] = raw["evidence"].strip()
        entry["time_tradeoff"] = str(raw.get("time_tradeoff") or raw.get("tradeoff") or "").strip()
        norm_decisions.append(entry)

    missing_fids = [fid for fid in finding_ids if fid not in seen_fids]
    if missing_fids:
        raise AdjudicationError(
            "Missing adjudication decision(s) for finding ID(s): " + ", ".join(missing_fids)
        )

    base_daily = daily_totals if daily_totals is not None else ((draft or {}).get("daily_totals") or {})
    base_marks = mark_totals if mark_totals is not None else ((draft or {}).get("mark_totals") or {})
    recomputed_totals = _recompute_numeric_map(
        base_daily, norm_decisions, delta_key="day_deltas", capacities=capacities
    )
    recomputed_marks = _recompute_numeric_map(
        base_marks, norm_decisions, delta_key="mark_deltas"
    )

    traceability: dict[str, Any] | None = None
    if topic_priorities is not None:
        traceability = synthesis.validate_priority_traceability(
            topic_priorities,
            tasks=tasks,
            omissions=omissions,
            completed_evidence=completed_evidence,
            raise_on_error=False,
        )

    applied_decisions = [d for d in norm_decisions if d["disposition"] in {"accept", "modify"}]
    requires_planner_rewrite = bool(
        force_major_rewrite or any(bool(d.get("major_rewrite")) for d in applied_decisions)
    )
    requires_rereview = bool(
        requires_planner_rewrite or any(bool(d.get("material")) for d in applied_decisions) or auto_invalidated
    )

    if requires_planner_rewrite:
        next_action = "return_to_matching_planner"
        target_role: str | None = "fresh_planner"
    elif requires_rereview:
        next_action = "independent_rereview"
        target_role = "reviewer"
    else:
        next_action = "proceed_to_plan_approval"
        target_role = None

    approval_blocked = validated["all_audits_passed"] is False or auto_invalidated
    if approval_blocked and not requires_rereview:
        failing = validated["failing_audits"] or list(REVIEW_AUDITS)
        raise AdjudicationError(
            "Adjudication approval blocked by non-pass audit(s): " + ", ".join(failing) + "."
        )

    if is_budget_free and finding_ids and not requires_rereview:
        _require_reading_evidence(context)

    target_revision = (
        next_revision
        if next_revision is not None
        else (revision + 1 if requires_rereview else revision)
    )
    if auto_invalidated and target_revision <= revision:
        target_revision = revision + 1
    persisted_digests = baseline_digests if auto_invalidated or baseline_digests is not None else current_digests

    record: dict[str, Any] = {
        "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
        "budget_free": is_budget_free,
        "revision": revision,
        "target_revision": target_revision,
        "clean_review": validated["clean_review"] and not auto_invalidated,
        "decisions": norm_decisions,
        "checked_evidence": validated["checked_evidence"],
        "reading_minimality_audit": validated["reading_minimality_audit"],
        "recomputed_totals": recomputed_totals,
        "recomputed_marks": recomputed_marks,
        "traceability": traceability,
        "requires_planner_rewrite": requires_planner_rewrite,
        "requires_rereview": requires_rereview,
        "auto_invalidated": auto_invalidated,
        "digest_drift": digest_drift,
        "reviewed_digests": persisted_digests,
        "next_action": next_action,
        "target_role": target_role,
        "recorded_at": _utc_now(),
    }
    if auto_invalidated:
        record["current_digests"] = current_digests
        record["approval_blocked"] = True
    if five_audits_required or validated["audits"]:
        record["audits"] = validated["audits"]
        record["all_audits_passed"] = validated["all_audits_passed"]
        record["failing_audits"] = validated["failing_audits"]
        record["approval_blocked"] = approval_blocked
    if five_audits_required:
        record["requires_five_audits"] = True
        record["requires_semantic_digests"] = True

    if write:
        plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
        plan_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_json(plan_dir / "decisions.json", record)
        subject_state.atomic_write_text(plan_dir / "decisions.md", _render_decisions_md(record))

        manifest = subject_state.StateManifest(canonical_root, owner_role=owner_role)
        if requires_rereview and target_revision > revision and manifest.exists():
            invalidate_from = "draft" if requires_planner_rewrite else "adjudicated_plan"
            if auto_invalidated and not requires_planner_rewrite:
                reason_txt = f"Automatic semantic-digest invalidation from revision {revision}: {_format_drift_artifacts(digest_drift)}"
            else:
                reason_txt = f"Material adjudication change from revision {revision}: {next_action}"
            invalidate_approvals_for_revision(
                canonical_root,
                new_revision=target_revision,
                invalidate_from=invalidate_from,
                reason=reason_txt,
                owner_role=owner_role,
            )

    return record


def _normalize_final_check_policy(policy: str) -> str:
    if not isinstance(policy, str) or not policy.strip():
        raise ValueError(
            f"Final check policy must be one of {FINAL_CHECK_POLICIES} (got {policy!r})"
        )
    norm = policy.strip().casefold().replace(" ", "_").replace("-", "_")
    if norm not in FINAL_CHECK_POLICIES:
        raise ValueError(
            f"Unsupported final check policy {policy!r}; expected one of {FINAL_CHECK_POLICIES}"
        )
    return norm


def decide_final_check_route(
    policy: str,
    *,
    risk_signals: dict[str, Any] | None = None,
    is_material_revision: bool = False,
    reviewer_available: bool = True,
    capabilities: dict[str, Any] | None = None,
    draft_review_completed: bool = True,
    parent_semantic_verified: bool = True,
    root: str | Path | None = None,
    revision: int = 1,
    write: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Select final-check route honoring Automatic, Always, and Scripts only with logged reason (D13.6-7)."""
    if write:
        checkpoints.require_parent_writer(owner_role, "final-check route")
        if root is None:
            raise ValueError("root is required when write=True")

    norm_policy = _normalize_final_check_policy(policy)
    signals = dict(risk_signals or {})
    triggered: list[str] = [
        sig for sig in HIGH_RISK_CONDITIONS if bool(signals.get(sig))
    ]
    if is_material_revision and "major_revision" not in signals and "major_revision" not in triggered:
        triggered.append("major_revision")

    cap_ok = True
    if isinstance(capabilities, dict):
        cap = capabilities.get("concurrency_cap", 5)
        if isinstance(cap, int) and not isinstance(cap, bool) and cap <= 0:
            cap_ok = False
    checker_available = bool(reviewer_available and cap_ok)

    if not draft_review_completed:
        decision: dict[str, Any] = {
            "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
            "ok": False,
            "status": "blocked_missing_draft_review",
            "policy": norm_policy,
            "route": "blocked",
            "run_final_checker": False,
            "fresh_context": False,
            "checker_available": checker_available,
            "triggered_risk_signals": triggered,
            "requires_draft_review": True,
            "draft_review_completed": False,
            "requires_parent_semantic_verification": True,
            "parent_semantic_verified": bool(parent_semantic_verified),
            "downgraded_to_scripts_only": False,
            "revision": revision,
            "reason": (
                "Independent draft review is required before finalizing under all policies "
                "(including scripts_only)."
            ),
            "recorded_at": _utc_now(),
        }
    elif norm_policy == "always":
        status = "ready" if checker_available else "checker_unavailable_retry_required"
        reason = (
            "Policy 'always' requires a fresh final checker on every new or materially revised output set."
        )
        if not checker_available:
            reason += " Checker is currently unavailable; retry required without downgrading to scripts_only."
        decision = {
            "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
            "ok": checker_available,
            "status": status,
            "policy": norm_policy,
            "route": "fresh_final_checker",
            "run_final_checker": True,
            "fresh_context": True,
            "checker_available": checker_available,
            "triggered_risk_signals": triggered,
            "requires_draft_review": True,
            "draft_review_completed": True,
            "requires_parent_semantic_verification": True,
            "parent_semantic_verified": bool(parent_semantic_verified),
            "downgraded_to_scripts_only": False,
            "revision": revision,
            "reason": reason,
            "recorded_at": _utc_now(),
        }
    elif norm_policy == "automatic" and triggered:
        status = "ready" if checker_available else "checker_unavailable_retry_required"
        reason = (
            f"Policy 'automatic' triggered fresh final checker for high-risk signal(s): "
            f"{', '.join(triggered)}."
        )
        if not checker_available:
            reason += " Checker is currently unavailable; retry required without downgrading to scripts_only."
        decision = {
            "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
            "ok": checker_available,
            "status": status,
            "policy": norm_policy,
            "route": "fresh_final_checker",
            "run_final_checker": True,
            "fresh_context": True,
            "checker_available": checker_available,
            "triggered_risk_signals": triggered,
            "requires_draft_review": True,
            "draft_review_completed": True,
            "requires_parent_semantic_verification": True,
            "parent_semantic_verified": bool(parent_semantic_verified),
            "downgraded_to_scripts_only": False,
            "revision": revision,
            "reason": reason,
            "recorded_at": _utc_now(),
        }
    elif norm_policy == "automatic":
        ok = bool(parent_semantic_verified)
        decision = {
            "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
            "ok": ok,
            "status": "scripts_and_parent_ready" if ok else "pending_parent_semantic_verification",
            "policy": norm_policy,
            "route": "scripts_and_parent_only",
            "run_final_checker": False,
            "fresh_context": False,
            "checker_available": checker_available,
            "triggered_risk_signals": [],
            "requires_draft_review": True,
            "draft_review_completed": True,
            "requires_parent_semantic_verification": True,
            "parent_semantic_verified": bool(parent_semantic_verified),
            "downgraded_to_scripts_only": False,
            "revision": revision,
            "reason": (
                "No high-risk signals detected under policy 'automatic'; deterministic scripts "
                "and parent semantic verification remain required."
            ),
            "recorded_at": _utc_now(),
        }
    else:  # scripts_only
        ok = bool(parent_semantic_verified)
        decision = {
            "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
            "ok": ok,
            "status": "scripts_only_ready" if ok else "pending_parent_semantic_verification",
            "policy": norm_policy,
            "route": "scripts_only",
            "run_final_checker": False,
            "fresh_context": False,
            "checker_available": checker_available,
            "triggered_risk_signals": triggered,
            "requires_draft_review": True,
            "draft_review_completed": True,
            "requires_parent_semantic_verification": True,
            "parent_semantic_verified": bool(parent_semantic_verified),
            "downgraded_to_scripts_only": False,
            "revision": revision,
            "reason": (
                "Policy 'scripts_only' omits the additional final checker; independent draft "
                "review and parent semantic verification remain required."
            ),
            "recorded_at": _utc_now(),
        }

    if write and root is not None:
        canonical_root = subject_state.resolve_subject_root(root)
        plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
        plan_dir.mkdir(parents=True, exist_ok=True)
        subject_state.atomic_write_json(
            plan_dir / "final-check.json",
            {"schema_version": REVIEW_FLOW_SCHEMA_VERSION, "route_decision": decision, "outcome": None},
        )
        manifest = subject_state.StateManifest(canonical_root, owner_role=owner_role)
        if manifest.exists():
            manifest.update(final_check_route=decision)

    return decision


def require_verified_publication(base: Path, state: dict, profile: dict, plan: dict) -> None:
    """Check persisted adjudication and final-check evidence for the active gate revision."""
    def load(name: str) -> dict:
        path = base / name
        doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(doc, dict):
            raise ValueError(f"Invalid publication record {name}")
        return doc

    revision = state.get("gate_revision", 1)
    check = load("planning/final-check.json")
    route = check.get("route_decision") or {}
    outcome = check.get("outcome") or {}
    if type(revision) is not int or revision < 1 or not isinstance(route, dict):
        raise ValueError("Invalid plan revision or final check route")
    update = load("update-plan.json")
    update_route = update.get("final_check_route") or {}
    policy = (profile.get("final_check_policy") or state.get("final_check_policy")
              or update_route.get("policy") or "automatic")
    signals = {}
    for source in (profile, state, plan):
        for key in HIGH_RISK_CONDITIONS:
            if source.get(key) or (source.get("risk_signals") or {}).get(key):
                signals[key] = True
    for decision in (route, state.get("final_check_route") or {}, update_route):
        signals.update(dict.fromkeys(decision.get("triggered_risk_signals") or (), True))
    expected = decide_final_check_route(policy, risk_signals=signals, is_material_revision=revision > 1, revision=revision)
    required = expected["run_final_checker"]
    if required and not outcome:
        record_final_check_outcome(
            base.parent, route_decision=expected, revision=revision, outcome="unavailable",
            failure_reason="Required final check is missing. Request approval to retry.",
        )
    if not isinstance(outcome, dict) or outcome.get("overall_success") is not True:
        status = outcome.get("status") if isinstance(outcome, dict) else None
        raise ValueError(f"Publication blocked by final check: {status or 'unverified_final_check'}")
    review = load("planning/decisions.json")
    bundle = load("planning/reviewer-bundle.json")
    if (not review.get("checked_evidence") or review.get("requires_rereview") is not False
            or route.get("draft_review_completed") is not True):
        raise ValueError("Publication requires independent draft review and adjudication")
    five_audits_required = _requires_five_audits(
        base.parent,
        plan,
        explicit=bool(
            state.get("requires_five_audits")
            or bundle.get("requires_five_audits")
            or review.get("requires_five_audits")
        ),
        include_decisions=True,
    )
    if five_audits_required or review.get("audits") is not None:
        audit_errors: list[str] = []
        audit_res = _validate_five_audits(
            review.get("audits"),
            required=five_audits_required,
            errors=audit_errors,
        )
        if audit_errors:
            raise ValueError("Publication blocked: " + "; ".join(audit_errors))
        if audit_res.all_passed is not True:
            raise ValueError(
                "Publication blocked by non-pass audit(s): " + ", ".join(audit_res.failing_audits or REVIEW_AUDITS)
            )
        if review.get("approval_blocked") is True:
            raise ValueError("Publication blocked: adjudication approval is blocked.")
    if _simplified(plan) and _extract_reading_justifications(plan):
        raw_rm = review.get("reading_minimality_audit")
        if raw_rm is None and isinstance(review.get("audits"), dict):
            raw_rm = _fold_minimality_evidence(review["audits"])
        errors: list[str] = []
        _audit_checks(
            "reading_minimality_audit",
            raw_rm,
            READING_MINIMALITY_CHECKS,
            True,
            errors,
            strict_audit=bool(five_audits_required or review.get("audits") is not None),
        )
        if errors:
            raise ValueError("Publication blocked: " + "; ".join(errors))
        _require_reading_evidence(plan)
    if five_audits_required or _requires_digests(state, review, bundle):
        reason = _review_drift_reason(
            base.parent, review.get("reviewed_digests"), revision,
            study_plan=plan, profile=profile, skip_inline_keys=frozenset({"synthesis"}),
        )
        if reason:
            raise ValueError(f"Publication blocked: {reason}")
    _check_prerequisite_graph_gate(base.parent, plan)
    _check_selection_rationale_gate(base.parent, plan)
    if any(type(value) is not int or value != revision for value in (
        review.get("revision"), route.get("revision"), outcome.get("revision"), outcome.get("verified_revision")
    )):
        raise ValueError("Review or final check belongs to a different plan revision")
    if (route.get("ok") is not True or not route.get("reason")
            or (required and route.get("fresh_context") is not True)
            or route.get("parent_semantic_verified") is not True
            or outcome.get("outcome") != "passed" or outcome.get("missing_bundle_items")
            or outcome.get("status") != ("verified" if required else "verified_without_extra_checker")
            or any(record.get("policy") != expected["policy"] or record.get("route") != expected["route"]
                   or record.get("run_final_checker") is not required for record in (route, outcome))):
        raise ValueError("Publication blocked by final check policy or incomplete verification")


def record_final_check_outcome(
    root: str | Path,
    *,
    route_decision: dict[str, Any],
    outcome: str,
    findings: dict[str, Any] | None = None,
    checked_bundle: dict[str, Any] | None = None,
    failure_reason: str = "",
    retry_approved: bool = False,
    retry_attempt: int = 0,
    deterministic_passed: bool = True,
    parent_semantic_verified: bool = True,
    revision: int = 1,
    budget_free: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Persist final-check outcome; never report success or downgrade on incomplete triggered checks (D13.7, D21)."""
    checkpoints.require_parent_writer(owner_role, "final-check outcome")
    canonical_root = subject_state.resolve_subject_root(root)

    if not isinstance(route_decision, dict):
        raise ValueError("route_decision must be a dict returned by decide_final_check_route.")
    norm_outcome = str(outcome or "").strip().casefold()
    if norm_outcome not in FINAL_CHECK_OUTCOMES:
        raise ValueError(
            f"Unsupported final-check outcome {outcome!r}; expected one of {sorted(FINAL_CHECK_OUTCOMES)}"
        )

    run_checker = bool(route_decision.get("run_final_checker"))
    draft_reviewed = bool(route_decision.get("draft_review_completed", True))
    missing_bundle_items: list[str] = []
    if checked_bundle is not None:
        if not isinstance(checked_bundle, dict):
            raise ValueError("checked_bundle must be a dict.")
        missing_bundle_items = [k for k in FINAL_CHECK_BUNDLE_KEYS if k not in checked_bundle]

    record: dict[str, Any] = {
        "schema_version": REVIEW_FLOW_SCHEMA_VERSION,
        "revision": revision,
        "policy": route_decision.get("policy"),
        "route": route_decision.get("route"),
        "route_reason": route_decision.get("reason"),
        "run_final_checker": run_checker,
        "outcome": norm_outcome,
        "downgraded_to_scripts_only": False,
        "missing_bundle_items": missing_bundle_items,
        "retry_offered": False,
        "retry_approved": bool(retry_approved),
        "retry_attempt": retry_attempt,
        "requires_revalidation": False,
        "failed_stage": None,
        "failure_reason": failure_reason,
        "verified_revision": None,
        "findings": None,
        "recorded_at": _utc_now(),
    }

    if norm_outcome == "retry_approved":
        if not retry_approved:
            raise FinalCheckError("Final-check retry requires explicit approval (retry_approved=True).")
        record.update({
            "status": "retry_scheduled",
            "overall_success": False,
            "retry_offered": False,
            "retry_attempt": retry_attempt + 1,
            "message": "Approved retry scheduled for the fresh final checker.",
        })
    elif run_checker and norm_outcome in {"failed", "unavailable", "timed_out"}:
        reason_txt = failure_reason.strip() or f"Final checker did not complete ({norm_outcome})."
        record.update({
            "status": "unverified_final_check",
            "overall_success": False,
            "retry_offered": True,
            "failed_stage": "final_check",
            "failure_reason": reason_txt,
            "message": (
                "Triggered/requested final check did not finish. Recorded as "
                "unverified_final_check; offer an approved retry without reporting "
                "overall success or silently downgrading to scripts_only."
            ),
        })
    elif norm_outcome == "findings_reported":
        validated = validate_reviewer_output(findings or {}, budget_free=budget_free, raise_on_error=True)
        record.update({
            "status": "adjudication_required",
            "overall_success": False,
            "requires_revalidation": True,
            "findings": validated,
            "message": "Final checker reported findings; parent adjudication and revalidation required.",
        })
    elif not draft_reviewed:
        record.update({
            "status": "blocked_missing_draft_review",
            "overall_success": False,
            "failed_stage": "draft_review",
            "message": "Independent draft review is required before reporting a verified result.",
        })
    elif not deterministic_passed:
        record.update({
            "status": "failed_deterministic_checks",
            "overall_success": False,
            "failed_stage": "deterministic_validation",
            "message": "Deterministic checks failed; resolve defects before reporting success.",
        })
    elif not parent_semantic_verified:
        record.update({
            "status": "pending_parent_semantic_verification",
            "overall_success": False,
            "failed_stage": "parent_semantic_verification",
            "message": "Parent semantic verification is required before reporting success.",
        })
    elif norm_outcome == "passed" and run_checker:
        record.update({
            "status": "verified",
            "overall_success": True,
            "verified_revision": revision,
            "message": "Fresh final check, deterministic checks, and parent semantic verification passed.",
        })
    elif norm_outcome == "passed" and not run_checker:
        record.update({
            "status": "verified_without_extra_checker",
            "overall_success": True,
            "verified_revision": revision,
            "message": "Draft review, deterministic checks, and parent semantic verification passed (no extra checker required by route).",
        })
    else:
        record.update({
            "status": "unverified_final_check",
            "overall_success": False,
            "retry_offered": True,
            "failed_stage": "final_check",
            "message": f"Final check did not pass ({norm_outcome}).",
        })

    plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
    plan_dir.mkdir(parents=True, exist_ok=True)
    subject_state.atomic_write_json(
        plan_dir / "final-check.json",
        {"schema_version": REVIEW_FLOW_SCHEMA_VERSION, "route_decision": route_decision, "outcome": record},
    )

    manifest = subject_state.StateManifest(canonical_root, owner_role=owner_role)
    if manifest.exists():
        manifest.update(
            status=record["status"],
            final_check_status=record["status"],
            final_check_route=route_decision,
            verified_revision=record["verified_revision"],
        )

    return record


def _load_json_arg(raw: str | None) -> Any:
    if raw is None:
        return None
    stripped = raw.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        return json.loads(stripped)
    return json.loads(Path(stripped).read_text(encoding="utf-8"))


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Fresh planner matching, independent review challenge, adjudication, and final-check routing (D13)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("planner-dispatch", help="Validate/prepare fresh matching planner dispatch.")
    p_plan.add_argument("--root", default=None)
    p_plan.add_argument("--brief", required=True, help="Path or inline JSON for compact planner brief.")
    p_plan.add_argument("--capabilities", required=True, help="Path or inline JSON for host capabilities.")
    p_plan.add_argument("--author-role", default="fresh_planner", dest="author_role")
    p_plan.add_argument("--requested-model", default=None, dest="requested_model", help="Optional path or inline JSON for requested planner model.")
    p_plan.add_argument("--approved-override", default=None, dest="approved_override", help="Optional path or inline JSON for intake-approved planner override.")
    p_plan.add_argument("--grants", default=None, help="Optional path or inline JSON for provider sharing grants.")
    p_plan.add_argument("--consent", default=None, help="Optional path or inline JSON for spending/destructive consent.")
    p_plan.add_argument("--revision", type=int, default=1)
    p_plan.add_argument("--write", action="store_true")
    p_plan.add_argument("--owner-role", default="parent", dest="owner_role")
    p_plan.add_argument("--json", action="store_true", dest="as_json")

    p_rev = sub.add_parser("reviewer-bundle", help="Prepare independent reviewer bundle without planner self-evaluation.")
    p_rev.add_argument("--root", default=None)
    p_rev.add_argument("--input", required=True, help="Path or inline JSON containing bundle inputs.")
    p_rev.add_argument("--revision", type=int, default=1)
    p_rev.add_argument("--simplified", action="store_true", dest="simplified")
    p_rev.add_argument("--require-prerequisite-graph", action="store_true", dest="require_prerequisite_graph")
    p_rev.add_argument("--require-selection-rationale", action="store_true", dest="require_selection_rationale")
    p_rev.add_argument("--require-five-audits", action="store_true", dest="require_five_audits")
    p_rev.add_argument("--write", action="store_true")
    p_rev.add_argument("--owner-role", default="parent", dest="owner_role")
    p_rev.add_argument("--json", action="store_true", dest="as_json")

    p_val = sub.add_parser("validate-review", help="Validate structured reviewer findings and checked_evidence.")
    p_val.add_argument("--root", default=None)
    p_val.add_argument("--review", required=True, help="Path or inline JSON for reviewer output.")
    p_val.add_argument("--draft", help="Draft JSON (defaults to the saved reviewer bundle or study plan).")
    p_val.add_argument("--require-family-audit", action="store_true", dest="require_family_audit")
    p_val.add_argument("--require-five-audits", action="store_true", dest="require_five_audits")
    p_val.add_argument("--budget-free", action="store_true", dest="budget_free")
    p_val.add_argument("--json", action="store_true", dest="as_json")

    p_adj = sub.add_parser("adjudicate", help="Record accept/modify/reject adjudication and recompute totals.")
    p_adj.add_argument("--root", default=None)
    p_adj.add_argument("--review", required=True)
    p_adj.add_argument("--decisions", required=True)
    p_adj.add_argument("--draft", default=None)
    p_adj.add_argument("--revision", type=int, default=1)
    p_adj.add_argument("--budget-free", action="store_true", dest="budget_free")
    p_adj.add_argument("--require-prerequisite-graph", action="store_true", dest="require_prerequisite_graph")
    p_adj.add_argument("--require-selection-rationale", action="store_true", dest="require_selection_rationale")
    p_adj.add_argument("--require-five-audits", action="store_true", dest="require_five_audits")
    p_adj.add_argument("--write", action="store_true")
    p_adj.add_argument("--owner-role", default="parent", dest="owner_role")
    p_adj.add_argument("--json", action="store_true", dest="as_json")

    p_gate = sub.add_parser("check-gate", help="Enforce revision-bound interactive approval gate.")
    p_gate.add_argument("--root", default=None)
    p_gate.add_argument("--stage", choices=list(intake.APPROVAL_STAGES), default=None)
    p_gate.add_argument("--action", choices=sorted(ACTION_TO_STAGE), default=None)
    p_gate.add_argument("--revision", type=int, default=None)
    p_gate.add_argument("--json", action="store_true", dest="as_json")

    p_route = sub.add_parser("final-check-route", help="Select and log final-check routing policy.")
    p_route.add_argument("--root", default=None)
    p_route.add_argument("--policy", required=True)
    p_route.add_argument("--risk-signals", default=None, dest="risk_signals")
    p_route.add_argument("--material-revision", action="store_true", dest="material_revision")
    p_route.add_argument("--no-draft-review", action="store_true", dest="no_draft_review")
    p_route.add_argument("--revision", type=int, default=1)
    p_route.add_argument("--write", action="store_true")
    p_route.add_argument("--owner-role", default="parent", dest="owner_role")
    p_route.add_argument("--json", action="store_true", dest="as_json")

    p_out = sub.add_parser("final-check-outcome", help="Persist final-check outcome without silent downgrades.")
    p_out.add_argument("--root", default=None)
    p_out.add_argument("--route", required=True)
    p_out.add_argument("--outcome", required=True, choices=sorted(FINAL_CHECK_OUTCOMES))
    p_out.add_argument("--findings", default=None)
    p_out.add_argument("--budget-free", action="store_true")
    p_out.add_argument("--reason", default="")
    p_out.add_argument("--retry-approved", action="store_true", dest="retry_approved")
    p_out.add_argument("--revision", type=int, default=1)
    p_out.add_argument("--owner-role", default="parent", dest="owner_role")
    p_out.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    try:
        root = subject_state.resolve_subject_root(args.root)
        if args.command == "planner-dispatch":
            res = prepare_planner_dispatch(
                root,
                brief=_load_json_arg(args.brief),
                capabilities=_load_json_arg(args.capabilities),
                author_role=args.author_role,
                requested_model=_load_json_arg(args.requested_model) if args.requested_model else None,
                approved_override=_load_json_arg(args.approved_override) if args.approved_override else None,
                grants=_load_json_arg(args.grants) if args.grants else None,
                consent=_load_json_arg(args.consent) if args.consent else None,
                revision=args.revision,
                write=bool(args.write),
                owner_role=args.owner_role,
            )
            _emit(res, as_json=args.as_json)
            return 0 if res["ok"] else 1

        if args.command == "reviewer-bundle":
            data = _load_json_arg(args.input)
            res = prepare_reviewer_bundle(
                root,
                draft=data["draft"],
                student_requirements=data["student_requirements"],
                course_map=data["course_map"],
                evidence_products=data["evidence_products"],
                raw_subparts=data.get("raw_subparts", []),
                excluded_subparts=data.get("excluded_subparts", []),
                merged_subparts=data.get("merged_subparts", []),
                source_access_refs=data.get("source_access_refs", []),
                mock=data.get("mock"),
                rubric=data.get("rubric"),
                revision=args.revision,
                planner_context_id=data.get("planner_context_id"),
                reviewer_config=data.get("reviewer_config"),
                simplified_planning=bool(args.simplified),
                require_prerequisite_graph=bool(args.require_prerequisite_graph),
                require_selection_rationale=bool(args.require_selection_rationale),
                require_five_audits=bool(args.require_five_audits),
                write=bool(args.write),
                owner_role=args.owner_role,
            )
            _emit(res, as_json=args.as_json)
            return 0

        if args.command == "validate-review":
            resolved_draft = _review_draft(root, _load_json_arg(args.draft))
            five_audits_required = _requires_five_audits(
                root,
                resolved_draft,
                explicit=bool(args.require_five_audits),
                include_planning_files=args.draft is None,
                include_bundle=args.draft is None,
                include_decisions=False,
            )
            res = validate_reviewer_output(
                _load_json_arg(args.review),
                draft=resolved_draft,
                require_family_audit=bool(args.require_family_audit),
                require_five_audits=five_audits_required,
                budget_free=bool(args.budget_free),
            )
            _emit(res, as_json=args.as_json)
            return 0 if res["ok"] else 1

        if args.command == "adjudicate":
            res = record_adjudication(
                root,
                review_output=_load_json_arg(args.review),
                decisions=_load_json_arg(args.decisions),
                draft=_load_json_arg(args.draft),
                revision=args.revision,
                budget_free=bool(args.budget_free),
                require_prerequisite_graph=bool(args.require_prerequisite_graph),
                require_selection_rationale=bool(args.require_selection_rationale),
                require_five_audits=bool(args.require_five_audits),
                write=bool(args.write),
                owner_role=args.owner_role,
            )
            _emit(res, as_json=args.as_json)
            return 0

        if args.command == "check-gate":
            assert_gate_approved(root, stage=args.stage, revision=args.revision, action=args.action)
            _emit(
                {"ok": True, "root": root.as_posix(), "stage": args.stage, "action": args.action, "revision": args.revision},
                as_json=args.as_json,
            )
            return 0

        if args.command == "final-check-route":
            res = decide_final_check_route(
                args.policy,
                risk_signals=_load_json_arg(args.risk_signals),
                is_material_revision=bool(args.material_revision),
                draft_review_completed=not bool(args.no_draft_review),
                root=root,
                revision=args.revision,
                write=bool(args.write),
                owner_role=args.owner_role,
            )
            _emit(res, as_json=args.as_json)
            return 0 if res["ok"] else 1

        if args.command == "final-check-outcome":
            res = record_final_check_outcome(
                root,
                route_decision=_load_json_arg(args.route),
                outcome=args.outcome,
                findings=_load_json_arg(args.findings),
                budget_free=args.budget_free,
                failure_reason=args.reason,
                retry_approved=bool(args.retry_approved),
                revision=args.revision,
                owner_role=args.owner_role,
            )
            _emit(res, as_json=args.as_json)
            return 0 if res["overall_success"] else 1
    except GateBlockedError as exc:
        _emit({"ok": False, "error": str(exc), "stage": exc.stage, "reason": exc.reason}, as_json=args.as_json)
        return 1
    except (
        OSError,
        KeyError,
        ValueError,
        json.JSONDecodeError,
        subject_state.UnsafeRootError,
        subject_state.WriterOwnershipError,
        PlannerMatchError,
        ReviewerBundleError,
        ReviewerValidationError,
        AdjudicationError,
        FinalCheckError,
    ) as exc:
        if getattr(args, "as_json", False):
            _emit({"ok": False, "error": str(exc)}, as_json=True)
        else:
            print(str(exc), file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
