"""Availability windows, v1.2.0 schedule index, dependency and coverage validation (D11, D14)."""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from scripts import subject_state, synthesis
except ImportError:
    import subject_state
    import synthesis

SCHEDULE_SCHEMA_VERSION = "1.2.0"
VALID_CONTINUITY: frozenset[str] = frozenset({"confirmed", "unconfirmed"})
TASK_KINDS: frozenset[str] = frozenset(
    {"learn", "practice", "practical", "review", "mock", "correction", "diagnostic", "retry"}
)
STUCK_REQUIRED_KINDS: frozenset[str] = frozenset({"learn", "practice", "practical", "retry"})
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_TIMEBOX_RE = re.compile(r"\b(?:[1-9]\d*)\s*(?:min(?:ute)?s?|mn|sec(?:ond(?:e)?)?s?)\b", re.I)
_HHMM_RE = re.compile(r"^(\d{2}):(\d{2})$")
_OFFSET_RE = re.compile(r"^([+-])(\d{2}):(\d{2})$")
_EN_DASH = "\u2013"
_ID_PAT = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_INDEX_CORE_RE = re.compile(
    rf"^- ({_ID_PAT}) \| ({_ID_PAT})/({_ID_PAT}) \| (\d+)\s*[\u2013-]\s*(\d+) \| (\d+) min$"
)
_INDEX_EXTRA_RE = re.compile(rf"^- ({_ID_PAT}) \| extra \| (\d+) min$")
_INDEX_DAY_RE = re.compile(rf"^- ({_ID_PAT}) \| (\d+)/(\d+) min$")
_INDEX_OPTIONAL_RE = re.compile(r"^- \+(\d+) min$")


class ScheduleValidationError(ValueError):
    """Raised when availability windows, schedule index, dependencies, or task rules fail validation."""

    def __init__(self, violations: list[dict[str, Any]]) -> None:
        self.violations = list(violations)
        summary = "; ".join(v.get("message", v.get("code", "validation error")) for v in self.violations)
        super().__init__(summary or "Schedule validation failed")


def _violation(code: str, message: str, **extra: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {"code": code, "message": message}
    rec.update(extra)
    return rec


def _is_int(value: Any) -> bool:
    return type(value) is int


def _parse_tz(tz_name: str) -> timezone | Any:
    cleaned = tz_name.strip()
    if cleaned.upper() in {"UTC", "Z", "GMT"}:
        return timezone.utc
    off = _OFFSET_RE.match(cleaned)
    if off:
        sign = 1 if off.group(1) == "+" else -1
        hours, mins = int(off.group(2)), int(off.group(3))
        if hours > 23 or mins > 59:
            raise ValueError(f"Invalid UTC offset timezone: {tz_name!r}")
        return timezone(timedelta(hours=sign * hours, minutes=sign * mins))
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(cleaned)
    except Exception as exc:
        raise ValueError(f"Unknown or unsupported timezone {tz_name!r}: {exc}") from exc


def _parse_point(value: Any, tz_name: str | None) -> tuple[str, int | datetime]:
    """Parse a clock boundary as ('hhmm', minutes), ('int', minutes), or ('dt', aware datetime)."""
    if _is_int(value):
        return ("int", value)
    if isinstance(value, str):
        text = value.strip()
        m = _HHMM_RE.match(text)
        if m:
            hh, mm = int(m.group(1)), int(m.group(2))
            if (hh == 24 and mm == 0) or (0 <= hh <= 23 and 0 <= mm <= 59):
                return ("hhmm", hh * 60 + mm)
            raise ValueError(f"Invalid HH:MM clock time: {value!r}")
        iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso_text)
        if dt.tzinfo is None:
            if not tz_name:
                raise ValueError(f"Naive datetime {value!r} requires a timezone")
            dt = dt.replace(tzinfo=_parse_tz(tz_name))
        return ("dt", dt)
    raise ValueError(f"Unsupported time boundary value: {value!r}")


def _format_point(kind: str, val: int | datetime) -> int | str:
    if kind == "int":
        return int(val)  # type: ignore[arg-type]
    if kind == "hhmm":
        total = int(val)  # type: ignore[arg-type]
        return f"{total // 60:02d}:{total % 60:02d}"
    return val.isoformat()  # type: ignore[union-attr]


def _diff_minutes(kind: str, start_val: int | datetime, end_val: int | datetime) -> float:
    if kind in {"int", "hhmm"}:
        return float(int(end_val) - int(start_val))  # type: ignore[arg-type]
    delta = end_val - start_val  # type: ignore[operator]
    return delta.total_seconds() / 60.0


def _add_minutes(kind: str, start_val: int | datetime, minutes: int) -> int | datetime:
    if kind in {"int", "hhmm"}:
        return int(start_val) + minutes  # type: ignore[arg-type]
    return start_val + timedelta(minutes=minutes)  # type: ignore[operator]


def _subtract_intervals(
    base_start: int | datetime,
    base_end: int | datetime,
    kind: str,
    blocks: list[tuple[int | datetime, int | datetime]],
) -> tuple[list[tuple[int | datetime, int | datetime]], int]:
    """Subtract half-open deduction intervals from [base_start, base_end), returning remaining slices."""
    clipped: list[tuple[int | datetime, int | datetime]] = []
    for b_start, b_end in blocks:
        s = max(base_start, b_start)  # type: ignore[type-var]
        e = min(base_end, b_end)  # type: ignore[type-var]
        if s < e:  # type: ignore[operator]
            clipped.append((s, e))
    clipped.sort(key=lambda pair: pair[0])  # type: ignore[arg-type,return-value]

    deducted = 0.0
    slices: list[tuple[int | datetime, int | datetime]] = []
    cursor = base_start
    for b_start, b_end in clipped:
        if cursor < b_start:  # type: ignore[operator]
            slices.append((cursor, b_start))
        deducted += _diff_minutes(kind, b_start, b_end)
        if b_end > cursor:  # type: ignore[operator]
            cursor = b_end
    if cursor < base_end:  # type: ignore[operator]
        slices.append((cursor, base_end))
    return slices, int(round(deducted))


def _deduction_intervals(
    raw_win: dict[str, Any],
    w_kind: str,
    w_start: int | datetime,
    w_end: int | datetime,
    tz_name: str | None,
    day_id: str,
    window_id: str,
    violations: list[dict[str, Any]],
) -> tuple[list[tuple[int | datetime, int | datetime]], int, bool]:
    """Parse explicit interval deductions and scalar deductions from a gross window.

    Returns (interval_blocks, scalar_minutes, had_error).
    """
    blocks: list[tuple[int | datetime, int | datetime]] = []
    scalar_min = 0
    had_error = False

    def _consume_item(item: Any, label: str) -> None:
        nonlocal scalar_min, had_error
        if _is_int(item):
            if item < 0:
                violations.append(
                    _violation("invalid_deduction", f"{day_id}/{window_id} {label} must be >= 0.", day_id=day_id, window_id=window_id)
                )
                had_error = True
                return
            scalar_min += item
            return
        if not isinstance(item, dict):
            violations.append(
                _violation("invalid_deduction", f"{day_id}/{window_id} {label} entry must be an object or int.", day_id=day_id, window_id=window_id)
            )
            had_error = True
            return
        if "start" in item or "end" in item:
            if "start" not in item or "end" not in item:
                violations.append(
                    _violation("unpaired_clock", f"{day_id}/{window_id} {label} requires both start and end.", day_id=day_id, window_id=window_id)
                )
                had_error = True
                return
            try:
                sk, sv = _parse_point(item["start"], tz_name)
                ek, ev = _parse_point(item["end"], tz_name)
            except ValueError as exc:
                violations.append(_violation("invalid_clock", f"{day_id}/{window_id} {label}: {exc}", day_id=day_id, window_id=window_id))
                had_error = True
                return
            if sk != ek or sk != w_kind:
                violations.append(
                    _violation("clock_type_mismatch", f"{day_id}/{window_id} {label} clock type does not match window.", day_id=day_id, window_id=window_id)
                )
                had_error = True
                return
            dur = _diff_minutes(sk, sv, ev)
            if dur <= 0 or not float(dur).is_integer():
                violations.append(
                    _violation("invalid_deduction", f"{day_id}/{window_id} {label} must have positive whole-minute duration.", day_id=day_id, window_id=window_id)
                )
                had_error = True
                return
            blocks.append((sv, ev))
        elif "offset_min" in item and ("min" in item or "duration_min" in item):
            off = item["offset_min"]
            dur = item.get("min", item.get("duration_min"))
            if not _is_int(off) or not _is_int(dur) or off < 0 or dur <= 0:
                violations.append(
                    _violation("invalid_deduction", f"{day_id}/{window_id} {label} offset/duration must be whole minutes.", day_id=day_id, window_id=window_id)
                )
                had_error = True
                return
            blocks.append((_add_minutes(w_kind, w_start, off), _add_minutes(w_kind, w_start, off + dur)))
        elif "min" in item or "duration_min" in item:
            dur = item.get("min", item.get("duration_min"))
            if not _is_int(dur) or dur < 0:
                violations.append(
                    _violation("invalid_deduction", f"{day_id}/{window_id} {label} minutes must be >= 0.", day_id=day_id, window_id=window_id)
                )
                had_error = True
                return
            scalar_min += dur
        else:
            violations.append(
                _violation("invalid_deduction", f"{day_id}/{window_id} {label} entry missing start/end or min.", day_id=day_id, window_id=window_id)
            )
            had_error = True

    if raw_win.get("breaks"):
        if not isinstance(raw_win["breaks"], list):
            violations.append(_violation("invalid_deduction", f"{day_id}/{window_id} breaks must be a list.", day_id=day_id, window_id=window_id))
            had_error = True
        else:
            for brk in raw_win["breaks"]:
                _consume_item(brk, "break")
    if "break_min" in raw_win and raw_win["break_min"] is not None:
        _consume_item(raw_win["break_min"], "break_min")
    for key in ("contingency", "buffer"):
        if raw_win.get(key) is not None:
            _consume_item(raw_win[key], key)
    for key in ("contingency_min", "buffer_min"):
        if raw_win.get(key) is not None:
            _consume_item(raw_win[key], key)

    # Reject overlapping deduction intervals so breaks/contingency are never double-subtracted.
    ordered = sorted(blocks, key=lambda pair: pair[0])  # type: ignore[arg-type,return-value]
    for idx in range(1, len(ordered)):
        if ordered[idx][0] < ordered[idx - 1][1]:  # type: ignore[operator]
            violations.append(
                _violation(
                    "overlapping_deduction",
                    f"{day_id}/{window_id} has overlapping break/contingency intervals.",
                    day_id=day_id,
                    window_id=window_id,
                )
            )
            had_error = True
            break

    return blocks, scalar_min, had_error


def _slice_suffix(index: int) -> str:
    if index < 26:
        return chr(ord("a") + index)
    return f"_{index + 1}"


def _clip_to_cutoff(
    w_kind: str,
    w_start: int | datetime,
    w_end: int | datetime,
    cutoff_raw: Any,
    tz_name: str,
    day_id: str,
    win_id: str,
    violations: list[dict[str, Any]],
) -> tuple[int | datetime | None, int | datetime | None, dict[str, Any] | None]:
    """Clip a half-open window [w_start, w_end) against exam_cutoff if provided."""
    if cutoff_raw is None:
        return w_start, w_end, None
    try:
        ck, cv = _parse_point(cutoff_raw, tz_name)
    except ValueError as exc:
        violations.append(_violation("invalid_cutoff", f"{day_id}/{win_id} exam_cutoff: {exc}", day_id=day_id, window_id=win_id))
        return None, None, None
    if ck != w_kind:
        violations.append(
            _violation(
                "cutoff_type_mismatch",
                f"{day_id}/{win_id} exam_cutoff clock type does not match window.",
                day_id=day_id,
                window_id=win_id,
            )
        )
        return None, None, None
    if w_start >= cv:  # type: ignore[operator]
        dropped = int(round(_diff_minutes(w_kind, w_start, w_end)))
        return None, None, {
            "day_id": day_id,
            "window_id": win_id,
            "status": "dropped",
            "clipped_min": dropped,
            "exam_cutoff": _format_point(ck, cv),
        }
    if w_end > cv:  # type: ignore[operator]
        clipped_min = int(round(_diff_minutes(w_kind, cv, w_end)))
        return w_start, cv, {
            "day_id": day_id,
            "window_id": win_id,
            "status": "clipped",
            "clipped_min": clipped_min,
            "original_end": _format_point(w_kind, w_end),
            "clipped_end": _format_point(ck, cv),
            "exam_cutoff": _format_point(ck, cv),
        }
    return w_start, w_end, None


def _check_window_order_and_overlaps(
    windows: list[dict[str, Any]],
    *,
    scope_label: str,
    violations: list[dict[str, Any]],
) -> None:
    """Reject overlapping or out-of-order half-open windows within a day (or globally for ISO datetimes)."""
    prev_kind: str | None = None
    prev_start: int | datetime | None = None
    prev_end: int | datetime | None = None
    prev_ref: str = ""
    for win in windows:
        if "start" not in win or "end" not in win:
            prev_kind = None
            prev_start = None
            prev_end = None
            continue
        w_ref = f"{win['day_id']}/{win['window_id']}"
        wk, ws = _parse_point(win["start"], win["timezone"])
        _, we = _parse_point(win["end"], win["timezone"])
        if prev_kind == wk and prev_end is not None and prev_start is not None:
            if ws < prev_end:  # type: ignore[operator]
                if ws < prev_start:  # type: ignore[operator]
                    violations.append(
                        _violation(
                            "windows_out_of_order",
                            f"{scope_label}: window {w_ref} starts before earlier window {prev_ref}.",
                            day_id=win["day_id"],
                            window_id=win["window_id"],
                            other_window=prev_ref,
                        )
                    )
                else:
                    violations.append(
                        _violation(
                            "overlapping_windows",
                            f"{scope_label}: window {w_ref} overlaps {prev_ref}.",
                            day_id=win["day_id"],
                            window_id=win["window_id"],
                            other_window=prev_ref,
                        )
                    )
        prev_kind, prev_start, prev_end, prev_ref = wk, ws, we, w_ref


def normalize_availability(spec: dict[str, Any], *, raise_on_error: bool = True) -> dict[str, Any]:
    """Normalize raw availability (gross or net, clock or undated) into ordered usable half-open windows."""
    if not isinstance(spec, dict):
        violations = [_violation("invalid_availability", "Availability specification must be a JSON object.")]
        if raise_on_error:
            raise ScheduleValidationError(violations)
        return {"ok": False, "violations": violations, "days": [], "capacity_min": 0}

    violations: list[dict[str, Any]] = []
    clipped_windows: list[dict[str, Any]] = []
    default_tz = spec.get("timezone")
    if default_tz is not None and (not isinstance(default_tz, str) or not default_tz.strip()):
        violations.append(_violation("invalid_timezone", "timezone must be a non-empty string."))
        default_tz = None
    default_mode = str(spec.get("availability_mode") or "").strip().casefold()
    top_cutoff = spec.get("exam_cutoff")
    raw_days = spec.get("days")

    # Support total-only undated budgets (e.g., {"total_min": 180, "timezone": "UTC"}).
    total_only_key = None
    for candidate_key in ("total_min", "total_budget_min"):
        if candidate_key in spec and spec[candidate_key] is not None:
            total_only_key = candidate_key
            break
    if raw_days is None and total_only_key is not None:
        total_val = spec[total_only_key]
        if not _is_int(total_val) or total_val < 0:
            violations.append(_violation("invalid_window_duration", f"{total_only_key} must be a non-negative integer."))
            raw_days = []
        elif total_val == 0:
            raw_days = [{"day_id": "B1", "timezone": default_tz or "UTC", "windows": []}]
        else:
            raw_days = [
                {
                    "day_id": "B1",
                    "timezone": default_tz or "UTC",
                    "windows": [
                        {
                            "window_id": "W1",
                            "net_min": total_val,
                            "timezone": default_tz or "UTC",
                            "continuity": "unconfirmed",
                            "undated": True,
                        }
                    ],
                }
            ]
    elif raw_days is None and isinstance(spec.get("windows"), list):
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in spec["windows"]:
            if not isinstance(item, dict) or not isinstance(item.get("day_id"), str):
                violations.append(_violation("invalid_window", "Each entry in top-level windows must include day_id."))
                continue
            grouped.setdefault(item["day_id"], []).append(item)
        raw_days = [{"day_id": did, "timezone": default_tz, "windows": wins} for did, wins in grouped.items()]

    normalized_days: list[dict[str, Any]] = []
    all_iso_windows: list[dict[str, Any]] = []
    total_gross = 0
    total_deducted = 0
    total_capacity = 0

    if not isinstance(raw_days, list):
        violations.append(_violation("invalid_days", "days must be a list of day window specifications."))
        raw_days = []

    seen_days: set[str] = set()
    for raw_day in raw_days:
        if not isinstance(raw_day, dict):
            violations.append(_violation("invalid_day", "Each day entry must be a JSON object."))
            continue
        day_id = raw_day.get("day_id")
        if not isinstance(day_id, str) or not ID_RE.fullmatch(day_id) or day_id == "extra":
            violations.append(_violation("invalid_day_id", f"Invalid day_id: {day_id!r}."))
            continue
        if day_id in seen_days:
            violations.append(_violation("duplicate_day_id", f"Duplicate day_id: {day_id!r}.", day_id=day_id))
            continue
        seen_days.add(day_id)

        day_tz = raw_day.get("timezone") or default_tz
        day_mode = str(raw_day.get("availability_mode") or default_mode or "net").strip().casefold()
        day_cutoff = raw_day.get("exam_cutoff") if raw_day.get("exam_cutoff") is not None else top_cutoff
        day_wins_raw = raw_day.get("windows")
        if not isinstance(day_wins_raw, list):
            violations.append(_violation("invalid_windows", f"{day_id} windows must be a list.", day_id=day_id))
            continue

        day_windows: list[dict[str, Any]] = []
        day_gross = 0
        day_deducted = 0
        day_cap = 0
        seen_win_ids: set[str] = set()

        for raw_win in day_wins_raw:
            if not isinstance(raw_win, dict):
                violations.append(_violation("invalid_window", f"{day_id} window must be an object.", day_id=day_id))
                continue
            win_id = raw_win.get("window_id")
            if not isinstance(win_id, str) or not ID_RE.fullmatch(win_id) or win_id == "extra":
                violations.append(_violation("invalid_window_id", f"{day_id} has invalid window_id: {win_id!r}.", day_id=day_id))
                continue
            if win_id in seen_win_ids:
                violations.append(
                    _violation("duplicate_window_id", f"{day_id} has duplicate window_id: {win_id!r}.", day_id=day_id, window_id=win_id)
                )
                continue
            seen_win_ids.add(win_id)

            win_tz = raw_win.get("timezone") or day_tz
            if not isinstance(win_tz, str) or not win_tz.strip():
                violations.append(
                    _violation("missing_timezone", f"{day_id}/{win_id} requires a timezone.", day_id=day_id, window_id=win_id)
                )
                continue
            win_tz = win_tz.strip()

            win_mode = str(raw_win.get("availability_mode") or day_mode or "net").strip().casefold()
            has_deduction_fields = any(
                raw_win.get(k) not in (None, [], 0)
                for k in ("breaks", "break_min", "contingency", "buffer", "contingency_min", "buffer_min")
            )
            if (win_mode == "net" or raw_win.get("deducted_once") is True) and has_deduction_fields:
                violations.append(
                    _violation(
                        "double_deduction",
                        f"{day_id}/{win_id} is already marked net and cannot deduct breaks/contingency again.",
                        day_id=day_id,
                        window_id=win_id,
                    )
                )
                continue

            is_undated = bool(raw_win.get("undated") or raw_win.get("total_only"))
            default_cont = "unconfirmed" if is_undated else "confirmed"
            continuity = str(raw_win.get("continuity") or default_cont).strip().casefold()
            if continuity not in VALID_CONTINUITY:
                violations.append(
                    _violation("invalid_continuity", f"{day_id}/{win_id} has invalid continuity {continuity!r}.", day_id=day_id, window_id=win_id)
                )
                continue

            win_cutoff = raw_win.get("exam_cutoff") if raw_win.get("exam_cutoff") is not None else day_cutoff

            has_start = "start" in raw_win and raw_win["start"] is not None
            has_end = "end" in raw_win and raw_win["end"] is not None
            if has_start != has_end:
                violations.append(
                    _violation("unpaired_clock", f"{day_id}/{win_id} must supply both start and end or neither.", day_id=day_id, window_id=win_id)
                )
                continue

            clock_kind: str | None = None
            w_start: int | datetime | None = None
            w_end: int | datetime | None = None
            clock_duration: int | None = None
            if has_start and has_end:
                try:
                    sk, sv = _parse_point(raw_win["start"], win_tz)
                    ek, ev = _parse_point(raw_win["end"], win_tz)
                except ValueError as exc:
                    violations.append(_violation("invalid_clock", f"{day_id}/{win_id}: {exc}", day_id=day_id, window_id=win_id))
                    continue
                if sk != ek:
                    violations.append(
                        _violation("clock_type_mismatch", f"{day_id}/{win_id} start and end must use the same time format.", day_id=day_id, window_id=win_id)
                    )
                    continue
                dur_f = _diff_minutes(sk, sv, ev)
                if dur_f <= 0 or not float(dur_f).is_integer():
                    violations.append(
                        _violation("invalid_window_duration", f"{day_id}/{win_id} clock span must be positive whole minutes.", day_id=day_id, window_id=win_id)
                    )
                    continue
                clock_kind, w_start, w_end, clock_duration = sk, sv, ev, int(dur_f)

            is_gross = win_mode == "gross" or "gross_min" in raw_win or has_deduction_fields
            if is_gross:
                gross_min = raw_win.get("gross_min", clock_duration)
                if not _is_int(gross_min) or gross_min <= 0:
                    violations.append(
                        _violation("invalid_window_duration", f"{day_id}/{win_id} gross_min must be a positive integer.", day_id=day_id, window_id=win_id)
                    )
                    continue
                if clock_duration is not None and gross_min != clock_duration:
                    violations.append(
                        _violation(
                            "clock_duration_mismatch",
                            f"{day_id}/{win_id} gross_min ({gross_min}) does not match clock span ({clock_duration} min).",
                            day_id=day_id,
                            window_id=win_id,
                        )
                    )
                    continue

                if clock_kind is not None and w_start is not None and w_end is not None:
                    interval_blocks, scalar_min, had_err = _deduction_intervals(
                        raw_win, clock_kind, w_start, w_end, win_tz, day_id, win_id, violations
                    )
                    if had_err:
                        continue
                    # Clip to exam_cutoff before finalizing usable slices.
                    c_start, c_end, clip_rec = _clip_to_cutoff(
                        clock_kind, w_start, w_end, win_cutoff, win_tz, day_id, win_id, violations
                    )
                    if clip_rec is not None:
                        clipped_windows.append(clip_rec)
                    if c_start is None or c_end is None:
                        continue
                    eff_gross = int(round(_diff_minutes(clock_kind, c_start, c_end)))

                    if interval_blocks:
                        slices, interval_deducted = _subtract_intervals(c_start, c_end, clock_kind, interval_blocks)
                        total_win_ded = interval_deducted + scalar_min
                        if total_win_ded > eff_gross:
                            violations.append(
                                _violation(
                                    "deduction_exceeds_window",
                                    f"{day_id}/{win_id} deductions ({total_win_ded} min) exceed usable gross window ({eff_gross} min).",
                                    day_id=day_id,
                                    window_id=win_id,
                                )
                            )
                            continue
                        remaining_scalar = scalar_min
                        trimmed_slices: list[tuple[int | datetime, int | datetime]] = []
                        for s_start, s_end in reversed(slices):
                            s_len = int(round(_diff_minutes(clock_kind, s_start, s_end)))
                            if remaining_scalar >= s_len:
                                remaining_scalar -= s_len
                                continue
                            if remaining_scalar > 0:
                                s_end = _add_minutes(clock_kind, s_end, -remaining_scalar)
                                remaining_scalar = 0
                            trimmed_slices.append((s_start, s_end))
                        trimmed_slices.reverse()

                        day_gross += eff_gross
                        day_deducted += total_win_ded
                        for idx, (s_start, s_end) in enumerate(trimmed_slices):
                            net_len = int(round(_diff_minutes(clock_kind, s_start, s_end)))
                            sub_id = win_id if len(trimmed_slices) == 1 else f"{win_id}{_slice_suffix(idx)}"
                            entry = {
                                "day_id": day_id,
                                "window_id": sub_id,
                                "net_min": net_len,
                                "timezone": win_tz,
                                "start": _format_point(clock_kind, s_start),
                                "end": _format_point(clock_kind, s_end),
                                "continuity": continuity,
                                "deducted_once": True,
                                "parent_window_id": win_id,
                            }
                            if win_cutoff is not None:
                                entry["exam_cutoff"] = win_cutoff
                            day_windows.append(entry)
                            if clock_kind == "dt":
                                all_iso_windows.append(entry)
                            day_cap += net_len
                    else:
                        if scalar_min > eff_gross:
                            violations.append(
                                _violation(
                                    "deduction_exceeds_window",
                                    f"{day_id}/{win_id} deductions ({scalar_min} min) exceed usable gross window ({eff_gross} min).",
                                    day_id=day_id,
                                    window_id=win_id,
                                )
                            )
                            continue
                        net_min = eff_gross - scalar_min
                        day_gross += eff_gross
                        day_deducted += scalar_min
                        if net_min > 0:
                            entry = {
                                "day_id": day_id,
                                "window_id": win_id,
                                "net_min": net_min,
                                "timezone": win_tz,
                                "start": _format_point(clock_kind, c_start),
                                "end": _format_point(clock_kind, _add_minutes(clock_kind, c_start, net_min)),
                                "gross_min": eff_gross,
                                "deducted_min": scalar_min,
                                "continuity": continuity,
                                "deducted_once": True,
                            }
                            if win_cutoff is not None:
                                entry["exam_cutoff"] = win_cutoff
                            day_windows.append(entry)
                            if clock_kind == "dt":
                                all_iso_windows.append(entry)
                            day_cap += net_min
                else:
                    interval_blocks, scalar_min, had_err = _deduction_intervals(
                        raw_win, "int", 0, gross_min, win_tz, day_id, win_id, violations
                    )
                    if had_err:
                        continue
                    ded_total = scalar_min
                    if interval_blocks:
                        _, interval_ded = _subtract_intervals(0, gross_min, "int", interval_blocks)
                        ded_total += interval_ded
                    if ded_total > gross_min:
                        violations.append(
                            _violation(
                                "deduction_exceeds_window",
                                f"{day_id}/{win_id} deductions ({ded_total} min) exceed gross window ({gross_min} min).",
                                day_id=day_id,
                                window_id=win_id,
                            )
                        )
                        continue
                    net_min = gross_min - ded_total
                    day_gross += gross_min
                    day_deducted += ded_total
                    if net_min > 0:
                        entry = {
                            "day_id": day_id,
                            "window_id": win_id,
                            "net_min": net_min,
                            "timezone": win_tz,
                            "gross_min": gross_min,
                            "deducted_min": ded_total,
                            "continuity": continuity,
                            "deducted_once": True,
                        }
                        if win_cutoff is not None:
                            entry["exam_cutoff"] = win_cutoff
                        day_windows.append(entry)
                        day_cap += net_min
            else:
                net_min = raw_win.get("net_min", clock_duration)
                if not _is_int(net_min) or net_min <= 0:
                    violations.append(
                        _violation("invalid_window_duration", f"{day_id}/{win_id} net_min must be a positive integer.", day_id=day_id, window_id=win_id)
                    )
                    continue
                if clock_duration is not None and net_min != clock_duration:
                    violations.append(
                        _violation(
                            "clock_duration_mismatch",
                            f"{day_id}/{win_id} net_min ({net_min}) does not match clock span ({clock_duration} min).",
                            day_id=day_id,
                            window_id=win_id,
                        )
                    )
                    continue
                if clock_kind is not None and w_start is not None and w_end is not None:
                    c_start, c_end, clip_rec = _clip_to_cutoff(
                        clock_kind, w_start, w_end, win_cutoff, win_tz, day_id, win_id, violations
                    )
                    if clip_rec is not None:
                        clipped_windows.append(clip_rec)
                    if c_start is None or c_end is None:
                        continue
                    net_min = int(round(_diff_minutes(clock_kind, c_start, c_end)))
                    w_start, w_end = c_start, c_end
                entry = {
                    "day_id": day_id,
                    "window_id": win_id,
                    "net_min": net_min,
                    "timezone": win_tz,
                    "continuity": continuity,
                    "deducted_once": False,
                }
                if clock_kind is not None and w_start is not None and w_end is not None:
                    entry["start"] = _format_point(clock_kind, w_start)
                    entry["end"] = _format_point(clock_kind, w_end)
                if win_cutoff is not None:
                    entry["exam_cutoff"] = win_cutoff
                day_windows.append(entry)
                if clock_kind == "dt":
                    all_iso_windows.append(entry)
                day_gross += net_min
                day_cap += net_min

        _check_window_order_and_overlaps(day_windows, scope_label=day_id, violations=violations)

        total_gross += day_gross
        total_deducted += day_deducted
        total_capacity += day_cap
        day_entry: dict[str, Any] = {
            "day_id": day_id,
            "timezone": day_tz,
            "capacity_min": day_cap,
            "gross_min": day_gross,
            "deducted_min": day_deducted,
            "windows": day_windows,
        }
        if day_cutoff is not None:
            day_entry["exam_cutoff"] = day_cutoff
        normalized_days.append(day_entry)

    if len(all_iso_windows) > 1:
        _check_window_order_and_overlaps(all_iso_windows, scope_label="schedule", violations=violations)

    continuity_unconfirmed = any(
        w.get("continuity") == "unconfirmed" for d in normalized_days for w in d["windows"]
    )
    result: dict[str, Any] = {
        "schema_version": SCHEDULE_SCHEMA_VERSION,
        "ok": not violations,
        "timezone": default_tz,
        "exam_cutoff": top_cutoff,
        "days": normalized_days,
        "gross_min": total_gross,
        "deducted_min": total_deducted,
        "capacity_min": total_capacity,
        "clipped_windows": clipped_windows,
        "continuity_unconfirmed": continuity_unconfirmed,
        "reference_only": total_capacity == 0,
        "violations": violations,
    }
    if raise_on_error and violations:
        raise ScheduleValidationError(violations)
    return result


def _is_extra_task(task: dict[str, Any]) -> bool:
    return task.get("day") == "extra" or task.get("extra") is True


def format_window_boundaries(availability: dict[str, Any]) -> str:
    """Format fixed-time and unconfirmed window boundaries with declared time zones."""
    lines: list[str] = []
    for day in availability.get("days") or ():
        day_id = day["day_id"]
        wins = day.get("windows") or ()
        if not wins:
            lines.append(f"- {day_id} | 0 min | {day.get('timezone') or availability.get('timezone') or 'UTC'}")
            continue
        for win in wins:
            tz = win.get("timezone") or day.get("timezone") or "UTC"
            if "start" in win and "end" in win:
                span = f"{win['start']}{_EN_DASH}{win['end']}"
            else:
                span = "undated"
            cont_suffix = " | continuity: unconfirmed" if win.get("continuity") == "unconfirmed" else ""
            lines.append(f"- {day_id}/{win['window_id']} | {span} | {win['net_min']} min | {tz}{cont_suffix}")
    return "\n".join(lines)


def format_schedule_index(availability: dict[str, Any], tasks: list[dict[str, Any]]) -> str:
    """Render the canonical language-independent v1.2.0 schedule index using en-dashes."""
    lines: list[str] = []
    day_totals: dict[str, int] = {d["day_id"]: 0 for d in availability.get("days") or ()}
    day_caps: dict[str, int] = {d["day_id"]: int(d["capacity_min"]) for d in availability.get("days") or ()}
    optional_total = 0

    for task in tasks:
        if _is_extra_task(task):
            lines.append(f"- {task['id']} | extra | {task['min']} min")
            optional_total += int(task["min"])
        else:
            day_id = task["day"]
            win_id = task["window"]
            start = int(task["start"])
            end = int(task["end"])
            dur = int(task["min"])
            lines.append(f"- {task['id']} | {day_id}/{win_id} | {start}{_EN_DASH}{end} | {dur} min")
            day_totals[day_id] = day_totals.get(day_id, 0) + dur

    for day_id, cap in day_caps.items():
        lines.append(f"- {day_id} | {day_totals.get(day_id, 0)}/{cap} min")
    lines.append(f"- +{optional_total} min")
    return "\n".join(lines)


def parse_schedule_index(text: str) -> dict[str, Any]:
    """Parse canonical v1.2.0 schedule-index lines, accepting either en-dash or ASCII hyphen."""
    core_entries: list[dict[str, Any]] = []
    extra_entries: list[dict[str, Any]] = []
    day_entries: list[dict[str, Any]] = []
    optional_entries: list[int] = []

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        m_core = _INDEX_CORE_RE.match(line)
        if m_core:
            core_entries.append(
                {
                    "id": m_core.group(1),
                    "day": m_core.group(2),
                    "window": m_core.group(3),
                    "start": int(m_core.group(4)),
                    "end": int(m_core.group(5)),
                    "min": int(m_core.group(6)),
                    "line": lineno,
                }
            )
            continue
        m_extra = _INDEX_EXTRA_RE.match(line)
        if m_extra:
            extra_entries.append({"id": m_extra.group(1), "min": int(m_extra.group(2)), "line": lineno})
            continue
        m_day = _INDEX_DAY_RE.match(line)
        if m_day:
            day_entries.append(
                {
                    "day_id": m_day.group(1),
                    "scheduled_min": int(m_day.group(2)),
                    "capacity_min": int(m_day.group(3)),
                    "line": lineno,
                }
            )
            continue
        m_opt = _INDEX_OPTIONAL_RE.match(line)
        if m_opt:
            optional_entries.append(int(m_opt.group(1)))

    return {
        "core": core_entries,
        "extra": extra_entries,
        "days": day_entries,
        "optional": optional_entries,
    }


def validate_schedule_index(
    text: str,
    availability: dict[str, Any],
    tasks: list[dict[str, Any]],
    *,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate that plan text contains an exact v1.2.0 schedule index matching availability and tasks."""
    parsed = parse_schedule_index(text)
    violations: list[dict[str, Any]] = []

    expected_core = [t for t in tasks if not _is_extra_task(t)]
    expected_extra = [t for t in tasks if _is_extra_task(t)]

    # Check duplicate IDs across parsed core and extra entries.
    seen_ids: set[str] = set()
    for entry in parsed["core"] + parsed["extra"]:
        tid = entry["id"]
        if tid in seen_ids:
            violations.append(
                _violation("index_duplicate_id", f"Schedule index duplicates task ID {tid}.", task_id=tid, line=entry["line"])
            )
        seen_ids.add(tid)

    # Check internal span consistency on every parsed core entry.
    for entry in parsed["core"]:
        if entry["end"] <= entry["start"] or entry["min"] != entry["end"] - entry["start"]:
            violations.append(
                _violation(
                    "index_duration_span_mismatch",
                    f"Schedule index entry {entry['id']} has duration {entry['min']} min != {entry['end']}-{entry['start']}.",
                    task_id=entry["id"],
                    line=entry["line"],
                )
            )

    parsed_core = parsed["core"]
    expected_core_ids = [t["id"] for t in expected_core]
    parsed_core_ids = [e["id"] for e in parsed_core]

    if set(expected_core_ids) != set(parsed_core_ids):
        missing = sorted(set(expected_core_ids) - set(parsed_core_ids))
        unexpected = sorted(set(parsed_core_ids) - set(expected_core_ids))
        if missing:
            violations.append(
                _violation("index_missing_task", f"Schedule index missing core task(s): {', '.join(missing)}.", task_ids=missing)
            )
        if unexpected:
            violations.append(
                _violation("index_unexpected_task", f"Schedule index lists unknown core task(s): {', '.join(unexpected)}.", task_ids=unexpected)
            )
    elif len(parsed_core_ids) == len(expected_core_ids) and parsed_core_ids != expected_core_ids:
        violations.append(
            _violation(
                "index_order_mismatch",
                f"Schedule index core task order {parsed_core_ids} does not match approved order {expected_core_ids}.",
            )
        )

    expected_core_by_id = {t["id"]: t for t in expected_core}
    for entry in parsed_core:
        tid = entry["id"]
        exp = expected_core_by_id.get(tid)
        if exp is None:
            continue
        if entry["day"] != exp.get("day") or entry["window"] != exp.get("window"):
            violations.append(
                _violation(
                    "index_window_mismatch",
                    f"Schedule index {tid} maps to {entry['day']}/{entry['window']}, expected {exp.get('day')}/{exp.get('window')}.",
                    task_id=tid,
                    line=entry["line"],
                )
            )
        if entry["start"] != exp.get("start") or entry["end"] != exp.get("end"):
            violations.append(
                _violation(
                    "index_offset_mismatch",
                    f"Schedule index {tid} offsets {entry['start']}\u2013{entry['end']} differ from {exp.get('start')}\u2013{exp.get('end')}.",
                    task_id=tid,
                    line=entry["line"],
                )
            )
        if entry["min"] != exp.get("min"):
            violations.append(
                _violation(
                    "index_duration_mismatch",
                    f"Schedule index {tid} duration {entry['min']} min differs from {exp.get('min')} min.",
                    task_id=tid,
                    line=entry["line"],
                )
            )

    parsed_extra = parsed["extra"]
    expected_extra_ids = [t["id"] for t in expected_extra]
    parsed_extra_ids = [e["id"] for e in parsed_extra]
    if set(expected_extra_ids) != set(parsed_extra_ids):
        missing_ex = sorted(set(expected_extra_ids) - set(parsed_extra_ids))
        unexpected_ex = sorted(set(parsed_extra_ids) - set(expected_extra_ids))
        if missing_ex:
            violations.append(
                _violation("index_missing_extra", f"Schedule index missing extra task(s): {', '.join(missing_ex)}.", task_ids=missing_ex)
            )
        if unexpected_ex:
            violations.append(
                _violation("index_unexpected_extra", f"Schedule index lists unknown extra task(s): {', '.join(unexpected_ex)}.", task_ids=unexpected_ex)
            )
    elif len(parsed_extra_ids) == len(expected_extra_ids) and parsed_extra_ids != expected_extra_ids:
        violations.append(
            _violation(
                "index_order_mismatch",
                f"Schedule index extra task order {parsed_extra_ids} does not match approved order {expected_extra_ids}.",
            )
        )

    expected_extra_by_id = {t["id"]: t for t in expected_extra}
    for entry in parsed_extra:
        tid = entry["id"]
        exp = expected_extra_by_id.get(tid)
        if exp is not None and entry["min"] != exp.get("min"):
            violations.append(
                _violation(
                    "index_duration_mismatch",
                    f"Schedule index extra {tid} duration {entry['min']} min differs from {exp.get('min')} min.",
                    task_id=tid,
                    line=entry["line"],
                )
            )

    # Validate daily summaries and optional total.
    day_totals: dict[str, int] = {d["day_id"]: 0 for d in availability.get("days") or ()}
    day_caps: dict[str, int] = {d["day_id"]: int(d["capacity_min"]) for d in availability.get("days") or ()}
    for t in expected_core:
        did = t.get("day")
        if isinstance(did, str) and did in day_totals and _is_int(t.get("min")):
            day_totals[did] += int(t["min"])
    expected_opt = sum(int(t["min"]) for t in expected_extra if _is_int(t.get("min")))

    seen_day_summary: set[str] = set()
    parsed_day_map: dict[str, dict[str, Any]] = {}
    for entry in parsed["days"]:
        did = entry["day_id"]
        if did in seen_day_summary:
            violations.append(
                _violation("index_duplicate_day", f"Schedule index duplicates daily summary for {did}.", day_id=did, line=entry["line"])
            )
            continue
        seen_day_summary.add(did)
        parsed_day_map[did] = entry

    for did, cap in day_caps.items():
        if did not in parsed_day_map:
            violations.append(
                _violation(
                    "index_missing_day",
                    f"Schedule index missing daily summary '- {did} | {day_totals[did]}/{cap} min'.",
                    day_id=did,
                )
            )
        else:
            p = parsed_day_map[did]
            if p["scheduled_min"] != day_totals[did] or p["capacity_min"] != cap:
                violations.append(
                    _violation(
                        "index_day_summary_mismatch",
                        f"Schedule index daily summary {did} is {p['scheduled_min']}/{p['capacity_min']} min, expected {day_totals[did]}/{cap} min.",
                        day_id=did,
                        line=p["line"],
                    )
                )
    for extra_day in sorted(set(parsed_day_map) - set(day_caps)):
        violations.append(
            _violation("index_unexpected_day", f"Schedule index lists unknown day summary {extra_day}.", day_id=extra_day)
        )

    opt_entries = parsed["optional"]
    if len(opt_entries) != 1:
        violations.append(
            _violation(
                "index_optional_summary_mismatch",
                f"Schedule index must include exactly one optional summary line '- +{expected_opt} min'.",
            )
        )
    elif opt_entries[0] != expected_opt:
        violations.append(
            _violation(
                "index_optional_summary_mismatch",
                f"Schedule index optional total +{opt_entries[0]} min differs from +{expected_opt} min.",
            )
        )

    res = {"ok": not violations, "parsed": parsed, "violations": violations}
    if raise_on_error and violations:
        raise ScheduleValidationError(violations)
    return res


def _task_topics(task: dict[str, Any]) -> list[str]:
    raw = task.get("topics")
    if raw is None:
        raw = task.get("topic_ids")
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return []


def _extract_completed_state(profile: dict[str, Any] | None) -> tuple[set[str], set[str]]:
    """Return (completed_task_ids, satisfied_topics) from profile state."""
    completed_ids: set[str] = set()
    satisfied_topics: set[str] = set()
    if not isinstance(profile, dict):
        return completed_ids, satisfied_topics
    for item in profile.get("completed") or ():
        if isinstance(item, str) and item.strip():
            completed_ids.add(item.strip())
    for item in profile.get("mastered_topics") or ():
        if isinstance(item, str) and item.strip():
            satisfied_topics.add(item.strip())
    for item in profile.get("completed_topics") or ():
        if isinstance(item, str) and item.strip():
            satisfied_topics.add(item.strip())
    for rec in profile.get("completed_records") or ():
        if not isinstance(rec, dict):
            continue
        rid = rec.get("id")
        if isinstance(rid, str) and rid.strip():
            completed_ids.add(rid.strip())
        if str(rec.get("kind") or "").strip().casefold() == "learn":
            for t in rec.get("topics") or rec.get("topic_ids") or ():
                if isinstance(t, str) and t.strip():
                    satisfied_topics.add(t.strip())
    return completed_ids, satisfied_topics


def _build_course_prereq_graph(course_map: dict[str, Any] | None) -> dict[str, set[str]]:
    """Return mapping target_topic -> set of prerequisite topics from course_map."""
    prereqs_of: dict[str, set[str]] = {}
    if not isinstance(course_map, dict):
        return prereqs_of
    for topic in course_map.get("topics") or ():
        if not isinstance(topic, dict):
            continue
        tid = str(topic.get("topic_id") or topic.get("id") or "").strip()
        if not tid:
            continue
        dest = prereqs_of.setdefault(tid, set())
        for p in topic.get("prerequisites") or topic.get("prereq_topics") or ():
            if isinstance(p, str) and p.strip():
                dest.add(p.strip())
    raw_prereqs = course_map.get("prerequisites")
    if isinstance(raw_prereqs, dict):
        for target, items in raw_prereqs.items():
            if not isinstance(target, str) or not target.strip():
                continue
            dest = prereqs_of.setdefault(target.strip(), set())
            for p in items or ():
                if isinstance(p, str) and p.strip():
                    dest.add(p.strip())
    elif isinstance(raw_prereqs, list):
        for edge in raw_prereqs:
            if not isinstance(edge, dict):
                continue
            src = edge.get("from") or edge.get("prereq") or edge.get("source")
            tgt = edge.get("to") or edge.get("topic") or edge.get("target")
            if isinstance(src, str) and isinstance(tgt, str) and src.strip() and tgt.strip():
                prereqs_of.setdefault(tgt.strip(), set()).add(src.strip())
    return prereqs_of


def _course_supports_edge(
    prereqs_of: dict[str, set[str]],
    topics_a: list[str],
    topics_b: list[str],
) -> bool:
    """Return True if some topic in topics_a is a direct or transitive prerequisite of some topic in topics_b."""
    set_a = set(topics_a)
    if not set_a or not topics_b or not prereqs_of:
        return False
    for target in topics_b:
        stack = list(prereqs_of.get(target, ()))
        seen: set[str] = set()
        while stack:
            cur = stack.pop()
            if cur in set_a:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(prereqs_of.get(cur, ()))
    return False


def _find_edge_justification(
    src_id: str,
    dst_task: dict[str, Any],
    chain_ids: list[str],
    chain_justifications: Any,
) -> str | None:
    dst_id = str(dst_task.get("id") or "")
    inline = dst_task.get("chain_justification")
    if isinstance(inline, str) and inline.strip():
        return inline.strip()
    edge_key = f"{src_id}->{dst_id}"
    if isinstance(chain_justifications, dict):
        for key in (edge_key, dst_id):
            val = chain_justifications.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    elif isinstance(chain_justifications, list):
        chain_set = set(chain_ids)
        for item in chain_justifications:
            if not isinstance(item, dict):
                continue
            reason = item.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                continue
            if item.get("edge") == edge_key:
                return reason.strip()
            tasks_ref = item.get("tasks")
            if isinstance(tasks_ref, list) and {str(x) for x in tasks_ref} <= chain_set and dst_id in tasks_ref:
                return reason.strip()
    return None


def _detect_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
    """Find directed cycles in task hard-needs graph (edge: task -> prerequisite)."""
    visiting: set[str] = set()
    visited: set[str] = set()
    cycles: list[list[str]] = []
    seen_sigs: set[tuple[str, ...]] = set()

    def dfs(node: str, stack: list[str]) -> None:
        visiting.add(node)
        stack.append(node)
        for dep in graph.get(node, ()):
            if dep not in graph:
                continue
            if dep in visiting:
                start = stack.index(dep)
                cyc = stack[start:] + [dep]
                sig = tuple(sorted(cyc[:-1]))
                if sig not in seen_sigs:
                    seen_sigs.add(sig)
                    cycles.append(cyc)
            elif dep not in visited:
                dfs(dep, stack)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for node in graph:
        if node not in visited:
            dfs(node, [])
    return cycles


def validate_dependencies(
    tasks: list[dict[str, Any]],
    *,
    profile: dict[str, Any] | None = None,
    course_map: dict[str, Any] | None = None,
    chain_justifications: Any = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate hard needs, soft preferences, prereq_topics, cycles, optional hard prereqs, and suspicious chains."""
    violations: list[dict[str, Any]] = []
    completed_ids, initial_topics = _extract_completed_state(profile)

    task_by_id: dict[str, dict[str, Any]] = {}
    order_index: dict[str, int] = {}
    for idx, task in enumerate(tasks):
        tid = str(task.get("id") or "")
        if tid:
            task_by_id[tid] = task
            order_index[tid] = idx

    # Build hard-dependency graph and detect cycles first.
    hard_graph: dict[str, list[str]] = {}
    for task in tasks:
        tid = str(task.get("id") or "")
        raw_needs = task.get("needs")
        if raw_needs is None:
            needs_list: list[str] = []
        elif isinstance(raw_needs, list) and all(isinstance(x, str) for x in raw_needs):
            needs_list = list(raw_needs)
        else:
            violations.append(_violation("invalid_needs", f"{tid} needs must be a list of task IDs.", task_id=tid))
            needs_list = []
        hard_graph[tid] = needs_list

    cycles = _detect_cycles(hard_graph)
    cyclic_nodes: set[str] = set()
    for cyc in cycles:
        cyclic_nodes.update(cyc)
        violations.append(
            _violation(
                "dependency_cycle",
                f"Cyclic hard dependency detected: {' -> '.join(cyc)}.",
                cycle=cyc,
            )
        )

    known_ids = set(task_by_id) | completed_ids
    core_learned_topics = set(initial_topics)
    all_learned_topics = set(initial_topics)
    seen_scheduled: set[str] = set(completed_ids)

    for task in tasks:
        tid = str(task.get("id") or "")
        is_extra = _is_extra_task(task)
        needs_list = hard_graph.get(tid, [])

        for dep in needs_list:
            if dep not in known_ids:
                violations.append(
                    _violation(
                        "missing_dependency",
                        f"{tid} hard dependency {dep!r} does not exist.",
                        task_id=tid,
                        dependency=dep,
                    )
                )
                continue
            dep_task = task_by_id.get(dep)
            if dep_task is not None and not is_extra and _is_extra_task(dep_task):
                violations.append(
                    _violation(
                        "optional_hard_prereq",
                        f"Core task {tid} cannot depend on optional extra task {dep} via hard needs.",
                        task_id=tid,
                        dependency=dep,
                    )
                )
                continue
            if dep not in seen_scheduled and not (tid in cyclic_nodes and dep in cyclic_nodes):
                violations.append(
                    _violation(
                        "late_dependency",
                        f"{tid} hard dependency {dep} is not completed or scheduled earlier.",
                        task_id=tid,
                        dependency=dep,
                    )
                )

        # Validate soft_needs reference existence only (never blocks order or optionality).
        raw_soft = task.get("soft_needs")
        if raw_soft is not None:
            if not isinstance(raw_soft, list) or not all(isinstance(x, str) for x in raw_soft):
                violations.append(_violation("invalid_soft_needs", f"{tid} soft_needs must be a list of task IDs.", task_id=tid))
            else:
                for sdep in raw_soft:
                    if sdep not in known_ids:
                        violations.append(
                            _violation(
                                "missing_soft_dependency",
                                f"{tid} soft_needs references unknown task {sdep!r}.",
                                task_id=tid,
                                dependency=sdep,
                            )
                        )

        # Validate prereq_topics against mastered_topics, completed_topics, archived learn records, and earlier learn tasks.
        raw_pt = task.get("prereq_topics")
        if raw_pt is not None:
            if not isinstance(raw_pt, list) or not all(isinstance(x, str) for x in raw_pt):
                violations.append(_violation("invalid_prereq_topics", f"{tid} prereq_topics must be a list of topic IDs.", task_id=tid))
            else:
                available_topics = all_learned_topics if is_extra else core_learned_topics
                for topic in raw_pt:
                    if topic not in available_topics:
                        violations.append(
                            _violation(
                                "unsatisfied_prereq_topic",
                                f"{tid} requires topic {topic!r} not covered by mastered_topics, archived completed learn records, or an earlier learn task.",
                                task_id=tid,
                                topic=topic,
                            )
                        )

        # Record topics learned by this task for subsequent tasks.
        seen_scheduled.add(tid)
        if str(task.get("kind") or "").strip().casefold() == "learn":
            learned = _task_topics(task)
            all_learned_topics.update(learned)
            if not is_extra:
                core_learned_topics.update(learned)

    # Detect suspicious single-predecessor consecutive chains (>= 3 tasks) with unsupported cross-topic edges.
    prereqs_of = _build_course_prereq_graph(course_map)
    suspicious_chains: list[dict[str, Any]] = []
    justified_chains: list[dict[str, Any]] = []

    i = 0
    while i < len(tasks):
        run = [tasks[i]]
        j = i + 1
        while j < len(tasks):
            prev_id = str(run[-1].get("id") or "")
            cur_needs = hard_graph.get(str(tasks[j].get("id") or ""), [])
            if len(cur_needs) == 1 and cur_needs[0] == prev_id:
                run.append(tasks[j])
                j += 1
            else:
                break
        if len(run) >= 3:
            chain_ids = [str(t.get("id") or "") for t in run]
            unsupported_edges: list[dict[str, Any]] = []
            justified_edges: list[dict[str, Any]] = []
            for k in range(1, len(run)):
                src_t = run[k - 1]
                dst_t = run[k]
                src_id = str(src_t.get("id") or "")
                dst_id = str(dst_t.get("id") or "")
                topics_a = _task_topics(src_t)
                topics_b = _task_topics(dst_t)
                if not topics_a or not topics_b:
                    continue
                if set(topics_a) & set(topics_b):
                    continue
                if _course_supports_edge(prereqs_of, topics_a, topics_b):
                    continue
                reason = _find_edge_justification(src_id, dst_t, chain_ids, chain_justifications)
                edge_rec = {
                    "from": src_id,
                    "to": dst_id,
                    "from_topics": topics_a,
                    "to_topics": topics_b,
                }
                if reason:
                    edge_rec["reason"] = reason
                    justified_edges.append(edge_rec)
                else:
                    unsupported_edges.append(edge_rec)
            if unsupported_edges:
                chain_rec = {
                    "tasks": chain_ids,
                    "unsupported_edges": unsupported_edges,
                    "justified_edges": justified_edges,
                }
                suspicious_chains.append(chain_rec)
                edges_txt = ", ".join(f"{e['from']}->{e['to']}" for e in unsupported_edges)
                violations.append(
                    _violation(
                        "suspicious_chain",
                        f"Suspicious single-predecessor chain {' -> '.join(chain_ids)} has unsupported cross-topic edge(s) ({edges_txt}); justify, remove, or make soft_needs.",
                        tasks=chain_ids,
                        unsupported_edges=unsupported_edges,
                    )
                )
            elif justified_edges:
                justified_chains.append({"tasks": chain_ids, "justified_edges": justified_edges})
        i = j if len(run) > 1 else i + 1

    res: dict[str, Any] = {
        "ok": not violations,
        "violations": violations,
        "suspicious_chains": suspicious_chains,
        "justified_chains": justified_chains,
    }
    if raise_on_error and violations:
        raise ScheduleValidationError(violations)
    return res


def _is_single_line_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not re.search(r"[\n\r\t]", value)


def validate_task_rules(
    tasks: list[dict[str, Any]],
    *,
    allowed_topics: set[str] | None = None,
    completed_ids: set[str] | None = None,
    diagnostic_allowed: bool | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate task IDs, kinds (incl. practical), demanding flag, stuck recovery time-boxes, and mock pacing."""
    violations: list[dict[str, Any]] = []
    seen_ids: set[str] = set(completed_ids or ())
    prev_order: int | None = None

    for task in tasks:
        if not isinstance(task, dict):
            violations.append(_violation("invalid_task", "Each task must be a JSON object."))
            continue
        tid = task.get("id")
        if not isinstance(tid, str) or not ID_RE.fullmatch(tid):
            violations.append(_violation("invalid_task_id", f"Invalid task ID: {tid!r}."))
            continue
        if tid in seen_ids:
            violations.append(_violation("duplicate_task_id", f"Duplicate or already-completed task ID: {tid}.", task_id=tid))
            continue
        seen_ids.add(tid)

        order_val = task.get("order")
        if order_val is not None:
            if not _is_int(order_val):
                violations.append(_violation("invalid_order", f"{tid} order must be an integer.", task_id=tid))
            elif prev_order is not None and order_val <= prev_order:
                violations.append(_violation("order_not_increasing", f"{tid} order ({order_val}) must exceed {prev_order}.", task_id=tid))
            else:
                prev_order = order_val

        dur = task.get("min")
        if not _is_int(dur) or dur <= 0:
            violations.append(_violation("invalid_duration", f"{tid} min must be a positive integer.", task_id=tid))

        kind = task.get("kind")
        if not isinstance(kind, str) or kind not in TASK_KINDS:
            violations.append(_violation("invalid_kind", f"{tid} has unsupported kind {kind!r}.", task_id=tid))
            kind_str = ""
        else:
            kind_str = kind
        if kind_str == "diagnostic" and diagnostic_allowed is False:
            violations.append(_violation("diagnostic_not_authorized", f"{tid} diagnostic task is not authorized.", task_id=tid))

        demanding = task.get("demanding", False)
        if not isinstance(demanding, bool):
            violations.append(_violation("invalid_demanding", f"{tid} demanding flag must be boolean.", task_id=tid))
            demanding = False

        topics = _task_topics(task)
        if allowed_topics is not None:
            if not topics or not (set(topics) <= allowed_topics):
                violations.append(
                    _violation("topic_outside_scope", f"{tid} topics {topics} are empty or outside approved scope.", task_id=tid)
                )

        stuck_val = task.get("stuck")
        pacing_val = task.get("pacing") if task.get("pacing") is not None else task.get("time_rule")

        if kind_str == "mock":
            if stuck_val is not None and str(stuck_val).strip():
                violations.append(
                    _violation(
                        "mock_stuck_forbidden",
                        f"Closed-book mock {tid} must not include stuck hints; use pacing/time_rule instead.",
                        task_id=tid,
                    )
                )
            if not _is_single_line_text(pacing_val):
                violations.append(
                    _violation(
                        "missing_mock_pacing",
                        f"Closed-book mock {tid} requires a single-line pacing or time_rule instruction.",
                        task_id=tid,
                    )
                )
        elif kind_str in STUCK_REQUIRED_KINDS or demanding:
            if not _is_single_line_text(stuck_val):
                violations.append(
                    _violation(
                        "missing_stuck_recovery",
                        f"{tid} ({kind_str or 'task'}{', demanding' if demanding else ''}) requires a time-boxed stuck recovery instruction.",
                        task_id=tid,
                    )
                )
            elif not _TIMEBOX_RE.search(stuck_val):
                violations.append(
                    _violation(
                        "stuck_not_timeboxed",
                        f"{tid} stuck recovery instruction must include a time-box (e.g. 'After 5 min, ...').",
                        task_id=tid,
                    )
                )
        elif stuck_val is not None and str(stuck_val) != "" and not _is_single_line_text(stuck_val):
            violations.append(
                _violation("invalid_stuck_recovery", f"{tid} stuck instruction must be single-line text.", task_id=tid)
            )

    res = {"ok": not violations, "violations": violations}
    if raise_on_error and violations:
        raise ScheduleValidationError(violations)
    return res


def availability_from_profile(profile: dict[str, Any], *, raise_on_error: bool = True) -> dict[str, Any]:
    """Build normalized availability from a v1.2.0 student profile dict."""
    if isinstance(profile.get("availability"), dict):
        return normalize_availability(profile["availability"], raise_on_error=raise_on_error)
    tz = profile.get("timezone") or "UTC"
    top_cutoff = profile.get("exam_cutoff")
    mode = profile.get("availability_mode")
    if "windows" in profile:
        raw_wins = profile["windows"]
        if isinstance(raw_wins, dict):
            raw_days = [
                {"day_id": did, "timezone": tz, "windows": wins}
                for did, wins in raw_wins.items()
            ]
            spec: dict[str, Any] = {"timezone": tz, "days": raw_days}
        else:
            spec = {"timezone": tz, "windows": raw_wins}
        if top_cutoff is not None:
            spec["exam_cutoff"] = top_cutoff
        if mode is not None:
            spec["availability_mode"] = mode
        return normalize_availability(spec, raise_on_error=raise_on_error)
    for total_key in ("total_min", "total_budget_min"):
        if total_key in profile and profile[total_key] is not None:
            spec = {"timezone": tz, total_key: profile[total_key]}
            if top_cutoff is not None:
                spec["exam_cutoff"] = top_cutoff
            return normalize_availability(spec, raise_on_error=raise_on_error)
    if isinstance(profile.get("days"), list):
        spec = {"timezone": tz, "days": profile["days"]}
        if top_cutoff is not None:
            spec["exam_cutoff"] = top_cutoff
        if mode is not None:
            spec["availability_mode"] = mode
        return normalize_availability(spec, raise_on_error=raise_on_error)
    if isinstance(profile.get("days"), dict):
        raw_days = []
        for did, val in profile["days"].items():
            if _is_int(val) and val == 0:
                raw_days.append({"day_id": did, "timezone": tz, "windows": []})
            elif _is_int(val) and val > 0:
                raw_days.append(
                    {
                        "day_id": did,
                        "timezone": tz,
                        "windows": [
                            {
                                "window_id": "W1",
                                "net_min": val,
                                "timezone": tz,
                                "continuity": "unconfirmed",
                                "undated": True,
                            }
                        ],
                    }
                )
            elif isinstance(val, dict):
                entry = dict(val)
                entry.setdefault("day_id", did)
                raw_days.append(entry)
        spec = {"timezone": tz, "days": raw_days}
        if top_cutoff is not None:
            spec["exam_cutoff"] = top_cutoff
        return normalize_availability(spec, raise_on_error=raise_on_error)
    return normalize_availability({"timezone": tz, "days": []}, raise_on_error=raise_on_error)


def _normalize_tasks_for_traceability(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        copy_t = dict(task)
        if _is_extra_task(task):
            copy_t["extra"] = True
        if not copy_t.get("topic_ids"):
            topics = _task_topics(task)
            if topics:
                copy_t["topic_ids"] = topics
        normalized.append(copy_t)
    return normalized


def is_diagnostic_authorized(value: Any) -> bool:
    """Return True only when diagnostic consent is explicitly True, 'live', or 'self_scored'."""
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().casefold() in {"live", "self_scored"}
    return False


def validate_schedule(
    availability: dict[str, Any],
    tasks_doc: dict[str, Any] | list[dict[str, Any]],
    *,
    plan_text: str | None = None,
    profile: dict[str, Any] | None = None,
    course_map: dict[str, Any] | None = None,
    topic_priorities: dict[str, Any] | None = None,
    omissions: dict[str, dict[str, Any]] | list[dict[str, Any]] | None = None,
    completed_evidence: dict[str, list[str]] | list[dict[str, Any]] | None = None,
    chain_justifications: Any = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate windows, task placement, zero-minute mode, index, dependencies, recovery, and priority coverage."""
    violations: list[dict[str, Any]] = []
    for av_v in availability.get("violations") or ():
        violations.append(dict(av_v))

    days_list = list(availability.get("days") or ())
    day_index_map: dict[str, int] = {}
    day_caps: dict[str, int] = {}
    day_meta: dict[str, dict[str, Any]] = {}
    win_lookup: dict[tuple[str, str], tuple[int, int, dict[str, Any]]] = {}
    all_iso_wins: list[dict[str, Any]] = []
    total_capacity = 0

    for d_idx, day in enumerate(days_list):
        did = day["day_id"]
        day_index_map[did] = d_idx
        day_meta[did] = day
        wins = list(day.get("windows") or ())
        _check_window_order_and_overlaps(wins, scope_label=did, violations=violations)
        d_cap = 0
        for w_idx, win in enumerate(wins):
            wid = win["window_id"]
            if "start" in win and "end" in win:
                try:
                    sk, sv = _parse_point(win["start"], win.get("timezone"))
                    ek, ev = _parse_point(win["end"], win.get("timezone"))
                    if sk == ek and int(round(_diff_minutes(sk, sv, ev))) != win.get("net_min"):
                        violations.append(
                            _violation(
                                "clock_duration_mismatch",
                                f"{did}/{wid} net_min ({win.get('net_min')}) does not match clock span.",
                                day_id=did,
                                window_id=wid,
                            )
                        )
                    if sk == "dt":
                        all_iso_wins.append(win)
                except ValueError as exc:
                    violations.append(_violation("invalid_clock", f"{did}/{wid}: {exc}", day_id=did, window_id=wid))
            net_min = int(win.get("net_min", 0))
            d_cap += net_min
            win_lookup[(did, wid)] = (d_idx, w_idx, win)
        day_caps[did] = d_cap
        total_capacity += d_cap

    if len(all_iso_wins) > 1:
        _check_window_order_and_overlaps(all_iso_wins, scope_label="schedule", violations=violations)

    reference_only = total_capacity == 0

    if isinstance(tasks_doc, list):
        tasks: list[dict[str, Any]] = tasks_doc
        doc_omissions = None
        doc_chain_just = None
    else:
        raw_tasks = tasks_doc.get("tasks")
        tasks = raw_tasks if isinstance(raw_tasks, list) else []
        doc_omissions = tasks_doc.get("omissions")
        doc_chain_just = tasks_doc.get("chain_justifications")

    completed_ids, _ = _extract_completed_state(profile)
    allowed_topics: set[str] | None = None
    diagnostic_allowed: bool | None = None
    if isinstance(profile, dict):
        if "topics" in profile:
            allowed_topics = set(profile.get("topics") or ()) - set(profile.get("excluded") or ())
        if "diagnostic" in profile:
            diagnostic_allowed = is_diagnostic_authorized(profile.get("diagnostic"))

    task_rules_res = validate_task_rules(
        tasks,
        allowed_topics=allowed_topics,
        completed_ids=completed_ids,
        diagnostic_allowed=diagnostic_allowed,
    )
    violations.extend(task_rules_res["violations"])

    day_totals: dict[str, int] = {did: 0 for did in day_caps}
    optional_total = 0
    prev_slot_pos: tuple[int, int] | None = None
    placed_by_win: dict[tuple[str, str], list[tuple[str, int, int]]] = {}
    top_cutoff = availability.get("exam_cutoff")

    for task in tasks:
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "")
        kind = str(task.get("kind") or "")
        dur = task.get("min")
        is_extra = _is_extra_task(task)

        if reference_only:
            if not is_extra:
                violations.append(
                    _violation(
                        "zero_capacity_core_task",
                        f"Zero-minute reference mode forbids scheduled core task {tid}.",
                        task_id=tid,
                    )
                )
            elif kind == "mock":
                violations.append(
                    _violation(
                        "zero_capacity_mock",
                        f"Zero-minute reference mode forbids scheduled mock {tid}.",
                        task_id=tid,
                    )
                )
            if is_extra and _is_int(dur) and dur > 0:
                optional_total += dur
            continue

        if is_extra:
            if any(task.get(k) is not None for k in ("window", "start", "end")):
                violations.append(
                    _violation(
                        "extra_has_window",
                        f"Extra task {tid} must not occupy a core window or start/end offset.",
                        task_id=tid,
                    )
                )
            if _is_int(dur) and dur > 0:
                optional_total += dur
            continue

        did = task.get("day")
        wid = task.get("window")
        if not isinstance(did, str) or not isinstance(wid, str) or (did, wid) not in win_lookup:
            violations.append(
                _violation(
                    "invalid_task_window",
                    f"{tid} references missing usable window {did!r}/{wid!r}.",
                    task_id=tid,
                    day_id=did,
                    window_id=wid,
                )
            )
            continue

        d_idx, w_idx, win = win_lookup[(did, wid)]
        start_off = task.get("start")
        end_off = task.get("end")
        if not _is_int(start_off) or not _is_int(end_off) or start_off < 0 or end_off <= start_off:
            violations.append(
                _violation(
                    "invalid_task_offsets",
                    f"{tid} start/end offsets must be whole minutes with 0 <= start < end.",
                    task_id=tid,
                )
            )
            continue
        if _is_int(dur) and dur != end_off - start_off:
            violations.append(
                _violation(
                    "duration_offset_mismatch",
                    f"{tid} duration ({dur} min) does not equal end-start ({end_off - start_off} min).",
                    task_id=tid,
                )
            )

        win_net = int(win["net_min"])
        if end_off > win_net:
            violations.append(
                _violation(
                    "window_overflow",
                    f"{tid} ({start_off}\u2013{end_off}, {dur} min) does not fit inside {did}/{wid} ({win_net} min).",
                    task_id=tid,
                    day_id=did,
                    window_id=wid,
                )
            )

        if kind == "mock" and win.get("continuity") == "unconfirmed":
            violations.append(
                _violation(
                    "mock_unconfirmed_continuity",
                    f"Authentic mock {tid} cannot be placed in unconfirmed-continuity window {did}/{wid}; confirm a continuous block or use timed practice.",
                    task_id=tid,
                    day_id=did,
                    window_id=wid,
                )
            )

        eff_cutoff = win.get("exam_cutoff")
        if eff_cutoff is None:
            eff_cutoff = day_meta[did].get("exam_cutoff")
        if eff_cutoff is None:
            eff_cutoff = top_cutoff
        if eff_cutoff is not None and "start" in win:
            try:
                wk, ws = _parse_point(win["start"], win.get("timezone"))
                ck, cv = _parse_point(eff_cutoff, win.get("timezone"))
                if wk == ck:
                    task_clock_end = _add_minutes(wk, ws, end_off)
                    if task_clock_end > cv:  # type: ignore[operator]
                        violations.append(
                            _violation(
                                "task_after_cutoff",
                                f"{tid} ends at {_format_point(wk, task_clock_end)}, past exam cutoff {_format_point(ck, cv)}.",
                                task_id=tid,
                                day_id=did,
                                window_id=wid,
                            )
                        )
            except ValueError as exc:
                violations.append(_violation("invalid_cutoff", f"{tid} cutoff check failed: {exc}", task_id=tid))

        slot_pos = (d_idx, w_idx)
        if prev_slot_pos is not None and slot_pos < prev_slot_pos:
            violations.append(
                _violation(
                    "tasks_out_of_order",
                    f"{tid} in {did}/{wid} appears after a task from a later day/window.",
                    task_id=tid,
                    day_id=did,
                    window_id=wid,
                )
            )
        prev_slot_pos = slot_pos

        prev_list = placed_by_win.setdefault((did, wid), [])
        for other_id, o_start, o_end in prev_list:
            if start_off < o_end and o_start < end_off:
                violations.append(
                    _violation(
                        "task_overlap",
                        f"{tid} ({start_off}\u2013{end_off}) overlaps {other_id} ({o_start}\u2013{o_end}) in {did}/{wid}.",
                        task_id=tid,
                        other_task_id=other_id,
                        day_id=did,
                        window_id=wid,
                    )
                )
        if prev_list and start_off < prev_list[-1][1]:
            violations.append(
                _violation(
                    "tasks_out_of_order",
                    f"{tid} (start {start_off}) appears after later task {prev_list[-1][0]} (start {prev_list[-1][1]}) in {did}/{wid}.",
                    task_id=tid,
                    day_id=did,
                    window_id=wid,
                )
            )
        prev_list.append((tid, start_off, end_off))

        if _is_int(dur) and dur > 0:
            day_totals[did] += dur
            if day_totals[did] > day_caps[did]:
                violations.append(
                    _violation(
                        "day_over_budget",
                        f"{did} scheduled total ({day_totals[did]} min) exceeds net capacity ({day_caps[did]} min) at {tid}.",
                        task_id=tid,
                        day_id=did,
                    )
                )

    eff_chain_just = chain_justifications if chain_justifications is not None else doc_chain_just
    dep_res = validate_dependencies(
        tasks,
        profile=profile,
        course_map=course_map,
        chain_justifications=eff_chain_just,
    )
    violations.extend(dep_res["violations"])

    index_res: dict[str, Any] | None = None
    if plan_text is not None:
        index_res = validate_schedule_index(plan_text, availability, tasks)
        violations.extend(index_res["violations"])

    trace_res: dict[str, Any] | None = None
    if topic_priorities is not None:
        eff_omissions = omissions if omissions is not None else doc_omissions
        if eff_omissions is None and isinstance(profile, dict):
            eff_omissions = profile.get("omissions")
        eff_comp = completed_evidence
        if eff_comp is None and isinstance(profile, dict):
            eff_comp = profile.get("completed_evidence")
        trace_res = synthesis.validate_priority_traceability(
            topic_priorities,
            tasks=_normalize_tasks_for_traceability(tasks),
            completed_evidence=eff_comp,
            omissions=eff_omissions,
            raise_on_error=False,
        )
        for tv in trace_res["violations"]:
            if reference_only and tv.get("code") == "uncovered_core_priority":
                continue
            violations.append(dict(tv))

    result: dict[str, Any] = {
        "schema_version": SCHEDULE_SCHEMA_VERSION,
        "ok": not violations,
        "reference_only": reference_only,
        "count": len(tasks),
        "days": day_totals,
        "minutes": sum(day_totals.values()),
        "capacity": total_capacity,
        "optional": optional_total,
        "suspicious_chains": dep_res["suspicious_chains"],
        "justified_chains": dep_res["justified_chains"],
        "index": index_res,
        "traceability": trace_res,
        "violations": violations,
    }
    if raise_on_error and violations:
        raise ScheduleValidationError(violations)
    return result


def _load_optional_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["normalize", "index", "validate"])
    parser.add_argument("--root", default=None, help="Explicit subject root directory.")
    parser.add_argument("--availability", default=None, help="Optional JSON file overriding profile availability.")
    args = parser.parse_args(argv)

    try:
        root = subject_state.resolve_subject_root(args.root)
        ep = root / subject_state.STATE_DIR_NAME
        if args.availability:
            avail_input = json.loads(Path(args.availability).read_text(encoding="utf-8"))
            avail = normalize_availability(avail_input, raise_on_error=False)
            profile = _load_optional_json(ep / "student-profile.json")
        else:
            profile = _load_optional_json(ep / "student-profile.json")
            if profile is None:
                raise FileNotFoundError(f"Missing {(ep / 'student-profile.json').as_posix()}")
            avail = availability_from_profile(profile, raise_on_error=False)

        if args.operation == "normalize":
            print(json.dumps(avail, ensure_ascii=False, indent=2))
            return 0 if avail["ok"] else 1

        tasks_doc = _load_optional_json(ep / "tasks.json") or {"tasks": []}
        if args.operation == "index":
            print(format_schedule_index(avail, tasks_doc.get("tasks") or []))
            return 0 if avail["ok"] else 1

        plan_path = root / "STUDY_PLAN.md"
        plan_text = plan_path.read_text(encoding="utf-8") if plan_path.is_file() else None
        course_map = _load_optional_json(ep / "course-map.json")
        priorities = _load_optional_json(ep / "synthesis" / "topic-priorities.json")
        res = validate_schedule(
            avail,
            tasks_doc,
            plan_text=plan_text,
            profile=profile,
            course_map=course_map,
            topic_priorities=priorities,
            raise_on_error=False,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    except (OSError, ValueError, json.JSONDecodeError, subject_state.UnsafeRootError) as exc:
        print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
