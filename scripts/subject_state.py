"""Subject-root resolution, atomic writes, state manifest, and artifact registry."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STATE_DIR_NAME = ".exam-prep"
SCHEMA_VERSION = "1.2.0"

FIXED_DELIVERABLE_KINDS: tuple[str, ...] = (
    "STUDY_PLAN.md",
    "STUDY_CHECKLIST.md",
    "STUDY_CHECKLIST_MOBILE.txt",
    "STUDY_SOLUTIONS.md",
    "EXAM_PATTERNS.md",
)
LEGACY_GENERATED_NAMES: tuple[str, ...] = (
    "STUDY_PLAN_GEMINI.md",
    "study-plan.zip",
)
MOCK_FILE_RE = re.compile(r"^STUDY_MOCK_([A-Za-z0-9][A-Za-z0-9._-]*)\.md$")
MARKING_FILE_RE = re.compile(r"^STUDY_MARKING_([A-Za-z0-9][A-Za-z0-9._-]*)\.md$")
MODULE_OUTPUT_SUFFIXES: dict[str, str] = {
    "plan": " plan.md",
    "mobile": " plan mobile.txt",
    "report": " exam patterns.md",
}
OBSOLETE_SIMPLIFIED_FIXED_NAMES: tuple[str, ...] = (
    "STUDY_PLAN.md",
    "STUDY_CHECKLIST.md",
    "STUDY_CHECKLIST_MOBILE.txt",
    "STUDY_SOLUTIONS.md",
    "EXAM_PATTERNS.md",
)


class UnsafeRootError(ValueError):
    """Raised when a subject root is inside internal state or otherwise unsafe."""


class DestinationConflictError(ValueError):
    """Raised when another subject or unrelated plan occupies the destination."""

    def __init__(self, conflicts: list[dict[str, str]]) -> None:
        self.conflicts = conflicts
        summary = "; ".join(f"{c['kind']} ({c['path']}): {c['detail']}" for c in conflicts)
        super().__init__(f"Destination conflict detected: {summary}")


class WriterOwnershipError(RuntimeError):
    """Raised when a non-parent role attempts to mutate shared subject state."""


class LocatorCollisionError(ValueError):
    """Raised when a source and artifact (or two active artifacts) share a locator."""


ARTIFACT_STATUSES: frozenset[str] = frozenset({"staged", "active", "retired", "archived", "superseded"})
ACTIVE_ARTIFACT_STATUSES: frozenset[str] = frozenset({"staged", "active"})
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def normalize_rel_posix(locator: str) -> str:
    """Validate and normalize a subject-relative POSIX locator."""
    if not isinstance(locator, str) or not locator or locator.strip() != locator:
        raise ValueError(f"Invalid locator: {locator!r}")
    if "\\" in locator or locator.startswith("/") or _DRIVE_PREFIX_RE.match(locator):
        raise ValueError(f"Locator must be a relative POSIX path inside the subject root: {locator!r}")
    parts = [p for p in locator.split("/") if p and p != "."]
    if not parts or ".." in parts or STATE_DIR_NAME in parts:
        raise ValueError(f"Locator escapes subject root or targets internal state: {locator!r}")
    return "/".join(parts)


def module_output_names(module_name: str, *, include_report: bool = True) -> dict[str, str]:
    """Return exact root-level student deliverable filenames for a confirmed module name."""
    if not isinstance(module_name, str):
        raise ValueError(f"Invalid module name: {module_name!r}")
    clean = " ".join(module_name.split()).strip()
    if (
        not clean
        or "/" in clean
        or "\\" in clean
        or clean in {".", "..", STATE_DIR_NAME}
        or "\x00" in clean
    ):
        raise ValueError(f"Invalid module name for deliverable filenames: {module_name!r}")
    names = {
        "plan": f"{clean}{MODULE_OUTPUT_SUFFIXES['plan']}",
        "mobile": f"{clean}{MODULE_OUTPUT_SUFFIXES['mobile']}",
    }
    if include_report:
        names["report"] = f"{clean}{MODULE_OUTPUT_SUFFIXES['report']}"
    return names


def is_module_deliverable_name(filename: str) -> bool:
    """Return True if filename is a root-level <Module> plan/mobile/exam patterns deliverable."""
    if not isinstance(filename, str) or "/" in filename or "\\" in filename:
        return False
    for suffix in MODULE_OUTPUT_SUFFIXES.values():
        if filename.endswith(suffix):
            prefix = filename[: -len(suffix)]
            if prefix.strip() and prefix == prefix.strip():
                return True
    return False


def is_valid_deliverable_kind(kind: str) -> bool:
    """Return True if kind matches a supported deliverable kind."""
    if kind in FIXED_DELIVERABLE_KINDS:
        return True
    if kind in {"STUDY_MOCK", "STUDY_MARKING", "MODULE_PLAN", "MODULE_MOBILE", "MODULE_EXAM_PATTERNS"}:
        return True
    if is_module_deliverable_name(kind):
        return True
    return bool(MOCK_FILE_RE.match(kind) or MARKING_FILE_RE.match(kind))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file without modifying it."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1048576), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_text(path: str | Path, text: str, *, mode: int | None = None) -> Path:
    """Atomically write UTF-8 LF text to path using a same-directory temp file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(tmp_path, target)
    except BaseException:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return target


def atomic_write_json(path: str | Path, payload: Any, *, mode: int | None = None) -> Path:
    """Atomically write formatted UTF-8 LF JSON to path."""
    return atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", mode=mode)


def ensure_state_dir(root: str | Path) -> Path:
    """Validate subject root and create its .exam-prep directory with restrictive mode."""
    canonical = resolve_subject_root(root)
    state_dir = canonical / STATE_DIR_NAME
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    return state_dir


def is_known_deliverable_path(rel_posix: str) -> bool:
    """Return True if a root-relative POSIX path is a known student deliverable or legacy output."""
    if "/" in rel_posix:
        return False
    if rel_posix in FIXED_DELIVERABLE_KINDS or rel_posix in LEGACY_GENERATED_NAMES:
        return True
    if is_module_deliverable_name(rel_posix):
        return True
    return bool(MOCK_FILE_RE.match(rel_posix) or MARKING_FILE_RE.match(rel_posix))


def _norm_label(value: Any) -> str:
    return value.strip().casefold() if isinstance(value, str) else ""


def _is_inside_state_dir(path: Path) -> bool:
    return STATE_DIR_NAME in path.parts


def _load_json_object(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _has_valid_state(candidate: Path) -> bool:
    state_dir = candidate / STATE_DIR_NAME
    if not state_dir.is_dir():
        return False
    state_data = _load_json_object(state_dir / "state.json")
    if state_data is not None and (
        "schema_version" in state_data or "subject_root" in state_data or "subject_name" in state_data
    ):
        return True
    inv_data = _load_json_object(state_dir / "inventory.json")
    if inv_data is not None and isinstance(inv_data.get("files"), dict):
        return True
    profile_data = _load_json_object(state_dir / "student-profile.json")
    if profile_data is not None:
        return True
    tasks_data = _load_json_object(state_dir / "tasks.json")
    if tasks_data is not None and isinstance(tasks_data.get("tasks"), list):
        return True
    return False


def resolve_subject_root(
    explicit_root: str | Path | None = None,
    *,
    cwd: str | Path | None = None,
) -> Path:
    """Resolve and canonicalize the single subject root without creating directories."""
    start_cwd = Path(cwd).resolve(strict=False) if cwd is not None else Path.cwd().resolve(strict=False)

    if explicit_root is not None:
        raw = Path(explicit_root)
        candidate = (start_cwd / raw).resolve(strict=False) if not raw.is_absolute() else raw.resolve(strict=False)
        if _is_inside_state_dir(candidate):
            raise UnsafeRootError(
                f"Refusing subject root inside {STATE_DIR_NAME} internal state: {candidate.as_posix()}"
            )
        if candidate.exists() and not candidate.is_dir():
            raise UnsafeRootError(f"Subject root is not a directory: {candidate.as_posix()}")
        return candidate

    if _is_inside_state_dir(start_cwd):
        raise UnsafeRootError(
            f"Refusing to run inside {STATE_DIR_NAME} without an explicit valid outer --root: "
            f"{start_cwd.as_posix()}"
        )

    for candidate in (start_cwd, *start_cwd.parents):
        if _has_valid_state(candidate):
            return candidate
    return start_cwd


def detect_destination_conflict(
    root: str | Path,
    *,
    expected_subject_id: str | None = None,
    expected_subject_name: str | None = None,
    raise_on_conflict: bool = False,
) -> list[dict[str, str]]:
    """Detect another subject, unrelated plan, or unowned deliverable at root without writing."""
    target = Path(root).resolve(strict=False)
    conflicts: list[dict[str, str]] = []
    state_dir = target / STATE_DIR_NAME

    state_data = _load_json_object(state_dir / "state.json") if state_dir.is_dir() else None
    profile_data = _load_json_object(state_dir / "student-profile.json") if state_dir.is_dir() else None
    tasks_data = _load_json_object(state_dir / "tasks.json") if state_dir.is_dir() else None
    artifacts_data = _load_json_object(state_dir / "artifacts.json") if state_dir.is_dir() else None

    if state_data is not None:
        existing_id = state_data.get("subject_id")
        if expected_subject_id and isinstance(existing_id, str) and existing_id and existing_id != expected_subject_id:
            conflicts.append(
                {
                    "kind": "other_subject",
                    "path": f"{STATE_DIR_NAME}/state.json",
                    "detail": f"Existing subject_id '{existing_id}' differs from '{expected_subject_id}'",
                }
            )
        existing_name = state_data.get("subject_name")
        if expected_subject_name and _norm_label(existing_name) and _norm_label(existing_name) != _norm_label(expected_subject_name):
            conflicts.append(
                {
                    "kind": "other_subject",
                    "path": f"{STATE_DIR_NAME}/state.json",
                    "detail": f"Existing subject_name '{existing_name}' differs from '{expected_subject_name}'",
                }
            )

    if profile_data is not None and expected_subject_name:
        prof_subject = profile_data.get("subject")
        if _norm_label(prof_subject) and _norm_label(prof_subject) != _norm_label(expected_subject_name):
            conflicts.append(
                {
                    "kind": "other_subject",
                    "path": f"{STATE_DIR_NAME}/student-profile.json",
                    "detail": f"Existing profile subject '{prof_subject}' differs from '{expected_subject_name}'",
                }
            )

    owned_locators: set[str] = set()
    if artifacts_data is not None and isinstance(artifacts_data.get("artifacts"), dict):
        for entry in artifacts_data["artifacts"].values():
            if isinstance(entry, dict) and isinstance(entry.get("locator"), str):
                owned_locators.add(entry["locator"])

    has_any_ownership_state = (
        state_data is not None or profile_data is not None or tasks_data is not None or artifacts_data is not None
    )

    if target.is_dir():
        for child in sorted(target.iterdir(), key=lambda p: p.name):
            if not child.is_file() or child.is_symlink():
                continue
            rel = child.name
            if not (rel in FIXED_DELIVERABLE_KINDS or MOCK_FILE_RE.match(rel) or MARKING_FILE_RE.match(rel)):
                continue
            if artifacts_data is not None:
                if rel not in owned_locators:
                    conflicts.append(
                        {
                            "kind": "unowned_deliverable",
                            "path": rel,
                            "detail": "Deliverable file exists at destination but is not registered in artifacts.json",
                        }
                    )
            elif not has_any_ownership_state:
                kind = "unrelated_plan" if rel == "STUDY_PLAN.md" else "unowned_deliverable"
                conflicts.append(
                    {
                        "kind": kind,
                        "path": rel,
                        "detail": "Existing deliverable found without study-plan ownership state",
                    }
                )

    if raise_on_conflict and conflicts:
        raise DestinationConflictError(conflicts)
    return conflicts


class StateManifest:
    """Single-writer versioned manifest stored at .exam-prep/state.json."""

    def __init__(self, root: str | Path, *, owner_role: str = "parent") -> None:
        self.root = resolve_subject_root(root)
        self.owner_role = owner_role
        self.path = self.root / STATE_DIR_NAME / "state.json"

    def _require_parent_writer(self) -> None:
        if self.owner_role != "parent":
            raise WriterOwnershipError(
                f"Only owner_role='parent' may mutate shared state (got {self.owner_role!r})"
            )

    def exists(self) -> bool:
        return self.path.is_file()

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            raise FileNotFoundError(f"State manifest not found: {self.path.as_posix()}")
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"State manifest must be a JSON object: {self.path.as_posix()}")
        return data

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        self._require_parent_writer()
        ensure_state_dir(self.root)
        record = dict(data)
        record["schema_version"] = SCHEMA_VERSION
        record["owner_role"] = "parent"
        record["subject_root"] = self.root.as_posix()
        record["updated_at"] = _utc_now()
        atomic_write_json(self.path, record)
        return record

    def init(
        self,
        *,
        subject_name: str | None = None,
        subject_id: str | None = None,
        phase: str = "init",
        status: str = "active",
    ) -> dict[str, Any]:
        self._require_parent_writer()
        return self.save(self.initial_record(
            subject_name=subject_name, subject_id=subject_id, phase=phase, status=status
        ))

    def initial_record(
        self,
        *,
        subject_name: str | None = None,
        subject_id: str | None = None,
        phase: str = "init",
        status: str = "active",
    ) -> dict[str, Any]:
        """Construct initial state without writing it before registration succeeds."""
        return {
            "schema_version": SCHEMA_VERSION,
            "subject_id": subject_id or f"subj-{uuid.uuid4().hex[:12]}",
            "subject_name": subject_name,
            "subject_root": self.root.as_posix(),
            "input_revision": 0,
            "output_revision": 0,
            "phase": phase,
            "status": status,
            "approvals": {},
            "attempt_ids": [],
            "owner_role": "parent",
            "updated_at": _utc_now(),
        }

    def update(self, **changes: Any) -> dict[str, Any]:
        self._require_parent_writer()
        data = self.load() if self.exists() else self.init()
        data.update(changes)
        return self.save(data)

    def set_approval(self, stage: str, *, revision: int, status: str, note: str = "") -> dict[str, Any]:
        self._require_parent_writer()
        data = self.load()
        approvals = dict(data.get("approvals") or {})
        approvals[stage] = {
            "revision": revision,
            "status": status,
            "note": note,
            "updated_at": _utc_now(),
        }
        data["approvals"] = approvals
        return self.save(data)

    def record_attempt(self, attempt_id: str) -> dict[str, Any]:
        self._require_parent_writer()
        data = self.load()
        attempts = list(data.get("attempt_ids") or [])
        if attempt_id not in attempts:
            attempts.append(attempt_id)
        data["attempt_ids"] = attempts
        return self.save(data)

    def bump_input_revision(self) -> int:
        self._require_parent_writer()
        data = self.load()
        rev = int(data.get("input_revision", 0)) + 1
        data["input_revision"] = rev
        self.save(data)
        return rev

    def bump_output_revision(self) -> int:
        self._require_parent_writer()
        data = self.load()
        rev = int(data.get("output_revision", 0)) + 1
        data["output_revision"] = rev
        self.save(data)
        return rev


_update_snapshot: ContextVar[tuple[Path, Path | None] | None] = ContextVar("update_snapshot", default=None)


def snapshot_subject(root: Path) -> Path | None:
    """Capture structured inputs, review records, reports and owned outputs together."""
    current = _update_snapshot.get()
    if current and current[0] == root:
        return current[1]
    base = root / STATE_DIR_NAME
    owned = ArtifactRegistry(root).owned_locators(include_retired=False)
    if not owned and not (base / "planning/study-plan.json").is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = base / "history" / stamp
    paths = [root / name for name in owned if Path(name).name == name]
    paths.extend(base.iterdir())
    for folder in ("planning", "synthesis", "reports", "evidence", "exams", "courses"):
        if not (base / folder).is_symlink():
            paths.extend((base / folder).rglob("*"))
    for path in paths:
        if path.is_symlink() or not path.is_file():
            continue
        target = backup / path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return backup


@contextmanager
def preserve_update(root: Path):
    """Restore pre-update file contents if a relink cannot be completed."""
    current = _update_snapshot.get()
    if current and current[0] == root:
        yield
        return
    backup = snapshot_subject(root)
    token = _update_snapshot.set((root, backup))
    try:
        yield
    except Exception:
        if backup:
            for path in backup.rglob("*"):
                if not path.is_file():
                    continue
                target = root / path.relative_to(backup)
                if not target.exists() or target.read_bytes() != path.read_bytes():
                    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
                    shutil.copy2(path, temp)
                    os.replace(temp, target)
        raise
    finally:
        _update_snapshot.reset(token)


class ArtifactRegistry:
    """Registry of generated deliverables stored at .exam-prep/artifacts.json."""

    def __init__(self, root: str | Path, *, owner_role: str = "parent") -> None:
        self.root = resolve_subject_root(root)
        self.owner_role = owner_role
        self.path = self.root / STATE_DIR_NAME / "artifacts.json"

    def _require_parent_writer(self) -> None:
        if self.owner_role != "parent":
            raise WriterOwnershipError(
                f"Only owner_role='parent' may mutate artifact registry (got {self.owner_role!r})"
            )

    def _empty_doc(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "artifacts": {},
            "history": [],
            "updated_at": _utc_now(),
        }

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return self._empty_doc()
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("artifacts"), dict):
            raise ValueError(f"Invalid artifact registry format: {self.path.as_posix()}")
        if not isinstance(data.get("history"), list):
            data["history"] = []
        return data

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        self._require_parent_writer()
        ensure_state_dir(self.root)
        record = {
            "schema_version": SCHEMA_VERSION,
            "artifacts": dict(data.get("artifacts") or {}),
            "history": list(data.get("history") or []),
            "updated_at": _utc_now(),
        }
        atomic_write_json(self.path, record)
        return record

    def _inventory_source_locators(self) -> set[str]:
        inv_path = self.root / STATE_DIR_NAME / "inventory.json"
        inv_data = _load_json_object(inv_path)
        if inv_data is None or not isinstance(inv_data.get("files"), dict):
            return set()
        return {k for k in inv_data["files"] if isinstance(k, str)}

    def register(
        self,
        *,
        artifact_id: str,
        kind: str,
        revision: int,
        locator: str,
        sha256: str | None = None,
        dependencies: list[str] | tuple[str, ...] = (),
        linked_mock_id: str | None = None,
        exposure_rule: str = "public",
        status: str = "active",
        source_locators: set[str] | list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        self._require_parent_writer()
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            raise ValueError("artifact_id must be a non-empty string")
        if not is_valid_deliverable_kind(kind):
            raise ValueError(f"Unsupported deliverable kind: {kind!r}")
        if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
            raise ValueError(f"revision must be a positive integer (got {revision!r})")
        if status not in ARTIFACT_STATUSES:
            raise ValueError(f"Invalid artifact status: {status!r}")
        if not isinstance(exposure_rule, str) or not exposure_rule.strip():
            raise ValueError("exposure_rule must be a non-empty string")

        norm_locator = normalize_rel_posix(locator)

        # Infer or verify linked_mock_id for mock and marking guide kinds
        mock_match = MOCK_FILE_RE.match(kind) or MARKING_FILE_RE.match(kind)
        if mock_match:
            inferred_mock_id = mock_match.group(1)
            if linked_mock_id is None:
                linked_mock_id = inferred_mock_id
            elif linked_mock_id != inferred_mock_id:
                raise ValueError(
                    f"linked_mock_id {linked_mock_id!r} does not match kind {kind!r} ({inferred_mock_id!r})"
                )
        elif kind in {"STUDY_MOCK", "STUDY_MARKING"} and not linked_mock_id:
            raise ValueError(f"linked_mock_id is required for kind {kind!r}")

        if sha256 is None:
            candidate_file = self.root / norm_locator
            if candidate_file.is_file():
                sha256 = sha256_file(candidate_file)
            else:
                raise ValueError(f"sha256 is required when artifact file does not yet exist: {norm_locator}")
        elif not isinstance(sha256, str) or not _SHA256_RE.match(sha256):
            raise ValueError(f"sha256 must be a 64-character lowercase hex digest (got {sha256!r})")

        all_sources = self._inventory_source_locators()
        if source_locators is not None:
            for s in source_locators:
                all_sources.add(normalize_rel_posix(s))
        if norm_locator in all_sources:
            raise LocatorCollisionError(
                f"Artifact locator {norm_locator!r} collides with a source file"
            )

        data = self.load()
        artifacts = data["artifacts"]
        if status in ACTIVE_ARTIFACT_STATUSES:
            for other_id, other in artifacts.items():
                if (
                    other_id != artifact_id
                    and isinstance(other, dict)
                    and other.get("status") in ACTIVE_ARTIFACT_STATUSES
                    and other.get("locator") == norm_locator
                ):
                    raise LocatorCollisionError(
                        f"Artifact locator {norm_locator!r} is already owned by active artifact {other_id!r}"
                    )

        if artifact_id in artifacts:
            data["history"].append(dict(artifacts[artifact_id]))

        entry: dict[str, Any] = {
            "id": artifact_id,
            "kind": kind,
            "revision": revision,
            "locator": norm_locator,
            "sha256": sha256,
            "dependencies": list(dependencies),
            "linked_mock_id": linked_mock_id,
            "exposure_rule": exposure_rule,
            "status": status,
            "updated_at": _utc_now(),
        }
        artifacts[artifact_id] = entry
        self.save(data)
        return entry

    def retire(self, artifact_id: str, *, reason: str = "") -> dict[str, Any]:
        self._require_parent_writer()
        data = self.load()
        if artifact_id not in data["artifacts"]:
            raise KeyError(f"Unknown artifact ID: {artifact_id!r}")
        previous = dict(data["artifacts"][artifact_id])
        data["history"].append(previous)
        updated = dict(previous)
        updated["status"] = "retired"
        updated["retired_reason"] = reason
        updated["updated_at"] = _utc_now()
        data["artifacts"][artifact_id] = updated
        self.save(data)
        return updated

    def get(self, artifact_id: str) -> dict[str, Any] | None:
        entry = self.load()["artifacts"].get(artifact_id)
        return dict(entry) if isinstance(entry, dict) else None

    def list_artifacts(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for entry in self.load()["artifacts"].values():
            if not isinstance(entry, dict):
                continue
            if status is not None and entry.get("status") != status:
                continue
            if kind is not None and entry.get("kind") != kind:
                continue
            results.append(dict(entry))
        return results

    def owned_locators(self, *, include_retired: bool = True) -> set[str]:
        locators: set[str] = set()
        for entry in self.load()["artifacts"].values():
            if not isinstance(entry, dict):
                continue
            loc = entry.get("locator")
            if not isinstance(loc, str):
                continue
            if include_retired or entry.get("status") in ACTIVE_ARTIFACT_STATUSES:
                locators.add(loc)
        return locators
