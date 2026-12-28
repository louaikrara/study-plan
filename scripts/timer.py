"""Persist calibrated per-attempt deadlines. Host owns wakeups and cancellation (D05)."""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from pathlib import Path
from typing import Any

try:
    from scripts import subject_state
except ImportError:
    import subject_state

TIMERS_REL_DIR = Path(subject_state.STATE_DIR_NAME) / "timers"
ROOT = TIMERS_REL_DIR

_SPEED_MULTIPLIERS: dict[str, float] = {
    "fast": 0.75,
    "standard": 1.0,
    "slow": 1.4,
}
_EFFORT_MULTIPLIERS: dict[str, float] = {
    "low": 0.85,
    "medium": 1.0,
    "high": 1.35,
    "deep": 1.75,
    "default": 1.15,
}
_CONTENT_CLASS_ALIASES: dict[str, str] = {
    "text": "text",
    "text_pdf": "text",
    "ordinary_text": "text",
    "scan": "ordinary_scan",
    "ordinary_scan": "ordinary_scan",
    "photo": "ordinary_scan",
    "image": "ordinary_scan",
    "dense": "dense_handwritten",
    "handwritten": "dense_handwritten",
    "dense_handwritten": "dense_handwritten",
    "diagram_heavy": "dense_handwritten",
}
_MIN_IDLE_SECONDS = 60
_MIN_HARD_GAP_SECONDS = 60
_DEFAULT_STARTUP_SECONDS = 30.0
_VALID_CLOSE_OUTCOMES = frozenset({"done", "stop", "cancelled", "timed_out"})
_EXAM_WORKER_ROLES = frozenset({"exam_reader", "difficult_scan"})
_RETIRED_WORKER_ROLES = frozenset({"solution_specialist"})


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def write_utf8(path: Path, text: str) -> None:
    subject_state.atomic_write_text(path, text)


def normalize_content_class(content_class: str | None) -> str:
    """Normalize material content class so incompatible workloads never cross-calibrate."""
    if not content_class or not str(content_class).strip():
        return "unspecified"
    key = str(content_class).strip().casefold().replace("-", "_").replace(" ", "_")
    return _CONTENT_CLASS_ALIASES.get(key, key)


def _validate_attempt_id(attempt: str) -> str:
    if not attempt or not all(c.isalnum() or c in "_-" for c in attempt):
        raise ValueError("use a simple unique attempt ID")
    return attempt


def _require_parent_writer(owner_role: str) -> None:
    if owner_role != "parent":
        raise subject_state.WriterOwnershipError(
            f"Only owner_role='parent' may mutate timer state (got {owner_role!r})"
        )


def _timers_dir(root: str | Path | None) -> Path:
    canonical = subject_state.resolve_subject_root(root)
    return canonical / TIMERS_REL_DIR


def cold_start_band(units: float, content_class: str | None = None) -> tuple[int, int]:
    """Return D05 cold-start (idle_seconds, hard_seconds) for standard model, medium effort.

    Bands have zero gaps and accept fractional units:
    - <= 5 units -> (180, 480) (3 / 8 min)
    - > 5 to 9 units -> (300, 900) (5 / 15 min)
    - > 9 units or dense_handwritten -> (480, 1500) (8 / 25 min)
    """
    if isinstance(units, bool) or not isinstance(units, (int, float)) or units <= 0:
        raise ValueError(f"units must be a positive number (got {units!r})")
    norm_class = normalize_content_class(content_class)
    if norm_class == "dense_handwritten" or float(units) > 9.0:
        return (480, 1500)
    if float(units) > 5.0:
        return (300, 900)
    return (180, 480)


def _band_name(units: float, content_class: str | None = None) -> str:
    norm_class = normalize_content_class(content_class)
    if norm_class == "dense_handwritten" or float(units) > 9.0:
        return "heavy"
    if float(units) > 5.0:
        return "standard"
    return "light"


def estimate_budget(
    units: float,
    largest: float | None = None,
    speed: str = "standard",
    effort: str = "default",
    history: list[float] | tuple[float, ...] = (),
    *,
    content_class: str | None = None,
) -> dict[str, Any]:
    """Estimate calibrated idle and hard deadlines plus diagnostic metadata."""
    if isinstance(units, bool) or not isinstance(units, (int, float)) or units <= 0:
        raise ValueError(f"units must be a positive number (got {units!r})")
    eff_largest = float(units) if largest is None else float(largest)
    if eff_largest <= 0 or eff_largest > float(units):
        raise ValueError(f"largest must satisfy 0 < largest <= units (got largest={eff_largest}, units={units})")
    if speed not in _SPEED_MULTIPLIERS:
        raise ValueError(f"unsupported speed: {speed!r}")
    if effort not in _EFFORT_MULTIPLIERS:
        raise ValueError(f"unsupported effort: {effort!r}")

    norm_class = normalize_content_class(content_class)
    band_idle, band_hard = cold_start_band(float(units), norm_class)
    speed_mult = _SPEED_MULTIPLIERS[speed]
    effort_mult = _EFFORT_MULTIPLIERS[effort]
    mult = speed_mult * effort_mult
    startup_s = round(_DEFAULT_STARTUP_SECONDS * speed_mult, 3)

    base_idle = band_idle * mult
    base_hard = band_hard * mult
    prior_rate = max(1.0, (base_hard - startup_s) / max(float(units) * 1.8, 1.0))

    clean_history = [float(x) for x in history if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
    if not clean_history:
        idle = math.ceil(base_idle)
        hard = math.ceil(max(idle + _MIN_HARD_GAP_SECONDS, base_hard))
        return {
            "idle_seconds": idle,
            "hard_seconds": hard,
            "band": _band_name(float(units), norm_class),
            "content_class": norm_class,
            "startup_seconds": startup_s,
            "rate_per_unit": round(prior_rate, 3),
            "largest": eff_largest,
            "cold_start": True,
            "compatible_samples": 0,
        }

    sample_rate = float(statistics.median(clean_history))
    clamped_rate = min(3.0 * prior_rate, max(0.4 * prior_rate, sample_rate))
    weight = min(0.75, len(clean_history) / 6.0)
    rate = prior_rate * (1.0 - weight) + clamped_rate * weight

    hard_from_rate = math.ceil(max(startup_s + float(units) * rate * 1.8, startup_s + _MIN_HARD_GAP_SECONDS))
    hard = math.ceil(max(_MIN_IDLE_SECONDS + _MIN_HARD_GAP_SECONDS, base_hard * (1.0 - weight) + hard_from_rate * weight))
    idle_from_rate = math.ceil(startup_s + 2.0 * eff_largest * rate)
    idle = math.ceil(base_idle * (1.0 - weight) + idle_from_rate * weight)
    idle = max(_MIN_IDLE_SECONDS, min(idle, hard - _MIN_HARD_GAP_SECONDS))
    hard = max(idle + _MIN_HARD_GAP_SECONDS, hard)
    return {
        "idle_seconds": idle,
        "hard_seconds": hard,
        "band": _band_name(float(units), norm_class),
        "content_class": norm_class,
        "startup_seconds": startup_s,
        "rate_per_unit": round(rate, 3),
        "largest": eff_largest,
        "cold_start": False,
        "compatible_samples": len(clean_history),
    }


def budget(
    units: float,
    largest: float,
    speed: str,
    effort: str,
    history: list[float] | tuple[float, ...],
    *,
    content_class: str | None = None,
) -> tuple[int, int]:
    """Return (idle_seconds, hard_seconds), preserving the v1.1.0 tuple contract."""
    est = estimate_budget(
        units,
        largest,
        speed,
        effort,
        history,
        content_class=content_class,
    )
    return (int(est["idle_seconds"]), int(est["hard_seconds"]))


def load_compatible_history(
    timers_path: Path,
    *,
    model: str,
    effort: str,
    content_class: str | None,
) -> list[float]:
    """Collect active seconds/unit from compatible completed runs only.

    Excludes failed/stopped/cancelled/open runs, mismatched models/efforts/content
    classes, human approval wait durations, and explicitly excluded records.
    """
    if not timers_path.is_dir():
        return []
    target_class = normalize_content_class(content_class)
    history: list[float] = []
    for item in sorted(timers_path.glob("*.json")):
        try:
            r = json.loads(item.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(r, dict):
            continue
        if r.get("outcome") != "done":
            continue
        if r.get("exclude_from_calibration") is True or r.get("human_wait_only") is True:
            continue
        if r.get("model") != model or r.get("effort") != effort:
            continue
        if normalize_content_class(r.get("content_class")) != target_class:
            continue
        start = r.get("start")
        end = r.get("end")
        units = r.get("units")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (start, end, units)):
            continue
        if float(units) <= 0:
            continue
        human_wait = float(r.get("human_wait_seconds") or 0.0)
        if human_wait < 0:
            human_wait = 0.0
        active_seconds = (float(end) - float(start)) - human_wait
        if active_seconds <= 0:
            continue
        history.append(active_seconds / float(units))
    return history


def status(d: dict[str, Any], now: float) -> dict[str, Any]:
    """Compute deadline status while keeping hard_epoch and run_ceiling_epoch immovable."""
    soft = float(d["progress"]) + float(d["idle"])
    base_hard = float(d["start"]) + float(d["hard"])
    ceiling = d.get("run_ceiling_epoch")
    has_ceiling = isinstance(ceiling, (int, float)) and not isinstance(ceiling, bool)
    hard = min(base_hard, float(ceiling)) if has_ceiling else base_hard

    outcome = d.get("outcome")
    expired_reason: str | None = None
    if outcome:
        action = str(outcome)
    elif d.get("status") == "timed_out_unconfirmed":
        action = "timed_out_unconfirmed"
        expired_reason = d.get("expired_reason") or "unconfirmed"
    elif now >= hard:
        action = "hard"
        if has_ceiling and now >= float(ceiling) and float(ceiling) <= base_hard:
            expired_reason = "run_ceiling"
        else:
            expired_reason = "hard"
    elif now >= soft:
        action = "idle"
        expired_reason = "idle"
    else:
        action = "continue"

    out: dict[str, Any] = {
        "action": action,
        "next_epoch": min(soft, hard),
        "hard_epoch": hard,
        "idle_seconds": int(d["idle"]),
        "hard_seconds": int(d["hard"]),
        "expired_reason": expired_reason,
        "content_class": normalize_content_class(d.get("content_class")),
        "cold_start": bool(d.get("cold_start", d.get("compatible_samples", 0) == 0)),
        "compatible_samples": int(d.get("compatible_samples", 0)),
    }
    if has_ceiling:
        out["run_ceiling_epoch"] = float(ceiling)
    return out


def arm_timer(
    root: str | Path | None,
    attempt: str,
    *,
    model: str,
    units: float,
    largest: float | None = None,
    speed: str = "standard",
    effort: str = "default",
    content_class: str | None = None,
    role: str | None = None,
    has_exams: bool | None = None,
    now: float | None = None,
    run_ceiling_epoch: float | None = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Arm a new immutable-hard-deadline attempt timer."""
    _require_parent_writer(owner_role)
    _validate_attempt_id(attempt)
    norm_role: str | None = None
    if role is not None and str(role).strip():
        norm_role = str(role).strip().casefold().replace("-", "_").replace(" ", "_")
        if norm_role in _RETIRED_WORKER_ROLES:
            raise ValueError(f"Retired worker role {norm_role!r} cannot arm timers")
        if has_exams is False and norm_role in _EXAM_WORKER_ROLES:
            raise ValueError(f"Cannot arm timer for exam worker role {norm_role!r} when past papers are absent")
    if not model or not str(model).strip():
        raise ValueError("model is required")
    if isinstance(units, bool) or not isinstance(units, (int, float)) or not (0 < float(units) < 1e6):
        raise ValueError("units must be in (0, 1e6)")
    eff_largest = float(units) if largest is None else float(largest)
    if not (0 < eff_largest <= float(units)):
        raise ValueError("largest must be in (0, units]")

    timers_path = _timers_dir(root)
    timers_path.mkdir(parents=True, exist_ok=True)
    path = timers_path / f"{attempt}.json"
    if path.exists():
        raise FileExistsError(f"Attempt timer already exists: {attempt}")

    cur_now = float(time.time() if now is None else now)
    norm_class = normalize_content_class(content_class)
    history = load_compatible_history(
        timers_path,
        model=model,
        effort=effort,
        content_class=norm_class,
    )
    est = estimate_budget(
        float(units),
        eff_largest,
        speed,
        effort,
        history,
        content_class=norm_class,
    )
    record: dict[str, Any] = {
        "attempt": attempt,
        "start": cur_now,
        "progress": cur_now,
        "completed": 0,
        "accepted_chunk_ids": [],
        "idle": est["idle_seconds"],
        "hard": est["hard_seconds"],
        "model": model,
        "speed": speed,
        "effort": effort,
        "content_class": norm_class,
        "band": est["band"],
        "startup_seconds": est["startup_seconds"],
        "units": float(units),
        "largest": eff_largest,
        "cold_start": est["cold_start"],
        "compatible_samples": est["compatible_samples"],
        "human_wait_seconds": 0.0,
    }
    if norm_role is not None:
        record["role"] = norm_role
    if run_ceiling_epoch is not None:
        record["run_ceiling_epoch"] = float(run_ceiling_epoch)
    subject_state.atomic_write_json(path, record)
    return status(record, cur_now)


def load_timer(root: str | Path | None, attempt: str) -> dict[str, Any]:
    _validate_attempt_id(attempt)
    path = _timers_dir(root) / f"{attempt}.json"
    if not path.is_file():
        raise FileNotFoundError(f"unknown attempt: {attempt}")
    return json.loads(path.read_text(encoding="utf-8"))


def record_progress(
    root: str | Path | None,
    attempt: str,
    *,
    completed: int | None = None,
    chunk_id: str | None = None,
    now: float | None = None,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Advance idle expiry strictly on a newly accepted distinct checkpoint.

    Never modifies start, hard, or run_ceiling_epoch.
    """
    _require_parent_writer(owner_role)
    _validate_attempt_id(attempt)
    path = _timers_dir(root) / f"{attempt}.json"
    if not path.is_file():
        raise FileNotFoundError(f"unknown attempt: {attempt}")
    d = json.loads(path.read_text(encoding="utf-8"))
    if "outcome" in d:
        raise RuntimeError(f"attempt closed: {attempt}")
    if d.get("status") == "timed_out_unconfirmed":
        raise RuntimeError(f"attempt is timed_out_unconfirmed: {attempt}")

    cur_now = float(time.time() if now is None else now)
    if cur_now < float(d["progress"]):
        raise ValueError(
            f"delayed progress timestamp {cur_now} precedes last progress {d['progress']}"
        )

    accepted_ids = list(d.get("accepted_chunk_ids") or [])
    if chunk_id is not None:
        cid = str(chunk_id).strip()
        if not cid:
            raise ValueError("chunk_id must be non-empty")
        if cid in accepted_ids:
            # Duplicate chunk notification does NOT advance idle time.
            return {**status(d, cur_now), "idle_advanced": False, "duplicate_chunk": True}
        accepted_ids.append(cid)
        target_completed = len(accepted_ids) if completed is None else max(int(completed), int(d["completed"]) + 1)
    else:
        if completed is None or int(completed) <= int(d["completed"]):
            raise ValueError("only increase after a new saved checkpoint")
        target_completed = int(completed)

    d["progress"] = cur_now
    d["completed"] = target_completed
    d["accepted_chunk_ids"] = accepted_ids
    subject_state.atomic_write_json(path, d)
    return {**status(d, cur_now), "idle_advanced": True, "duplicate_chunk": False}


def check_timer(
    root: str | Path | None,
    attempt: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    d = load_timer(root, attempt)
    cur_now = float(time.time() if now is None else now)
    return status(d, cur_now)


def mark_timer_unconfirmed(
    root: str | Path | None,
    attempt: str,
    *,
    now: float | None = None,
    expired_reason: str = "unconfirmed",
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Keep timer open as timed_out_unconfirmed without recording a false terminal outcome."""
    _require_parent_writer(owner_role)
    _validate_attempt_id(attempt)
    path = _timers_dir(root) / f"{attempt}.json"
    if not path.is_file():
        raise FileNotFoundError(f"unknown attempt: {attempt}")
    d = json.loads(path.read_text(encoding="utf-8"))
    if "outcome" in d:
        raise RuntimeError(f"attempt closed: {attempt}")
    cur_now = float(time.time() if now is None else now)
    d["status"] = "timed_out_unconfirmed"
    d["expired_reason"] = expired_reason
    d["unconfirmed_at"] = cur_now
    subject_state.atomic_write_json(path, d)
    return status(d, cur_now)


def close_timer(
    root: str | Path | None,
    attempt: str,
    *,
    outcome: str = "done",
    now: float | None = None,
    human_wait_seconds: float = 0.0,
    exclude_from_calibration: bool = False,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Close an open attempt timer with its true confirmed terminal outcome."""
    _require_parent_writer(owner_role)
    _validate_attempt_id(attempt)
    if outcome not in _VALID_CLOSE_OUTCOMES:
        raise ValueError(f"unsupported outcome: {outcome!r}")
    if human_wait_seconds < 0:
        raise ValueError("human_wait_seconds must be >= 0")

    path = _timers_dir(root) / f"{attempt}.json"
    if not path.is_file():
        raise FileNotFoundError(f"unknown attempt: {attempt}")
    d = json.loads(path.read_text(encoding="utf-8"))
    if "outcome" in d:
        raise RuntimeError(f"attempt closed: {attempt}")

    cur_now = float(time.time() if now is None else now)
    d["outcome"] = outcome
    d["end"] = cur_now
    d["status"] = outcome
    d["human_wait_seconds"] = round(float(d.get("human_wait_seconds") or 0.0) + float(human_wait_seconds), 6)
    if exclude_from_calibration:
        d["exclude_from_calibration"] = True
    subject_state.atomic_write_json(path, d)
    return status(d, cur_now)


def main(argv: list[str] | None = None) -> None:
    configure_stdio()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("op", choices=["arm", "progress", "check", "done", "stop"])
    p.add_argument("attempt", type=str)
    p.add_argument("--root", default=None, help="Explicit subject root directory")
    p.add_argument("--model", help="provider/model plus exact effort identifier")
    p.add_argument("--speed", choices=["fast", "standard", "slow"], default="standard")
    p.add_argument("--effort", choices=["low", "medium", "high", "deep", "default"], default="default")
    p.add_argument("--content-class", default=None, help="text, ordinary_scan, dense_handwritten, etc.")
    p.add_argument("--role", default=None, help="worker role (course_reader, td_tp_reader, exam_reader, difficult_scan)")
    p.add_argument("--no-exams", action="store_true", help="Disallow arming timers for exam worker roles")
    p.add_argument("--units", type=float)
    p.add_argument("--largest", type=float)
    p.add_argument("--completed", type=int, help="cumulative distinct checkpoints")
    p.add_argument("--chunk-id", default=None, help="newly accepted durable chunk ID")
    p.add_argument("--now", type=float, default=None, help="override current Unix epoch seconds")
    p.add_argument("--run-ceiling", type=float, default=None, help="overall run ceiling Unix epoch seconds")
    p.add_argument("--human-wait-seconds", type=float, default=0.0, help="excluded human wait seconds")
    p.add_argument("--exclude-from-calibration", action="store_true")
    p.add_argument("--owner-role", default="parent", help="writer role (only parent may mutate)")
    a = p.parse_args(argv)

    try:
        _validate_attempt_id(a.attempt)
        now = float(time.time() if a.now is None else a.now)
        if a.op == "arm":
            if not a.model or not a.units or not a.largest or not (0 < a.largest <= a.units < 1e6):
                p.error("need a new ID, --model, --units and --largest within total units")
            res = arm_timer(
                a.root,
                a.attempt,
                model=a.model,
                units=a.units,
                largest=a.largest,
                speed=a.speed,
                effort=a.effort,
                content_class=a.content_class,
                role=a.role,
                has_exams=False if a.no_exams else None,
                now=now,
                run_ceiling_epoch=a.run_ceiling,
                owner_role=a.owner_role,
            )
        elif a.op == "progress":
            res = record_progress(
                a.root,
                a.attempt,
                completed=a.completed,
                chunk_id=a.chunk_id,
                now=now,
                owner_role=a.owner_role,
            )
        elif a.op == "check":
            res = check_timer(a.root, a.attempt, now=now)
        else:
            res = close_timer(
                a.root,
                a.attempt,
                outcome=a.op,
                now=now,
                human_wait_seconds=a.human_wait_seconds,
                exclude_from_calibration=a.exclude_from_calibration,
                owner_role=a.owner_role,
            )
    except (
        subject_state.UnsafeRootError,
        subject_state.WriterOwnershipError,
        FileExistsError,
        FileNotFoundError,
        RuntimeError,
        ValueError,
    ) as exc:
        p.error(str(exc))

    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
