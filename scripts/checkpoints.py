"""Parent-sole-writer durable checkpoints, retry budgets, and recovery (D05)."""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

try:
    from scripts import queue_manager, subject_state, timer
except ImportError:
    import queue_manager
    import subject_state
    import timer

CHECKPOINT_SCHEMA_VERSION = "1.2.0"
CHECKPOINTS_FILENAME = "checkpoints.json"
ATTEMPTS_ROOT_REL = Path(subject_state.STATE_DIR_NAME) / "exams" / "batches"
DEFAULT_MAX_RETRIES = 2

VALID_DISPOSITIONS: frozenset[str] = frozenset({
    "extracted",
    "covered",
    "unreadable",
    "excluded",
    "duplicate",
    "gap",
})
NON_QUESTION_DISPOSITIONS: frozenset[str] = frozenset({
    "unreadable",
    "excluded",
    "duplicate",
    "gap",
})
NON_RETRYABLE_REASONS: frozenset[str] = frozenset({
    "missing_key",
    "unsupported_input",
    "denied_access",
    "missing_grant",
    "quota_exhausted",
    "spending_ceiling",
    "runtime_ceiling",
})


class ChunkValidationError(ValueError):
    """Raised when a checkpoint chunk fails structural or coverage validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


class CloseAttemptError(RuntimeError):
    """Raised when attempting to close an attempt as successful without valid coverage."""


class RetryBudgetError(RuntimeError):
    """Raised when a lineage retry reservation violates budget or safety rules."""


def require_parent_writer(owner_role: str, target: str = "shared checkpoint state") -> None:
    """Enforce that only the parent agent mutates shared queue, ledger, or timer state."""
    if owner_role != "parent":
        raise subject_state.WriterOwnershipError(
            f"Only owner_role='parent' may mutate {target} (got {owner_role!r})"
        )


def _validate_safe_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or not all(c.isalnum() or c in "_-" for c in value):
        raise ValueError(f"Invalid {label}: {value!r}")
    return value


def ledger_path(root: str | Path) -> Path:
    canonical = subject_state.resolve_subject_root(root)
    return canonical / subject_state.STATE_DIR_NAME / CHECKPOINTS_FILENAME


def attempt_dir(root: str | Path, attempt_id: str) -> Path:
    canonical = subject_state.resolve_subject_root(root)
    safe_attempt = _validate_safe_id(attempt_id, "attempt_id")
    return canonical / ATTEMPTS_ROOT_REL / safe_attempt


def chunk_dir(root: str | Path, attempt_id: str) -> Path:
    return attempt_dir(root, attempt_id) / "chunks"


def late_archive_dir(root: str | Path, attempt_id: str) -> Path:
    return attempt_dir(root, attempt_id) / "late-archive"


def _empty_ledger() -> dict[str, Any]:
    return {
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "owner_role": "parent",
        "attempts": {},
        "lineage_budgets": {},
        "disclosures": [],
    }


def load_ledger(root: str | Path) -> dict[str, Any]:
    path = ledger_path(root)
    if not path.is_file():
        return _empty_ledger()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Checkpoint ledger must be a JSON object: {path.as_posix()}")
    data.setdefault("schema_version", CHECKPOINT_SCHEMA_VERSION)
    data.setdefault("owner_role", "parent")
    data.setdefault("attempts", {})
    data.setdefault("lineage_budgets", {})
    data.setdefault("disclosures", [])
    return data


def save_ledger(root: str | Path, data: dict[str, Any], *, owner_role: str = "parent") -> Path:
    require_parent_writer(owner_role, "checkpoints.json")
    canonical = subject_state.resolve_subject_root(root)
    subject_state.ensure_state_dir(canonical)
    payload = copy.deepcopy(data)
    payload["schema_version"] = CHECKPOINT_SCHEMA_VERSION
    payload["owner_role"] = "parent"
    return subject_state.atomic_write_json(canonical / subject_state.STATE_DIR_NAME / CHECKPOINTS_FILENAME, payload)


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _write_immutable_chunk(target_dir: Path, attempt_id: str, chunk: dict[str, Any]) -> Path:
    if not isinstance(chunk, dict):
        raise ValueError("chunk must be a dict")
    cid = _validate_safe_id(chunk.get("chunk_id"), "chunk_id")
    if chunk.get("attempt_id") is not None and str(chunk.get("attempt_id")) != attempt_id:
        raise ValueError(
            f"chunk attempt_id {chunk.get('attempt_id')!r} does not match destination attempt {attempt_id!r}"
        )
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{cid}.json"
    serialized = _canonical_json(chunk)
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if existing == serialized:
            return path
        raise FileExistsError(
            f"Immutable chunk already exists with different content: {path.as_posix()}"
        )
    return subject_state.atomic_write_text(path, serialized)


def write_worker_chunk(
    root: str | Path,
    attempt_id: str,
    chunk: dict[str, Any],
    *,
    owner_role: str = "worker",
) -> Path:
    """Write an immutable versioned chunk strictly inside this worker's attempt area.

    Never touches shared queue, ledger, timer, or manifest state.
    """
    if owner_role not in {"worker", "parent"}:
        raise subject_state.WriterOwnershipError(f"Unsupported writer role: {owner_role!r}")
    safe_attempt = _validate_safe_id(attempt_id, "attempt_id")
    return _write_immutable_chunk(chunk_dir(root, safe_attempt), safe_attempt, chunk)


def persist_returned_chunk(
    root: str | Path,
    attempt_id: str,
    chunk: dict[str, Any],
    *,
    owner_role: str = "parent",
) -> Path:
    """Parent-only helper to persist a worker-returned chunk when storage is not shared."""
    require_parent_writer(owner_role, "persisted worker chunk")
    safe_attempt = _validate_safe_id(attempt_id, "attempt_id")
    return _write_immutable_chunk(chunk_dir(root, safe_attempt), safe_attempt, chunk)


def _normalize_span_entry(raw: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return canonical span key '<source>#p<lo>-<hi>' (or '<source>#<locator>') and error."""
    source = raw.get("source") or raw.get("source_id") or raw.get("locator")
    if not isinstance(source, str) or not source.strip():
        return (None, "span missing non-empty source")
    source_key = source.strip()
    pages = raw.get("pages")
    if pages is not None:
        if (
            not isinstance(pages, list)
            or len(pages) != 2
            or any(isinstance(v, bool) or not isinstance(v, int) for v in pages)
        ):
            return (None, f"invalid pages range for {source_key}: {pages!r}")
        lo, hi = pages
        if lo < 1 or hi < lo:
            return (None, f"invalid pages bounds for {source_key}: {pages!r}")
        return (f"{source_key}#p{lo}-{hi}", None)
    span_id = raw.get("span")
    if isinstance(span_id, str) and span_id.strip():
        return (f"{source_key}#{span_id.strip()}", None)
    return (None, f"span for {source_key} must specify pages [lo, hi] or span locator")


def _expand_assigned_keys(assigned_spans: list[dict[str, Any]] | None) -> tuple[set[str], dict[str, set[int]]]:
    """Build exact keys and per-source assigned page sets for overlap/bounds checking."""
    exact: set[str] = set()
    page_sets: dict[str, set[int]] = {}
    for entry in assigned_spans or []:
        if not isinstance(entry, dict):
            continue
        key, err = _normalize_span_entry(entry)
        if err or key is None:
            continue
        exact.add(key)
        pages = entry.get("pages")
        src = (entry.get("source") or entry.get("source_id") or entry.get("locator") or "").strip()
        if isinstance(pages, list) and len(pages) == 2 and src:
            page_sets.setdefault(src, set()).update(range(pages[0], pages[1] + 1))
    return (exact, page_sets)


def _span_within_assigned(
    span: dict[str, Any],
    exact_keys: set[str],
    page_sets: dict[str, set[int]],
) -> bool:
    key, err = _normalize_span_entry(span)
    if err or key is None:
        return False
    if key in exact_keys:
        return True
    src = (span.get("source") or span.get("source_id") or span.get("locator") or "").strip()
    pages = span.get("pages")
    if src in page_sets and isinstance(pages, list) and len(pages) == 2:
        needed = set(range(pages[0], pages[1] + 1))
        return needed.issubset(page_sets[src])
    return False


def _unit_keys_for_span(span: dict[str, Any]) -> list[str]:
    """Expand a page-range span into unit page keys when paginated, else exact key."""
    src = (span.get("source") or span.get("source_id") or span.get("locator") or "").strip()
    pages = span.get("pages")
    if src and isinstance(pages, list) and len(pages) == 2:
        lo, hi = pages
        return [f"{src}#p{p}" for p in range(lo, hi + 1)]
    key, _ = _normalize_span_entry(span)
    return [key] if key else []


def is_heartbeat_or_empty(chunk: Any) -> bool:
    """Return True if payload is empty or a heartbeat-only message."""
    if not isinstance(chunk, dict) or not chunk:
        return True
    if chunk.get("heartbeat_only") is True:
        return True
    kind = str(chunk.get("kind") or chunk.get("type") or "").strip().casefold()
    if kind in {"heartbeat", "ping", "keepalive", "status"}:
        return True
    return False


def validate_chunk(
    chunk: Any,
    *,
    expected_attempt_id: str,
    expected_role: str | None = None,
    expected_batch_id: str | None = None,
    expected_source_versions: dict[str, str] | None = None,
    assigned_spans: list[dict[str, Any]] | None = None,
) -> tuple[bool, list[str]]:
    """Validate chunk identity, source versions, spans, schema, and coverage per D05."""
    errors: list[str] = []
    if is_heartbeat_or_empty(chunk):
        return (False, ["empty or heartbeat-only chunk does not count as durable progress"])

    schema_ver = chunk.get("schema_version")
    if not isinstance(schema_ver, str) or not schema_ver.strip():
        errors.append("missing schema_version")

    cid = chunk.get("chunk_id")
    if not isinstance(cid, str) or not cid.strip() or not all(c.isalnum() or c in "_-" for c in cid):
        errors.append(f"invalid chunk_id: {cid!r}")

    aid = chunk.get("attempt_id")
    if aid != expected_attempt_id:
        errors.append(f"attempt_id mismatch: got {aid!r}, expected {expected_attempt_id!r}")

    bid = chunk.get("batch_id")
    if expected_batch_id is not None and bid != expected_batch_id:
        errors.append(f"batch_id mismatch: got {bid!r}, expected {expected_batch_id!r}")
    elif not isinstance(bid, str) or not bid.strip():
        errors.append("missing batch_id")

    version = chunk.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        errors.append(f"version must be a positive integer (got {version!r})")

    src_versions = chunk.get("source_versions")
    if not isinstance(src_versions, dict) or not src_versions:
        errors.append("missing or empty source_versions")
    elif expected_source_versions is not None:
        for src, ver in src_versions.items():
            if src not in expected_source_versions:
                errors.append(f"unexpected source in source_versions: {src!r}")
            elif str(ver) != str(expected_source_versions[src]):
                errors.append(
                    f"source_version mismatch for {src!r}: got {ver!r}, expected {expected_source_versions[src]!r}"
                )

    spans = chunk.get("spans")
    exact_assigned, assigned_page_sets = _expand_assigned_keys(assigned_spans)
    seen_span_units: set[str] = set()
    dispositions: list[str] = []
    if not isinstance(spans, list) or not spans:
        errors.append("spans must be a non-empty list")
    else:
        for idx, sp in enumerate(spans):
            if not isinstance(sp, dict):
                errors.append(f"spans[{idx}] must be an object")
                continue
            key, sp_err = _normalize_span_entry(sp)
            if sp_err or key is None:
                errors.append(f"spans[{idx}]: {sp_err}")
                continue
            if isinstance(src_versions, dict):
                sp_src = (sp.get("source") or sp.get("source_id") or sp.get("locator") or "").strip()
                if sp_src and sp_src not in src_versions:
                    errors.append(f"spans[{idx}]: source {sp_src!r} missing from source_versions")
            if assigned_spans is not None and not _span_within_assigned(sp, exact_assigned, assigned_page_sets):
                errors.append(f"spans[{idx}]: span {key!r} is outside assigned_spans")
            disp = str(sp.get("disposition") or "").strip().casefold()
            if disp not in VALID_DISPOSITIONS:
                errors.append(f"spans[{idx}]: invalid disposition {disp!r}")
            else:
                dispositions.append(disp)
            for ukey in _unit_keys_for_span(sp):
                if ukey in seen_span_units:
                    errors.append(f"spans[{idx}]: duplicate span coverage {ukey!r}")
                seen_span_units.add(ukey)

    if expected_role and chunk.get("role", expected_role) != expected_role:
        errors.append("chunk role differs from registered attempt")
    fields = {
        "questions": (("id", "question_id", "canonical_id", "local_id"), ("prompt", "text")),
        "topics": (("topic_id",), ("title",)),
        "exercises": (("exercise_id", "td_id"), ("title", "exercise", "prompt")),
        "tps": (("tp_id",), ("title", "exercise", "prompt")),
    }
    fields["records"] = fields["questions"]
    allowed = {
        "course_reader": {"topics"},
        "td_tp_reader": {"exercises", "tps"},
        "exam_reader": {"questions", "records"},
        "difficult_scan": {"questions", "records", "topics", "exercises", "tps"},
    }
    counts = dict.fromkeys(fields, 0)
    for field, groups in fields.items():
        items = chunk.get(field, [])
        if not isinstance(items, list):
            errors.append(f"{field} must be a list")
            continue
        counts[field] = len(items)
        if items and expected_role and field not in allowed.get(expected_role, ()):
            errors.append(f"{field} incompatible with {expected_role}")
        for index, item in enumerate(items):
            if not isinstance(item, dict) or not all(
                any(isinstance(item.get(key), str) and item[key].strip() for key in group)
                for group in groups
            ):
                errors.append(f"{field}[{index}] missing extraction identity or content")

    question_count = counts["questions"] + counts["records"]
    extracted_count = sum(counts.values())

    # A chunk with zero extracted items (questions/records/topics/exercises/tps) is valid ONLY
    # when every span carries an explicit non-question disposition (unreadable, excluded, duplicate, gap).
    if extracted_count == 0:
        if not dispositions or not all(d in NON_QUESTION_DISPOSITIONS for d in dispositions):
            errors.append(
                "chunk with zero questions/records requires explicit non-question dispositions "
                "(unreadable, excluded, duplicate, or gap) on all spans"
            )

    coverage = chunk.get("coverage")
    if not isinstance(coverage, dict):
        errors.append("missing coverage object")
    else:
        if isinstance(spans, list) and "span_count" in coverage and coverage["span_count"] != len(spans):
            errors.append(
                f"coverage.span_count ({coverage['span_count']!r}) != len(spans) ({len(spans)})"
            )
        if "question_count" in coverage and coverage["question_count"] != question_count:
            errors.append(
                f"coverage.question_count ({coverage['question_count']!r}) != len(questions) ({question_count})"
            )
        for cov_key, field in (("topic_count", "topics"), ("exercise_count", "exercises"), ("tp_count", "tps")):
            if cov_key in coverage:
                actual_len = counts[field]
                if coverage[cov_key] != actual_len:
                    errors.append(
                        f"coverage.{cov_key} ({coverage[cov_key]!r}) != len({field}) ({actual_len})"
                    )

    return (len(errors) == 0, errors)


def register_attempt(
    root: str | Path,
    *,
    attempt_id: str,
    batch_id: str,
    lineage_id: str | None = None,
    role: str | None = None,
    has_exams: bool | None = None,
    assigned_spans: list[dict[str, Any]] | None = None,
    expected_source_versions: dict[str, str] | None = None,
    is_nonempty_reader: bool = True,
    max_retries: int = DEFAULT_MAX_RETRIES,
    now: float | None = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Register an attempt and initialize its lineage retry budget in checkpoints.json."""
    require_parent_writer(owner_role, "checkpoints.json")
    safe_attempt = _validate_safe_id(attempt_id, "attempt_id")
    norm_role: str | None = None
    if role is not None and str(role).strip():
        try:
            norm_role = queue_manager._validate_worker_role(str(role), has_exams=has_exams, label=safe_attempt)
        except queue_manager.QueueStateError as exc:
            raise ValueError(str(exc)) from exc
    eff_lineage = lineage_id or batch_id
    data = load_ledger(root)
    if eff_lineage not in data["lineage_budgets"]:
        data["lineage_budgets"][eff_lineage] = {
            "max_retries": int(max_retries),
            "used": 0,
            "remaining": int(max_retries),
            "reservations": [],
        }
    record: dict[str, Any] = {
        "attempt_id": safe_attempt,
        "batch_id": batch_id,
        "lineage_id": eff_lineage,
        "role": norm_role,
        "assigned_spans": copy.deepcopy(assigned_spans or []),
        "expected_source_versions": dict(expected_source_versions or {}),
        "is_nonempty_reader": bool(is_nonempty_reader),
        "accepted_chunks": {},
        "rejected_chunks": [],
        "span_dispositions": {},
        "covered_spans": [],
        "status": "active",
        "outcome": None,
        "quarantined": False,
        "quarantined_spans": [],
        "user_abandoned": False,
        "late_accepted": False,
        "late_returns": [],
        "gaps": [],
        "excluded_spans": [],
        "created_at": now,
        "closed_at": None,
    }
    data["attempts"][safe_attempt] = record
    save_ledger(root, data, owner_role=owner_role)
    return copy.deepcopy(record)


def _contiguous_page_runs(pages: list[int]) -> list[tuple[int, int]]:
    """Collapse sorted unique page integers into contiguous [lo, hi] runs."""
    if not pages:
        return []
    runs: list[tuple[int, int]] = []
    start = prev = pages[0]
    for p in pages[1:]:
        if p == prev + 1:
            prev = p
        else:
            runs.append((start, prev))
            start = prev = p
    runs.append((start, prev))
    return runs


def _compute_uncovered_spans(
    assigned_spans: list[dict[str, Any]],
    span_dispositions: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return uncovered span slices lacking an explicit disposition, prorating units."""
    uncovered: list[dict[str, Any]] = []
    for sp in assigned_spans:
        units = _unit_keys_for_span(sp)
        if not units:
            continue
        missing = [u for u in units if u not in span_dispositions]
        if not missing:
            continue
        src = (sp.get("source") or sp.get("source_id") or sp.get("locator") or "").strip()
        pages = sp.get("pages")
        if (
            src
            and isinstance(pages, list)
            and len(pages) == 2
            and len(missing) < len(units)
        ):
            lo, hi = int(pages[0]), int(pages[1])
            total_pages = hi - lo + 1
            missing_set = set(missing)
            missing_pages = [p for p in range(lo, hi + 1) if f"{src}#p{p}" in missing_set]
            orig_units = float(sp.get("units", 0.0)) if sp.get("units") is not None else None
            for sub_lo, sub_hi in _contiguous_page_runs(missing_pages):
                sub = copy.deepcopy(sp)
                sub["pages"] = [sub_lo, sub_hi]
                if orig_units is not None:
                    sub["units"] = round(orig_units * (sub_hi - sub_lo + 1) / total_pages, 6)
                sub["missing_units"] = [f"{src}#p{p}" for p in range(sub_lo, sub_hi + 1)]
                uncovered.append(sub)
        else:
            uncovered.append({**copy.deepcopy(sp), "missing_units": missing})
    return uncovered


def _load_timer_if_exists(root: str | Path, attempt_id: str) -> dict[str, Any] | None:
    try:
        return timer.load_timer(root, attempt_id)
    except FileNotFoundError:
        return None


def _safe_timer_status(root: str | Path, attempt_id: str, now: float) -> dict[str, Any] | None:
    d = _load_timer_if_exists(root, attempt_id)
    if d is None:
        return None
    return timer.status(d, now)


def reconcile_attempt_chunks(
    root: str | Path,
    attempt_id: str,
    *,
    now: float,
    expected_batch_id: str | None = None,
    expected_source_versions: dict[str, str] | None = None,
    assigned_spans: list[dict[str, Any]] | None = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Reconcile immutable chunks under an attempt directory exactly once.

    Ignores empty, malformed, duplicate, stale, and heartbeat-only writes without
    advancing idle expiry. Commits accepted checkpoints and idle timer together.
    """
    require_parent_writer(owner_role, "checkpoints.json")
    safe_attempt = _validate_safe_id(attempt_id, "attempt_id")
    data = load_ledger(root)
    att = data["attempts"].get(safe_attempt)
    if att is None:
        att = {
            "attempt_id": safe_attempt,
            "batch_id": expected_batch_id or safe_attempt,
            "lineage_id": expected_batch_id or safe_attempt,
            "assigned_spans": copy.deepcopy(assigned_spans or []),
            "expected_source_versions": dict(expected_source_versions or {}),
            "is_nonempty_reader": True,
            "accepted_chunks": {},
            "rejected_chunks": [],
            "span_dispositions": {},
            "covered_spans": [],
            "status": "active",
            "outcome": None,
            "quarantined": False,
            "quarantined_spans": [],
            "user_abandoned": False,
            "late_accepted": False,
            "late_returns": [],
            "gaps": [],
            "excluded_spans": [],
            "created_at": now,
            "closed_at": None,
        }
        data["attempts"][safe_attempt] = att

    eff_batch_id = expected_batch_id if expected_batch_id is not None else att.get("batch_id")
    eff_versions = (
        expected_source_versions
        if expected_source_versions is not None
        else (att.get("expected_source_versions") or None)
    )
    eff_assigned = assigned_spans if assigned_spans is not None else (att.get("assigned_spans") or None)
    if assigned_spans is not None:
        att["assigned_spans"] = copy.deepcopy(assigned_spans)
    if expected_source_versions is not None:
        att["expected_source_versions"] = dict(expected_source_versions)

    # Reject stale writes from confirmed cancelled/exhausted/timed_out attempts.
    if att.get("status") in {"cancelled", "exhausted", "timed_out"}:
        t_stat = _safe_timer_status(root, safe_attempt, now)
        return {
            "attempt_id": safe_attempt,
            "newly_accepted": [],
            "already_accepted": sorted(att["accepted_chunks"].keys()),
            "rejected": [{"file": "*", "errors": [f"stale write rejected: attempt status is {att['status']}"]}],
            "accepted_count": len(att["accepted_chunks"]),
            "covered_spans": sorted(att["span_dispositions"].keys()),
            "uncovered_spans": _compute_uncovered_spans(eff_assigned or [], att["span_dispositions"]),
            "idle_advanced": False,
            "new_next_epoch": t_stat["next_epoch"] if t_stat else None,
            "hard_epoch": t_stat["hard_epoch"] if t_stat else None,
        }

    cdir = chunk_dir(root, safe_attempt)
    newly_accepted: list[str] = []
    already_accepted: list[str] = []
    rejected: list[dict[str, Any]] = []

    if cdir.is_dir():
        for p in sorted(cdir.iterdir(), key=lambda item: item.name):
            if not p.is_file() or p.suffix != ".json" or p.name.endswith(".tmp"):
                continue
            try:
                raw_text = p.read_text(encoding="utf-8")
                if not raw_text.strip():
                    rejected.append({"file": p.name, "errors": ["empty chunk file"]})
                    continue
                payload = json.loads(raw_text)
            except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                rejected.append({"file": p.name, "errors": [f"malformed JSON: {exc}"]})
                continue

            cid = payload.get("chunk_id") if isinstance(payload, dict) else None
            if isinstance(cid, str) and cid in att["accepted_chunks"]:
                already_accepted.append(cid)
                continue

            ok, errs = validate_chunk(
                payload,
                expected_attempt_id=safe_attempt,
                expected_role=att.get("role"),
                expected_batch_id=eff_batch_id,
                expected_source_versions=eff_versions,
                assigned_spans=eff_assigned,
            )
            if not ok:
                rejected.append({"file": p.name, "chunk_id": cid, "errors": errs})
                continue

            cid_str = str(payload["chunk_id"])
            span_entries = payload["spans"]
            for sp in span_entries:
                disp = str(sp["disposition"]).strip().casefold()
                reason = str(sp.get("reason") or "")
                for ukey in _unit_keys_for_span(sp):
                    att["span_dispositions"][ukey] = {
                        "disposition": disp,
                        "reason": reason,
                        "chunk_id": cid_str,
                        "source": sp.get("source") or sp.get("source_id") or sp.get("locator"),
                        "pages": copy.deepcopy(sp.get("pages")),
                    }

            att["accepted_chunks"][cid_str] = {
                "chunk_id": cid_str,
                "version": payload["version"],
                "file": p.name,
                "span_count": len(span_entries),
                "question_count": len(payload.get("questions") or payload.get("records") or []),
                "topic_count": len(payload.get("topics") or []),
                "exercise_count": len(payload.get("exercises") or []),
                "tp_count": len(payload.get("tps") or []),
                "accepted_at": now,
                "source_versions": dict(payload["source_versions"]),
            }
            newly_accepted.append(cid_str)

    att["covered_spans"] = sorted(att["span_dispositions"].keys())
    att["rejected_chunks"] = rejected
    save_ledger(root, data, owner_role=owner_role)

    idle_advanced = False
    t_stat = _safe_timer_status(root, safe_attempt, now)
    if newly_accepted and t_stat is not None and t_stat["action"] not in {"done", "stop", "cancelled", "timed_out", "timed_out_unconfirmed"}:
        # Advance idle expiry strictly for the newly accepted durable chunk(s).
        last_chunk = newly_accepted[-1]
        t_rec = _load_timer_if_exists(root, safe_attempt)
        if t_rec is not None and float(now) >= float(t_rec["progress"]):
            prog = timer.record_progress(
                root,
                safe_attempt,
                completed=len(att["accepted_chunks"]),
                chunk_id=last_chunk,
                now=now,
                owner_role=owner_role,
            )
            idle_advanced = bool(prog.get("idle_advanced"))
            t_stat = prog

    uncovered = _compute_uncovered_spans(eff_assigned or [], att["span_dispositions"])
    return {
        "attempt_id": safe_attempt,
        "newly_accepted": newly_accepted,
        "already_accepted": already_accepted,
        "rejected": rejected,
        "accepted_count": len(att["accepted_chunks"]),
        "covered_spans": sorted(att["span_dispositions"].keys()),
        "uncovered_spans": uncovered,
        "idle_advanced": idle_advanced,
        "new_next_epoch": t_stat["next_epoch"] if t_stat else None,
        "hard_epoch": t_stat["hard_epoch"] if t_stat else None,
    }


_EXTRACTION_ID_KEYS: dict[str, tuple[str, ...]] = {
    "questions": ("id", "question_id", "canonical_id", "local_id"),
    "records": ("id", "question_id", "canonical_id", "local_id"),
    "topics": ("topic_id",),
    "exercises": ("exercise_id", "td_id"),
    "tps": ("tp_id",),
}
_EXTRACTION_DEDUP_POOLS: dict[str, str] = {
    "questions": "questions",
    "records": "questions",
    "topics": "topics",
    "exercises": "exercises",
    "tps": "tps",
}
_EXTRACTED_DISPOSITIONS: frozenset[str] = frozenset({"extracted", "covered"})


def reconcile_lineage_slices(root: str | Path, lineage_id: str) -> dict[str, Any]:
    """Merge accepted chunks across all attempts in a lineage without duplicating evidence or dropping pages."""
    data = load_ledger(root)
    attempts = [
        att
        for att in (data.get("attempts") or {}).values()
        if isinstance(att, dict) and str(att.get("lineage_id") or "") == str(lineage_id)
    ]
    if not attempts:
        return {
            "lineage_id": lineage_id,
            "attempt_ids": [],
            "covered_units": [],
            "deduplicated_units": [],
            "span_dispositions": {},
            "missing_spans": [],
            "errors": [f"Unknown lineage_id: {lineage_id!r}"],
            "complete": False,
            **{k: [] for k in _EXTRACTION_ID_KEYS},
        }
    attempts.sort(key=lambda a: (float(a.get("created_at")) if a.get("created_at") is not None else 0.0, str(a.get("attempt_id") or "")))

    root_assigned: list[dict[str, Any]] = copy.deepcopy(attempts[0].get("assigned_spans") or [])
    span_dispositions: dict[str, dict[str, Any]] = {}
    deduplicated_units: set[str] = set()
    extracted: dict[str, list[dict[str, Any]]] = {k: [] for k in _EXTRACTION_ID_KEYS}
    seen_item_ids: dict[str, set[str]] = {pool: set() for pool in set(_EXTRACTION_DEDUP_POOLS.values())}
    attempt_ids: list[str] = []
    errors: list[str] = []

    for att in attempts:
        aid = str(att.get("attempt_id") or "")
        accepted_map = att.get("accepted_chunks") or {}
        if not accepted_map:
            continue
        attempt_ids.append(aid)
        cdir = chunk_dir(root, aid)
        ordered_chunks = sorted(
            accepted_map.items(),
            key=lambda kv: (float(kv[1].get("accepted_at")) if kv[1].get("accepted_at") is not None else 0.0, str(kv[0])),
        )
        for cid, meta in ordered_chunks:
            fpath = cdir / str(meta.get("file") or f"{cid}.json")
            if not fpath.is_file():
                errors.append(f"Missing accepted chunk file for {aid}/{cid}: {fpath.name}")
                continue
            try:
                payload = json.loads(fpath.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                errors.append(f"Unreadable accepted chunk file for {aid}/{cid}: {exc}")
                continue
            if not isinstance(payload, dict):
                errors.append(f"Invalid accepted chunk payload for {aid}/{cid}: expected object")
                continue
            for sp in payload.get("spans") or []:
                if not isinstance(sp, dict):
                    continue
                disp = str(sp.get("disposition") or "").strip().casefold()
                reason = str(sp.get("reason") or "")
                for ukey in _unit_keys_for_span(sp):
                    existing = span_dispositions.get(ukey)
                    if existing is not None:
                        deduplicated_units.add(ukey)
                        if (
                            existing["disposition"] not in _EXTRACTED_DISPOSITIONS
                            and disp in _EXTRACTED_DISPOSITIONS
                        ):
                            span_dispositions[ukey] = {
                                "disposition": disp,
                                "reason": reason,
                                "attempt_id": aid,
                                "chunk_id": str(cid),
                                "source": sp.get("source") or sp.get("source_id") or sp.get("locator"),
                                "pages": copy.deepcopy(sp.get("pages")),
                            }
                        continue
                    span_dispositions[ukey] = {
                        "disposition": disp,
                        "reason": reason,
                        "attempt_id": aid,
                        "chunk_id": str(cid),
                        "source": sp.get("source") or sp.get("source_id") or sp.get("locator"),
                        "pages": copy.deepcopy(sp.get("pages")),
                    }
            for field, id_keys in _EXTRACTION_ID_KEYS.items():
                pool = _EXTRACTION_DEDUP_POOLS[field]
                for item in payload.get(field) or []:
                    if not isinstance(item, dict):
                        continue
                    item_id: str | None = None
                    for key in id_keys:
                        raw = item.get(key)
                        if isinstance(raw, str) and raw.strip():
                            item_id = raw.strip()
                            break
                    if item_id is not None:
                        if item_id in seen_item_ids[pool]:
                            continue
                        seen_item_ids[pool].add(item_id)
                    extracted[field].append(copy.deepcopy(item))

    missing_spans = _compute_uncovered_spans(root_assigned, span_dispositions)
    complete = bool(root_assigned) and len(missing_spans) == 0 and len(errors) == 0
    return {
        "lineage_id": lineage_id,
        "attempt_ids": attempt_ids,
        "covered_units": sorted(span_dispositions.keys()),
        "deduplicated_units": sorted(deduplicated_units),
        "span_dispositions": span_dispositions,
        "missing_spans": missing_spans,
        "errors": errors,
        "complete": complete,
        **extracted,
    }


def close_attempt_success(
    root: str | Path,
    attempt_id: str,
    *,
    now: float,
    assigned_spans: list[dict[str, Any]] | None = None,
    expected_source_versions: dict[str, str] | None = None,
    is_nonempty_reader: bool | None = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Close an attempt as successful only after durable checkpoint & full-span verification."""
    require_parent_writer(owner_role, "checkpoints.json")
    rec = reconcile_attempt_chunks(
        root,
        attempt_id,
        now=now,
        expected_source_versions=expected_source_versions,
        assigned_spans=assigned_spans,
        owner_role=owner_role,
    )
    data = load_ledger(root)
    att = data["attempts"][attempt_id]
    nonempty = att.get("is_nonempty_reader", True) if is_nonempty_reader is None else bool(is_nonempty_reader)

    if nonempty and rec["accepted_count"] == 0:
        raise CloseAttemptError(
            f"Nonempty reader {attempt_id!r} cannot close successfully with zero accepted checkpoints"
        )
    if rec["uncovered_spans"]:
        missing_summary = ", ".join(
            f"{sp.get('source')} {sp.get('missing_units')}" for sp in rec["uncovered_spans"]
        )
        raise CloseAttemptError(
            f"Attempt {attempt_id!r} has assigned spans without dispositions: {missing_summary}"
        )

    gaps: list[dict[str, Any]] = []
    excluded_spans: list[dict[str, Any]] = []
    for ukey, meta in sorted(att["span_dispositions"].items()):
        entry = {"unit": ukey, **copy.deepcopy(meta)}
        if meta["disposition"] in {"unreadable", "gap"}:
            gaps.append(entry)
        elif meta["disposition"] == "excluded":
            excluded_spans.append(entry)

    att["status"] = "accepted"
    att["outcome"] = "done"
    att["gaps"] = gaps
    att["excluded_spans"] = excluded_spans
    att["closed_at"] = now
    save_ledger(root, data, owner_role=owner_role)

    t_rec = _load_timer_if_exists(root, attempt_id)
    if t_rec is not None and "outcome" not in t_rec:
        timer.close_timer(root, attempt_id, outcome="done", now=now, owner_role=owner_role)

    return {
        "attempt_id": attempt_id,
        "outcome": "done",
        "accepted_count": rec["accepted_count"],
        "covered_spans": rec["covered_spans"],
        "gaps": gaps,
        "excluded_spans": excluded_spans,
    }


def reserve_lineage_retries(
    root: str | Path,
    lineage_id: str,
    *,
    desired_parts: int,
    attempt_id: str,
    reason: str = "",
    non_retryable_reason: str | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    now: float | None = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Atomically reserve descendant retry attempts against the lineage retry budget."""
    require_parent_writer(owner_role, "checkpoints.json")
    if isinstance(desired_parts, bool) or not isinstance(desired_parts, int) or desired_parts < 0:
        raise ValueError(f"desired_parts must be an integer >= 0 (got {desired_parts!r})")

    data = load_ledger(root)
    budget = data["lineage_budgets"].setdefault(
        lineage_id,
        {
            "max_retries": int(max_retries),
            "used": 0,
            "remaining": int(max_retries),
            "reservations": [],
        },
    )

    if non_retryable_reason is not None and str(non_retryable_reason).strip():
        nr = str(non_retryable_reason).strip().casefold()
        return {
            "lineage_id": lineage_id,
            "allowed": 0,
            "used": int(budget["used"]),
            "remaining": int(budget["remaining"]),
            "retryable": False,
            "blocked_reason": nr,
        }

    remaining = int(budget["remaining"])
    allowed = min(desired_parts, remaining)
    if allowed > 0:
        budget["used"] = int(budget["used"]) + allowed
        budget["remaining"] = remaining - allowed
        budget["reservations"].append({
            "attempt_id": attempt_id,
            "requested": desired_parts,
            "reserved": allowed,
            "reason": reason,
            "at": now,
        })
        save_ledger(root, data, owner_role=owner_role)

    return {
        "lineage_id": lineage_id,
        "allowed": allowed,
        "used": int(budget["used"]),
        "remaining": int(budget["remaining"]),
        "retryable": True,
        "blocked_reason": None,
    }


def _find_racing_completion_event(host: Any, attempt_id: str) -> Any | None:
    if host is None or not hasattr(host, "poll_events"):
        return None
    # Inspect queued events non-destructively first by checking history for completed.
    history = getattr(host, "event_history", None) or []
    for ev in reversed(history):
        if getattr(ev, "attempt_id", None) == attempt_id and getattr(ev, "event_type", None) == "completed":
            return ev
    return None


def _is_span_compliant(span: dict[str, Any]) -> bool:
    units = float(span.get("units", 0.0))
    files = span.get("files")
    file_count = len(files) if isinstance(files, list) and files else int(span.get("file_count", 1))
    return units <= queue_manager.MAX_BATCH_UNITS and file_count <= queue_manager.MAX_BATCH_FILES


def _build_replacement_specs(
    lineage_id: str,
    base_batch_id: str,
    uncovered_spans: list[dict[str, Any]],
    *,
    allowed: int,
    desired_parts: int,
    role: str | None = None,
    split_candidates: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Select up to `allowed` limit-compliant replacements and return (replacements, gaps)."""
    candidates = copy.deepcopy(split_candidates if split_candidates is not None else uncovered_spans)
    # Sort highest priority first, preserving original order as tiebreaker.
    indexed = list(enumerate(candidates))
    indexed.sort(key=lambda pair: (-float(pair[1].get("priority", 0.0)), pair[0]))

    replacements: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []

    if allowed <= 0:
        return ([], [copy.deepcopy(c) for _, c in indexed])

    def _spec(batch_id: str, spans: list[dict[str, Any]], units: float, file_count: int) -> dict[str, Any]:
        spec: dict[str, Any] = {
            "batch_id": batch_id,
            "lineage_id": lineage_id,
            "spans": spans,
            "units": units,
            "file_count": file_count,
        }
        if role:
            spec["role"] = role
        return spec

    if desired_parts <= 1 or allowed == 1:
        # Pick highest-priority single compliant candidate (never relax unit/file limits).
        chosen_idx: int | None = None
        for orig_idx, cand in indexed:
            if _is_span_compliant(cand):
                chosen_idx = orig_idx
                break
        if chosen_idx is not None:
            chosen = candidates[chosen_idx]
            units = float(chosen.get("units", 0.0))
            files = chosen.get("files") or [chosen.get("source") or chosen.get("locator") or "unknown"]
            replacements.append(_spec(f"{base_batch_id}-r1", [copy.deepcopy(chosen)], units, len(files)))
            for orig_idx, cand in indexed:
                if orig_idx != chosen_idx:
                    gaps.append({**copy.deepcopy(cand), "gap_reason": "retry_budget_limited"})
            return (replacements, gaps)
        # No single candidate complied — try combining only if not over limit, else mark all as gaps.
        total_u = sum(float(c.get("units", 0.0)) for c in candidates)
        all_files = {c.get("source") or c.get("locator") or "unknown" for c in candidates}
        if candidates and total_u <= queue_manager.MAX_BATCH_UNITS and len(all_files) <= queue_manager.MAX_BATCH_FILES:
            replacements.append(_spec(f"{base_batch_id}-r1", copy.deepcopy(candidates), round(total_u, 6), len(all_files)))
            return (replacements, [])
        return ([], [{**copy.deepcopy(c), "gap_reason": "exceeds_batch_limit"} for _, c in indexed])

    # Multi-part replacement when allowed >= 2.
    compliant_selected = 0
    for orig_idx, cand in indexed:
        if compliant_selected < allowed and _is_span_compliant(cand):
            compliant_selected += 1
            files = cand.get("files") or [cand.get("source") or cand.get("locator") or "unknown"]
            replacements.append(_spec(f"{base_batch_id}-r{compliant_selected}", [copy.deepcopy(cand)], float(cand.get("units", 0.0)), len(files)))
        else:
            reason = "exceeds_batch_limit" if not _is_span_compliant(cand) else "retry_budget_limited"
            gaps.append({**copy.deepcopy(cand), "gap_reason": reason})
    return (replacements, gaps)


def handle_timeout_or_stall(
    root: str | Path,
    attempt_id: str,
    *,
    now: float,
    host: Any,
    queue: Any = None,
    desired_parts: int = 1,
    split_candidates: list[dict[str, Any]] | None = None,
    non_retryable_reason: str | None = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Reconcile chunks first, check racing completion, cancel if supported, and retry boundedly."""
    require_parent_writer(owner_role, "checkpoints.json")
    rec = reconcile_attempt_chunks(root, attempt_id, now=now, owner_role=owner_role)
    data = load_ledger(root)
    att = data["attempts"][attempt_id]
    batch_id = att["batch_id"]
    lineage_id = att["lineage_id"]

    # Step 2: Check for racing completion on the host before cancelling.
    racing_ev = _find_racing_completion_event(host, attempt_id)
    if racing_ev is not None:
        if hasattr(host, "poll_events"):
            host.poll_events()
        try:
            closed = close_attempt_success(root, attempt_id, now=now, owner_role=owner_role)
        except CloseAttemptError:
            # Completed event lacked valid checkpoints — fall through to failure handling.
            pass
        else:
            if queue is not None and attempt_id in queue.attempts and queue.attempts[attempt_id].get("outcome") is None:
                queue.on_terminal_event(
                    attempt_id,
                    outcome="completed",
                    event_id=getattr(racing_ev, "seq", None),
                    now=now,
                    requester_role=owner_role,
                )
            budget = load_ledger(root)["lineage_budgets"].get(lineage_id, {"used": 0, "remaining": DEFAULT_MAX_RETRIES})
            return {
                "status": "completed_racing",
                "attempt_id": attempt_id,
                "batch_id": batch_id,
                "reconciled": rec,
                "closed": closed,
                "cancellation_confirmed": False,
                "replacements": [],
                "gaps": closed["gaps"],
                "retries_used": int(budget["used"]),
                "retries_remaining": int(budget["remaining"]),
            }

    # Step 3: Request host cancellation where supported.
    cancel_res = host.cancel(attempt_id) if host is not None and hasattr(host, "cancel") else {"confirmed": False, "status": "unsupported"}
    confirmed = bool(isinstance(cancel_res, dict) and cancel_res.get("confirmed") is True)
    uncovered = rec["uncovered_spans"]

    if not confirmed:
        quarantined_spans = copy.deepcopy(uncovered if uncovered else att.get("assigned_spans") or [])
        att["status"] = "timed_out_unconfirmed"
        att["quarantined"] = True
        att["quarantined_spans"] = quarantined_spans
        att["expired_at"] = now
        att["cancel_status"] = str(cancel_res.get("status") if isinstance(cancel_res, dict) else "unsupported")
        save_ledger(root, data, owner_role=owner_role)

        t_rec = _load_timer_if_exists(root, attempt_id)
        if t_rec is not None and "outcome" not in t_rec:
            timer.mark_timer_unconfirmed(root, attempt_id, now=now, expired_reason=att["cancel_status"], owner_role=owner_role)

        if queue is not None and attempt_id in queue.attempts:
            queue.mark_timed_out_unconfirmed(
                attempt_id, quarantined_spans=quarantined_spans, now=now, requester_role=owner_role
            )

        free_slots = queue.available_slots if queue is not None else None
        return {
            "status": "timed_out_unconfirmed",
            "attempt_id": attempt_id,
            "batch_id": batch_id,
            "lineage_id": lineage_id,
            "reconciled": rec,
            "cancellation_confirmed": False,
            "cancel_status": att["cancel_status"],
            "quarantined_spans": quarantined_spans,
            "slot_reserved": True,
            "free_slots": free_slots,
            "blocked": free_slots == 0 if free_slots is not None else False,
            "choices": ["resume_on_termination", "abandon_unconfirmed"],
            "replacements": [],
            "gaps": [],
        }

    # Step 4: Confirmed termination — close timer as "stop" (never "done").
    t_rec = _load_timer_if_exists(root, attempt_id)
    if t_rec is not None and "outcome" not in t_rec:
        timer.close_timer(root, attempt_id, outcome="stop", now=now, owner_role=owner_role)

    # All spans already covered by reconciled chunks -> accept without spending retry!
    if att.get("assigned_spans") and not uncovered and rec["accepted_count"] > 0:
        closed = close_attempt_success(root, attempt_id, now=now, owner_role=owner_role)
        if queue is not None and attempt_id in queue.attempts and queue.attempts[attempt_id].get("outcome") is None:
            queue.on_terminal_event(attempt_id, outcome="completed", now=now, requester_role=owner_role)
        budget = load_ledger(root)["lineage_budgets"].get(lineage_id, {"used": 0, "remaining": DEFAULT_MAX_RETRIES})
        return {
            "status": "completed_from_checkpoints",
            "attempt_id": attempt_id,
            "batch_id": batch_id,
            "reconciled": rec,
            "closed": closed,
            "cancellation_confirmed": True,
            "replacements": [],
            "gaps": closed["gaps"],
            "retries_used": int(budget["used"]),
            "retries_remaining": int(budget["remaining"]),
        }

    # Non-retryable failure -> preserve gaps, never spend retries.
    if non_retryable_reason is not None and str(non_retryable_reason).strip():
        nr = str(non_retryable_reason).strip().casefold()
        gaps = [{**copy.deepcopy(sp), "gap_reason": nr} for sp in (uncovered or att.get("assigned_spans") or [])]
        att["status"] = "cancelled"
        att["outcome"] = "blocked_non_retryable"
        att["gaps"] = gaps
        att["closed_at"] = now
        save_ledger(root, data, owner_role=owner_role)
        if queue is not None and attempt_id in queue.attempts and queue.attempts[attempt_id].get("outcome") is None:
            queue.on_terminal_event(attempt_id, outcome="cancelled", now=now, requester_role=owner_role)
            queue.batches[batch_id]["status"] = "blocked"
            queue.batches[batch_id]["gaps"] = copy.deepcopy(gaps)
            queue.save()
        budget = load_ledger(root)["lineage_budgets"].get(lineage_id, {"used": 0, "remaining": DEFAULT_MAX_RETRIES})
        return {
            "status": "blocked_non_retryable",
            "attempt_id": attempt_id,
            "batch_id": batch_id,
            "reconciled": rec,
            "cancellation_confirmed": True,
            "non_retryable_reason": nr,
            "replacements": [],
            "gaps": gaps,
            "retries_used": int(budget["used"]),
            "retries_remaining": int(budget["remaining"]),
        }

    # Atomic retry reservation across the whole lineage.
    candidates = split_candidates if split_candidates is not None else uncovered
    if not candidates:
        candidates = copy.deepcopy(att.get("assigned_spans") or [])
    if desired_parts <= 1 and len(candidates) > 1 and split_candidates is None:
        # Bundle uncovered spans into one compliant replacement when desired_parts == 1.
        total_u = round(sum(float(c.get("units", 0.0)) for c in candidates), 6)
        all_files = sorted({str(c.get("source") or c.get("locator") or "unknown") for c in candidates})
        effective_candidates = [{
            "source": all_files[0],
            "files": all_files,
            "spans": copy.deepcopy(candidates),
            "pages": candidates[0].get("pages"),
            "units": total_u,
        }]
    else:
        effective_candidates = candidates

    resv = reserve_lineage_retries(
        root,
        lineage_id,
        desired_parts=desired_parts,
        attempt_id=attempt_id,
        reason="confirmed_timeout_or_stall",
        now=now,
        owner_role=owner_role,
    )
    replacements, gaps = _build_replacement_specs(
        lineage_id,
        batch_id,
        uncovered,
        allowed=resv["allowed"],
        desired_parts=desired_parts,
        role=att.get("role"),
        split_candidates=effective_candidates,
    )

    data = load_ledger(root)
    att = data["attempts"][attempt_id]
    att["status"] = "cancelled" if replacements else "exhausted"
    att["outcome"] = "timed_out"
    att["gaps"] = gaps
    att["closed_at"] = now
    save_ledger(root, data, owner_role=owner_role)

    if queue is not None and attempt_id in queue.attempts and queue.attempts[attempt_id].get("outcome") is None:
        queue.on_terminal_event(attempt_id, outcome="timed_out", now=now, requester_role=owner_role)
        if replacements:
            queue.batches[batch_id]["status"] = "exhausted"
            queue.batches[batch_id]["superseded_by"] = [r["batch_id"] for r in replacements]
            queue.batches[batch_id]["gaps"] = copy.deepcopy(gaps)
            queue.save()
        else:
            queue.batches[batch_id]["status"] = "exhausted"
            queue.batches[batch_id]["gaps"] = copy.deepcopy(gaps)
            queue.save()

    return {
        "status": "retry_scheduled" if replacements else "exhausted",
        "attempt_id": attempt_id,
        "batch_id": batch_id,
        "lineage_id": lineage_id,
        "reconciled": rec,
        "cancellation_confirmed": True,
        "replacements": replacements,
        "gaps": gaps,
        "retries_used": resv["used"],
        "retries_remaining": resv["remaining"],
    }


def abandon_unconfirmed(
    root: str | Path,
    attempt_id: str,
    *,
    now: float,
    queue: Any,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Abandon a timed_out_unconfirmed attempt without releasing its live slot reservation.

    Allows delegated planning/review only when at least one child slot remains free.
    When zero slots remain free, saves partial reconciled evidence and offers waiting
    for confirmed host termination or exporting the guided manual handoff.
    """
    require_parent_writer(owner_role, "checkpoints.json")
    rec = reconcile_attempt_chunks(root, attempt_id, now=now, owner_role=owner_role)
    data = load_ledger(root)
    if attempt_id not in data["attempts"]:
        raise KeyError(f"Unknown attempt: {attempt_id!r}")
    att = data["attempts"][attempt_id]
    if att.get("status") != "timed_out_unconfirmed":
        raise RuntimeError(
            f"Only timed_out_unconfirmed attempts can be abandoned (got {att.get('status')!r})"
        )

    quarantined = copy.deepcopy(att.get("quarantined_spans") or rec["uncovered_spans"] or att.get("assigned_spans") or [])
    gaps = [{**copy.deepcopy(sp), "gap_reason": "abandoned_unconfirmed"} for sp in quarantined]
    att["user_abandoned"] = True
    att["abandoned_at"] = now
    att["gaps"] = gaps
    save_ledger(root, data, owner_role=owner_role)

    queue.mark_unconfirmed_abandoned(attempt_id, gaps=gaps, now=now, requester_role=owner_role)
    free_slots = int(queue.available_slots)
    saved_evidence = {
        "attempt_id": attempt_id,
        "accepted_count": rec["accepted_count"],
        "covered_spans": rec["covered_spans"],
        "uncovered_spans": rec["uncovered_spans"],
    }

    if free_slots >= 1:
        return {
            "status": "abandoned_proceed_delegated",
            "attempt_id": attempt_id,
            "batch_id": att["batch_id"],
            "delegated_planning_allowed": True,
            "slot_reserved": True,
            "free_slots": free_slots,
            "gaps": gaps,
            "saved_evidence": saved_evidence,
            "choices": ["proceed_delegated_planning"],
        }

    return {
        "status": "abandoned_blocked_no_free_slot",
        "attempt_id": attempt_id,
        "batch_id": att["batch_id"],
        "delegated_planning_allowed": False,
        "slot_reserved": True,
        "free_slots": 0,
        "gaps": gaps,
        "saved_evidence": saved_evidence,
        "choices": ["wait_for_confirmed_termination", "export_guided_manual_handoff"],
    }


def _archive_late_payload(
    root: str | Path,
    attempt_id: str,
    *,
    seq: int,
    chunks: list[dict[str, Any]] | None,
    result: dict[str, Any] | None,
    now: float,
    reason: str,
) -> str:
    adir = late_archive_dir(root, attempt_id)
    adir.mkdir(parents=True, exist_ok=True)
    archive_path = adir / f"late-{seq:03d}.json"
    subject_state.atomic_write_json(
        archive_path,
        {
            "attempt_id": attempt_id,
            "archived_at": now,
            "reason": reason,
            "chunks": copy.deepcopy(chunks or []),
            "result": copy.deepcopy(result),
        },
    )
    canonical = subject_state.resolve_subject_root(root)
    return archive_path.relative_to(canonical).as_posix()


def handle_late_return(
    root: str | Path,
    attempt_id: str,
    *,
    now: float,
    chunks: list[dict[str, Any]] | None = None,
    result: dict[str, Any] | None = None,
    host_terminated: bool = False,
    queue: Any = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Accept a late return at most once if still wanted, else archive until host release."""
    require_parent_writer(owner_role, "checkpoints.json")
    data = load_ledger(root)
    if attempt_id not in data["attempts"]:
        raise KeyError(f"Unknown attempt: {attempt_id!r}")
    att = data["attempts"][attempt_id]
    batch_id = att["batch_id"]
    seq = len(att.get("late_returns") or []) + 1

    still_wanted = (
        att.get("status") == "timed_out_unconfirmed"
        and not att.get("user_abandoned")
        and not att.get("late_accepted")
    )

    if still_wanted:
        for ch in chunks or []:
            persist_returned_chunk(root, attempt_id, ch, owner_role=owner_role)
        rec = reconcile_attempt_chunks(root, attempt_id, now=now, owner_role=owner_role)
        data = load_ledger(root)
        att = data["attempts"][attempt_id]
        att["late_accepted"] = True
        att["late_accepted_at"] = now
        att["late_returns"].append({
            "seq": seq,
            "at": now,
            "disposition": "accepted_once",
            "host_terminated": bool(host_terminated),
            "accepted_count": rec["accepted_count"],
        })
        if host_terminated:
            att["status"] = "accepted"
            att["outcome"] = "done"
            att["closed_at"] = now
        save_ledger(root, data, owner_role=owner_role)

        if host_terminated:
            t_rec = _load_timer_if_exists(root, attempt_id)
            if t_rec is not None and "outcome" not in t_rec:
                timer.close_timer(root, attempt_id, outcome="done", now=now, owner_role=owner_role)
            if queue is not None and attempt_id in queue.attempts and queue.attempts[attempt_id].get("outcome") is None:
                queue.release_unconfirmed_attempt(attempt_id, outcome="completed", now=now, requester_role=owner_role)
                queue.batches[batch_id]["status"] = "accepted"
                queue.save()

        return {
            "attempt_id": attempt_id,
            "batch_id": batch_id,
            "disposition": "accepted_once",
            "slot_reserved": not bool(host_terminated),
            "reconciled": rec,
        }

    reason = (
        "duplicate_after_late_accept"
        if att.get("late_accepted")
        else ("attempt_abandoned" if att.get("user_abandoned") else f"attempt_status_{att.get('status')}")
    )
    archive_rel = _archive_late_payload(
        root, attempt_id, seq=seq, chunks=chunks, result=result, now=now, reason=reason
    )
    att["late_returns"].append({
        "seq": seq,
        "at": now,
        "disposition": "archived_duplicate" if att.get("late_accepted") else "archived",
        "reason": reason,
        "archive_path": archive_rel,
        "host_terminated": bool(host_terminated),
    })
    if host_terminated:
        att["status"] = "cancelled" if att.get("user_abandoned") else (
            "accepted" if att.get("late_accepted") else "timed_out"
        )
        if att.get("outcome") is None:
            att["outcome"] = "done" if att.get("late_accepted") else "timed_out"
        att["closed_at"] = now
    save_ledger(root, data, owner_role=owner_role)

    if host_terminated:
        t_rec = _load_timer_if_exists(root, attempt_id)
        if t_rec is not None and "outcome" not in t_rec:
            timer.close_timer(
                root,
                attempt_id,
                outcome="done" if att.get("late_accepted") else "stop",
                now=now,
                owner_role=owner_role,
            )
        if queue is not None and attempt_id in queue.attempts and queue.attempts[attempt_id].get("outcome") is None:
            queue.release_unconfirmed_attempt(
                attempt_id,
                outcome="completed" if att.get("late_accepted") else "timed_out",
                now=now,
                requester_role=owner_role,
            )
            if att.get("late_accepted") and not att.get("user_abandoned"):
                queue.batches[batch_id]["status"] = "accepted"
                queue.save()

    return {
        "attempt_id": attempt_id,
        "batch_id": batch_id,
        "disposition": "archived_duplicate" if att.get("late_accepted") else "archived",
        "archive_path": archive_rel,
        "reason": reason,
        "slot_reserved": not bool(host_terminated),
    }


def disclose_host_limitations(capabilities: dict[str, Any]) -> dict[str, Any]:
    """Disclose missing callbacks/cancellation truthfully and recommend smaller batches."""
    callbacks_enabled = bool(capabilities.get("callbacks_enabled", True))
    cancellation_mode = str(capabilities.get("cancellation_mode", "supported")).strip().casefold()
    can_cancel = cancellation_mode == "supported"
    active_watchdog = callbacks_enabled and can_cancel

    limitations: list[str] = []
    if not callbacks_enabled:
        limitations.append("timed wakeups/callbacks are unavailable")
    if not can_cancel:
        limitations.append(f"confirmed cancellation is unavailable (mode: {cancellation_mode})")

    if active_watchdog:
        return {
            "active_watchdog_available": True,
            "callbacks_enabled": True,
            "cancellation_mode": cancellation_mode,
            "disclosure_required": False,
            "disclosure": "",
            "smaller_batch_recommended": False,
            "recommended_max_units": queue_manager.MAX_BATCH_UNITS,
            "recommended_max_files": queue_manager.MAX_BATCH_FILES,
            "deadline_evaluation_mode": "callback",
        }

    detail = " and ".join(limitations)
    disclosure = (
        f"Host limitation: {detail}. Automatic stall replacement is limited and no "
        "active watchdog can run; issuing smaller batches and evaluating stored "
        "deadlines at the next permitted host event or resume."
    )
    return {
        "active_watchdog_available": False,
        "callbacks_enabled": callbacks_enabled,
        "cancellation_mode": cancellation_mode,
        "disclosure_required": True,
        "disclosure": disclosure,
        "smaller_batch_recommended": True,
        "recommended_max_units": 6.0,
        "recommended_max_files": 3,
        "deadline_evaluation_mode": "next_permitted_event_or_resume",
    }


_SKIP_HYGIENE_DIRS: frozenset[str] = frozenset({".git", "__pycache__", "node_modules", ".venv", "venv"})


def _scan_nested_state_roots(canonical: Path) -> list[str]:
    nested: list[str] = []
    for dirpath, dirnames, _ in os.walk(canonical):
        cur = Path(dirpath)
        kept: list[str] = []
        for d in sorted(dirnames):
            if d in _SKIP_HYGIENE_DIRS:
                continue
            if d == subject_state.STATE_DIR_NAME:
                if cur == canonical:
                    continue
                nested.append((cur / d).relative_to(canonical).as_posix())
                continue
            kept.append(d)
        dirnames[:] = kept
    return sorted(nested)


def _scan_temp_files(canonical: Path) -> list[str]:
    state_dir = canonical / subject_state.STATE_DIR_NAME
    if not state_dir.is_dir():
        return []
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(state_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_HYGIENE_DIRS)
        for name in sorted(filenames):
            if name.endswith(".tmp"):
                found.append((Path(dirpath) / name).relative_to(canonical).as_posix())
    return sorted(found)


def recover_on_resume(
    root: str | Path,
    *,
    now: float,
    host: Any,
    queue: Any = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Recover cleanly from crashes after claim, launch, commit, or publication (C09, C10)."""
    require_parent_writer(owner_role, "checkpoints.json")
    canonical = subject_state.resolve_subject_root(root)

    snap = host.snapshot() if host is not None and hasattr(host, "snapshot") else {}
    host_active_ids = set(snap.get("active_attempt_ids") or [])
    host_dispatches = snap.get("dispatches") or []
    host_known_ids = {str(d["attempt_id"]) for d in host_dispatches if isinstance(d, dict) and d.get("attempt_id")}
    host_completed_ids: set[str] = set()
    if host is not None and hasattr(host, "poll_events"):
        for ev in host.poll_events():
            if getattr(ev, "event_type", None) == "completed" and getattr(ev, "attempt_id", None):
                host_completed_ids.add(str(ev.attempt_id))
    for ev in (getattr(host, "event_history", None) or []):
        if getattr(ev, "event_type", None) == "completed" and getattr(ev, "attempt_id", None):
            host_completed_ids.add(str(ev.attempt_id))

    released_unlaunched_claims: list[str] = []
    still_live_attempts: list[str] = []
    published_completions: list[str] = []
    unconfirmed_blocked: list[str] = []
    released_unconfirmed: list[str] = []

    # 1. Reconcile claims interrupted between claim and launch.
    if queue is not None:
        for aid, q_att in list(queue.attempts.items()):
            if q_att.get("status") == "claimed":
                rec = queue.reconcile_unlaunched_claim(
                    aid,
                    host_known_attempt_ids=host_known_ids,
                    now=now,
                    requester_role=owner_role,
                )
                if rec["action"] == "released_unlaunched":
                    released_unlaunched_claims.append(aid)
                elif rec["action"] == "promoted_active":
                    still_live_attempts.append(aid)

    # 2. Reconcile durable chunks, live attempts, unconfirmed blocks, and unpublished completions.
    data = load_ledger(canonical)
    known_attempt_ids = set(data["attempts"].keys())
    if queue is not None:
        known_attempt_ids.update(queue.attempts.keys())

    for aid in sorted(data["attempts"].keys()):
        att = data["attempts"][aid]
        status_now = att.get("status")
        if status_now in {"cancelled", "exhausted", "timed_out"}:
            continue

        if status_now == "timed_out_unconfirmed":
            if host is not None and hasattr(host, "snapshot") and aid not in host_active_ids and aid not in host_completed_ids:
                # Host snapshot now confirms termination (no longer active).
                att["status"] = "cancelled" if att.get("user_abandoned") else "timed_out"
                if att.get("outcome") is None:
                    att["outcome"] = "timed_out"
                att["closed_at"] = now
                save_ledger(canonical, data, owner_role=owner_role)
                if queue is not None and aid in queue.attempts and queue.attempts[aid].get("outcome") is None:
                    queue.release_unconfirmed_attempt(aid, outcome="timed_out", now=now, requester_role=owner_role)
                released_unconfirmed.append(aid)
            else:
                unconfirmed_blocked.append(aid)
            continue

        rec = reconcile_attempt_chunks(canonical, aid, now=now, owner_role=owner_role)
        data = load_ledger(canonical)
        att = data["attempts"][aid]

        # Completed on host or fully covered/accepted on disk but unpublished in queue/timer.
        if aid in host_completed_ids or (att.get("outcome") == "done"):
            if att.get("outcome") != "done":
                try:
                    close_attempt_success(canonical, aid, now=now, owner_role=owner_role)
                    published_completions.append(aid)
                except CloseAttemptError:
                    # Leave unclosed for explicit failure/retry handling.
                    pass
            else:
                published_completions.append(aid)
            if queue is not None and aid in queue.attempts and queue.attempts[aid].get("outcome") is None:
                queue.on_terminal_event(aid, outcome="completed", now=now, requester_role=owner_role)
            t_rec = _load_timer_if_exists(canonical, aid)
            if t_rec is not None and "outcome" not in t_rec:
                timer.close_timer(canonical, aid, outcome="done", now=now, owner_role=owner_role)
            continue

        if aid in host_active_ids:
            still_live_attempts.append(aid)
            continue

        # Also promote active attempts still reported live on host even without ledger updates.
        if queue is not None and aid in queue.attempts and queue.attempts[aid].get("status") == "active":
            if aid in host_active_ids:
                still_live_attempts.append(aid)

    # 3. Hygiene scan: interrupted temp files, nested .exam-prep roots (never delete!), orphaned timers.
    temp_files = _scan_temp_files(canonical)
    nested_roots = _scan_nested_state_roots(canonical)
    orphaned_timers: list[str] = []
    timers_dir = canonical / subject_state.STATE_DIR_NAME / "timers"
    if timers_dir.is_dir():
        for p in sorted(timers_dir.glob("*.json")):
            if p.stem not in known_attempt_ids:
                orphaned_timers.append(p.stem)

    return {
        "released_unlaunched_claims": sorted(set(released_unlaunched_claims)),
        "still_live_attempts": sorted(set(still_live_attempts)),
        "published_completions": sorted(set(published_completions)),
        "unconfirmed_blocked": sorted(set(unconfirmed_blocked)),
        "released_unconfirmed": sorted(set(released_unconfirmed)),
        "temp_files_found": temp_files,
        "nested_state_roots": nested_roots,
        "orphaned_timers": orphaned_timers,
    }


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=None if as_json else 2))


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    import argparse
    import time

    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="op", required=True)

    p_val = sub.add_parser("validate-chunk", help="Validate a checkpoint chunk JSON file.")
    p_val.add_argument("--attempt", required=True)
    p_val.add_argument("--input", required=True)
    p_val.add_argument("--batch-id", default=None)
    p_val.add_argument("--json", action="store_true", dest="as_json")

    p_rec = sub.add_parser("reconcile", help="Reconcile durable chunks for an attempt.")
    p_rec.add_argument("--root", default=None)
    p_rec.add_argument("--attempt", required=True)
    p_rec.add_argument("--now", type=float, default=None)
    p_rec.add_argument("--batch-id", default=None)
    p_rec.add_argument("--json", action="store_true", dest="as_json")

    p_close = sub.add_parser("close", help="Close an attempt as successful after validation.")
    p_close.add_argument("--root", default=None)
    p_close.add_argument("--attempt", required=True)
    p_close.add_argument("--now", type=float, default=None)
    p_close.add_argument("--allow-empty", action="store_true")
    p_close.add_argument("--json", action="store_true", dest="as_json")

    p_status = sub.add_parser("status", help="Inspect checkpoint ledger status.")
    p_status.add_argument("--root", default=None)
    p_status.add_argument("--attempt", default=None)
    p_status.add_argument("--json", action="store_true", dest="as_json")

    p_disc = sub.add_parser("disclose", help="Evaluate host callback/cancellation disclosures.")
    p_disc.add_argument("--capabilities", required=True)
    p_disc.add_argument("--json", action="store_true", dest="as_json")

    p_abandon = sub.add_parser("abandon", help="Abandon a timed_out_unconfirmed attempt.")
    p_abandon.add_argument("--root", default=None)
    p_abandon.add_argument("--attempt", required=True)
    p_abandon.add_argument("--now", type=float, default=None)
    p_abandon.add_argument("--json", action="store_true", dest="as_json")

    args = p.parse_args(argv)
    try:
        if args.op == "validate-chunk":
            raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
            ok, errs = validate_chunk(raw, expected_attempt_id=args.attempt, expected_batch_id=args.batch_id)
            _emit({"ok": ok, "errors": errs}, as_json=args.as_json)
            return 0 if ok else 2

        if args.op == "disclose":
            caps = json.loads(Path(args.capabilities).read_text(encoding="utf-8"))
            _emit({"ok": True, **disclose_host_limitations(caps)}, as_json=args.as_json)
            return 0

        root = subject_state.resolve_subject_root(args.root)
        raw_now = getattr(args, "now", None)
        now = float(time.time() if raw_now is None else raw_now)
        if args.op == "reconcile":
            res = reconcile_attempt_chunks(root, args.attempt, now=now, expected_batch_id=args.batch_id)
            _emit({"ok": True, "root": root.as_posix(), **res}, as_json=args.as_json)
            return 0
        if args.op == "close":
            res = close_attempt_success(
                root, args.attempt, now=now, is_nonempty_reader=not args.allow_empty
            )
            _emit({"ok": True, "root": root.as_posix(), **res}, as_json=args.as_json)
            return 0
        if args.op == "abandon":
            q = queue_manager.DispatchQueue.load(root)
            res = abandon_unconfirmed(root, args.attempt, now=now, queue=q)
            _emit({"ok": True, "root": root.as_posix(), **res}, as_json=args.as_json)
            return 0
        if args.op == "status":
            data = load_ledger(root)
            if args.attempt:
                att = data["attempts"].get(args.attempt)
                if att is None:
                    raise FileNotFoundError(f"Unknown attempt: {args.attempt}")
                _emit({"ok": True, "root": root.as_posix(), "attempt": att}, as_json=args.as_json)
            else:
                _emit({"ok": True, "root": root.as_posix(), **data}, as_json=args.as_json)
            return 0
    except (
        subject_state.UnsafeRootError,
        subject_state.WriterOwnershipError,
        ChunkValidationError,
        CloseAttemptError,
        RetryBudgetError,
        FileNotFoundError,
        ValueError,
    ) as exc:
        _emit({"ok": False, "error": str(exc)}, as_json=args.as_json)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
