"""Structured Zed Markdown preview verification record and completion gating (#34)."""
from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from scripts import checkpoints, subject_state
except ImportError:
    import checkpoints
    import subject_state

ZED_PREVIEW_SCHEMA_VERSION = subject_state.SCHEMA_VERSION
ZED_PREVIEW_REL = ".exam-prep/planning/zed-preview.json"

VALID_STATUSES: tuple[str, ...] = ("pass", "fail", "unverified")
REQUIRED_CHECKS: tuple[str, ...] = (
    "wide_pane",
    "narrow_pane",
    "formulas",
    "arabic_latin_bidi",
    "ordinary_links",
    "portable_pdf_references",
    "checkbox_toggle",
    "layout_spacing",
)
OPTIONAL_CHECKS: tuple[str, ...] = ("native_pdf_navigation",)
LEGACY_REQUIRED_CHECKS: tuple[str, ...] = (
    "wide_pane",
    "narrow_pane",
    "formulas",
    "arabic_latin_bidi",
    "links_and_pdf_jumps",
    "checkbox_toggle",
    "layout_spacing",
)


class ZedPreviewValidationError(ValueError):
    """Raised when a Zed preview verification record violates the required schema."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors) or "Invalid Zed preview verification record")


def _validate_non_empty_str(value: Any, field: str, errors: list[str]) -> bool:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{field!r} must be a non-empty string.")
        return False
    return True


def _validate_limitation(
    item: Any,
    idx: int,
    errors: list[str],
    *,
    allowed_checks: tuple[str, ...],
) -> None:
    if isinstance(item, str):
        if not item.strip():
            errors.append(f"editor_limitations[{idx}] must be a non-empty string or object.")
        return
    if not isinstance(item, dict):
        errors.append(f"editor_limitations[{idx}] must be a non-empty string or object.")
        return
    _validate_non_empty_str(item.get("description"), f"editor_limitations[{idx}].description", errors)
    for opt_key in ("id", "mitigation", "affected_version"):
        if opt_key in item and item[opt_key] is not None and not isinstance(item[opt_key], str):
            errors.append(f"editor_limitations[{idx}].{opt_key} must be a string when provided.")
    if "affected_checks" in item and item["affected_checks"] is not None:
        affected = item["affected_checks"]
        if not isinstance(affected, list):
            errors.append(f"editor_limitations[{idx}].affected_checks must be a list of check names.")
        else:
            for c_idx, check_name in enumerate(affected):
                if not isinstance(check_name, str) or check_name not in allowed_checks:
                    errors.append(
                        f"editor_limitations[{idx}].affected_checks[{c_idx}] unknown check {check_name!r}; "
                        f"expected one of {allowed_checks}."
                    )


def validate_record(
    record: Any,
    *,
    allow_legacy: bool = True,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate a Zed preview verification record against the current or historical schema."""
    errors: list[str] = []
    schema_mode = "current"
    if not isinstance(record, dict):
        errors.append("Zed preview record must be a JSON object.")
        if raise_on_error:
            raise ZedPreviewValidationError(errors)
        return {"ok": False, "errors": errors, "schema_mode": schema_mode}

    _validate_non_empty_str(record.get("zed_version"), "zed_version", errors)
    _validate_non_empty_str(record.get("platform"), "platform", errors)

    if "schema_version" in record and record["schema_version"] is not None:
        _validate_non_empty_str(record["schema_version"], "schema_version", errors)

    checks = record.get("checks")
    allowed_checks: tuple[str, ...] = REQUIRED_CHECKS + OPTIONAL_CHECKS
    if not isinstance(checks, dict):
        errors.append("'checks' must be an object mapping each required check to a verdict entry.")
    else:
        has_legacy = "links_and_pdf_jumps" in checks
        has_split = any(k in checks for k in ("ordinary_links", "portable_pdf_references", *OPTIONAL_CHECKS))
        if has_legacy and has_split:
            errors.append(
                "checks cannot mix historical 'links_and_pdf_jumps' with split "
                "'ordinary_links'/'portable_pdf_references'/'native_pdf_navigation' checks."
            )
            req_checks = REQUIRED_CHECKS
        elif has_legacy:
            schema_mode = "legacy"
            req_checks = LEGACY_REQUIRED_CHECKS
            allowed_checks = LEGACY_REQUIRED_CHECKS
            if not allow_legacy:
                errors.append(
                    "Fresh Zed preview records must use independent 'ordinary_links' and "
                    "'portable_pdf_references' checks instead of retired 'links_and_pdf_jumps'."
                )
        else:
            req_checks = REQUIRED_CHECKS

        for name in req_checks:
            if name not in checks:
                errors.append(f"checks missing required check {name!r}.")
        for name, entry in checks.items():
            if name not in allowed_checks:
                errors.append(f"checks contains unknown check {name!r}.")
                continue
            if not isinstance(entry, dict):
                errors.append(f"checks.{name} must be an object with 'status' and optional 'note'.")
                continue
            status = entry.get("status")
            if not isinstance(status, str) or status not in VALID_STATUSES:
                errors.append(
                    f"checks.{name}.status must be one of {VALID_STATUSES} (got {status!r})."
                )
            if "note" in entry and entry["note"] is not None and not isinstance(entry["note"], str):
                errors.append(f"checks.{name}.note must be a string.")

    limitations = record.get("editor_limitations")
    if not isinstance(limitations, list):
        errors.append("'editor_limitations' must be a list.")
    else:
        for idx, item in enumerate(limitations):
            _validate_limitation(item, idx, errors, allowed_checks=allowed_checks)

    if "files_checked" in record and record["files_checked"] is not None:
        files_checked = record["files_checked"]
        if not isinstance(files_checked, list):
            errors.append("'files_checked' must be a list of relative file paths.")
        else:
            for idx, fp in enumerate(files_checked):
                _validate_non_empty_str(fp, f"files_checked[{idx}]", errors)

    if "recorded_at" in record and record["recorded_at"] is not None:
        _validate_non_empty_str(record["recorded_at"], "recorded_at", errors)

    result = {"ok": not errors, "errors": errors, "schema_mode": schema_mode}
    if raise_on_error and errors:
        raise ZedPreviewValidationError(errors)
    return result


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_record_path(root: str | Path | None = None, path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    canonical_root = subject_state.resolve_subject_root(root)
    return canonical_root / ZED_PREVIEW_REL


def load_record(root: str | Path | None = None, *, path: str | Path | None = None) -> dict[str, Any]:
    """Load the Zed preview verification JSON record from disk."""
    target = _resolve_record_path(root, path)
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ZedPreviewValidationError(["Zed preview record must be a JSON object."])
    return data


def record_zed_preview(
    root: str | Path,
    *,
    zed_version: str,
    platform: str,
    checks: dict[str, Any],
    editor_limitations: list[Any] | tuple[Any, ...] = (),
    files_checked: list[str] | tuple[str, ...] | None = None,
    recorded_at: str | None = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Validate and atomically write .exam-prep/planning/zed-preview.json."""
    checkpoints.require_parent_writer(owner_role, "zed preview record")
    canonical_root = subject_state.resolve_subject_root(root)
    record: dict[str, Any] = {
        "schema_version": ZED_PREVIEW_SCHEMA_VERSION,
        "zed_version": zed_version,
        "platform": platform,
        "checks": copy.deepcopy(checks),
        "editor_limitations": copy.deepcopy(list(editor_limitations)),
        "recorded_at": recorded_at or _utc_now(),
    }
    if files_checked is not None:
        record["files_checked"] = list(files_checked)

    validate_record(record, allow_legacy=False, raise_on_error=True)

    plan_dir = subject_state.ensure_state_dir(canonical_root) / "planning"
    plan_dir.mkdir(parents=True, exist_ok=True)
    target = plan_dir / "zed-preview.json"
    subject_state.atomic_write_json(target, record)
    return {"ok": True, "path": ZED_PREVIEW_REL, "record": record}


def _gate_result(
    *,
    ok: bool,
    status: str,
    schema_mode: str | None = None,
    errors: list[str] | None = None,
    zed_version: str | None = None,
    platform: str | None = None,
    passed_checks: list[str] | None = None,
    failed_checks: list[str] | None = None,
    unverified_checks: list[str] | None = None,
    optional_passed_checks: list[str] | None = None,
    optional_failed_checks: list[str] | None = None,
    optional_unverified_checks: list[str] | None = None,
    disclosure_required: bool = False,
    disclosure: str | None = None,
    editor_limitations: list[Any] | None = None,
) -> dict[str, Any]:
    return {
        "ok": ok,
        "gate_passed": ok,
        "blocks_completion": not ok,
        "status": status,
        "schema_mode": schema_mode,
        "errors": list(errors or ()),
        "zed_version": zed_version,
        "platform": platform,
        "passed_checks": list(passed_checks or ()),
        "failed_checks": list(failed_checks or ()),
        "unverified_checks": list(unverified_checks or ()),
        "optional_passed_checks": list(optional_passed_checks or ()),
        "optional_failed_checks": list(optional_failed_checks or ()),
        "optional_unverified_checks": list(optional_unverified_checks or ()),
        "disclosure_required": disclosure_required,
        "disclosure": disclosure,
        "editor_limitations": copy.deepcopy(editor_limitations) if isinstance(editor_limitations, list) else [],
    }


def evaluate_record(record: Any) -> dict[str, Any]:
    """Evaluate completion gating for a Zed preview verification record."""
    validation = validate_record(record, allow_legacy=True)
    schema_mode = validation.get("schema_mode", "current")
    if not validation["ok"]:
        return _gate_result(
            ok=False,
            status="invalid_record",
            schema_mode=schema_mode,
            errors=validation["errors"],
            zed_version=record.get("zed_version") if isinstance(record, dict) else None,
            platform=record.get("platform") if isinstance(record, dict) else None,
            editor_limitations=record.get("editor_limitations") if isinstance(record, dict) else [],
        )

    checks: dict[str, dict[str, Any]] = record["checks"]
    zed_version = str(record["zed_version"])
    platform = str(record["platform"])
    limitations = record["editor_limitations"]

    if schema_mode == "legacy":
        passed_checks = [name for name in LEGACY_REQUIRED_CHECKS if checks[name]["status"] == "pass"]
        failed_checks = [name for name in LEGACY_REQUIRED_CHECKS if checks[name]["status"] == "fail"]
        unverified_checks = [name for name in LEGACY_REQUIRED_CHECKS if checks[name]["status"] == "unverified"]
        if failed_checks:
            return _gate_result(
                ok=False,
                status="blocked_failed_checks",
                schema_mode="legacy",
                zed_version=zed_version,
                platform=platform,
                passed_checks=passed_checks,
                failed_checks=failed_checks,
                unverified_checks=unverified_checks,
                editor_limitations=limitations,
            )
        return _gate_result(
            ok=False,
            status="legacy_schema_requires_fresh_record",
            schema_mode="legacy",
            errors=[
                "Historical record uses retired combined 'links_and_pdf_jumps' check; "
                "record a fresh verification with independent 'ordinary_links' and "
                "'portable_pdf_references' checks."
            ],
            zed_version=zed_version,
            platform=platform,
            passed_checks=passed_checks,
            unverified_checks=unverified_checks,
            editor_limitations=limitations,
        )

    passed_checks = [name for name in REQUIRED_CHECKS if checks[name]["status"] == "pass"]
    failed_checks = [name for name in REQUIRED_CHECKS if checks[name]["status"] == "fail"]
    unverified_checks = [name for name in REQUIRED_CHECKS if checks[name]["status"] == "unverified"]
    optional_passed = [name for name in OPTIONAL_CHECKS if name in checks and checks[name]["status"] == "pass"]
    optional_failed = [name for name in OPTIONAL_CHECKS if name in checks and checks[name]["status"] == "fail"]
    optional_unverified = [name for name in OPTIONAL_CHECKS if name in checks and checks[name]["status"] == "unverified"]

    if failed_checks:
        return _gate_result(
            ok=False,
            status="blocked_failed_checks",
            schema_mode="current",
            zed_version=zed_version,
            platform=platform,
            passed_checks=passed_checks,
            failed_checks=failed_checks,
            unverified_checks=unverified_checks,
            optional_passed_checks=optional_passed,
            optional_failed_checks=optional_failed,
            optional_unverified_checks=optional_unverified,
            editor_limitations=limitations,
        )

    disclosure_parts: list[str] = []
    if unverified_checks:
        disclosure_parts.append(
            f"Live Zed Markdown preview remains unverified for: {', '.join(unverified_checks)}"
        )
    if optional_failed:
        disclosure_parts.append(
            f"Optional preview check failed: {', '.join(optional_failed)}"
        )
    if optional_unverified:
        disclosure_parts.append(
            f"Optional preview check remains unverified: {', '.join(optional_unverified)}"
        )

    if disclosure_parts:
        disclosure = f"{'; '.join(disclosure_parts)} (zed_version={zed_version}, platform={platform})."
        return _gate_result(
            ok=True,
            status="pass_with_disclosure",
            schema_mode="current",
            zed_version=zed_version,
            platform=platform,
            passed_checks=passed_checks,
            unverified_checks=unverified_checks,
            optional_passed_checks=optional_passed,
            optional_failed_checks=optional_failed,
            optional_unverified_checks=optional_unverified,
            disclosure_required=True,
            disclosure=disclosure,
            editor_limitations=limitations,
        )

    return _gate_result(
        ok=True,
        status="pass",
        schema_mode="current",
        zed_version=zed_version,
        platform=platform,
        passed_checks=passed_checks,
        optional_passed_checks=optional_passed,
        editor_limitations=limitations,
    )


def evaluate_gate(root: str | Path | None = None, *, path: str | Path | None = None) -> dict[str, Any]:
    """Load and evaluate the completion gate for .exam-prep/planning/zed-preview.json."""
    target = _resolve_record_path(root, path)
    if not target.is_file():
        return _gate_result(
            ok=False,
            status="missing_record",
            errors=[f"Missing Zed preview verification record: {target.as_posix()}"],
        )
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _gate_result(
            ok=False,
            status="invalid_record",
            errors=[f"Could not read Zed preview record: {exc}"],
        )
    return evaluate_record(record)


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))


def _load_json_arg(raw: str) -> Any:
    stripped = raw.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        return json.loads(stripped)
    return json.loads(Path(stripped).read_text(encoding="utf-8"))


def _parse_check_flag(raw: str) -> tuple[str, dict[str, str]]:
    if "=" not in raw:
        raise ValueError(f"Invalid --check value {raw!r}; expected NAME=STATUS or NAME=STATUS:NOTE.")
    name, rest = raw.split("=", 1)
    name = name.strip()
    if ":" in rest:
        status, note = rest.split(":", 1)
    else:
        status, note = rest, ""
    return (name, {"status": status.strip(), "note": note.strip()})


def _parse_limitation_flag(raw: str) -> Any:
    stripped = raw.strip()
    if stripped.startswith("{"):
        return json.loads(stripped)
    return raw


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Write, validate, and gate .exam-prep/planning/zed-preview.json verification records."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_rec = sub.add_parser("record", help="Validate and write .exam-prep/planning/zed-preview.json.")
    p_rec.add_argument("--root", default=None)
    p_rec.add_argument("--input", default=None, help="Path or inline JSON for a complete record.")
    p_rec.add_argument("--zed-version", default=None, dest="zed_version")
    p_rec.add_argument("--platform", default=None)
    default_group = p_rec.add_mutually_exclusive_group()
    default_group.add_argument("--all-pass", action="store_true", dest="all_pass")
    default_group.add_argument("--all-unverified", action="store_true", dest="all_unverified")
    p_rec.add_argument("--note", default="", help="Default note applied with --all-pass or --all-unverified.")
    p_rec.add_argument("--check", action="append", default=[], help="Check override as NAME=STATUS or NAME=STATUS:NOTE.")
    p_rec.add_argument("--limitation", action="append", default=[], dest="limitations", help="Editor limitation string or JSON object.")
    p_rec.add_argument("--file", action="append", default=None, dest="files_checked", help="Relative path checked in Zed preview.")
    p_rec.add_argument("--owner-role", default="parent", dest="owner_role")
    p_rec.add_argument("--json", action="store_true", dest="as_json")

    p_val = sub.add_parser("validate", help="Validate .exam-prep/planning/zed-preview.json schema.")
    p_val.add_argument("--root", default=None)
    p_val.add_argument("--path", default=None)
    p_val.add_argument("--json", action="store_true", dest="as_json")

    p_gate = sub.add_parser("gate", help="Evaluate completion gating from .exam-prep/planning/zed-preview.json.")
    p_gate.add_argument("--root", default=None)
    p_gate.add_argument("--path", default=None)
    p_gate.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            root = subject_state.resolve_subject_root(args.root)
            if args.input is not None:
                data = _load_json_arg(args.input)
                if not isinstance(data, dict):
                    raise ZedPreviewValidationError(["--input payload must be a JSON object."])
                zed_version = args.zed_version if args.zed_version is not None else data.get("zed_version")
                platform = args.platform if args.platform is not None else data.get("platform")
                raw_checks = data.get("checks")
                checks = copy.deepcopy(raw_checks) if isinstance(raw_checks, dict) else raw_checks
                limitations = list(data.get("editor_limitations") or []) if isinstance(data.get("editor_limitations"), list) else data.get("editor_limitations")
                files_checked = args.files_checked if args.files_checked is not None else data.get("files_checked")
                recorded_at = data.get("recorded_at")
            else:
                zed_version = args.zed_version
                platform = args.platform
                checks = {}
                if args.all_pass:
                    checks = {name: {"status": "pass", "note": args.note} for name in REQUIRED_CHECKS}
                elif args.all_unverified:
                    checks = {name: {"status": "unverified", "note": args.note} for name in REQUIRED_CHECKS}
                limitations = []
                files_checked = args.files_checked
                recorded_at = None

            if args.check:
                if not isinstance(checks, dict):
                    checks = {}
                for raw_check in args.check:
                    name, entry = _parse_check_flag(raw_check)
                    checks[name] = entry
            if args.limitations:
                if not isinstance(limitations, list):
                    limitations = []
                limitations.extend(_parse_limitation_flag(raw_lim) for raw_lim in args.limitations)

            saved = record_zed_preview(
                root,
                zed_version=zed_version,
                platform=platform,
                checks=checks,
                editor_limitations=limitations,
                files_checked=files_checked,
                recorded_at=recorded_at,
                owner_role=args.owner_role,
            )
            saved["evaluation"] = evaluate_record(saved["record"])
            _emit(saved, as_json=args.as_json)
            return 0

        if args.command == "validate":
            target = _resolve_record_path(args.root, args.path)
            if not target.is_file():
                _emit(
                    {"ok": False, "errors": [f"Missing Zed preview verification record: {target.as_posix()}"]},
                    as_json=args.as_json,
                )
                return 1
            try:
                record = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                _emit({"ok": False, "errors": [f"Could not read Zed preview record: {exc}"]}, as_json=args.as_json)
                return 1
            res = validate_record(record)
            _emit(res, as_json=args.as_json)
            return 0 if res["ok"] else 1

        if args.command == "gate":
            res = evaluate_gate(args.root, path=args.path)
            _emit(res, as_json=args.as_json)
            return 0 if res["gate_passed"] else 1
    except (
        OSError,
        KeyError,
        ValueError,
        json.JSONDecodeError,
        subject_state.UnsafeRootError,
        subject_state.WriterOwnershipError,
        ZedPreviewValidationError,
    ) as exc:
        if getattr(args, "as_json", False):
            _emit({"ok": False, "error": str(exc)}, as_json=True)
        else:
            print(str(exc), file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
