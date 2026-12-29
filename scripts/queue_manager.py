"""Workload estimation, batch planning, and five-slot rolling dispatch queue (D04)."""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from scripts import subject_state
except ImportError:
    import subject_state

QUEUE_FILENAME = "queue.json"
MAX_GLOBAL_SLOTS = 5
MAX_BATCH_UNITS = 12.0
MIN_TARGET_UNITS = 6.0
MAX_BATCH_FILES = 5

_SPENDING_TIER_ORDER: dict[str, int] = {
    "existing_only": 0,
    "free": 0,
    "included": 0,
    "new_paid_approved": 1,
    "paid": 1,
}
_REASONING_TIER_ORDER: dict[str, int] = {
    "low": 0,
    "medium": 1,
    "high": 2,
    "xhigh": 3,
    "max": 3,
}
_COST_TIER_ORDER: dict[str, int] = {"low": 0, "medium": 1, "high": 2}
_EFFORT_RANK: dict[str, int] = {
    "minimal": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "xhigh": 4,
    "max": 4,
}
_ROLE_STRENGTH_RANK: dict[str, int] = {
    "course_reader": 0,
    "td_tp_reader": 0,
    "exam_reader": 1,
    "final_checker": 1,
    "difficult_scan": 2,
    "reviewer": 2,
    "planner": 3,
}
_VISUAL_ESCALATION_REASONS: frozenset[str] = frozenset({
    "visual_uncertainty",
    "uncertain_scan",
    "scan",
    "scanned",
    "handwritten",
    "diagram",
    "diagram_heavy",
    "unreadable_scan",
    "image",
})
_NON_REPORTED_USAGE_SOURCES: frozenset[str] = frozenset({
    "estimated",
    "inferred",
    "synthetic",
    "mock",
    "approx",
    "approximate",
})

WORKER_ROLES: tuple[str, ...] = (
    "course_reader",
    "td_tp_reader",
    "exam_reader",
    "difficult_scan",
)
MATERIAL_WORKER_ROLES: frozenset[str] = frozenset({"course_reader", "td_tp_reader"})
EXAM_WORKER_ROLES: frozenset[str] = frozenset({"exam_reader", "difficult_scan"})
EXAM_ONLY_WORKER_ROLES: frozenset[str] = frozenset({"exam_reader"})
RETIRED_WORKER_ROLES: frozenset[str] = frozenset({"solution_specialist"})
EXAM_SOURCE_ROLES: frozenset[str] = frozenset({"exam", "correction"})
_VISUAL_CLASSIFICATIONS: frozenset[str] = frozenset({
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
# Legacy D04 (#20) exam fixtures price legible scans as ordinary_scan on exam_reader.
_LEGACY_NON_ESCALATED_CLASSES: frozenset[str] = frozenset({"ordinary_scan", "photo"})


def page_unit_weight_for_classification(classification: str | None) -> float:
    """Return canonical unit weight for a doc_prep page classification."""
    cls = str(classification or "searchable").strip().casefold()
    if cls == "scanned":
        return float(SCAN_UNIT_RATE)
    if cls in {"diagram_heavy", "mixed"}:
        return float(DENSE_UNIT_RATE)
    return float(TEXT_UNIT_RATE)

TEXT_UNIT_RATE = 1.0
SCAN_UNIT_RATE = 2.0
DENSE_UNIT_RATE = 3.0
CORRECTION_BONUS_RATE = 0.5

_DENSE_CLASSES = frozenset({"dense", "handwritten", "dense_handwritten", "diagram_heavy"})
_SCAN_CLASSES = frozenset({"ordinary_scan", "scan", "photo", "image"})
_BREAKDOWN_KEYS = (
    "text_pages",
    "ordinary_scan_pages",
    "scan_pages",
    "dense_pages",
    "handwritten_pages",
)


class BatchLimitError(ValueError):
    """Raised when an assignment exceeds unit/file limits without a valid exception."""


class QueueStateError(RuntimeError):
    """Raised for invalid queue transitions, undisclosed host modes, or integrity failures."""


class DuplicateClaimError(QueueStateError):
    """Raised when attempting to reuse an idempotency key or double-claim a batch."""


def _nonneg_float(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a non-negative number (got {value!r})")
    result = float(value)
    if result < 0:
        raise ValueError(f"{field} must be >= 0 (got {result})")
    return result


def _item_base_rate(item: dict[str, Any]) -> float:
    content_class = str(item.get("content_class") or item.get("material_type") or "").strip().casefold()
    if item.get("dense") or item.get("handwritten") or content_class in _DENSE_CLASSES:
        return DENSE_UNIT_RATE
    if (
        item.get("is_scan")
        or item.get("scanned") is True
        or content_class in _SCAN_CLASSES
        or str(item.get("file_type") or "").casefold() == "image"
    ):
        return SCAN_UNIT_RATE
    return TEXT_UNIT_RATE


def _item_is_correction(item: dict[str, Any]) -> bool:
    return bool(item.get("is_correction")) or str(item.get("role") or "").strip().casefold() == "correction"


def _normalize_worker_role_name(raw: Any) -> str:
    return str(raw or "").strip().casefold().replace("-", "_").replace(" ", "_")


def _normalize_class_token(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    norm = raw.strip().casefold().replace("-", "_").replace(" ", "_").replace("/", "_")
    return norm or None


def _item_needs_visual_routing(item: dict[str, Any]) -> bool:
    """Return True when a source item or slice requires visual routing via difficult_scan."""
    if item.get("needs_visual_escalation") is True:
        return True
    if item.get("needs_visual_escalation") is False:
        return False
    if (
        item.get("needs_vision") is True
        or item.get("scanned") is True
        or item.get("handwritten") is True
        or item.get("diagram_heavy") is True
        or _normalize_worker_role_name(item.get("visual_reader")) == "difficult_scan"
    ):
        return True
    for field in ("classification", "doc_class"):
        norm = _normalize_class_token(item.get(field))
        if norm in _VISUAL_CLASSIFICATIONS:
            return True
    source_role = str(item.get("role") or "").strip().casefold()
    for field in ("content_class", "material_type"):
        norm = _normalize_class_token(item.get(field))
        if norm in _VISUAL_CLASSIFICATIONS and (
            norm not in _LEGACY_NON_ESCALATED_CLASSES or source_role not in EXAM_SOURCE_ROLES
        ):
            return True
    return str(item.get("file_type") or "").casefold() == "image"


def _validate_worker_role(role: str, *, has_exams: bool | None = None, label: str = "batch") -> str:
    norm = _normalize_worker_role_name(role)
    if norm in RETIRED_WORKER_ROLES:
        raise QueueStateError(f"Retired worker role {norm!r} cannot be dispatched ({label})")
    if norm not in WORKER_ROLES:
        raise ValueError(f"Unsupported worker role {role!r} ({label})")
    if has_exams is False and norm in EXAM_ONLY_WORKER_ROLES:
        raise QueueStateError(
            f"Exam worker role {norm!r} cannot be scheduled or dispatched when past papers are absent ({label})"
        )
    return norm


def resolve_worker_role(item: dict[str, Any]) -> str:
    """Resolve the canonical worker role for a source item."""
    explicit = item.get("worker_role")
    if explicit is not None and str(explicit).strip():
        return _validate_worker_role(str(explicit), label=str(item.get("id") or item.get("locator") or "item"))
    if _item_needs_visual_routing(item):
        return "difficult_scan"
    source_role = str(item.get("role") or "").strip().casefold()
    if source_role == "course":
        return "course_reader"
    if source_role in {"td", "tp"}:
        return "td_tp_reader"
    return "exam_reader"


def _validate_role_assignments(role_assignments: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not role_assignments:
        return {}
    if not isinstance(role_assignments, dict):
        raise ValueError("role_assignments must be a dict mapping worker role to assignment dict")
    cleaned: dict[str, dict[str, Any]] = {}
    for raw_role, raw_cfg in role_assignments.items():
        norm_role = _validate_worker_role(str(raw_role), label="role_assignments")
        if not isinstance(raw_cfg, dict):
            raise ValueError(f"Assignment for role {norm_role!r} must be a dict")
        provider = raw_cfg.get("provider")
        model_id = raw_cfg.get("model_id")
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError(f"Assignment for role {norm_role!r} requires a non-empty provider")
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError(f"Assignment for role {norm_role!r} requires a non-empty model_id")
        cleaned[norm_role] = copy.deepcopy(raw_cfg)
    return cleaned


def _normalize_spending_tier(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        return None
    token = raw.strip().casefold().replace("-", "_").replace(" ", "_")
    if token not in _SPENDING_TIER_ORDER:
        return None
    return "new_paid_approved" if _SPENDING_TIER_ORDER[token] > 0 else "existing_only"


def _validate_approved_models(approved_models: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not approved_models:
        return []
    if not isinstance(approved_models, list):
        raise ValueError("approved_models must be a list of model assignment dicts")
    cleaned: list[dict[str, Any]] = []
    for idx, raw in enumerate(approved_models):
        if not isinstance(raw, dict):
            raise ValueError(f"approved_models[{idx}] must be a dict")
        provider = raw.get("provider")
        model_id = raw.get("model_id")
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError(f"approved_models[{idx}] requires a non-empty provider")
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError(f"approved_models[{idx}] requires a non-empty model_id")
        entry = copy.deepcopy(raw)
        entry["provider"] = provider.strip()
        entry["model_id"] = model_id.strip()
        cleaned.append(entry)
    return cleaned


def _normalize_effort_key(raw: Any) -> str:
    cleaned = str(raw or "").strip().casefold().replace("-", "_").replace(" ", "_")
    if cleaned in {"x_high", "extra_high"}:
        return "xhigh"
    if cleaned == "maximum":
        return "max"
    return cleaned


def _model_strength_key(assignment: dict[str, Any] | None, *, role: str | None = None) -> tuple[int, int, int, int, int]:
    cfg = assignment if isinstance(assignment, dict) else {}
    vision_rank = 1 if cfg.get("vision") is True else 0
    reasoning_rank = _REASONING_TIER_ORDER.get(str(cfg.get("reasoning_tier") or "").strip().casefold(), -1)
    role_rank = _ROLE_STRENGTH_RANK.get(_normalize_worker_role_name(role), -1) if role else -1
    cost_rank = _COST_TIER_ORDER.get(str(cfg.get("cost_tier") or "").strip().casefold(), -1)
    effort_rank = _EFFORT_RANK.get(_normalize_effort_key(cfg.get("effort")), -1)
    return (vision_rank, reasoning_rank, role_rank, cost_rank, effort_rank)


def _sanitize_usage_dict(raw: Any) -> dict[str, Any] | None:
    """Keep only provider-reported numeric usage counters; reject estimates/quotas."""
    if not isinstance(raw, dict):
        return None
    if raw.get("estimated") is True or raw.get("inferred") is True:
        return None
    source = str(raw.get("source") or "").strip().casefold()
    if source in _NON_REPORTED_USAGE_SOURCES:
        return None
    cleaned: dict[str, Any] = {}
    for k, v in raw.items():
        lk = str(k).casefold()
        if lk.startswith(("subscription", "quota", "estimated", "inferred", "approx")):
            continue
        if lk in {"input_tokens", "output_tokens", "cached_tokens", "cost"}:
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                cleaned[k] = v
        elif lk in {"provider", "model_id", "cost_unit", "source"} and v is not None:
            cleaned[k] = v
    has_metric = any(k in cleaned for k in ("input_tokens", "output_tokens", "cached_tokens", "cost"))
    return cleaned if has_metric else None


def approved_escalation_config_from_intake(intake_validation: dict[str, Any]) -> dict[str, Any]:
    """Extract queue role assignments, approved models, and spending tier from intake validation."""
    if not isinstance(intake_validation, dict):
        raise ValueError("intake_validation must be a dict")
    resolved_roles = intake_validation.get("resolved_roles") or {}
    effective_settings = intake_validation.get("effective_settings") or {}
    role_assignments: dict[str, dict[str, Any]] = {}
    approved_models: list[dict[str, Any]] = []
    seen_models: set[tuple[str, str, str | None]] = set()
    for role_name, info in resolved_roles.items():
        if not isinstance(info, dict):
            continue
        resolved = info.get("resolved")
        if not isinstance(resolved, dict):
            continue
        provider = resolved.get("provider")
        model_id = resolved.get("model_id")
        if not isinstance(provider, str) or not provider.strip():
            continue
        if not isinstance(model_id, str) or not model_id.strip():
            continue
        norm_role = _normalize_worker_role_name(role_name)
        if norm_role in WORKER_ROLES:
            role_assignments[norm_role] = copy.deepcopy(resolved)
        model_key = (provider.strip(), model_id.strip(), str(resolved.get("effort")) if resolved.get("effort") is not None else None)
        if model_key not in seen_models:
            seen_models.add(model_key)
            entry = copy.deepcopy(resolved)
            entry["role"] = norm_role
            approved_models.append(entry)
    raw_spend = effective_settings.get("spending_limit", "existing_only")
    norm_spend = _normalize_spending_tier(raw_spend)
    if norm_spend is None:
        raise ValueError(f"Unsupported spending_limit in intake validation: {raw_spend!r}")
    return {
        "role_assignments": role_assignments,
        "approved_models": approved_models,
        "approved_spending_tier": norm_spend,
    }


def _item_page_count(item: dict[str, Any]) -> float:
    if "pages" in item and item["pages"] is not None:
        return _nonneg_float(item["pages"], "pages")
    spans = item.get("spans")
    if isinstance(spans, list) and spans:
        page_spans = [
            s for s in spans
            if isinstance(s, dict) and s.get("unit") == "page"
        ]
        if page_spans:
            return float(len(page_spans))
    return 1.0


def _shared_context_cost(item: dict[str, Any], seen_context_ids: set[str] | None) -> float:
    raw_ctx = item.get("shared_context")
    if isinstance(raw_ctx, dict):
        ctx_id = raw_ctx.get("id")
        if "units" in raw_ctx and raw_ctx["units"] is not None:
            ctx_units = _nonneg_float(raw_ctx["units"], "shared_context.units")
        else:
            ctx_units = estimate_units(raw_ctx)
    else:
        ctx_id = item.get("shared_context_id")
        raw_units = item.get("shared_context_units")
        ctx_units = _nonneg_float(raw_units, "shared_context_units") if raw_units is not None else 0.0

    if ctx_units == 0.0:
        if ctx_id and seen_context_ids is not None:
            seen_context_ids.add(str(ctx_id))
        return 0.0
    if ctx_id is not None and seen_context_ids is not None:
        key = str(ctx_id)
        if key in seen_context_ids:
            return 0.0
        seen_context_ids.add(key)
    return ctx_units


def estimate_units(
    item: dict[str, Any],
    *,
    seen_context_ids: set[str] | None = None,
) -> float:
    """Estimate workload units for a single source item per D04."""
    if not isinstance(item, dict):
        raise ValueError(f"item must be a dict (got {type(item).__name__})")

    has_breakdown = any(item.get(k) is not None for k in _BREAKDOWN_KEYS)
    if has_breakdown:
        text_p = _nonneg_float(item.get("text_pages", 0), "text_pages")
        scan_p = (
            _nonneg_float(item.get("ordinary_scan_pages", 0), "ordinary_scan_pages")
            + _nonneg_float(item.get("scan_pages", 0), "scan_pages")
        )
        dense_p = (
            _nonneg_float(item.get("dense_pages", 0), "dense_pages")
            + _nonneg_float(item.get("handwritten_pages", 0), "handwritten_pages")
        )
        base_units = text_p * TEXT_UNIT_RATE + scan_p * SCAN_UNIT_RATE + dense_p * DENSE_UNIT_RATE
        total_pages = text_p + scan_p + dense_p
        if item.get("correction_pages") is not None:
            corr_p = _nonneg_float(item["correction_pages"], "correction_pages")
        elif _item_is_correction(item):
            corr_p = total_pages
        else:
            corr_p = 0.0
    else:
        total_pages = _item_page_count(item)
        base_units = total_pages * _item_base_rate(item)
        if item.get("correction_pages") is not None:
            corr_p = _nonneg_float(item["correction_pages"], "correction_pages")
        elif _item_is_correction(item):
            corr_p = total_pages
        else:
            corr_p = 0.0

    shared_units = _shared_context_cost(item, seen_context_ids)
    return round(base_units + corr_p * CORRECTION_BONUS_RATE + shared_units, 6)


def _validate_exception(exc: Any, *, label: str) -> dict[str, str]:
    required = ("reason", "coverage_boundary", "checkpoint_plan")
    if not isinstance(exc, dict):
        raise BatchLimitError(
            f"Batch/item {label!r} exceeds limits ({MAX_BATCH_UNITS} units / {MAX_BATCH_FILES} files) "
            "without a valid indivisible_exception"
        )
    cleaned: dict[str, str] = {}
    missing = []
    for field in required:
        val = exc.get(field)
        if not isinstance(val, str) or not val.strip():
            missing.append(field)
        else:
            cleaned[field] = val.strip()
    if missing:
        raise BatchLimitError(
            f"indivisible_exception for {label!r} is missing required field(s): {', '.join(missing)}"
        )
    return cleaned


def _lookup_exception(item: dict[str, Any], exceptions: dict[str, Any] | None) -> Any:
    if item.get("indivisible_exception") is not None:
        return item["indivisible_exception"]
    if not exceptions:
        return None
    for key in (item.get("id"), item.get("source_id"), item.get("locator")):
        if key is not None and str(key) in exceptions:
            return exceptions[str(key)]
    return None


def _item_file_key(item: dict[str, Any]) -> str:
    return str(item.get("source_id") or item.get("locator") or item.get("parent_item_id") or item.get("id"))


def _expand_per_page_units(item: dict[str, Any]) -> list[float]:
    has_breakdown = any(item.get(k) is not None for k in _BREAKDOWN_KEYS)
    if has_breakdown:
        text_p = int(round(_nonneg_float(item.get("text_pages", 0), "text_pages")))
        scan_p = int(round(
            _nonneg_float(item.get("ordinary_scan_pages", 0), "ordinary_scan_pages")
            + _nonneg_float(item.get("scan_pages", 0), "scan_pages")
        ))
        dense_p = int(round(
            _nonneg_float(item.get("dense_pages", 0), "dense_pages")
            + _nonneg_float(item.get("handwritten_pages", 0), "handwritten_pages")
        ))
        rates = [TEXT_UNIT_RATE] * text_p + [SCAN_UNIT_RATE] * scan_p + [DENSE_UNIT_RATE] * dense_p
        if item.get("correction_pages") is not None:
            corr_p = int(round(_nonneg_float(item["correction_pages"], "correction_pages")))
        elif _item_is_correction(item):
            corr_p = len(rates)
        else:
            corr_p = 0
        # Apply +0.5 bonus to the trailing correction pages (or all if equal).
        for idx in range(max(0, len(rates) - corr_p), len(rates)):
            rates[idx] = round(rates[idx] + CORRECTION_BONUS_RATE, 6)
        return rates

    total_pages = _item_page_count(item)
    int_pages = int(math.ceil(total_pages))
    if int_pages <= 0:
        return []
    rate = _item_base_rate(item)
    corr_p = (
        _nonneg_float(item["correction_pages"], "correction_pages")
        if item.get("correction_pages") is not None
        else (total_pages if _item_is_correction(item) else 0.0)
    )
    if total_pages == int_pages and corr_p == int(corr_p):
        rates = [rate] * int_pages
        for idx in range(max(0, int_pages - int(corr_p)), int_pages):
            rates[idx] = round(rates[idx] + CORRECTION_BONUS_RATE, 6)
        return rates
    # Fractional fallback spreads uniformly across integer page buckets.
    per_page = (total_pages * rate + corr_p * CORRECTION_BONUS_RATE) / int_pages
    return [round(per_page, 6)] * int_pages


def _partition_balanced_pages(page_units: list[float], max_units: float) -> list[tuple[int, int, float]]:
    """Partition page_units into minimum balanced contiguous slices each <= max_units."""
    n = len(page_units)
    if n == 0:
        return []
    if any(u > max_units for u in page_units):
        raise BatchLimitError(
            f"Single page exceeds max batch units ({max(page_units)} > {max_units})"
        )
    total = sum(page_units)
    min_k = max(1, int(math.ceil(total / max_units)))

    for k in range(min_k, n + 1):
        # Try even distribution of page counts first (matches D04 5->[3,2], 14->[5,5,4]).
        base, rem = divmod(n, k)
        sizes = [base + (1 if i < rem else 0) for i in range(k)]
        slices: list[tuple[int, int, float]] = []
        pos = 0
        ok = True
        for sz in sizes:
            chunk_u = round(sum(page_units[pos:pos + sz]), 6)
            if chunk_u > max_units:
                ok = False
                break
            slices.append((pos + 1, pos + sz, chunk_u))
            pos += sz
        if ok:
            return slices

        # Greedy fallback for heterogeneous page rates.
        greedy: list[tuple[int, int, float]] = []
        start = 0
        while start < n:
            end = start
            acc = 0.0
            while end < n and round(acc + page_units[end], 6) <= max_units:
                acc = round(acc + page_units[end], 6)
                end += 1
            greedy.append((start + 1, end, acc))
            start = end
        if len(greedy) <= k:
            return greedy

    return [(i + 1, i + 1, page_units[i]) for i in range(n)]


_STEM_SUFFIX_RE = re.compile(
    r"(?:^|[_\-\s]+)(?:exam|examen|statement|stmt|sujet|correction|corrige|corrigé|solution|solutions|sol|answer|answers|key|rubric|bareme|barème|marking)(?=$|[_\-\s]+)",
    re.IGNORECASE,
)


def _normalize_pair_stem(item: dict[str, Any]) -> str:
    locator = str(item.get("locator") or item.get("id") or "")
    stem = Path(locator).stem.casefold()
    cleaned = _STEM_SUFFIX_RE.sub(" ", stem)
    cleaned = re.sub(r"[_\-\s]+", " ", cleaned).strip()
    return cleaned


def _split_item_at_boundaries(
    item: dict[str, Any],
    *,
    item_id: str,
    total_units: float,
    shared_units: float,
    shared_ctx_id: Any,
) -> list[dict[str, Any]] | None:
    raw_boundaries = item.get("boundaries")
    if not isinstance(raw_boundaries, list) or not raw_boundaries:
        return None
    segments: list[dict[str, Any]] = []
    page_units = _expand_per_page_units(item)
    for b in raw_boundaries:
        if not isinstance(b, dict):
            return None
        sp = b.get("start_page")
        ep = b.get("end_page")
        if not isinstance(sp, int) or not isinstance(ep, int) or sp < 1 or ep < sp:
            return None
        if b.get("units") is not None:
            seg_u = _nonneg_float(b["units"], "boundary.units")
        elif page_units and ep <= len(page_units):
            seg_u = round(sum(page_units[sp - 1:ep]), 6)
        else:
            seg_u = round((ep - sp + 1) * _item_base_rate(item) + (
                (ep - sp + 1) * CORRECTION_BONUS_RATE if _item_is_correction(item) else 0.0
            ), 6)
        segments.append({
            "start_page": sp,
            "end_page": ep,
            "units": seg_u,
            "label": str(b.get("label") or f"pp {sp}-{ep}"),
        })

    effective_max = round(MAX_BATCH_UNITS - shared_units, 6) if shared_units > 0 else MAX_BATCH_UNITS
    if effective_max <= 0:
        raise BatchLimitError(
            f"Shared context alone for {item_id!r} leaves no budget under {MAX_BATCH_UNITS} units"
        )

    # Expand any individual boundary segment exceeding effective_max.
    expanded: list[dict[str, Any]] = []
    for seg in segments:
        if seg["units"] <= effective_max:
            expanded.append(seg)
            continue
        seg_pages = seg["end_page"] - seg["start_page"] + 1
        if seg_pages <= 1:
            raise BatchLimitError(
                f"Boundary {seg['label']!r} in {item_id!r} exceeds {MAX_BATCH_UNITS} units without exception"
            )
        sub_rates = (
            page_units[seg["start_page"] - 1:seg["end_page"]]
            if page_units and seg["end_page"] <= len(page_units)
            else [round(seg["units"] / seg_pages, 6)] * seg_pages
        )
        for rel_s, rel_e, sub_u in _partition_balanced_pages(sub_rates, effective_max):
            expanded.append({
                "start_page": seg["start_page"] + rel_s - 1,
                "end_page": seg["start_page"] + rel_e - 1,
                "units": sub_u,
                "label": seg["label"],
                "split_from_boundary": True,
            })

    # Pack consecutive boundary segments greedily while preserving coherence.
    grouped_segs: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    acc = 0.0
    for seg in expanded:
        if current and round(acc + seg["units"], 6) > effective_max:
            grouped_segs.append(current)
            current = [seg]
            acc = seg["units"]
        else:
            current.append(seg)
            acc = round(acc + seg["units"], 6)
    if current:
        grouped_segs.append(current)

    out: list[dict[str, Any]] = []
    total_slices = len(grouped_segs)
    for idx, seg_group in enumerate(grouped_segs, start=1):
        start_p = seg_group[0]["start_page"]
        end_p = seg_group[-1]["end_page"]
        slice_u = round(sum(s["units"] for s in seg_group), 6)
        rec = copy.deepcopy(item)
        rec["parent_item_id"] = item_id
        rec["id"] = f"{item_id}#p{start_p}-{end_p}"
        rec["page_range"] = [start_p, end_p]
        rec["pages"] = end_p - start_p + 1
        rec["boundary_labels"] = [s["label"] for s in seg_group]
        rec["split_index"] = idx
        rec["split_total"] = total_slices
        rec["source_original_units"] = total_units
        rec_u = round(slice_u + (shared_units if idx == 1 else 0.0), 6)
        rec["units"] = rec_u
        rec["original_units"] = rec_u
        if shared_ctx_id is not None:
            rec["shared_context_id"] = str(shared_ctx_id)
            rec["shared_context_units"] = 0.0
        out.append(rec)
    return out


def _split_item_to_slices(
    item: dict[str, Any],
    *,
    seen_context_ids: set[str],
    exceptions: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    item_id = str(item.get("id") or item.get("source_id") or item.get("locator"))
    raw_exc = _lookup_exception(item, exceptions)
    units = estimate_units(item, seen_context_ids=seen_context_ids)
    shared_ctx_id = None
    if isinstance(item.get("shared_context"), dict):
        shared_ctx_id = item["shared_context"].get("id")
    elif item.get("shared_context_id") is not None:
        shared_ctx_id = item.get("shared_context_id")

    if item.get("indivisible") is True or item.get("can_split") is False:
        if units > MAX_BATCH_UNITS:
            exc = _validate_exception(raw_exc, label=item_id)
            rec = copy.deepcopy(item)
            rec["id"] = item_id
            rec["units"] = units
            rec["original_units"] = units
            rec["indivisible_exception"] = exc
            return [rec]
        rec = copy.deepcopy(item)
        rec["id"] = item_id
        rec["units"] = units
        rec["original_units"] = units
        return [rec]

    if units <= MAX_BATCH_UNITS:
        rec = copy.deepcopy(item)
        rec["id"] = item_id
        rec["units"] = units
        rec["original_units"] = units
        return [rec]

    if raw_exc is not None:
        exc = _validate_exception(raw_exc, label=item_id)
        rec = copy.deepcopy(item)
        rec["id"] = item_id
        rec["units"] = units
        rec["original_units"] = units
        rec["indivisible_exception"] = exc
        return [rec]

    page_units = _expand_per_page_units(item)
    shared_units = round(units - sum(page_units), 6) if page_units else units
    boundary_slices = _split_item_at_boundaries(
        item,
        item_id=item_id,
        total_units=units,
        shared_units=shared_units,
        shared_ctx_id=shared_ctx_id,
    )
    if boundary_slices is not None:
        return boundary_slices

    if len(page_units) <= 1:
        raise BatchLimitError(
            f"Item {item_id!r} costs {units} units (> {MAX_BATCH_UNITS}) and cannot be split "
            "without an indivisible_exception"
        )

    effective_max = round(MAX_BATCH_UNITS - shared_units, 6) if shared_units > 0 else MAX_BATCH_UNITS
    if effective_max <= 0:
        raise BatchLimitError(
            f"Shared context alone for {item_id!r} leaves no budget under {MAX_BATCH_UNITS} units"
        )

    slices = _partition_balanced_pages(page_units, effective_max)
    total_slices = len(slices)
    raw_base_range = item.get("page_range")
    base_page = (
        int(raw_base_range[0])
        if (
            isinstance(raw_base_range, list)
            and len(raw_base_range) == 2
            and all(isinstance(p, int) and not isinstance(p, bool) for p in raw_base_range)
            and int(raw_base_range[0]) >= 1
        )
        else 1
    )
    orig_parent_id = str(item.get("parent_item_id") or item_id)
    out: list[dict[str, Any]] = []
    for idx, (start_p, end_p, slice_u) in enumerate(slices, start=1):
        abs_start = base_page + start_p - 1
        abs_end = base_page + end_p - 1
        rec = copy.deepcopy(item)
        rec["parent_item_id"] = orig_parent_id
        rec["id"] = f"{orig_parent_id}#p{abs_start}-{abs_end}"
        rec["page_range"] = [abs_start, abs_end]
        rec["pages"] = abs_end - abs_start + 1
        rec["split_index"] = idx
        rec["split_total"] = total_slices
        rec["source_original_units"] = units
        _filter_slice_assets_to_range(rec, abs_start, abs_end)
        rec_u = round(slice_u + (shared_units if idx == 1 else 0.0), 6)
        rec["units"] = rec_u
        rec["original_units"] = rec_u
        if shared_ctx_id is not None:
            rec["shared_context_id"] = str(shared_ctx_id)
            rec["shared_context_units"] = 0.0
        out.append(rec)
    return out


def _group_items(items: list[dict[str, Any]], groupings: list[Any] | None) -> list[tuple[list[dict[str, Any]], bool, str | None]]:
    """Cluster strongly matching items using union-find without merging unrelated papers."""
    n = len(items)
    if n == 0:
        return []
    parent = list(range(n))
    strict_roots: dict[int, str | None] = {}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    key_to_idx: dict[str, int] = {}
    for idx, item in enumerate(items):
        for key_field in ("id", "source_id", "locator"):
            val = item.get(key_field)
            if val is not None:
                key_to_idx[str(val)] = idx

    # 1. Explicit groupings (lists of IDs or dicts with item_ids/strict_group/group_id).
    for grp in groupings or []:
        if isinstance(grp, dict):
            ids = grp.get("item_ids") or grp.get("ids") or []
            is_strict = bool(grp.get("strict_group") or grp.get("indivisible"))
            gid = str(grp["group_id"]) if grp.get("group_id") is not None else None
        elif isinstance(grp, (list, tuple)):
            ids = list(grp)
            is_strict = False
            gid = None
        else:
            continue
        idxs = [key_to_idx[str(i)] for i in ids if str(i) in key_to_idx]
        for other in idxs[1:]:
            union(idxs[0], other)
        if idxs and is_strict:
            strict_roots[find(idxs[0])] = gid or str(ids[0])

    # 2. Shared explicit group_id or assessment_id.
    by_group_key: dict[str, int] = {}
    for idx, item in enumerate(items):
        for field in ("group_id", "assessment_id"):
            val = item.get(field)
            if val is not None and str(val).strip():
                gk = f"{field}:{str(val).strip()}"
                if gk in by_group_key:
                    union(by_group_key[gk], idx)
                else:
                    by_group_key[gk] = idx

    # 3. Explicit pairwise links (pairs_with, correction_of, statement_id, linked_source_id).
    for idx, item in enumerate(items):
        for field in ("pairs_with", "correction_of", "statement_id", "linked_source_id"):
            target = item.get(field)
            if target is None:
                continue
            targets = target if isinstance(target, (list, tuple)) else [target]
            for t in targets:
                t_key = str(t)
                if t_key in key_to_idx:
                    union(idx, key_to_idx[t_key])

    # 4. Unambiguous normalized stem match between an exam/statement and a correction.
    exams_by_stem: dict[str, list[int]] = {}
    corrs_by_stem: dict[str, list[int]] = {}
    for idx, item in enumerate(items):
        stem = _normalize_pair_stem(item)
        if not stem:
            continue
        role = str(item.get("role") or "").strip().casefold()
        if role == "exam":
            exams_by_stem.setdefault(stem, []).append(idx)
        elif _item_is_correction(item):
            corrs_by_stem.setdefault(stem, []).append(idx)
    for stem, e_idxs in exams_by_stem.items():
        c_idxs = corrs_by_stem.get(stem, [])
        if len(e_idxs) == 1 and len(c_idxs) == 1:
            union(e_idxs[0], c_idxs[0])

    clusters: dict[int, list[dict[str, Any]]] = {}
    cluster_strict: dict[int, tuple[bool, str | None]] = {}
    for idx, item in enumerate(items):
        r = find(idx)
        clusters.setdefault(r, []).append(item)
        if r in strict_roots:
            cluster_strict[r] = (True, strict_roots[r])
    return [
        (members, cluster_strict.get(root, (False, None))[0], cluster_strict.get(root, (False, None))[1])
        for root, members in sorted(clusters.items(), key=lambda kv: kv[0])
    ]


def _pack_slices_into_groups(slices: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Pack slices from one matching group into balanced batches respecting unit & file ceilings."""
    if not slices:
        return []
    total_units = round(sum(float(s["units"]) for s in slices), 6)
    unique_files: list[str] = []
    for s in slices:
        fk = _item_file_key(s)
        if fk not in unique_files:
            unique_files.append(fk)
    if total_units <= MAX_BATCH_UNITS and len(unique_files) <= MAX_BATCH_FILES:
        return [slices]

    # Single indivisible-exception slice stays alone.
    if len(slices) == 1 and slices[0].get("indivisible_exception") is not None:
        return [slices]

    # Choose minimum balanced group count k keeping every bucket <= MAX_BATCH_UNITS and <= MAX_BATCH_FILES.
    n = len(slices)
    min_k = max(
        int(math.ceil(total_units / MAX_BATCH_UNITS)) if total_units > 0 else 1,
        int(math.ceil(len(unique_files) / MAX_BATCH_FILES)) if unique_files else 1,
        1,
    )
    for k in range(min_k, n + 1):
        base, rem = divmod(n, k)
        sizes = [base + (1 if i < rem else 0) for i in range(k)]
        buckets: list[list[dict[str, Any]]] = []
        pos = 0
        ok = True
        for sz in sizes:
            chunk = slices[pos:pos + sz]
            chunk_u = round(sum(float(s["units"]) for s in chunk), 6)
            chunk_files = {_item_file_key(s) for s in chunk}
            if chunk_u > MAX_BATCH_UNITS or len(chunk_files) > MAX_BATCH_FILES:
                ok = False
                break
            buckets.append(chunk)
            pos += sz
        if ok:
            return buckets

    # Greedy fallback preserving order.
    packed: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_u = 0.0
    cur_files: set[str] = set()
    for s in slices:
        su = float(s["units"])
        sf = _item_file_key(s)
        next_files = cur_files | {sf}
        if cur and (round(cur_u + su, 6) > MAX_BATCH_UNITS or len(next_files) > MAX_BATCH_FILES):
            packed.append(cur)
            cur = [s]
            cur_u = su
            cur_files = {sf}
        else:
            cur.append(s)
            cur_u = round(cur_u + su, 6)
            cur_files = next_files
    if cur:
        packed.append(cur)
    return packed


def _batch_priority_key(batch: dict[str, Any]) -> tuple[int, int, int, int, float, int]:
    """Uncertain scans early, relevant before non-relevant, long/recent early, FIFO tiebreak."""
    return (
        0 if batch["is_uncertain_scan"] else 1,
        0 if batch["is_relevant"] else 1,
        0 if batch["units"] >= 9.0 else 1,
        -(batch["year"] if isinstance(batch["year"], int) else 0),
        -float(batch["units"]),
        int(batch["enqueue_seq"]),
    )


def _make_batch(batch_id: str, items: list[dict[str, Any]], *, enqueue_seq: int) -> dict[str, Any]:
    units = round(sum(float(it["units"]) for it in items), 6)
    file_keys: list[str] = []
    for it in items:
        fk = _item_file_key(it)
        if fk not in file_keys:
            file_keys.append(fk)
    exc = None
    for it in items:
        if it.get("indivisible_exception") is not None:
            exc = copy.deepcopy(it["indivisible_exception"])
            break
    if (units > MAX_BATCH_UNITS or len(file_keys) > MAX_BATCH_FILES) and exc is None:
        raise BatchLimitError(
            f"Batch {batch_id!r} exceeds limits ({units} units, {len(file_keys)} files)"
        )
    shared_refs: list[str] = []
    for it in items:
        ref = it.get("shared_context_id")
        if ref is None and isinstance(it.get("shared_context"), dict):
            ref = it["shared_context"].get("id")
        if ref is not None and str(ref) not in shared_refs:
            shared_refs.append(str(ref))
    role = _validate_worker_role(resolve_worker_role(items[0]), label=batch_id)
    for it in items:
        it["worker_role"] = role
    years = [it["year"] for it in items if isinstance(it.get("year"), int) and not isinstance(it.get("year"), bool)]
    is_uncertain = any(
        bool(it.get("uncertain_scan") or it.get("needs_visual_escalation") or it.get("readability") == "uncertain")
        for it in items
    )
    is_relevant = any(it.get("relevant", True) is not False for it in items)
    return {
        "batch_id": batch_id,
        "role": role,
        "status": "pending",
        "items": items,
        "files": file_keys,
        "file_count": len(file_keys),
        "units": units,
        "original_units": units,
        "shared_context_refs": shared_refs,
        "indivisible_exception": exc,
        "is_uncertain_scan": is_uncertain,
        "is_relevant": is_relevant,
        "year": max(years) if years else None,
        "enqueue_seq": enqueue_seq,
        "skipped_count": 0,
        "attempt_count": 0,
    }


def _split_cluster_by_worker_role(members: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Keep distinct worker roles separated while keeping escalated exam+correction pairs together."""
    by_role: dict[str, list[dict[str, Any]]] = {}
    for m in members:
        role = resolve_worker_role(m)
        rec = copy.deepcopy(m)
        rec["worker_role"] = role
        by_role.setdefault(role, []).append(rec)
    if "exam_reader" in by_role and "difficult_scan" in by_role:
        promoted = by_role.pop("exam_reader")
        for rec in promoted:
            rec["worker_role"] = "difficult_scan"
        by_role["difficult_scan"].extend(promoted)
    ordered_groups: list[list[dict[str, Any]]] = []
    for role in WORKER_ROLES:
        if role in by_role:
            ordered_groups.append(by_role[role])
    return ordered_groups


_PAGE_FILE_NUM_RE = re.compile(r"page-(\d+)\.txt$", re.IGNORECASE)


def _filter_slice_assets_to_range(rec: dict[str, Any], start_p: int, end_p: int) -> None:
    """Restrict page_text_files, rendered_pages, and missing_renders strictly to [start_p, end_p]."""
    raw_texts = rec.get("page_text_files")
    if isinstance(raw_texts, list) and raw_texts:
        filtered_texts: list[str] = []
        for path in raw_texts:
            match = _PAGE_FILE_NUM_RE.search(str(path))
            if match:
                pnum = int(match.group(1))
                if start_p <= pnum <= end_p:
                    filtered_texts.append(path)
        rec["page_text_files"] = filtered_texts
    raw_renders = rec.get("rendered_pages")
    if isinstance(raw_renders, list) and raw_renders:
        rec["rendered_pages"] = [
            rp for rp in raw_renders
            if isinstance(rp, dict)
            and isinstance(rp.get("page"), int)
            and start_p <= int(rp["page"]) <= end_p
        ]
    raw_missing = rec.get("missing_renders")
    if isinstance(raw_missing, list) and raw_missing:
        rec["missing_renders"] = [
            p for p in raw_missing
            if isinstance(p, int) and not isinstance(p, bool) and start_p <= p <= end_p
        ]


def _item_content_hash(item: dict[str, Any]) -> str | None:
    for field in ("sha256", "content_hash"):
        raw = item.get(field)
        if isinstance(raw, str):
            norm = raw.strip().casefold()
            if norm:
                return norm
    return None


def _item_owner_key(item: dict[str, Any]) -> str:
    return str(item.get("parent_item_id") or item.get("locator") or item.get("id") or "")


def _safe_page_range_key(raw_range: Any) -> tuple[int, ...] | None:
    if not isinstance(raw_range, list) or not raw_range:
        return None
    if not all(isinstance(p, int) and not isinstance(p, bool) for p in raw_range):
        return None
    return tuple(int(p) for p in raw_range)


def _deduplicate_items_by_hash(
    items: list[dict[str, Any]],
    *,
    excluded_locators: frozenset[str] | set[str] = frozenset(),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Skip duplicate content hashes across files or repeated identical slices while keeping distinct slices of one file."""
    kept: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    hash_owner: dict[str, str] = {}
    seen_slices: set[tuple[str, str, tuple[int, ...] | None]] = set()
    for it in items:
        dup_of = it.get("duplicate_of")
        digest = _item_content_hash(it)
        owner = _item_owner_key(it)
        if digest is not None:
            canonical = hash_owner.get(digest)
            if canonical is not None and canonical != owner:
                skipped.append({
                    "id": it.get("id"),
                    "locator": it.get("locator"),
                    "source_id": it.get("source_id"),
                    "role": it.get("role"),
                    "sha256": digest,
                    "duplicate_of": canonical,
                })
                continue
        if dup_of and (digest is None or str(dup_of) not in excluded_locators):
            skipped.append({
                "id": it.get("id"),
                "locator": it.get("locator"),
                "source_id": it.get("source_id"),
                "role": it.get("role"),
                "sha256": digest,
                "duplicate_of": str(dup_of),
            })
            continue
        if digest is not None:
            hash_owner.setdefault(digest, owner)
            range_key = _safe_page_range_key(it.get("page_range"))
            slice_sig = (digest, owner, range_key)
            if slice_sig in seen_slices:
                skipped.append({
                    "id": it.get("id"),
                    "locator": it.get("locator"),
                    "source_id": it.get("source_id"),
                    "role": it.get("role"),
                    "sha256": digest,
                    "duplicate_of": str(it.get("id") or hash_owner[digest]),
                })
                continue
            seen_slices.add(slice_sig)
        kept.append(it)
    return (kept, skipped)


def _slice_page_breakdown(pages: list[dict[str, Any]], start_page: int, end_page: int) -> dict[str, int]:
    """Count text, scan, and dense pages in [start_page, end_page] matching doc_prep unit weights."""
    text_p = 0
    scan_p = 0
    dense_p = 0
    for page in pages:
        if not isinstance(page, dict):
            continue
        pnum = page.get("page")
        if not isinstance(pnum, int) or isinstance(pnum, bool) or pnum < start_page or pnum > end_page:
            continue
        weight = page_unit_weight_for_classification(page.get("classification"))
        if weight == float(SCAN_UNIT_RATE):
            scan_p += 1
        elif weight == float(DENSE_UNIT_RATE):
            dense_p += 1
        else:
            text_p += 1
    return {"text_pages": text_p, "ordinary_scan_pages": scan_p, "dense_pages": dense_p}


def _classify_slice_pages(pages: list[dict[str, Any]]) -> tuple[str, bool, str]:
    classes = {str(p.get("classification") or "searchable") for p in pages}
    if not classes:
        return ("unknown", False, "unavailable")
    if len(classes) == 1:
        cls = next(iter(classes))
    elif "diagram_heavy" in classes:
        cls = "diagram_heavy"
    else:
        cls = "mixed"
    if cls == "searchable":
        return (cls, False, "text")
    if cls == "scanned":
        return (cls, True, "visual")
    if cls in {"diagram_heavy", "mixed"}:
        return (cls, True, "text_and_image")
    return (cls, False, "unavailable")


def _subsplit_prepared_slice_range(
    pages_by_num: dict[int, dict[str, Any]],
    start_p: int,
    end_p: int,
    *,
    is_correction: bool,
) -> list[tuple[int, int]]:
    """Sub-split a prepared slice in exact page order so every sub-slice is <= MAX_BATCH_UNITS."""
    page_nums = list(range(start_p, end_p + 1))
    bonus = CORRECTION_BONUS_RATE if is_correction else 0.0
    weights = [
        round(page_unit_weight_for_classification(pages_by_num.get(p, {}).get("classification")) + bonus, 6)
        for p in page_nums
    ]
    if round(sum(weights), 6) <= MAX_BATCH_UNITS or len(page_nums) <= 1:
        return [(start_p, end_p)]
    return [
        (start_p + rel_s - 1, start_p + rel_e - 1)
        for rel_s, rel_e, _ in _partition_balanced_pages(weights, MAX_BATCH_UNITS)
    ]


def _build_prepared_slice_item(
    entry: dict[str, Any],
    eff_locator: str,
    parent_id: str,
    digest: str | None,
    pages_by_num: dict[int, dict[str, Any]],
    *,
    slice_id: str,
    slice_index: int | None,
    slice_total: int | None,
    start_p: int,
    end_p: int,
    fallback_cls: str | None,
    fallback_needs_vision: bool,
    fallback_mode: str | None,
    fallback_units: Any = None,
    raw_text_files: list[str] | None = None,
    raw_rendered_pages: list[dict[str, Any]] | None = None,
    raw_missing_renders: list[int] | None = None,
) -> dict[str, Any]:
    sub_pages = [pages_by_num[p] for p in range(start_p, end_p + 1) if p in pages_by_num]
    if sub_pages:
        cls, needs_vision, reading_mode = _classify_slice_pages(sub_pages)
        text_files = [str(p["text_file"]) for p in sub_pages if p.get("text_file")]
        rendered_pages = [
            {
                "page": p["page"],
                "classification": p["classification"],
                "render_id": p["render_id"],
                "locator": p["render_locator"],
                **({"visual_reader": p["visual_reader"]} if p.get("visual_reader") else {}),
            }
            for p in sub_pages
            if p.get("render_locator")
        ]
        missing_renders = [p["page"] for p in sub_pages if p.get("needs_vision") and not p.get("render_locator")]
    else:
        cls = fallback_cls
        needs_vision = bool(fallback_needs_vision)
        reading_mode = fallback_mode
        text_files = list(raw_text_files or [])
        rendered_pages = copy.deepcopy(raw_rendered_pages or [])
        missing_renders = list(raw_missing_renders or [])

    slice_item: dict[str, Any] = {
        "id": f"{parent_id}#{slice_id}",
        "parent_item_id": parent_id,
        "locator": eff_locator,
        "role": entry.get("role"),
        "sha256": digest,
        "slice_id": slice_id,
        "slice_index": slice_index,
        "slice_total": slice_total,
        "page_range": [start_p, end_p],
        "pages": end_p - start_p + 1,
        "classification": cls,
        "needs_vision": needs_vision,
        "reading_mode": reading_mode,
        "page_text_files": text_files,
        "rendered_pages": rendered_pages,
        "missing_renders": missing_renders,
        "prep_status": entry.get("status"),
        "cache_hit": bool(entry.get("cache_hit")),
        "disclosures": list(entry.get("disclosures") or []),
    }
    if not sub_pages:
        _filter_slice_assets_to_range(slice_item, start_p, end_p)
    for opt_field in ("source_id", "year", "relevant", "assessment_id"):
        if entry.get(opt_field) is not None:
            slice_item[opt_field] = entry[opt_field]
    breakdown = _slice_page_breakdown(sub_pages, start_p, end_p)
    if sum(breakdown.values()) > 0:
        slice_item.update(breakdown)
    elif fallback_units is not None:
        slice_item["units"] = float(fallback_units)
    slice_item["worker_role"] = resolve_worker_role(slice_item)
    return slice_item


def _filter_items_for_exam_mode(
    items: list[dict[str, Any]],
    *,
    has_exams: bool | None,
) -> tuple[list[dict[str, Any]], set[str]]:
    filtered: list[dict[str, Any]] = []
    excluded_locators: set[str] = set()
    for it in items:
        role = resolve_worker_role(it)
        source_role = str(it.get("role") or "").strip().casefold()
        if has_exams is False and (role in EXAM_ONLY_WORKER_ROLES or source_role in EXAM_SOURCE_ROLES):
            if it.get("locator"):
                excluded_locators.add(str(it["locator"]))
            continue
        rec = copy.deepcopy(it)
        rec["worker_role"] = role
        filtered.append(rec)
    return (filtered, excluded_locators)


def build_queue_plan_from_prep(
    prep_manifest: dict[str, Any],
    *,
    groupings: list[Any] | None = None,
    exceptions: dict[str, Any] | None = None,
    has_exams: bool | None = None,
) -> dict[str, Any]:
    """Convert a doc_prep manifest into deduplicated, role-routed batches and skipped records."""
    if not isinstance(prep_manifest, dict) or not isinstance(prep_manifest.get("files"), dict):
        raise ValueError("prep_manifest must be a dict containing a 'files' mapping")
    files = prep_manifest["files"]
    items: list[dict[str, Any]] = []
    skipped_duplicates: list[dict[str, Any]] = []
    skipped_non_dispatchable: list[dict[str, Any]] = []
    seen_hashes: dict[str, str] = {}
    excluded_locators: set[str] = set()

    for locator in sorted(files.keys()):
        entry = files[locator]
        if not isinstance(entry, dict):
            continue
        eff_locator = str(entry.get("locator") or locator)
        source_role = str(entry.get("role") or "").strip().casefold()
        if has_exams is False and source_role in EXAM_SOURCE_ROLES:
            excluded_locators.add(eff_locator)
            continue

        raw_digest = entry.get("sha256")
        digest = raw_digest.strip().casefold() if isinstance(raw_digest, str) and raw_digest.strip() else None
        dup_of = entry.get("duplicate_of")
        if digest is not None and digest in seen_hashes:
            skipped_duplicates.append({
                "locator": eff_locator,
                "source_id": entry.get("source_id"),
                "role": entry.get("role"),
                "sha256": digest,
                "duplicate_of": seen_hashes[digest],
            })
            continue
        if dup_of and (digest is None or str(dup_of) not in excluded_locators):
            skipped_duplicates.append({
                "locator": eff_locator,
                "source_id": entry.get("source_id"),
                "role": entry.get("role"),
                "sha256": digest,
                "duplicate_of": str(dup_of),
            })
            continue

        raw_slices = entry.get("slices")
        if not isinstance(raw_slices, list) or not raw_slices:
            skipped_non_dispatchable.append({
                "locator": eff_locator,
                "source_id": entry.get("source_id"),
                "role": entry.get("role"),
                "sha256": digest,
                "status": entry.get("status"),
                "disclosures": list(entry.get("disclosures") or []),
            })
            continue

        if digest is not None:
            seen_hashes[digest] = eff_locator

        parent_id = str(entry.get("source_id") or eff_locator)
        raw_pages = entry.get("pages") if isinstance(entry.get("pages"), list) else []
        pages_by_num = {
            int(p["page"]): p
            for p in raw_pages
            if isinstance(p, dict) and isinstance(p.get("page"), int) and not isinstance(p.get("page"), bool)
        }
        is_corr = _item_is_correction(entry)
        expanded_ranges: list[tuple[dict[str, Any], int, int]] = []
        for sl in raw_slices:
            if not isinstance(sl, dict):
                continue
            start_p = int(sl["start_page"])
            end_p = int(sl["end_page"])
            for sub_s, sub_e in _subsplit_prepared_slice_range(
                pages_by_num, start_p, end_p, is_correction=is_corr
            ):
                expanded_ranges.append((sl, sub_s, sub_e))

        total_out = len(expanded_ranges)
        width = max(3, len(str(total_out)))
        for idx, (sl, sub_s, sub_e) in enumerate(expanded_ranges, start=1):
            was_subsplit = (sub_s, sub_e) != (int(sl["start_page"]), int(sl["end_page"]))
            slice_id = (
                f"slice-{idx:0{width}d}"
                if was_subsplit
                else str(sl.get("slice_id") or f"p{sub_s}-{sub_e}")
            )
            items.append(
                _build_prepared_slice_item(
                    entry,
                    eff_locator,
                    parent_id,
                    digest,
                    pages_by_num,
                    slice_id=slice_id,
                    slice_index=idx,
                    slice_total=total_out,
                    start_p=sub_s,
                    end_p=sub_e,
                    fallback_cls=sl.get("classification") or entry.get("classification"),
                    fallback_needs_vision=bool(sl.get("needs_vision")),
                    fallback_mode=sl.get("reading_mode") or entry.get("reading_mode"),
                    fallback_units=None if was_subsplit else sl.get("estimated_units"),
                    raw_text_files=list(sl.get("page_text_files") or []),
                    raw_rendered_pages=list(sl.get("rendered_pages") or []),
                    raw_missing_renders=list(sl.get("missing_renders") or []),
                )
            )

    raw_cache_hits = prep_manifest.get("cache_hits")
    if isinstance(raw_cache_hits, int) and not isinstance(raw_cache_hits, bool) and raw_cache_hits >= 0:
        cache_hits = raw_cache_hits
    else:
        cached_locators = {
            str(entry.get("locator") or loc)
            for loc, entry in files.items()
            if isinstance(entry, dict) and entry.get("cache_hit") is True
        }
        cache_hits = len(cached_locators) + len(skipped_duplicates)
    batches = _plan_filtered_batches(items, groupings=groupings, exceptions=exceptions)
    return {
        "batches": batches,
        "items": items,
        "skipped_duplicates": skipped_duplicates,
        "skipped_non_dispatchable": skipped_non_dispatchable,
        "cache_hits": cache_hits,
    }


def _plan_filtered_batches(
    filtered_items: list[dict[str, Any]],
    *,
    groupings: list[Any] | None = None,
    exceptions: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    seen_context_ids: set[str] = set()
    raw_batches: list[dict[str, Any]] = []
    seq = 0
    for cluster_members, is_strict, strict_id in _group_items(filtered_items, groupings):
        role_groups = _split_cluster_by_worker_role(cluster_members)
        for members in role_groups:
            if is_strict:
                sliced_members: list[dict[str, Any]] = []
                for m in members:
                    u = estimate_units(m, seen_context_ids=seen_context_ids)
                    rec = copy.deepcopy(m)
                    rec["id"] = str(m.get("id") or m.get("source_id") or m.get("locator"))
                    rec["units"] = u
                    rec["original_units"] = u
                    sliced_members.append(rec)
                total_u = round(sum(float(x["units"]) for x in sliced_members), 6)
                unique_files = {_item_file_key(x) for x in sliced_members}
                if total_u > MAX_BATCH_UNITS or len(unique_files) > MAX_BATCH_FILES:
                    raw_exc = (exceptions or {}).get(strict_id or "") if strict_id else None
                    if raw_exc is None:
                        for m in members:
                            raw_exc = _lookup_exception(m, exceptions)
                            if raw_exc is not None:
                                break
                    exc = _validate_exception(raw_exc, label=strict_id or sliced_members[0]["id"])
                    sliced_members[0]["indivisible_exception"] = exc
                seq += 1
                raw_batches.append(_make_batch(f"B{seq:03d}", sliced_members, enqueue_seq=seq - 1))
                continue

            group_slices: list[dict[str, Any]] = []
            for member in members:
                group_slices.extend(
                    _split_item_to_slices(
                        member,
                        seen_context_ids=seen_context_ids,
                        exceptions=exceptions,
                    )
                )
            for bucket in _pack_slices_into_groups(group_slices):
                seq += 1
                raw_batches.append(_make_batch(f"B{seq:03d}", bucket, enqueue_seq=seq - 1))

    raw_batches.sort(key=_batch_priority_key)
    for idx, batch in enumerate(raw_batches, start=1):
        batch["batch_id"] = f"B{idx:03d}"
    return raw_batches


def plan_batches(
    items: list[dict[str, Any]],
    groupings: list[Any] | None = None,
    exceptions: dict[str, Any] | None = None,
    *,
    has_exams: bool | None = None,
) -> list[dict[str, Any]]:
    """Plan bounded reader batches enforcing D04 limits, role separation, grouping, and priority."""
    filtered_items, excluded_locators = _filter_items_for_exam_mode(items, has_exams=has_exams)
    filtered_items, _ = _deduplicate_items_by_hash(filtered_items, excluded_locators=excluded_locators)
    return _plan_filtered_batches(filtered_items, groupings=groupings, exceptions=exceptions)


ALLOWED_BATCH_STATES: tuple[str, ...] = (
    "pending",
    "claimed",
    "active",
    "cancellation_pending",
    "blocked",
    "retryable",
    "accepted",
    "exhausted",
)
ACTIVE_SLOT_STATES: frozenset[str] = frozenset({
    "claimed",
    "starting",
    "running",
    "active",
    "cancellation_pending",
    "timed_out_unconfirmed",
})
TERMINAL_OUTCOMES: frozenset[str] = frozenset({"completed", "failed", "cancelled", "timed_out"})
_DONE_BATCH_STATES: frozenset[str] = frozenset({"accepted", "excluded", "duplicate", "exhausted", "gap"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _extract_event_usage(
    explicit: dict[str, Any] | None,
    ev_dict: dict[str, Any] | None = None,
    ev_payload: dict[str, Any] | None = None,
    ev_result: Any = None,
) -> dict[str, Any] | None:
    for candidate in (
        explicit,
        (ev_dict or {}).get("usage"),
        (ev_dict or {}).get("provider_usage"),
        (ev_payload or {}).get("usage"),
        (ev_payload or {}).get("provider_usage"),
        ev_result.get("usage") if isinstance(ev_result, dict) else None,
        ev_result.get("provider_usage") if isinstance(ev_result, dict) else None,
    ):
        sanitized = _sanitize_usage_dict(candidate)
        if sanitized is not None:
            return sanitized
    return None


def _parse_event(
    event_or_attempt_id: Any,
    *,
    outcome: str | None,
    result: dict[str, Any] | None,
    coverage: Any,
    event_id: str | int | None,
    replayed: bool,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if isinstance(event_or_attempt_id, str):
        if outcome is None:
            raise ValueError("outcome is required when passing attempt_id as a string")
        ev_result = copy.deepcopy(result) if isinstance(result, dict) else ({} if result is None else result)
        return {
            "attempt_id": event_or_attempt_id,
            "outcome": outcome,
            "result": ev_result,
            "coverage": copy.deepcopy(coverage),
            "event_id": str(event_id) if event_id is not None else None,
            "replayed": bool(replayed),
            "usage": _extract_event_usage(usage, ev_result=ev_result),
        }
    if isinstance(event_or_attempt_id, dict):
        ev_type = event_or_attempt_id.get("outcome") or event_or_attempt_id.get("event_type") or outcome
        ev_payload = event_or_attempt_id.get("payload") if isinstance(event_or_attempt_id.get("payload"), dict) else {}
        ev_result = result if result is not None else (
            event_or_attempt_id.get("result") if "result" in event_or_attempt_id else ev_payload.get("result", {})
        )
        ev_id = event_id if event_id is not None else event_or_attempt_id.get("seq", event_or_attempt_id.get("event_id"))
        return {
            "attempt_id": event_or_attempt_id.get("attempt_id"),
            "outcome": ev_type,
            "result": copy.deepcopy(ev_result),
            "coverage": copy.deepcopy(coverage if coverage is not None else ev_payload.get("coverage")),
            "event_id": str(ev_id) if ev_id is not None else None,
            "replayed": bool(replayed or event_or_attempt_id.get("replayed", False)),
            "usage": _extract_event_usage(usage, event_or_attempt_id, ev_payload, ev_result),
        }
    # HostEvent dataclass-compatible object (from tests/sim_host.py).
    ev_payload = getattr(event_or_attempt_id, "payload", None) or {}
    ev_type = outcome or getattr(event_or_attempt_id, "event_type", None)
    ev_result = result if result is not None else ev_payload.get("result", {})
    ev_id = event_id if event_id is not None else getattr(event_or_attempt_id, "seq", None)
    return {
        "attempt_id": getattr(event_or_attempt_id, "attempt_id", None),
        "outcome": ev_type,
        "result": copy.deepcopy(ev_result),
        "coverage": copy.deepcopy(coverage if coverage is not None else ev_payload.get("coverage")),
        "event_id": str(ev_id) if ev_id is not None else None,
        "replayed": bool(replayed or getattr(event_or_attempt_id, "replayed", False)),
        "usage": _extract_event_usage(usage, None, ev_payload if isinstance(ev_payload, dict) else None, ev_result),
    }


def _validate_limit(value: int | None, name: str) -> int:
    if value is None:
        return MAX_GLOBAL_SLOTS
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0 (got {value!r})")
    return value


class DispatchQueue:
    """Single-writer rolling dispatch queue persisted to .exam-prep/queue.json."""

    def __init__(
        self,
        root: str | Path,
        *,
        batches: list[dict[str, Any]] | None = None,
        student_limit: int = MAX_GLOBAL_SLOTS,
        host_capacity: int = MAX_GLOBAL_SLOTS,
        resource_limit: int | None = None,
        delivery_mode: str = "event_driven",
        role_assignments: dict[str, dict[str, Any]] | None = None,
        approved_models: list[dict[str, Any]] | None = None,
        approved_spending_tier: str = "existing_only",
        max_escalations_per_slice: int = 1,
        escalation_failure_threshold: int = 2,
        skipped_duplicates: list[dict[str, Any]] | None = None,
        cache_hits: int | None = None,
        has_exams: bool | None = None,
        owner_role: str = "parent",
        starvation_threshold: int = 3,
        run_id: str | None = None,
        load_existing: bool = True,
    ) -> None:
        self.root = subject_state.resolve_subject_root(root)
        self.owner_role = owner_role
        self.path = self.root / subject_state.STATE_DIR_NAME / QUEUE_FILENAME

        if delivery_mode not in {"event_driven", "group_only"}:
            raise ValueError(f"Unsupported delivery_mode: {delivery_mode!r}")

        norm_spending_tier = _normalize_spending_tier(approved_spending_tier)
        if norm_spending_tier is None:
            raise ValueError(f"Unsupported approved_spending_tier: {approved_spending_tier!r}")

        self.student_limit = _validate_limit(student_limit, "student_limit")
        self.host_capacity = _validate_limit(host_capacity, "host_capacity")
        self.resource_limit = _validate_limit(resource_limit, "resource_limit")
        self.effective_cap = max(
            0,
            min(MAX_GLOBAL_SLOTS, self.student_limit, self.host_capacity, self.resource_limit),
        )
        self.delivery_mode = delivery_mode
        self.role_assignments = _validate_role_assignments(role_assignments)
        self.approved_models = _validate_approved_models(approved_models)
        self.approved_spending_tier = norm_spending_tier
        self.max_escalations_per_slice = _validate_limit(max_escalations_per_slice, "max_escalations_per_slice")
        self.escalation_failure_threshold = max(1, _validate_limit(escalation_failure_threshold, "escalation_failure_threshold"))
        self.has_exams = has_exams
        self.starvation_threshold = max(0, int(starvation_threshold))
        self.run_id = run_id or f"run-{uuid.uuid4().hex[:8]}"

        self.batches: dict[str, dict[str, Any]] = {}
        self.batch_order: list[str] = []
        self.attempts: dict[str, dict[str, Any]] = {}
        self.idempotency_keys: set[str] = set()
        self.processed_event_keys: set[str] = set()
        self.reconciliation_queue: list[dict[str, Any]] = []
        self.skipped_duplicates: list[dict[str, Any]] = copy.deepcopy(skipped_duplicates or [])
        self.cache_hits: int | None = (
            _validate_limit(cache_hits, "cache_hits") if cache_hits is not None else None
        )
        self.accepted_slices: dict[str, dict[str, dict[str, Any]]] = {}
        self.slice_retries: int = 0
        self.escalations: list[dict[str, Any]] = []
        self.rejected_escalations: list[dict[str, Any]] = []
        self.evidence_gaps: list[dict[str, Any]] = []
        self.slice_escalation_counts: dict[str, int] = {}
        self.lineage_failure_counts: dict[str, int] = {}
        self.idle_reasons: list[dict[str, Any]] = []
        self.blockers: dict[str, Any] = {
            "pending_approvals": [],
            "missing_grants": [],
            "spending_ceiling": False,
            "runtime_ceiling": False,
            "quota_exhausted": False,
            "details": {},
        }
        self.peak_concurrency = 0
        self.group_only_disclosed = False
        self.group_only_disclosure = ""
        self.group_history: list[dict[str, Any]] = []
        self._group_seq = 0
        self._active_group_id: str | None = None
        self._active_group_attempts: list[str] = []

        if batches is not None:
            for b in batches:
                rec = copy.deepcopy(b)
                bid = str(rec["batch_id"])
                rec.setdefault("status", "pending")
                rec["role"] = _validate_worker_role(
                    str(rec.get("role") or "exam_reader"),
                    has_exams=self.has_exams,
                    label=bid,
                )
                rec.setdefault("skipped_count", 0)
                rec.setdefault("attempt_count", 0)
                rec.setdefault("enqueue_seq", len(self.batch_order))
                rec.setdefault("original_units", rec.get("units", 0.0))
                self.batches[bid] = rec
                self.batch_order.append(bid)
            if self.owner_role == "parent":
                self.save()
        elif load_existing and self.path.is_file():
            self._load_from_disk()

    def _require_parent_writer(self, *, requester_role: str = "parent") -> None:
        if self.owner_role != "parent":
            raise subject_state.WriterOwnershipError(
                f"Only owner_role='parent' may mutate queue state (got {self.owner_role!r})"
            )
        if requester_role != "parent":
            raise subject_state.WriterOwnershipError(
                f"Workers cannot delegate or mutate queue state (requester_role={requester_role!r})"
            )

    def _load_from_disk(self) -> None:
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.run_id = str(data.get("run_id") or self.run_id)
        self.student_limit = int(data.get("student_limit", self.student_limit))
        self.host_capacity = int(data.get("host_capacity", self.host_capacity))
        self.resource_limit = int(data.get("resource_limit", self.resource_limit))
        self.effective_cap = max(
            0,
            min(MAX_GLOBAL_SLOTS, self.student_limit, self.host_capacity, self.resource_limit),
        )
        self.delivery_mode = str(data.get("delivery_mode") or self.delivery_mode)
        self.role_assignments = _validate_role_assignments(data.get("role_assignments"))
        self.approved_models = _validate_approved_models(data.get("approved_models"))
        raw_tier = data.get("approved_spending_tier")
        self.approved_spending_tier = _normalize_spending_tier(raw_tier) or "existing_only"
        self.max_escalations_per_slice = int(data.get("max_escalations_per_slice", self.max_escalations_per_slice))
        self.escalation_failure_threshold = max(1, int(data.get("escalation_failure_threshold", self.escalation_failure_threshold)))
        self.has_exams = data.get("has_exams") if isinstance(data.get("has_exams"), bool) else None
        self.starvation_threshold = int(data.get("starvation_threshold", self.starvation_threshold))
        self.batches = dict(data.get("batches") or {})
        self.batch_order = list(data.get("batch_order") or list(self.batches.keys()))
        self.attempts = dict(data.get("attempts") or {})
        self.idempotency_keys = set(data.get("idempotency_keys") or [])
        self.processed_event_keys = set(data.get("processed_event_keys") or [])
        self.reconciliation_queue = list(data.get("reconciliation_queue") or [])
        self.skipped_duplicates = list(data.get("skipped_duplicates") or [])
        raw_cache_hits = data.get("cache_hits")
        self.cache_hits = (
            int(raw_cache_hits)
            if isinstance(raw_cache_hits, int) and not isinstance(raw_cache_hits, bool) and raw_cache_hits >= 0
            else None
        )
        loaded_accepted = data.get("accepted_slices")
        self.accepted_slices = copy.deepcopy(loaded_accepted) if isinstance(loaded_accepted, dict) else {}
        self.slice_retries = int(data.get("slice_retries", 0))
        self.escalations = list(data.get("escalations") or [])
        self.rejected_escalations = list(data.get("rejected_escalations") or [])
        self.evidence_gaps = list(data.get("evidence_gaps") or [])
        self.slice_escalation_counts = {
            str(k): int(v) for k, v in (data.get("slice_escalation_counts") or {}).items()
        }
        self.lineage_failure_counts = {
            str(k): int(v) for k, v in (data.get("lineage_failure_counts") or {}).items()
        }
        self.idle_reasons = list(data.get("idle_reasons") or [])
        loaded_blockers = data.get("blockers")
        if isinstance(loaded_blockers, dict):
            self.blockers = {
                "pending_approvals": list(loaded_blockers.get("pending_approvals") or []),
                "missing_grants": list(loaded_blockers.get("missing_grants") or []),
                "spending_ceiling": bool(loaded_blockers.get("spending_ceiling", False)),
                "runtime_ceiling": bool(loaded_blockers.get("runtime_ceiling", False)),
                "quota_exhausted": bool(loaded_blockers.get("quota_exhausted", False)),
                "details": dict(loaded_blockers.get("details") or {}),
            }
        self.peak_concurrency = int(data.get("peak_concurrency", 0))
        self.group_only_disclosed = bool(data.get("group_only_disclosed", False))
        self.group_only_disclosure = str(data.get("group_only_disclosure") or "")
        self.group_history = list(data.get("group_history") or [])
        self._group_seq = int(data.get("group_seq", len(self.group_history)))
        self._active_group_id = data.get("active_group_id")
        self._active_group_attempts = list(data.get("active_group_attempts") or [])

    @classmethod
    def load(cls, root: str | Path, *, owner_role: str = "parent") -> "DispatchQueue":
        q = cls(root, owner_role=owner_role, load_existing=True)
        if not q.path.is_file():
            raise FileNotFoundError(f"Queue state not found: {q.path.as_posix()}")
        return q

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": subject_state.SCHEMA_VERSION,
            "owner_role": "parent",
            "run_id": self.run_id,
            "student_limit": self.student_limit,
            "host_capacity": self.host_capacity,
            "resource_limit": self.resource_limit,
            "effective_cap": self.effective_cap,
            "delivery_mode": self.delivery_mode,
            "execution_mode": self._execution_mode(),
            "role_assignments": copy.deepcopy(self.role_assignments),
            "approved_models": copy.deepcopy(self.approved_models),
            "approved_spending_tier": self.approved_spending_tier,
            "max_escalations_per_slice": self.max_escalations_per_slice,
            "escalation_failure_threshold": self.escalation_failure_threshold,
            "has_exams": self.has_exams,
            "starvation_threshold": self.starvation_threshold,
            "peak_concurrency": self.peak_concurrency,
            "batch_order": list(self.batch_order),
            "batches": copy.deepcopy(self.batches),
            "attempts": copy.deepcopy(self.attempts),
            "idempotency_keys": sorted(self.idempotency_keys),
            "processed_event_keys": sorted(self.processed_event_keys),
            "reconciliation_queue": copy.deepcopy(self.reconciliation_queue),
            "skipped_duplicates": copy.deepcopy(self.skipped_duplicates),
            "cache_hits": self.cache_hits,
            "accepted_slices": copy.deepcopy(self.accepted_slices),
            "slice_retries": self.slice_retries,
            "escalations": copy.deepcopy(self.escalations),
            "rejected_escalations": copy.deepcopy(self.rejected_escalations),
            "evidence_gaps": copy.deepcopy(self.evidence_gaps),
            "slice_escalation_counts": copy.deepcopy(self.slice_escalation_counts),
            "lineage_failure_counts": copy.deepcopy(self.lineage_failure_counts),
            "idle_reasons": copy.deepcopy(self.idle_reasons),
            "blockers": copy.deepcopy(self.blockers),
            "group_only_disclosed": self.group_only_disclosed,
            "group_only_disclosure": self.group_only_disclosure,
            "group_history": copy.deepcopy(self.group_history),
            "group_seq": self._group_seq,
            "active_group_id": self._active_group_id,
            "active_group_attempts": list(self._active_group_attempts),
            "updated_at": _utc_now(),
        }

    def save(self) -> Path:
        self._require_parent_writer()
        subject_state.ensure_state_dir(self.root)
        return subject_state.atomic_write_json(self.path, self.to_dict())

    def _execution_mode(self) -> str:
        if self.effective_cap == 0:
            return "guided_manual_fallback"
        return self.delivery_mode

    def active_attempts(self) -> list[dict[str, Any]]:
        return [
            att for att in self.attempts.values()
            if att.get("status") in ACTIVE_SLOT_STATES
        ]

    @property
    def active_count(self) -> int:
        return len(self.active_attempts())

    @property
    def available_slots(self) -> int:
        return max(0, self.effective_cap - self.active_count)

    def set_blocker(
        self,
        kind: str,
        value: Any,
        *,
        detail: str = "",
        requester_role: str = "parent",
    ) -> None:
        """Record an explicit dispatch blocker and persist state immediately."""
        self._require_parent_writer(requester_role=requester_role)
        if kind in {"pending_approvals", "missing_grants"}:
            items = [str(v) for v in (value if isinstance(value, (list, tuple, set)) else ([value] if value else []))]
            self.blockers[kind] = sorted(set(items))
        elif kind in {"spending_ceiling", "runtime_ceiling", "quota_exhausted"}:
            self.blockers[kind] = bool(value)
        else:
            raise ValueError(f"Unsupported blocker kind: {kind!r}")
        if detail:
            self.blockers["details"][kind] = str(detail)
        elif not self.blockers[kind]:
            self.blockers["details"].pop(kind, None)
        self._refresh_idle_reasons()
        self.save()

    def clear_blocker(self, kind: str, *, requester_role: str = "parent") -> None:
        """Clear a previously recorded dispatch blocker."""
        if kind in {"pending_approvals", "missing_grants"}:
            self.set_blocker(kind, [], detail="", requester_role=requester_role)
        elif kind in {"spending_ceiling", "runtime_ceiling", "quota_exhausted"}:
            self.set_blocker(kind, False, detail="", requester_role=requester_role)
        else:
            raise ValueError(f"Unsupported blocker kind: {kind!r}")

    def _global_stop_blocker(self) -> tuple[str | None, str]:
        details = self.blockers.get("details") or {}
        if self.blockers.get("spending_ceiling"):
            return ("spending_ceiling", details.get("spending_ceiling") or "Spending ceiling reached")
        if self.blockers.get("quota_exhausted"):
            return ("quota_exhausted", details.get("quota_exhausted") or "Provider quota exhausted")
        if self.blockers.get("runtime_ceiling"):
            return ("runtime_ceiling", details.get("runtime_ceiling") or "AI runtime ceiling reached")
        pending_approvals = self.blockers.get("pending_approvals") or []
        if pending_approvals:
            return (
                "pending_approval",
                details.get("pending_approvals") or f"Pending approval gate(s): {', '.join(pending_approvals)}",
            )
        return (None, "")

    def _batch_missing_grants(self, batch: dict[str, Any]) -> list[str]:
        missing = set(self.blockers.get("missing_grants") or [])
        if not missing:
            return []
        needed: set[str] = set()
        if batch.get("required_grant"):
            needed.add(str(batch["required_grant"]))
        for it in batch.get("items") or []:
            if isinstance(it, dict) and it.get("required_grant"):
                needed.add(str(it["required_grant"]))
        return sorted(needed & missing)

    def _waiting_batch_ids(self) -> list[str]:
        return [
            bid for bid in self.batch_order
            if self.batches[bid].get("status") in {"pending", "retryable"}
        ]

    def _eligible_batch_ids(self) -> list[str]:
        eligible: list[str] = []
        for bid in self._waiting_batch_ids():
            batch = self.batches[bid]
            if self._batch_missing_grants(batch):
                continue
            eligible.append(bid)
        return eligible

    def _refresh_idle_reasons(self) -> None:
        waiting = self._waiting_batch_ids()
        if self.available_slots <= 0 and self.effective_cap > 0:
            self.idle_reasons = []
            return
        if self.effective_cap == 0:
            if waiting:
                _, msg = self._manual_fallback_info()
                self._record_idle_reason("zero_slot_manual_fallback", msg, eligible_batch_ids=waiting)
            else:
                self.idle_reasons = []
            return
        if not waiting:
            self.idle_reasons = []
            return
        stop_reason, stop_detail = self._global_stop_blocker()
        if stop_reason is not None:
            self._record_idle_reason(stop_reason, stop_detail, eligible_batch_ids=waiting)
            return
        blocked_by_grant = [bid for bid in waiting if self._batch_missing_grants(self.batches[bid])]
        if blocked_by_grant:
            grants = sorted({g for bid in blocked_by_grant for g in self._batch_missing_grants(self.batches[bid])})
            detail = (self.blockers.get("details") or {}).get("missing_grants") or f"Missing data grant(s): {', '.join(grants)}"
            self._record_idle_reason("missing_grant", f"{detail} ({', '.join(grants)})", eligible_batch_ids=blocked_by_grant)
            return
        self.idle_reasons = []

    def _pick_next_batch_id(self, eligible: list[str]) -> str:
        starved = [
            bid for bid in eligible
            if self.batches[bid].get("skipped_count", 0) >= self.starvation_threshold
            and self.starvation_threshold > 0
        ]
        if starved:
            starved.sort(key=lambda bid: (self.batches[bid].get("enqueue_seq", 0), self.batch_order.index(bid)))
            return starved[0]
        return eligible[0]

    def _record_idle_reason(self, reason: str, detail: str, *, eligible_batch_ids: list[str] | None = None) -> None:
        entry = {
            "reason": reason,
            "detail": detail,
            "slots_idle": self.available_slots,
            "eligible_batch_ids": list(eligible_batch_ids or []),
        }
        self.idle_reasons = [entry]

    def _manual_fallback_info(self) -> tuple[bool, str]:
        if self.effective_cap == 0:
            return (
                True,
                "Host supports 0 concurrent delegated workers; offer the guided manual workflow instead of spawning children.",
            )
        return (False, "")

    def disclose_group_only(self, message: str | None = None, *, requester_role: str = "parent") -> str:
        """Record mandatory disclosure before dispatching on a group_only host."""
        self._require_parent_writer(requester_role=requester_role)
        text = message or (
            "Host reports completions only per whole group (group_only mode); "
            "per-worker mid-group refill is unavailable. Dispatching small matched-duration "
            f"groups up to the {self.effective_cap}-slot cap and refilling at the first group return."
        )
        self.group_only_disclosed = True
        self.group_only_disclosure = text
        self.save()
        return text

    def _batch_duration_estimate(self, batch: dict[str, Any]) -> float:
        raw = batch.get("estimated_duration")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return float(raw)
        return float(batch.get("units", 0.0))

    def _select_matched_group(self, eligible: list[str], max_size: int) -> list[str]:
        """Select up to max_size eligible batches with similar estimated durations."""
        if not eligible or max_size <= 0:
            return []
        anchor_id = self._pick_next_batch_id(eligible)
        anchor_dur = self._batch_duration_estimate(self.batches[anchor_id])
        tolerance = max(3.0, anchor_dur * 0.5)
        candidates = [bid for bid in eligible if bid != anchor_id]
        matched = [
            bid for bid in candidates
            if abs(self._batch_duration_estimate(self.batches[bid]) - anchor_dur) <= tolerance
        ]
        matched.sort(
            key=lambda bid: (
                abs(self._batch_duration_estimate(self.batches[bid]) - anchor_dur),
                self.batch_order.index(bid),
            )
        )
        return [anchor_id] + matched[: max(0, max_size - 1)]

    def _claim_specific_batch(
        self,
        chosen_id: str,
        eligible: list[str],
        *,
        now: float | None = None,
        idempotency_key: str | None = None,
        group_id: str | None = None,
    ) -> dict[str, Any]:
        chosen_seq = int(self.batches[chosen_id].get("enqueue_seq", 0))
        for other_id in eligible:
            if other_id != chosen_id and int(self.batches[other_id].get("enqueue_seq", 0)) < chosen_seq:
                self.batches[other_id]["skipped_count"] = self.batches[other_id].get("skipped_count", 0) + 1

        batch = self.batches[chosen_id]
        role = _validate_worker_role(str(batch.get("role") or "exam_reader"), has_exams=self.has_exams, label=chosen_id)
        assignment: dict[str, Any] | None = None
        if isinstance(batch.get("assignment_override"), dict):
            assignment = copy.deepcopy(batch["assignment_override"])
        elif self.role_assignments:
            if role not in self.role_assignments:
                raise QueueStateError(f"Missing configured assignment for worker role {role!r} (batch {chosen_id})")
            assignment = copy.deepcopy(self.role_assignments[role])

        attempt_num = int(batch.get("attempt_count", 0)) + 1
        attempt_id = f"{chosen_id}-a{attempt_num}"
        key = idempotency_key or f"{self.run_id}:{attempt_id}:{uuid.uuid4().hex[:8]}"
        if key in self.idempotency_keys:
            raise DuplicateClaimError(f"Duplicate idempotency_key: {key!r}")

        batch["status"] = "claimed"
        batch["attempt_count"] = attempt_num
        batch["skipped_count"] = 0
        batch["active_attempt_id"] = attempt_id

        attempt: dict[str, Any] = {
            "attempt_id": attempt_id,
            "batch_id": chosen_id,
            "role": role,
            "status": "claimed",
            "idempotency_key": key,
            "group_id": group_id,
            "units": batch.get("units", 0.0),
            "original_units": batch.get("original_units", batch.get("units", 0.0)),
            "claimed_at": now,
            "started_at": now,
            "finished_at": None,
            "outcome": None,
        }
        if assignment is not None:
            attempt["assignment"] = assignment
        if batch.get("escalated"):
            attempt["escalated"] = True
            attempt["escalation_reason"] = batch.get("escalation_reason")
            attempt["escalation_from"] = copy.deepcopy(batch.get("escalation_from"))
        self.attempts[attempt_id] = attempt
        self.idempotency_keys.add(key)
        self.peak_concurrency = max(self.peak_concurrency, self.active_count)
        return attempt

    def enqueue_replacement(
        self,
        batch: dict[str, Any],
        *,
        replaces_batch_id: str | None = None,
        requester_role: str = "parent",
    ) -> dict[str, Any]:
        """Enqueue a limit-compliant replacement batch and retire any superseded batch."""
        self._require_parent_writer(requester_role=requester_role)
        rec = copy.deepcopy(batch)
        bid = str(rec["batch_id"])
        if bid in self.batches:
            raise QueueStateError(f"Replacement batch_id already exists: {bid!r}")
        units = float(rec.get("units", 0.0))
        items = rec.get("items") or []
        if items:
            file_count = len({_item_file_key(it) for it in items if isinstance(it, dict)})
        else:
            file_count = int(rec.get("file_count", len(rec.get("files") or [])))
        if units > MAX_BATCH_UNITS or file_count > MAX_BATCH_FILES:
            _validate_exception(rec.get("indivisible_exception"), label=bid)
        rec.setdefault("status", "pending")
        rec["role"] = _validate_worker_role(
            str(rec.get("role") or "exam_reader"),
            has_exams=self.has_exams,
            label=bid,
        )
        rec.setdefault("skipped_count", 0)
        rec.setdefault("attempt_count", 0)
        rec.setdefault("enqueue_seq", len(self.batch_order))
        rec.setdefault("original_units", units)
        rec["file_count"] = file_count
        if replaces_batch_id is not None:
            rec["replaces_batch_id"] = str(replaces_batch_id)
            if str(replaces_batch_id) in self.batches:
                orig = self.batches[str(replaces_batch_id)]
                rec.setdefault("lineage_id", str(orig.get("lineage_id") or replaces_batch_id))
                orig["status"] = "exhausted"
                sup = list(orig.get("superseded_by") or [])
                if bid not in sup:
                    sup.append(bid)
                orig["superseded_by"] = sup
                orig["active_attempt_id"] = None
        self.batches[bid] = rec
        self.batch_order.append(bid)
        self._refresh_idle_reasons()
        self.save()
        return copy.deepcopy(rec)

    def claim_next_eligible(
        self,
        *,
        now: float | None = None,
        requester_role: str = "parent",
        idempotency_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically claim the next eligible batch if a global slot is open."""
        self._require_parent_writer(requester_role=requester_role)
        waiting = self._waiting_batch_ids()
        if self.effective_cap == 0:
            if waiting:
                self._refresh_idle_reasons()
                self.save()
            return None
        stop_reason, _ = self._global_stop_blocker()
        if stop_reason is not None:
            self._refresh_idle_reasons()
            self.save()
            return None
        if self.available_slots <= 0:
            return None
        eligible = self._eligible_batch_ids()
        if not eligible:
            self._refresh_idle_reasons()
            self.save()
            return None

        chosen_id = self._pick_next_batch_id(eligible)
        attempt = self._claim_specific_batch(
            chosen_id,
            eligible,
            now=now,
            idempotency_key=idempotency_key,
        )
        self._refresh_idle_reasons()
        self.save()
        return {**copy.deepcopy(attempt), "batch": copy.deepcopy(self.batches[chosen_id])}

    def _active_group_still_open(self) -> bool:
        if not self._active_group_id:
            return False
        return any(
            self.attempts.get(aid, {}).get("status") in ACTIVE_SLOT_STATES
            for aid in self._active_group_attempts
        )

    def dispatch_available(
        self,
        spawn_fn: Callable[[dict[str, Any]], Any] | None = None,
        *,
        now: float | None = None,
        requester_role: str = "parent",
    ) -> list[dict[str, Any]]:
        """Fill all currently free slots up to effective_cap."""
        self._require_parent_writer(requester_role=requester_role)
        self._refresh_idle_reasons()
        if self.effective_cap == 0 or self._global_stop_blocker()[0] is not None:
            self.save()
            return []

        if self.delivery_mode == "group_only":
            if not self.group_only_disclosed:
                raise QueueStateError(
                    "group_only host limitation must be disclosed via disclose_group_only() before dispatch"
                )
            if self._active_group_still_open():
                return []
            eligible = self._eligible_batch_ids()
            if not eligible or self.available_slots <= 0:
                self.save()
                return []
            chosen_ids = self._select_matched_group(eligible, self.available_slots)
            self._group_seq += 1
            group_id = f"G{self._group_seq:03d}"
            self._active_group_id = group_id
            self._active_group_attempts = []
            dispatched: list[dict[str, Any]] = []
            remaining_eligible = list(eligible)
            for bid in chosen_ids:
                attempt = self._claim_specific_batch(bid, remaining_eligible, now=now, group_id=group_id)
                remaining_eligible.remove(bid)
                claim = {**copy.deepcopy(attempt), "batch": copy.deepcopy(self.batches[bid])}
                if spawn_fn is not None:
                    spawn_fn(claim)
                self.attempts[attempt["attempt_id"]]["status"] = "active"
                self.batches[bid]["status"] = "active"
                self._active_group_attempts.append(attempt["attempt_id"])
                claim["status"] = "active"
                dispatched.append(claim)
            self.group_history.append({
                "group_id": group_id,
                "dispatched_at": now,
                "batch_ids": list(chosen_ids),
                "attempt_ids": list(self._active_group_attempts),
                "units": [self.batches[bid]["units"] for bid in chosen_ids],
            })
            self._refresh_idle_reasons()
            self.save()
            return dispatched

        dispatched = []
        while self.available_slots > 0:
            claim = self.claim_next_eligible(now=now, requester_role=requester_role)
            if claim is None:
                break
            if spawn_fn is not None:
                spawn_fn(claim)
            self.attempts[claim["attempt_id"]]["status"] = "active"
            self.batches[claim["batch_id"]]["status"] = "active"
            self._refresh_idle_reasons()
            self.save()
            claim["status"] = "active"
            dispatched.append(claim)
        self._refresh_idle_reasons()
        self.save()
        return dispatched

    def _slice_item_id(self, item: dict[str, Any]) -> str:
        raw_id = item.get("id")
        if raw_id is not None and str(raw_id).strip():
            return str(raw_id)
        raw_slice = item.get("slice_id")
        if raw_slice is not None and str(raw_slice).strip():
            return str(raw_slice)
        return _item_file_key(item)

    def _match_batch_slice_ids(self, batch_items: list[dict[str, Any]], raw_ids: Any) -> set[str]:
        if not raw_ids:
            return set()
        id_list = list(raw_ids.keys()) if isinstance(raw_ids, dict) else list(raw_ids)
        by_exact = {self._slice_item_id(it): self._slice_item_id(it) for it in batch_items if isinstance(it, dict)}
        slice_counts: dict[str, list[str]] = {}
        for it in batch_items:
            if isinstance(it, dict) and it.get("slice_id") is not None:
                slice_counts.setdefault(str(it["slice_id"]), []).append(self._slice_item_id(it))
        matched: set[str] = set()
        for raw in id_list:
            token = str(raw)
            if token in by_exact:
                matched.add(by_exact[token])
            elif token in slice_counts and len(slice_counts[token]) == 1:
                matched.add(slice_counts[token][0])
        return matched

    def _persist_accepted_slice(
        self,
        lineage_id: str,
        item: dict[str, Any],
        *,
        batch_id: str,
        attempt_id: str,
        coverage: Any,
        now: float | None,
    ) -> str:
        sid = self._slice_item_id(item)
        bucket = self.accepted_slices.setdefault(lineage_id, {})
        if sid not in bucket:
            bucket[sid] = {
                "slice_id": sid,
                "batch_id": batch_id,
                "attempt_id": attempt_id,
                "locator": item.get("locator"),
                "sha256": _item_content_hash(item),
                "page_range": copy.deepcopy(item.get("page_range")),
                "pages": item.get("pages"),
                "coverage": copy.deepcopy(coverage),
                "accepted_at": now,
            }
        return sid

    def _next_retry_batch_id(self, lineage_id: str) -> str:
        seq = 1
        while f"{lineage_id}-r{seq}" in self.batches:
            seq += 1
        return f"{lineage_id}-r{seq}"

    def _lookup_accepted_coverage(self, accepted_cov: dict[str, Any], item: dict[str, Any], sid: str, default: Any = None) -> Any:
        cov = accepted_cov.get(sid)
        if cov is None and item.get("slice_id") is not None:
            cov = accepted_cov.get(str(item["slice_id"]))
        return default if cov is None else cov

    def _map_slice_reason_keys(self, batch_items: list[dict[str, Any]], raw_rejected: Any) -> dict[str, str]:
        if not isinstance(raw_rejected, dict):
            return {}
        mapped: dict[str, str] = {}
        for k, v in raw_rejected.items():
            matched = self._match_batch_slice_ids(batch_items, [k])
            key = next(iter(matched)) if len(matched) == 1 else str(k)
            mapped[key] = str(v)
        return mapped

    def _evaluate_partial_validation(
        self,
        batch: dict[str, Any],
        val_res: dict[str, Any],
    ) -> dict[str, Any]:
        batch_items = [it for it in (batch.get("items") or []) if isinstance(it, dict)]
        lineage_id = str(batch.get("lineage_id") or batch["batch_id"])
        already = self.accepted_slices.get(lineage_id) or {}
        accepted_ids = self._match_batch_slice_ids(batch_items, val_res.get("accepted_slices"))
        raw_rejected = val_res.get("rejected_slices")
        rejected_ids = self._match_batch_slice_ids(batch_items, raw_rejected)
        rejected_reasons = self._map_slice_reason_keys(batch_items, raw_rejected)
        missing_ids = self._match_batch_slice_ids(batch_items, val_res.get("missing_slices"))
        uncertain_ids = self._match_batch_slice_ids(batch_items, val_res.get("uncertain_slices"))
        accepted_cov = val_res.get("accepted_coverage") if isinstance(val_res.get("accepted_coverage"), dict) else {}

        accepted_items = [
            it for it in batch_items
            if self._slice_item_id(it) in accepted_ids and self._slice_item_id(it) not in already
        ]
        retry_items: list[dict[str, Any]] = []
        derived_missing: list[str] = []
        for it in batch_items:
            sid = self._slice_item_id(it)
            if sid in accepted_ids or sid in already:
                continue
            retry_items.append(copy.deepcopy(it))
            if sid not in rejected_ids and sid not in uncertain_ids:
                derived_missing.append(sid)
        all_missing_ids = sorted(missing_ids | set(derived_missing))
        return {
            "ok": bool(val_res.get("ok", True)),
            "lineage_id": lineage_id,
            "accepted_items": accepted_items,
            "retry_items": retry_items,
            "rejected_ids": sorted(rejected_ids),
            "rejected_reasons": rejected_reasons,
            "missing_ids": all_missing_ids,
            "uncertain_ids": sorted(uncertain_ids),
            "accepted_coverage": accepted_cov,
            "escalate": bool(val_res.get("escalate")),
            "escalation_reason": val_res.get("escalation_reason"),
            "target_role": val_res.get("target_role"),
            "escalate_to": copy.deepcopy(val_res.get("escalate_to")) if isinstance(val_res.get("escalate_to"), dict) else None,
        }

    def _schedule_slice_retry(
        self,
        batch: dict[str, Any],
        attempt_id: str,
        *,
        partial_info: dict[str, Any],
        now: float | None,
    ) -> tuple[str, list[str], list[str]]:
        batch_id = str(batch["batch_id"])
        lineage_id = partial_info["lineage_id"]
        accepted_ids: list[str] = []
        for it in partial_info["accepted_items"]:
            sid = self._slice_item_id(it)
            cov = self._lookup_accepted_coverage(partial_info["accepted_coverage"], it, sid)
            self._persist_accepted_slice(
                lineage_id,
                it,
                batch_id=batch_id,
                attempt_id=attempt_id,
                coverage=cov,
                now=now,
            )
            accepted_ids.append(sid)

        retry_items = partial_info["retry_items"]
        retry_ids = [self._slice_item_id(it) for it in retry_items]
        retry_bid = self._next_retry_batch_id(lineage_id)
        retry_units = round(sum(float(it.get("units", 0.0)) for it in retry_items), 6)
        retry_files: list[str] = []
        for it in retry_items:
            fk = _item_file_key(it)
            if fk not in retry_files:
                retry_files.append(fk)
        retry_batch = {
            "batch_id": retry_bid,
            "lineage_id": lineage_id,
            "replaces_batch_id": batch_id,
            "role": batch["role"],
            "status": "pending",
            "is_retry": True,
            "items": retry_items,
            "files": retry_files,
            "file_count": len(retry_files),
            "units": retry_units,
            "original_units": retry_units,
            "shared_context_refs": list(batch.get("shared_context_refs") or []),
            "indivisible_exception": None,
            "is_uncertain_scan": bool(batch.get("is_uncertain_scan")),
            "is_relevant": bool(batch.get("is_relevant", True)),
            "year": batch.get("year"),
            "enqueue_seq": len(self.batch_order),
            "skipped_count": 0,
            "attempt_count": 0,
        }
        batch["status"] = "exhausted"
        batch["partial_accepted"] = True
        batch["accepted_slice_ids"] = accepted_ids
        batch["rejected_slice_ids"] = partial_info["rejected_ids"]
        batch["rejected_reasons"] = partial_info["rejected_reasons"]
        batch["missing_slice_ids"] = partial_info["missing_ids"]
        sup = list(batch.get("superseded_by") or [])
        if retry_bid not in sup:
            sup.append(retry_bid)
        batch["superseded_by"] = sup
        batch["active_attempt_id"] = None
        self.batches[retry_bid] = retry_batch
        self.batch_order.append(retry_bid)
        self.slice_retries += 1
        return (retry_bid, accepted_ids, retry_ids)

    def reconcile_lineage_slices(self, lineage_id: str) -> dict[str, Any]:
        """Reconcile accepted slices across a lineage without duplicating evidence or dropping pages."""
        root_batch = self.batches.get(lineage_id)
        if root_batch is None:
            for bid in self.batch_order:
                if str(self.batches[bid].get("lineage_id") or "") == lineage_id:
                    root_batch = self.batches[bid]
                    break
        if root_batch is None and lineage_id not in self.accepted_slices:
            return {
                "ok": False,
                "lineage_id": lineage_id,
                "slices": [],
                "missing_slice_ids": [],
                "covered_pages": {},
                "error": f"Unknown lineage_id: {lineage_id!r}",
            }
        expected_ids: list[str] = []
        if root_batch is not None:
            for it in root_batch.get("items") or []:
                if isinstance(it, dict):
                    expected_ids.append(self._slice_item_id(it))
        bucket = self.accepted_slices.get(lineage_id) or {}
        ordered_ids = [sid for sid in expected_ids if sid in bucket] + sorted(
            sid for sid in bucket if sid not in expected_ids
        )
        slices = [copy.deepcopy(bucket[sid]) for sid in ordered_ids]
        missing_ids = [sid for sid in expected_ids if sid not in bucket]
        page_sets: dict[str, set[int]] = {}
        for rec in slices:
            loc = rec.get("locator")
            pr = rec.get("page_range")
            if isinstance(loc, str) and loc and isinstance(pr, list) and len(pr) == 2:
                lo, hi = int(pr[0]), int(pr[1])
                page_sets.setdefault(loc, set()).update(range(lo, hi + 1))
        covered_pages = {loc: sorted(pages) for loc, pages in sorted(page_sets.items())}
        return {
            "ok": len(missing_ids) == 0,
            "lineage_id": lineage_id,
            "slices": slices,
            "missing_slice_ids": missing_ids,
            "covered_pages": covered_pages,
        }

    def _next_escalation_batch_id(self, lineage_id: str) -> str:
        seq = 1
        while f"{lineage_id}-e{seq}" in self.batches:
            seq += 1
        return f"{lineage_id}-e{seq}"

    def _build_approved_catalog(
        self,
    ) -> tuple[dict[tuple[str, str], list[dict[str, Any]]], set[str], list[tuple[str | None, dict[str, Any]]]]:
        by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
        providers: set[str] = set()
        entries: list[tuple[str | None, dict[str, Any]]] = []
        for role_name, cfg in self.role_assignments.items():
            if not isinstance(cfg, dict) or cfg.get("approved") is False:
                continue
            prov = str(cfg.get("provider") or "").strip()
            mid = str(cfg.get("model_id") or "").strip()
            if not prov or not mid:
                continue
            by_key.setdefault((prov, mid), []).append(cfg)
            providers.add(prov)
            entries.append((role_name, cfg))
        for cfg in self.approved_models:
            if cfg.get("approved") is False:
                continue
            prov = str(cfg.get("provider") or "").strip()
            mid = str(cfg.get("model_id") or "").strip()
            if not prov or not mid:
                continue
            by_key.setdefault((prov, mid), []).append(cfg)
            providers.add(prov)
            role_hint = _normalize_worker_role_name(cfg.get("role")) if cfg.get("role") else None
            entries.append((role_hint, cfg))
        return (by_key, providers, entries)

    def _spending_violation(self, candidate: dict[str, Any]) -> str | None:
        approved_rank = _SPENDING_TIER_ORDER.get(self.approved_spending_tier, 0)
        if candidate.get("new_spending_required") is True and approved_rank < 1:
            return (
                f"Escalation to {candidate.get('provider')}/{candidate.get('model_id')} requires "
                f"new spending, exceeding approved spending tier {self.approved_spending_tier!r}."
            )
        raw_tier = candidate.get("spending_tier")
        if raw_tier is not None:
            norm_tier = _normalize_spending_tier(raw_tier)
            if norm_tier is None:
                return (
                    f"Escalation target specifies unrecognized spending tier {raw_tier!r}; "
                    f"approved spending tier is {self.approved_spending_tier!r}."
                )
            if _SPENDING_TIER_ORDER[norm_tier] > approved_rank:
                return (
                    f"Escalation target spending tier {norm_tier!r} exceeds student-approved "
                    f"spending tier {self.approved_spending_tier!r}."
                )
        return None

    def _effort_approved_for_entries(self, requested_effort: Any, matching_entries: list[dict[str, Any]]) -> bool:
        if requested_effort is None:
            return True
        req_norm = _normalize_effort_key(requested_effort)
        for entry in matching_entries:
            supported = entry.get("supported_efforts")
            if isinstance(supported, list) and supported:
                if any(_normalize_effort_key(s) == req_norm for s in supported):
                    return True
            entry_eff = entry.get("effort")
            if entry_eff is not None and _normalize_effort_key(entry_eff) == req_norm:
                return True
            if entry_eff is None and not supported:
                return True
        return False

    def _record_escalation_rejection(
        self,
        batch: dict[str, Any],
        *,
        slice_id: str | None,
        reason: str,
        reason_code: str,
        disclosure: str,
        requested_target: dict[str, Any] | None,
        now: float | None,
    ) -> dict[str, Any]:
        batch_id = str(batch["batch_id"])
        lineage_id = str(batch.get("lineage_id") or batch_id)
        target_label = None
        if isinstance(requested_target, dict):
            prov = requested_target.get("provider")
            mid = requested_target.get("model_id")
            if prov or mid:
                target_label = f"{prov}/{mid}"
            elif requested_target.get("role"):
                target_label = str(requested_target["role"])
        gap: dict[str, Any] = {
            "kind": "escalation_rejected",
            "reason_code": reason_code,
            "batch_id": batch_id,
            "lineage_id": lineage_id,
            "slice_id": slice_id,
            "locators": sorted({str(it.get("locator")) for it in (batch.get("items") or []) if isinstance(it, dict) and it.get("locator")}),
            "requested_target": copy.deepcopy(requested_target),
            "message": disclosure,
        }
        record: dict[str, Any] = {
            "batch_id": batch_id,
            "lineage_id": lineage_id,
            "slice_id": slice_id,
            "reason": reason,
            "reason_code": reason_code,
            "requested_target": copy.deepcopy(requested_target),
            "target_label": target_label,
            "disclosure": disclosure,
            "evidence_gap": gap,
            "recorded_at": now,
        }
        self.rejected_escalations.append(record)
        self.evidence_gaps.append(gap)
        batch.setdefault("escalation_disclosures", []).append(disclosure)
        batch.setdefault("gaps", []).append(disclosure)
        self.save()
        return {
            "ok": False,
            "escalated": False,
            "status": "rejected",
            "batch_id": batch_id,
            "slice_id": slice_id,
            "reason_code": reason_code,
            "disclosure": disclosure,
            "evidence_gap": gap,
        }

    def _select_approved_escalation_candidate(
        self,
        *,
        current_role: str,
        current_assignment: dict[str, Any] | None,
        reason: str,
    ) -> tuple[str | None, dict[str, Any] | None]:
        _, _, entries = self._build_approved_catalog()
        current_key = _model_strength_key(current_assignment, role=current_role)
        current_pair = (
            str((current_assignment or {}).get("provider") or ""),
            str((current_assignment or {}).get("model_id") or ""),
            _normalize_effort_key((current_assignment or {}).get("effort")),
        )
        visual_hint = _normalize_worker_role_name(reason) in _VISUAL_ESCALATION_REASONS
        missing_grants = set(self.blockers.get("missing_grants") or [])
        candidates: list[tuple[tuple[int, int, int, int, int, int], str, dict[str, Any]]] = []
        for role_hint, cfg in entries:
            prov = str(cfg.get("provider") or "").strip()
            mid = str(cfg.get("model_id") or "").strip()
            if prov in missing_grants:
                continue
            if self._spending_violation(cfg) is not None:
                continue
            eff_role = role_hint if role_hint in WORKER_ROLES else (
                "difficult_scan" if (visual_hint and cfg.get("vision") is True) else current_role
            )
            if eff_role == "exam_reader" and self.has_exams is False:
                continue
            if eff_role in RETIRED_WORKER_ROLES:
                continue
            cand_pair = (prov, mid, _normalize_effort_key(cfg.get("effort")))
            cand_key = _model_strength_key(cfg, role=eff_role)
            if cand_pair == current_pair and eff_role == current_role:
                continue
            if cand_key <= current_key:
                continue
            pref_vision = 1 if (visual_hint and cfg.get("vision") is True) else 0
            candidates.append(((pref_vision, *cand_key), eff_role, copy.deepcopy(cfg)))
        if not candidates:
            return (None, None)
        candidates.sort(key=lambda item: item[0], reverse=True)
        _, best_role, best_cfg = candidates[0]
        return (best_role, best_cfg)

    def _validate_escalation_target(
        self,
        *,
        current_role: str,
        current_assignment: dict[str, Any] | None,
        reason: str,
        target_role: str | None,
        target_assignment: dict[str, Any] | None,
    ) -> tuple[bool, str | None, dict[str, Any] | None, str | None, str | None]:
        """Return (ok, eff_role, eff_assignment, reason_code, disclosure)."""
        if self.blockers.get("spending_ceiling"):
            return (
                False,
                None,
                None,
                "spending_ceiling",
                "Escalation rejected: spending ceiling blocker is active.",
            )
        by_key, providers, _ = self._build_approved_catalog()
        missing_grants = set(self.blockers.get("missing_grants") or [])

        eff_role: str | None = None
        if target_role is not None:
            norm_role = _normalize_worker_role_name(target_role)
            if norm_role in RETIRED_WORKER_ROLES:
                return (
                    False,
                    None,
                    None,
                    "retired_role",
                    f"Escalation rejected: target role {norm_role!r} is retired.",
                )
            if norm_role == "exam_reader" and self.has_exams is False:
                return (
                    False,
                    None,
                    None,
                    "exam_role_disallowed",
                    "Escalation rejected: exam_reader cannot run when past papers are absent.",
                )
            if norm_role not in WORKER_ROLES:
                return (
                    False,
                    None,
                    None,
                    "unsupported_role",
                    f"Escalation rejected: unsupported target role {target_role!r}.",
                )
            eff_role = norm_role

        if target_assignment is not None:
            if not isinstance(target_assignment, dict):
                return (
                    False,
                    None,
                    None,
                    "invalid_target",
                    "Escalation rejected: target_assignment must be a dict.",
                )
            prov = str(target_assignment.get("provider") or "").strip()
            mid = str(target_assignment.get("model_id") or "").strip()
            if not prov or not mid:
                return (
                    False,
                    None,
                    None,
                    "invalid_target",
                    "Escalation rejected: target_assignment requires non-empty provider and model_id.",
                )
            spend_err = self._spending_violation(target_assignment)
            if spend_err is not None:
                return (False, None, None, "unapproved_spending_tier", f"Escalation rejected: {spend_err}")
            if prov in missing_grants:
                return (
                    False,
                    None,
                    None,
                    "missing_sharing_grant",
                    f"Escalation rejected: provider {prov!r} lacks an active data-sharing grant.",
                )
            if prov not in providers:
                return (
                    False,
                    None,
                    None,
                    "unapproved_provider",
                    f"Escalation rejected: provider {prov!r} is not approved in the student intake profile.",
                )
            matching_entries = by_key.get((prov, mid))
            if not matching_entries:
                return (
                    False,
                    None,
                    None,
                    "unapproved_model",
                    f"Escalation rejected: model '{prov}/{mid}' is not approved in the student intake profile.",
                )
            for approved_entry in matching_entries:
                entry_spend_err = self._spending_violation(approved_entry)
                if entry_spend_err is not None:
                    return (False, None, None, "unapproved_spending_tier", f"Escalation rejected: {entry_spend_err}")
            req_effort = target_assignment.get("effort")
            if not self._effort_approved_for_entries(req_effort, matching_entries):
                return (
                    False,
                    None,
                    None,
                    "unapproved_effort",
                    f"Escalation rejected: effort {req_effort!r} is not approved for '{prov}/{mid}'.",
                )
            base_cfg = copy.deepcopy(matching_entries[0])
            for field in ("vision", "reasoning_tier", "cost_tier", "effort", "spending_tier"):
                if target_assignment.get(field) is not None and base_cfg.get(field) is None:
                    base_cfg[field] = target_assignment[field]
            if req_effort is not None:
                base_cfg["effort"] = req_effort
            resolved_role = eff_role or (
                "difficult_scan"
                if (_normalize_worker_role_name(reason) in _VISUAL_ESCALATION_REASONS and base_cfg.get("vision") is True)
                else current_role
            )
            if _model_strength_key(base_cfg, role=resolved_role) <= _model_strength_key(current_assignment, role=current_role):
                return (
                    False,
                    None,
                    None,
                    "not_stronger_than_current",
                    f"Escalation rejected: target '{prov}/{mid}' ({resolved_role}) is not stronger than current assignment.",
                )
            return (True, resolved_role, base_cfg, None, None)

        if eff_role is not None:
            if eff_role not in self.role_assignments:
                return (
                    False,
                    None,
                    None,
                    "unapproved_role_target",
                    f"Escalation rejected: role {eff_role!r} has no student-approved model assignment.",
                )
            cand_cfg = copy.deepcopy(self.role_assignments[eff_role])
            spend_err = self._spending_violation(cand_cfg)
            if spend_err is not None:
                return (False, None, None, "unapproved_spending_tier", f"Escalation rejected: {spend_err}")
            prov = str(cand_cfg.get("provider") or "").strip()
            if prov in missing_grants:
                return (
                    False,
                    None,
                    None,
                    "missing_sharing_grant",
                    f"Escalation rejected: provider {prov!r} lacks an active data-sharing grant.",
                )
            if _model_strength_key(cand_cfg, role=eff_role) <= _model_strength_key(current_assignment, role=current_role):
                return (
                    False,
                    None,
                    None,
                    "not_stronger_than_current",
                    f"Escalation rejected: role {eff_role!r} is not stronger than current role {current_role!r}.",
                )
            return (True, eff_role, cand_cfg, None, None)

        best_role, best_cfg = self._select_approved_escalation_candidate(
            current_role=current_role,
            current_assignment=current_assignment,
            reason=reason,
        )
        if best_role is None or best_cfg is None:
            return (
                False,
                None,
                None,
                "no_approved_escalation_target",
                "Escalation rejected: no stronger student-approved model is available in the intake profile.",
            )
        return (True, best_role, best_cfg, None, None)

    def escalate_slice(
        self,
        batch_id: str,
        *,
        slice_id: str | None = None,
        reason: str = "repeated_failure",
        target_role: str | None = None,
        target_assignment: dict[str, Any] | None = None,
        now: float | None = None,
        requester_role: str = "parent",
    ) -> dict[str, Any]:
        """Escalate a failing or uncertain slice strictly to a stronger approved model."""
        self._require_parent_writer(requester_role=requester_role)
        if batch_id not in self.batches:
            raise KeyError(f"Unknown batch_id: {batch_id!r}")
        batch = self.batches[batch_id]
        lineage_id = str(batch.get("lineage_id") or batch_id)
        batch_items = [it for it in (batch.get("items") or []) if isinstance(it, dict)]

        target_items = batch_items
        remaining_items: list[dict[str, Any]] = []
        if slice_id is not None:
            matched_ids = self._match_batch_slice_ids(batch_items, [slice_id])
            if not matched_ids:
                raise ValueError(f"Slice {slice_id!r} not found in batch {batch_id!r}")
            target_items = [it for it in batch_items if self._slice_item_id(it) in matched_ids]
            remaining_items = [it for it in batch_items if self._slice_item_id(it) not in matched_ids]

        count_keys = [
            f"{lineage_id}:{self._slice_item_id(it)}" for it in target_items
        ] if target_items else [f"{lineage_id}:__batch__"]
        current_esc_count = max(self.slice_escalation_counts.get(k, 0) for k in count_keys)
        current_role = str(batch.get("role") or "exam_reader")
        current_assignment = (
            copy.deepcopy(batch["assignment_override"])
            if isinstance(batch.get("assignment_override"), dict)
            else copy.deepcopy(self.role_assignments.get(current_role))
        )
        # Validate explicit target approval before limit check so unapproved targets are always disclosed as such.
        if target_assignment is None and target_role is None and current_esc_count >= self.max_escalations_per_slice:
            return self._record_escalation_rejection(
                batch,
                slice_id=slice_id,
                reason=reason,
                reason_code="escalation_limit_reached",
                disclosure=(
                    f"Escalation rejected: slice reached bounded escalation limit "
                    f"({self.max_escalations_per_slice}) for lineage {lineage_id!r}."
                ),
                requested_target=None,
                now=now,
            )
        ok, eff_role, eff_assignment, reason_code, disclosure = self._validate_escalation_target(
            current_role=current_role,
            current_assignment=current_assignment,
            reason=reason,
            target_role=target_role,
            target_assignment=target_assignment,
        )
        if not ok or eff_role is None or eff_assignment is None:
            requested_target = target_assignment or ({"role": target_role} if target_role else None)
            return self._record_escalation_rejection(
                batch,
                slice_id=slice_id,
                reason=reason,
                reason_code=reason_code or "escalation_rejected",
                disclosure=disclosure or "Escalation rejected: target is not approved.",
                requested_target=requested_target,
                now=now,
            )
        if current_esc_count >= self.max_escalations_per_slice:
            return self._record_escalation_rejection(
                batch,
                slice_id=slice_id,
                reason=reason,
                reason_code="escalation_limit_reached",
                disclosure=(
                    f"Escalation rejected: slice reached bounded escalation limit "
                    f"({self.max_escalations_per_slice}) for lineage {lineage_id!r}."
                ),
                requested_target=target_assignment or ({"role": target_role} if target_role else None),
                now=now,
            )

        from_info = {
            "role": current_role,
            "provider": (current_assignment or {}).get("provider"),
            "model_id": (current_assignment or {}).get("model_id"),
            "effort": (current_assignment or {}).get("effort"),
        }
        in_place = (
            batch.get("status") == "pending"
            and int(batch.get("attempt_count", 0)) == 0
            and not remaining_items
        )
        if in_place:
            target_bid = batch_id
            batch["role"] = eff_role
            batch["assignment_override"] = copy.deepcopy(eff_assignment)
            batch["escalated"] = True
            batch["escalation_reason"] = reason
            batch["escalation_from"] = from_info
            batch["escalation_count"] = int(batch.get("escalation_count", 0)) + 1
        else:
            target_bid = self._next_escalation_batch_id(lineage_id)
            esc_units = round(sum(float(it.get("units", 0.0)) for it in target_items), 6) if target_items else float(batch.get("units", 0.0))
            esc_files: list[str] = []
            for it in target_items:
                fk = _item_file_key(it)
                if fk not in esc_files:
                    esc_files.append(fk)
            if not esc_files:
                esc_files = list(batch.get("files") or [])
            esc_batch: dict[str, Any] = {
                "batch_id": target_bid,
                "lineage_id": lineage_id,
                "replaces_batch_id": batch_id,
                "role": eff_role,
                "assignment_override": copy.deepcopy(eff_assignment),
                "escalated": True,
                "escalation_reason": reason,
                "escalation_from": from_info,
                "escalation_count": int(batch.get("escalation_count", 0)) + 1,
                "status": "pending",
                "is_retry": True,
                "items": copy.deepcopy(target_items),
                "files": esc_files,
                "file_count": len(esc_files),
                "units": esc_units,
                "original_units": esc_units,
                "shared_context_refs": list(batch.get("shared_context_refs") or []),
                "indivisible_exception": copy.deepcopy(batch.get("indivisible_exception")),
                "is_uncertain_scan": bool(batch.get("is_uncertain_scan")) or (_normalize_worker_role_name(reason) in _VISUAL_ESCALATION_REASONS),
                "is_relevant": bool(batch.get("is_relevant", True)),
                "year": batch.get("year"),
                "enqueue_seq": len(self.batch_order),
                "skipped_count": 0,
                "attempt_count": 0,
            }
            if remaining_items:
                batch["items"] = remaining_items
                batch["units"] = round(sum(float(it.get("units", 0.0)) for it in remaining_items), 6)
                rem_files: list[str] = []
                for it in remaining_items:
                    fk = _item_file_key(it)
                    if fk not in rem_files:
                        rem_files.append(fk)
                batch["files"] = rem_files
                batch["file_count"] = len(rem_files)
            else:
                batch["status"] = "exhausted"
                batch["active_attempt_id"] = None
            sup = list(batch.get("superseded_by") or [])
            if target_bid not in sup:
                sup.append(target_bid)
            batch["superseded_by"] = sup
            self.batches[target_bid] = esc_batch
            self.batch_order.append(target_bid)

        for k in count_keys:
            self.slice_escalation_counts[k] = self.slice_escalation_counts.get(k, 0) + 1
        record: dict[str, Any] = {
            "batch_id": batch_id,
            "escalated_batch_id": target_bid,
            "lineage_id": lineage_id,
            "slice_id": slice_id,
            "reason": reason,
            "from_role": current_role,
            "to_role": eff_role,
            "from_assignment": from_info,
            "to_assignment": copy.deepcopy(eff_assignment),
            "recorded_at": now,
        }
        self.escalations.append(record)
        self._refresh_idle_reasons()
        self.save()
        return {
            "ok": True,
            "escalated": True,
            "status": "escalated",
            "batch_id": batch_id,
            "escalated_batch_id": target_bid,
            "slice_id": slice_id,
            "reason": reason,
            "from_role": current_role,
            "to_role": eff_role,
            "to_assignment": copy.deepcopy(eff_assignment),
        }

    def _finalize_group_and_refill(
        self,
        *,
        spawn_fn: Callable[[dict[str, Any]], Any] | None,
        now: float | None,
        requester_role: str,
    ) -> list[dict[str, Any]]:
        if self._active_group_id and not self._active_group_still_open():
            self._active_group_id = None
            self._active_group_attempts = []
        self._refresh_idle_reasons()
        self.save()
        return (
            self.dispatch_available(spawn_fn=spawn_fn, now=now, requester_role=requester_role)
            if spawn_fn is not None
            else []
        )

    def _apply_auto_escalation(
        self,
        target_batch_id: str,
        *,
        partial_info: dict[str, Any] | None,
        ev_outcome: str,
        lineage_id: str,
        now: float | None,
        requester_role: str,
    ) -> dict[str, Any]:
        explicit_request = bool(
            partial_info
            and (
                partial_info.get("uncertain_ids")
                or partial_info.get("escalate")
                or partial_info.get("escalate_to") is not None
                or partial_info.get("target_role") is not None
            )
        )
        failure_threshold_hit = (
            ev_outcome in {"failed", "timed_out"}
            and self.lineage_failure_counts.get(lineage_id, 0) >= self.escalation_failure_threshold
            and bool(self.role_assignments or self.approved_models)
        )
        if not explicit_request and not failure_threshold_hit:
            return {}
        reason = (
            str(partial_info.get("escalation_reason"))
            if partial_info and partial_info.get("escalation_reason")
            else ("visual_uncertainty" if (partial_info and partial_info.get("uncertain_ids")) else "repeated_failure")
        )
        esc_target_role = partial_info.get("target_role") if partial_info else None
        esc_target_assignment = partial_info.get("escalate_to") if partial_info else None
        # For partial retries with mixed rejected + uncertain slices, isolate only uncertain slice(s) when needed.
        uncertain_ids = list(partial_info.get("uncertain_ids") or []) if partial_info else []
        esc_slice_id: str | None = None
        if ev_outcome == "partial" and uncertain_ids:
            retry_items = [it for it in (self.batches[target_batch_id].get("items") or []) if isinstance(it, dict)]
            if len(retry_items) > len(uncertain_ids):
                esc_slice_id = uncertain_ids[0]
        esc_res = self.escalate_slice(
            target_batch_id,
            slice_id=esc_slice_id,
            reason=reason,
            target_role=esc_target_role,
            target_assignment=esc_target_assignment,
            now=now,
            requester_role=requester_role,
        )
        if esc_res.get("escalated"):
            return {"escalated": True, "escalation": esc_res}
        return {
            "escalated": False,
            "escalation_rejected": True,
            "escalation_rejection": esc_res,
            "escalation_disclosure": esc_res.get("disclosure"),
            "evidence_gap": esc_res.get("evidence_gap"),
        }

    def on_terminal_event(
        self,
        event_or_attempt_id: Any,
        *,
        outcome: str | None = None,
        result: dict[str, Any] | None = None,
        coverage: Any = None,
        usage: dict[str, Any] | None = None,
        event_id: str | int | None = None,
        now: float | None = None,
        spawn_fn: Callable[[dict[str, Any]], Any] | None = None,
        validate_fn: Callable[[dict[str, Any]], Any] | None = None,
        replayed: bool = False,
        requester_role: str = "parent",
    ) -> dict[str, Any]:
        """Validate return, record coverage, release slot, and immediately refill."""
        self._require_parent_writer(requester_role=requester_role)
        ev = _parse_event(
            event_or_attempt_id,
            outcome=outcome,
            result=result,
            coverage=coverage,
            event_id=event_id,
            replayed=replayed,
            usage=usage,
        )
        attempt_id = ev["attempt_id"]
        ev_outcome = str(ev["outcome"] or "")
        if not attempt_id or attempt_id not in self.attempts:
            return {"status": "ignored_unknown", "attempt_id": attempt_id, "released": False, "dispatched": []}

        dedup_key = f"{attempt_id}:{ev_outcome}:{ev['event_id'] or ''}"
        attempt = self.attempts[attempt_id]
        if ev["replayed"] or attempt.get("outcome") is not None or dedup_key in self.processed_event_keys:
            return {"status": "ignored_duplicate", "attempt_id": attempt_id, "released": False, "dispatched": []}

        if ev_outcome not in TERMINAL_OUTCOMES:
            raise ValueError(f"Unsupported terminal outcome: {ev_outcome!r}")

        batch_id = attempt["batch_id"]
        batch = self.batches[batch_id]
        partial_info: dict[str, Any] | None = None
        if validate_fn is not None and ev_outcome == "completed":
            val_res = validate_fn(ev)
            if isinstance(val_res, dict):
                partial_info = self._evaluate_partial_validation(batch, val_res)
                if partial_info["accepted_items"] and partial_info["retry_items"]:
                    ev_outcome = "partial"
                elif partial_info["ok"] and not partial_info["retry_items"]:
                    ev_outcome = "completed"
                else:
                    ev_outcome = "failed"
            elif not val_res:
                ev_outcome = "failed"

        attempt["outcome"] = ev_outcome
        attempt["status"] = "completed" if ev_outcome == "partial" else ev_outcome
        attempt["finished_at"] = now
        if attempt.get("started_at") is not None and now is not None:
            attempt["measured_elapsed"] = round(float(now) - float(attempt["started_at"]), 6)
        if ev.get("usage") is not None:
            attempt["usage"] = copy.deepcopy(ev["usage"])

        self.processed_event_keys.add(dedup_key)

        esc_meta: dict[str, Any] = {}
        lineage_id = str(batch.get("lineage_id") or batch_id)

        if ev_outcome == "partial" and partial_info is not None:
            if attempt.get("user_abandoned"):
                attempt["late_archived"] = True
                if batch.get("status") not in _DONE_BATCH_STATES:
                    batch["status"] = "exhausted"
                batch["active_attempt_id"] = None
                retry_bid = None
                accepted_ids: list[str] = []
                retry_ids: list[str] = []
            else:
                retry_bid, accepted_ids, retry_ids = self._schedule_slice_retry(
                    batch,
                    attempt_id,
                    partial_info=partial_info,
                    now=now,
                )
                esc_meta = self._apply_auto_escalation(
                    retry_bid,
                    partial_info=partial_info,
                    ev_outcome="partial",
                    lineage_id=lineage_id,
                    now=now,
                    requester_role=requester_role,
                )
                self.reconciliation_queue.append({
                    "attempt_id": attempt_id,
                    "batch_id": batch_id,
                    "status": "pending",
                    "accepted_slice_ids": accepted_ids,
                    "enqueued_at": now,
                })
            dispatched = self._finalize_group_and_refill(spawn_fn=spawn_fn, now=now, requester_role=requester_role)
            return {
                "status": "processed",
                "attempt_id": attempt_id,
                "batch_id": batch_id,
                "outcome": "partial",
                "partial": True,
                "accepted_slice_ids": accepted_ids,
                "rejected_slice_ids": partial_info["rejected_ids"],
                "missing_slice_ids": partial_info["missing_ids"],
                "uncertain_slice_ids": partial_info["uncertain_ids"],
                "retry_batch_id": retry_bid,
                "retry_slice_ids": retry_ids,
                "released": True,
                "reconciliation_enqueued": bool(accepted_ids),
                "dispatched": dispatched,
                "active_count": self.active_count,
                "idle_reasons": copy.deepcopy(self.idle_reasons),
                **esc_meta,
            }

        if ev_outcome == "completed":
            if attempt.get("user_abandoned"):
                attempt["late_archived"] = True
            else:
                batch["status"] = "accepted"
                cov_payload = ev["coverage"] if ev["coverage"] is not None else ev["result"]
                batch["coverage"] = cov_payload
                batch["measured_elapsed"] = attempt.get("measured_elapsed")
                if batch.get("lineage_id") is not None or lineage_id in self.accepted_slices:
                    accepted_cov = partial_info["accepted_coverage"] if partial_info else {}
                    for it in batch.get("items") or []:
                        if not isinstance(it, dict):
                            continue
                        sid = self._slice_item_id(it)
                        item_cov = self._lookup_accepted_coverage(accepted_cov, it, sid, default=cov_payload)
                        self._persist_accepted_slice(
                            lineage_id,
                            it,
                            batch_id=batch_id,
                            attempt_id=attempt_id,
                            coverage=item_cov,
                            now=now,
                        )
                self.reconciliation_queue.append({
                    "attempt_id": attempt_id,
                    "batch_id": batch_id,
                    "status": "pending",
                    "enqueued_at": now,
                })
        elif not attempt.get("user_abandoned"):
            batch["status"] = "retryable"
            if ev_outcome in {"failed", "timed_out"}:
                self.lineage_failure_counts[lineage_id] = self.lineage_failure_counts.get(lineage_id, 0) + 1
            esc_meta = self._apply_auto_escalation(
                batch_id,
                partial_info=partial_info,
                ev_outcome=ev_outcome,
                lineage_id=lineage_id,
                now=now,
                requester_role=requester_role,
            )
        batch["active_attempt_id"] = None
        dispatched = self._finalize_group_and_refill(spawn_fn=spawn_fn, now=now, requester_role=requester_role)
        return {
            "status": "processed",
            "attempt_id": attempt_id,
            "batch_id": batch_id,
            "outcome": ev_outcome,
            "released": True,
            "reconciliation_enqueued": ev_outcome == "completed",
            "dispatched": dispatched,
            "active_count": self.active_count,
            "idle_reasons": copy.deepcopy(self.idle_reasons),
            **esc_meta,
        }

    def on_terminal_events(
        self,
        events: list[Any],
        *,
        now: float | None = None,
        spawn_fn: Callable[[dict[str, Any]], Any] | None = None,
        validate_fn: Callable[[dict[str, Any]], bool] | None = None,
        requester_role: str = "parent",
    ) -> dict[str, Any]:
        """Process simultaneous terminal events once each, then refill all freed slots."""
        self._require_parent_writer(requester_role=requester_role)
        receipts: list[dict[str, Any]] = []
        released_count = 0
        for ev in events:
            rec = self.on_terminal_event(
                ev,
                now=now,
                spawn_fn=None,
                validate_fn=validate_fn,
                requester_role=requester_role,
            )
            receipts.append(rec)
            if rec.get("released"):
                released_count += 1
        dispatched = (
            self.dispatch_available(spawn_fn=spawn_fn, now=now, requester_role=requester_role)
            if spawn_fn is not None
            else []
        )
        return {
            "receipts": receipts,
            "released_count": released_count,
            "dispatched": dispatched,
            "active_count": self.active_count,
            "idle_reasons": copy.deepcopy(self.idle_reasons),
        }

    def mark_launched(
        self,
        attempt_id: str,
        *,
        host_task_id: str | None = None,
        now: float | None = None,
        requester_role: str = "parent",
    ) -> dict[str, Any]:
        """Transition a claimed attempt to active once host launch is confirmed."""
        self._require_parent_writer(requester_role=requester_role)
        if attempt_id not in self.attempts:
            raise KeyError(f"Unknown attempt_id: {attempt_id!r}")
        attempt = self.attempts[attempt_id]
        attempt["status"] = "active"
        if host_task_id is not None:
            attempt["host_task_id"] = host_task_id
        if now is not None:
            attempt["launched_at"] = now
        self.batches[attempt["batch_id"]]["status"] = "active"
        self.save()
        return copy.deepcopy(attempt)

    def reconcile_unlaunched_claim(
        self,
        attempt_id: str,
        *,
        host_known_attempt_ids: set[str] | frozenset[str],
        now: float | None = None,
        requester_role: str = "parent",
    ) -> dict[str, Any]:
        """Reconcile a claim interrupted by a crash between claim and host launch."""
        self._require_parent_writer(requester_role=requester_role)
        if attempt_id not in self.attempts:
            raise KeyError(f"Unknown attempt_id: {attempt_id!r}")
        attempt = self.attempts[attempt_id]
        batch = self.batches[attempt["batch_id"]]
        if attempt.get("status") != "claimed":
            return {"action": "noop", "attempt_id": attempt_id, "status": attempt.get("status")}
        if attempt_id in host_known_attempt_ids:
            attempt["status"] = "active"
            batch["status"] = "active"
            self.save()
            return {"action": "promoted_active", "attempt_id": attempt_id}
        attempt["status"] = "cancelled"
        attempt["outcome"] = "cancelled"
        attempt["finished_at"] = now
        attempt["reconcile_note"] = "crash_before_launch"
        batch["status"] = "pending"
        batch["active_attempt_id"] = None
        # Keep idempotency_key spent so it can never be reused.
        self.save()
        return {"action": "released_unlaunched", "attempt_id": attempt_id, "batch_id": batch["batch_id"]}

    def mark_timed_out_unconfirmed(
        self,
        attempt_id: str,
        *,
        quarantined_spans: list[Any] | None = None,
        now: float | None = None,
        requester_role: str = "parent",
    ) -> dict[str, Any]:
        """Quarantine an expired attempt while keeping its slot reservation intact."""
        self._require_parent_writer(requester_role=requester_role)
        if attempt_id not in self.attempts:
            raise KeyError(f"Unknown attempt_id: {attempt_id!r}")
        attempt = self.attempts[attempt_id]
        if attempt.get("outcome") is not None:
            raise QueueStateError(f"Attempt {attempt_id!r} already has terminal outcome {attempt['outcome']!r}")
        attempt["status"] = "timed_out_unconfirmed"
        attempt["outcome"] = None
        attempt["timed_out_at"] = now
        attempt["quarantined_spans"] = copy.deepcopy(quarantined_spans or [])
        batch = self.batches[attempt["batch_id"]]
        batch["status"] = "blocked"
        batch["quarantined_spans"] = copy.deepcopy(quarantined_spans or [])
        self._refresh_idle_reasons()
        self.save()
        return copy.deepcopy(attempt)

    def mark_unconfirmed_abandoned(
        self,
        attempt_id: str,
        *,
        gaps: list[Any] | None = None,
        now: float | None = None,
        requester_role: str = "parent",
    ) -> dict[str, Any]:
        """Mark a timed_out_unconfirmed attempt user-abandoned with gaps while holding its slot."""
        self._require_parent_writer(requester_role=requester_role)
        if attempt_id not in self.attempts:
            raise KeyError(f"Unknown attempt_id: {attempt_id!r}")
        attempt = self.attempts[attempt_id]
        if attempt.get("status") != "timed_out_unconfirmed":
            raise QueueStateError(
                f"Only timed_out_unconfirmed attempts can be abandoned (got {attempt.get('status')!r})"
            )
        attempt["user_abandoned"] = True
        attempt["abandoned_at"] = now
        recorded_gaps = copy.deepcopy(gaps if gaps is not None else (attempt.get("quarantined_spans") or []))
        batch = self.batches[attempt["batch_id"]]
        batch["status"] = "exhausted"
        batch["gaps"] = recorded_gaps
        batch["active_attempt_id"] = None
        self._refresh_idle_reasons()
        self.save()
        return copy.deepcopy(attempt)

    def release_unconfirmed_attempt(
        self,
        attempt_id: str,
        *,
        outcome: str = "timed_out",
        now: float | None = None,
        requester_role: str = "parent",
    ) -> dict[str, Any]:
        """Release a quarantined slot ONLY after confirmed host termination."""
        self._require_parent_writer(requester_role=requester_role)
        if attempt_id not in self.attempts:
            raise KeyError(f"Unknown attempt_id: {attempt_id!r}")
        if outcome not in TERMINAL_OUTCOMES:
            raise ValueError(f"Unsupported terminal outcome: {outcome!r}")
        attempt = self.attempts[attempt_id]
        attempt["status"] = outcome
        attempt["outcome"] = outcome
        attempt["finished_at"] = now
        batch = self.batches[attempt["batch_id"]]
        if not attempt.get("user_abandoned") and batch.get("status") == "blocked":
            batch["status"] = "retryable"
            batch["active_attempt_id"] = None
        self._refresh_idle_reasons()
        self.save()
        return copy.deepcopy(attempt)

    def is_complete(self) -> bool:
        for att in self.active_attempts():
            if att.get("status") == "timed_out_unconfirmed" and att.get("user_abandoned") is True:
                continue
            return False
        return all(
            self.batches[bid].get("status") in _DONE_BATCH_STATES
            for bid in self.batch_order
        )

    def _is_exam_dispatch(self, att: dict[str, Any]) -> bool:
        role = str(att.get("role") or "")
        if role in EXAM_ONLY_WORKER_ROLES:
            return True
        if role != "difficult_scan":
            return False
        batch = self.batches.get(str(att.get("batch_id") or "")) or {}
        items = batch.get("items") or []
        if items:
            source_roles = {str(it.get("role") or "").strip().casefold() for it in items if isinstance(it, dict)}
            non_empty = {r for r in source_roles if r}
            if non_empty:
                return not non_empty.isdisjoint(EXAM_SOURCE_ROLES)
        source_role = str(batch.get("source_role") or "").strip().casefold()
        if source_role:
            return source_role in EXAM_SOURCE_ROLES
        return self.has_exams is not False

    def report(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for b in self.batches.values():
            st = str(b.get("status"))
            counts[st] = counts.get(st, 0) + 1
        manual_required, manual_msg = self._manual_fallback_info()
        stop_reason, stop_detail = self._global_stop_blocker()
        pending_ids = self._waiting_batch_ids()
        launched_attempts = [
            att for att in self.attempts.values()
            if att.get("reconcile_note") != "crash_before_launch"
        ]
        roles_dispatched = sorted({str(att.get("role")) for att in launched_attempts if att.get("role")})
        exam_worker_dispatches = sum(
            1 for att in launched_attempts if self._is_exam_dispatch(att)
        )
        return {
            "run_id": self.run_id,
            "execution_mode": self._execution_mode(),
            "has_exams": self.has_exams,
            "effective_cap": self.effective_cap,
            "peak_concurrency": self.peak_concurrency,
            "total_batches": len(self.batches),
            "accepted_batches": counts.get("accepted", 0),
            "pending_batch_ids": pending_ids,
            "status_counts": counts,
            "active_count": self.active_count,
            "roles_dispatched": roles_dispatched,
            "exam_worker_dispatches": exam_worker_dispatches,
            "skipped_duplicates": copy.deepcopy(self.skipped_duplicates),
            "duplicate_count": len(self.skipped_duplicates),
            "cache_hits": self.cache_hits,
            "slice_retries": self.slice_retries,
            "approved_spending_tier": self.approved_spending_tier,
            "escalations": copy.deepcopy(self.escalations),
            "escalation_count": len(self.escalations),
            "rejected_escalations": copy.deepcopy(self.rejected_escalations),
            "rejected_escalation_count": len(self.rejected_escalations),
            "evidence_gaps": copy.deepcopy(self.evidence_gaps),
            "attempts": copy.deepcopy(launched_attempts),
            "pending_reconciliation": len([r for r in self.reconciliation_queue if r.get("status") == "pending"]),
            "idle_reasons": copy.deepcopy(self.idle_reasons),
            "stop_reason": stop_reason,
            "stop_detail": stop_detail,
            "manual_fallback_required": manual_required,
            "manual_fallback_message": manual_msg,
            "per_worker_refill_claimed": self.delivery_mode == "event_driven" and self.effective_cap > 0,
            "group_only_disclosed": self.group_only_disclosed,
            "group_only_disclosure": self.group_only_disclosure,
            "group_history": copy.deepcopy(self.group_history),
            "complete": self.is_complete(),
        }


_SCRIPT_EXTS: frozenset[str] = frozenset({
    ".py", ".sh", ".ps1", ".js", ".mjs", ".ts", ".bat", ".cmd",
})
_ORCH_NAME_RE = re.compile(
    r"(?:orchestrat|dispatch|batch_runner|run_batches|run_queue|run_exams|exam_runner|queue_helper|worker_pool|spawn_workers)",
    re.IGNORECASE,
)
_ORCH_CONTENT_RE = re.compile(
    r"(?:delegate_task|queue_manager|DispatchQueue|spawn_worker|\.exam-prep/queue|\.exam-prep/exams/batches)",
)
_SKIP_SCAN_DIRS: frozenset[str] = frozenset({".git", "__pycache__", "node_modules", ".venv", "venv"})


def _load_inventory_source_locators(root: Path) -> set[str]:
    inv_path = root / subject_state.STATE_DIR_NAME / "inventory.json"
    if not inv_path.is_file():
        return set()
    try:
        data = json.loads(inv_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return set()
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return set()
    return {subject_state.normalize_rel_posix(k) for k in files if isinstance(k, str)}


def check_run_integrity(
    batches: list[dict[str, Any]],
    *,
    root: str | Path | None = None,
    source_locators: set[str] | list[str] | tuple[str, ...] | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Reject undocumented over-limit batches and generated orchestration scripts."""
    violations: list[dict[str, Any]] = []

    for batch in batches:
        bid = str(batch.get("batch_id") or "unknown")
        role_norm = _normalize_worker_role_name(batch.get("role"))
        if role_norm in RETIRED_WORKER_ROLES:
            violations.append({
                "kind": "retired_worker_role",
                "batch_id": bid,
                "role": role_norm,
                "detail": f"Batch {bid!r} uses retired worker role {role_norm!r}",
            })
        units = float(batch.get("units", 0.0))
        items = batch.get("items") or []
        if items:
            file_count = len({_item_file_key(it) for it in items if isinstance(it, dict)})
        else:
            file_count = int(batch.get("file_count", len(batch.get("files") or [])))
        if units > MAX_BATCH_UNITS or file_count > MAX_BATCH_FILES:
            exc = batch.get("indivisible_exception")
            try:
                _validate_exception(exc, label=bid)
            except BatchLimitError as err:
                violations.append({
                    "kind": "over_limit_batch",
                    "batch_id": bid,
                    "units": units,
                    "file_count": file_count,
                    "detail": str(err),
                })

    if root is not None:
        canonical = subject_state.resolve_subject_root(root)
        allowed_sources = _load_inventory_source_locators(canonical)
        if source_locators is not None:
            for loc in source_locators:
                allowed_sources.add(subject_state.normalize_rel_posix(loc))

        # 1. Any script created inside .exam-prep/ is flagged as generated orchestration code.
        state_dir = canonical / subject_state.STATE_DIR_NAME
        if state_dir.is_dir():
            for dirpath, dirnames, filenames in os.walk(state_dir):
                dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_SCAN_DIRS)
                for name in sorted(filenames):
                    p = Path(dirpath) / name
                    if p.suffix.lower() in _SCRIPT_EXTS:
                        rel = p.relative_to(canonical).as_posix()
                        violations.append({
                            "kind": "generated_orchestration_script",
                            "path": rel,
                            "detail": "Script found inside internal .exam-prep/ state directory",
                        })

        # 2. Outside .exam-prep/, allow student-provided inventory code; flag unregistered orchestration scripts.
        if canonical.is_dir():
            for dirpath, dirnames, filenames in os.walk(canonical):
                dirnames[:] = sorted(
                    d for d in dirnames
                    if d not in _SKIP_SCAN_DIRS and d != subject_state.STATE_DIR_NAME
                )
                for name in sorted(filenames):
                    p = Path(dirpath) / name
                    if p.suffix.lower() not in _SCRIPT_EXTS:
                        continue
                    rel = p.relative_to(canonical).as_posix()
                    if rel in allowed_sources:
                        continue
                    flagged_reason = ""
                    if _ORCH_NAME_RE.search(name):
                        flagged_reason = f"Unregistered script matches orchestration naming: {name}"
                    else:
                        try:
                            text = p.read_text(encoding="utf-8", errors="ignore")
                        except OSError:
                            text = ""
                        if _ORCH_CONTENT_RE.search(text):
                            flagged_reason = f"Unregistered script references orchestration helpers: {rel}"
                    if flagged_reason:
                        violations.append({
                            "kind": "generated_orchestration_script",
                            "path": rel,
                            "detail": flagged_reason,
                        })

    result = {"ok": len(violations) == 0, "violations": violations}
    if raise_on_error and violations:
        summary = "; ".join(v["detail"] for v in violations)
        raise QueueStateError(f"Run-integrity check failed: {summary}")
    return result


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _load_json_file(path_str: str) -> Any:
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)

    p_est = sub.add_parser("estimate", help="Estimate workload units for item(s) in a JSON file.")
    p_est.add_argument("--input", required=True, help="JSON file containing an item dict or list of items.")
    p_est.add_argument("--json", action="store_true", dest="as_json")

    p_plan = sub.add_parser("plan", help="Plan bounded batches and persist .exam-prep/queue.json.")
    p_plan.add_argument("--root", default=None, help="Explicit subject root directory.")
    p_plan.add_argument("--input", default=None, help="JSON file containing a list of source items.")
    p_plan.add_argument("--prep-manifest", default=None, help="Optional doc_prep manifest JSON file to build deduplicated slice batches.")
    p_plan.add_argument("--groupings", default=None, help="Optional JSON file with explicit groupings.")
    p_plan.add_argument("--exceptions", default=None, help="Optional JSON file with indivisible exceptions.")
    p_plan.add_argument("--student-limit", type=int, default=MAX_GLOBAL_SLOTS)
    p_plan.add_argument("--host-capacity", type=int, default=MAX_GLOBAL_SLOTS)
    p_plan.add_argument("--resource-limit", type=int, default=None)
    p_plan.add_argument("--delivery-mode", choices=["event_driven", "group_only"], default="event_driven")
    p_plan.add_argument("--role-assignments", default=None, help="Optional JSON file mapping worker role to assignment.")
    p_plan.add_argument("--no-exams", action="store_true", help="Skip exam/correction sources and exam_reader batches (non-exam difficult_scan remains enabled).")
    p_plan.add_argument("--json", action="store_true", dest="as_json")

    p_status = sub.add_parser("status", help="Show persisted queue status.")
    p_status.add_argument("--root", default=None, help="Explicit subject root directory.")
    p_status.add_argument("--json", action="store_true", dest="as_json")

    p_chk = sub.add_parser("check-integrity", help="Check batch limits and orchestration script hygiene.")
    p_chk.add_argument("--root", default=None, help="Explicit subject root directory.")
    p_chk.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    try:
        if args.op == "estimate":
            raw = _load_json_file(args.input)
            seen: set[str] = set()
            if isinstance(raw, dict):
                payload = {"ok": True, "units": estimate_units(raw, seen_context_ids=seen)}
            elif isinstance(raw, list):
                per_item = [
                    {"id": it.get("id"), "units": estimate_units(it, seen_context_ids=seen)}
                    for it in raw
                ]
                payload = {
                    "ok": True,
                    "items": per_item,
                    "total_units": round(sum(float(x["units"]) for x in per_item), 6),
                }
            else:
                raise ValueError("Input JSON must be an object or list")
            _emit(payload, as_json=args.as_json)
            return 0

        root = subject_state.resolve_subject_root(args.root)
        if args.op == "plan":
            if bool(args.input) == bool(args.prep_manifest):
                raise ValueError("plan requires exactly one of --input or --prep-manifest")
            groupings = _load_json_file(args.groupings) if args.groupings else None
            exceptions = _load_json_file(args.exceptions) if args.exceptions else None
            role_assignments = _load_json_file(args.role_assignments) if args.role_assignments else None
            has_exams = False if args.no_exams else None
            skipped_duplicates: list[dict[str, Any]] = []
            skipped_non_dispatchable: list[dict[str, Any]] = []
            cache_hits: int | None = None
            if args.prep_manifest:
                prep_manifest = _load_json_file(args.prep_manifest)
                plan_res = build_queue_plan_from_prep(
                    prep_manifest,
                    groupings=groupings,
                    exceptions=exceptions,
                    has_exams=has_exams,
                )
                batches = plan_res["batches"]
                skipped_duplicates = plan_res["skipped_duplicates"]
                skipped_non_dispatchable = plan_res["skipped_non_dispatchable"]
                cache_hits = plan_res["cache_hits"]
            else:
                items = _load_json_file(args.input)
                if not isinstance(items, list):
                    raise ValueError("plan --input must be a JSON list of items")
                filtered_items, excluded_locators = _filter_items_for_exam_mode(
                    [it for it in items if isinstance(it, dict)],
                    has_exams=has_exams,
                )
                deduped_items, skipped_duplicates = _deduplicate_items_by_hash(
                    filtered_items,
                    excluded_locators=excluded_locators,
                )
                batches = _plan_filtered_batches(deduped_items, groupings=groupings, exceptions=exceptions)
            queue = DispatchQueue(
                root,
                batches=batches,
                student_limit=args.student_limit,
                host_capacity=args.host_capacity,
                resource_limit=args.resource_limit,
                delivery_mode=args.delivery_mode,
                role_assignments=role_assignments,
                skipped_duplicates=skipped_duplicates,
                cache_hits=cache_hits,
                has_exams=has_exams,
            )
            payload = {
                "ok": True,
                "root": root.as_posix(),
                "batch_count": len(batches),
                "total_units": round(sum(float(b["units"]) for b in batches), 6),
                "effective_cap": queue.effective_cap,
                "execution_mode": queue.report()["execution_mode"],
                "duplicate_count": len(skipped_duplicates),
                "cache_hits": cache_hits,
                "skipped_duplicates": skipped_duplicates,
                "skipped_non_dispatchable": skipped_non_dispatchable,
                "batches": batches,
            }
            _emit(payload, as_json=args.as_json)
            return 0

        if args.op == "status":
            queue = DispatchQueue.load(root)
            _emit({"ok": True, "root": root.as_posix(), **queue.report()}, as_json=args.as_json)
            return 0

        if args.op == "check-integrity":
            queue = DispatchQueue.load(root)
            res = check_run_integrity(list(queue.batches.values()), root=root)
            _emit({"root": root.as_posix(), **res}, as_json=args.as_json)
            return 0 if res["ok"] else 2
    except (
        subject_state.UnsafeRootError,
        subject_state.WriterOwnershipError,
        BatchLimitError,
        QueueStateError,
        FileNotFoundError,
        ValueError,
    ) as exc:
        _emit({"ok": False, "error": str(exc)}, as_json=args.as_json)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
