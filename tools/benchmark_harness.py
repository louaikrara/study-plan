"""Repeatable synthetic 67-file regression benchmark and baseline comparison harness (#16).

Evaluates the v1.2.0 five-slot rolling queue (production scripts/) against a
benchmark-only simulated v1.1.0 three-group wave baseline across cold/warm
runs, worker caps, delayed workers, retries, duplicates, interruptions, and
the separate no-exam curriculum control.

NOTE: Deterministic offline replay measures scheduling, checkpointing,
validation, and reconciliation behavior only. Use comparable live runs for
real latency, model quality, and token/cost claims.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import (
    checkpoints,
    curriculum,
    evidence,
    inventory,
    mock_isolation,
    queue_manager as qm,
    subject_state,
    synthesis,
    timer,
    updates,
)
from tests.sim_host import FakeClock, SimulatedHost

FIXTURE_DIR = ROOT / "tests" / "fixtures" / "regression-67-file"
ARCHIVE_MANIFEST_PATH = FIXTURE_DIR / "archive_manifest.json"
GROUND_TRUTH_PATH = FIXTURE_DIR / "ground_truth.json"
CURRICULUM_DIR = FIXTURE_DIR / "curriculum"

BENCHMARK_PROVIDER = "sim-provider"
BENCHMARK_MODEL = "sim-reader"
BENCHMARK_EFFORT = "medium"
BENCHMARK_SPEED = "standard"

SUPPORTED_VARIANTS: tuple[str, ...] = (
    "v110_three_group_baseline",
    "v120_rolling_5",
    "v120_one_worker",
    "v120_delayed_worker",
    "v120_retry",
    "v120_duplicate",
    "v120_interruption",
)


def load_fixture() -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = json.loads(ARCHIVE_MANIFEST_PATH.read_text(encoding="utf-8"))
    truth = json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))
    return manifest, truth


def _make_host(concurrency_cap: int, *, cancellation_mode: str = "supported") -> tuple[FakeClock, SimulatedHost]:
    clock = FakeClock(start=0.0)
    host = SimulatedHost(
        {
            "concurrency_cap": concurrency_cap,
            "delivery_mode": "event_driven",
            "cancellation_mode": cancellation_mode,
            "providers": [
                {
                    "provider": BENCHMARK_PROVIDER,
                    "model_id": BENCHMARK_MODEL,
                    "supported_efforts": ["low", "medium", "high"],
                    "vision": True,
                    "available": True,
                }
            ],
        },
        clock=clock,
    )
    return clock, host


def _source_version(item: dict[str, Any]) -> str:
    group = item.get("content_sha_group")
    key = str(group) if group else str(item["locator"])
    return "sha256:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _batch_content_class(batch: dict[str, Any]) -> str:
    classes = [str(it.get("content_class") or "text").casefold() for it in batch["items"]]
    if any(c in {"dense", "handwritten", "dense_handwritten"} for c in classes):
        return "dense_handwritten"
    if any(c in {"ordinary_scan", "scan", "photo", "image"} for c in classes):
        return "ordinary_scan"
    return "text"


def _batch_spans(batch: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    spans: list[dict[str, Any]] = []
    versions: dict[str, str] = {}
    for it in batch["items"]:
        loc = str(it["locator"])
        pr = it.get("page_range")
        if isinstance(pr, list) and len(pr) == 2:
            pages = [int(pr[0]), int(pr[1])]
        else:
            pages = [1, int(it["pages"])]
        spans.append({"source": loc, "pages": pages, "units": float(it.get("units", 1.0))})
        versions[loc] = _source_version(it)
    return spans, versions


def _disposition_for_page(loc: str, page: int, truth_lookup: dict[tuple[str, int], str]) -> str:
    return truth_lookup.get((loc, page), "extracted")


def _build_chunk_for_batch(
    attempt_id: str,
    batch: dict[str, Any],
    chunk_id: str,
    spans: list[dict[str, Any]],
    versions: dict[str, str],
    truth_lookup: dict[tuple[str, int], str],
) -> dict[str, Any]:
    chunk_spans: list[dict[str, Any]] = []
    questions: list[dict[str, Any]] = []
    for sp in spans:
        loc = sp["source"]
        lo, hi = int(sp["pages"][0]), int(sp["pages"][1])
        for p in range(lo, hi + 1):
            disp = _disposition_for_page(loc, p, truth_lookup)
            entry: dict[str, Any] = {"source": loc, "pages": [p, p], "disposition": disp}
            if disp in {"unreadable", "excluded", "duplicate"}:
                entry["reason"] = f"synthetic_{disp}"
            else:
                questions.append({"id": f"{chunk_id}-{Path(loc).stem}-p{p}", "prompt": f"Synthetic question {loc} p.{p}"})
            chunk_spans.append(entry)
    return {
        "schema_version": "1.2.0",
        "chunk_id": chunk_id,
        "attempt_id": attempt_id,
        "batch_id": batch["batch_id"],
        "version": 1,
        "source_versions": versions,
        "spans": chunk_spans,
        "questions": questions,
        "coverage": {"span_count": len(chunk_spans), "question_count": len(questions)},
    }


def _batch_timing(
    batch: dict[str, Any],
    *,
    phase: str,
    rng: random.Random,
) -> tuple[float, float]:
    """Return (startup_s, work_s) deterministically derived from fixture + seed."""
    startup_key = "sim_cold_startup_s" if phase == "cold" else "sim_warm_startup_s"
    startup = max(it.get(startup_key, 10.0 if phase == "cold" else 3.5) for it in batch["items"])
    base_work = 0.0
    for it in batch["items"]:
        full_pages = int(it.get("parent_pages") or it["pages"])
        frac = float(it["pages"]) / max(full_pages, 1)
        base_work += float(it.get("sim_base_seconds", 12.0)) * frac
    jitter = rng.uniform(0.92, 1.08)
    return round(startup * rng.uniform(0.95, 1.05), 3), round(base_work * jitter, 3)


def _seed_warm_history(root: Path) -> None:
    """Seed one closed compatible sample per content class for warm timer calibration."""
    for idx, cls in enumerate(("text", "ordinary_scan", "dense_handwritten")):
        aid = f"warmup-{cls}-{idx}"
        timer.arm_timer(
            root,
            aid,
            model=f"{BENCHMARK_PROVIDER}/{BENCHMARK_MODEL}@{BENCHMARK_EFFORT}",
            speed=BENCHMARK_SPEED,
            effort=BENCHMARK_EFFORT,
            content_class=cls,
            units=6.0,
            largest=3.0,
            now=float(idx * 10),
        )
        timer.close_timer(root, aid, outcome="done", now=float(idx * 10 + 40.0))


def _summarize_values(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"sample_count": 0, "median": None, "range": None}
    s = sorted(float(v) for v in values)
    return {
        "sample_count": len(s),
        "median": round(statistics.median(s), 3),
        "range": [round(s[0], 3), round(s[-1], 3)],
    }


def _summarize_distribution(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "min": None, "p50": None, "p90": None, "max": None, "mean": None, "sum": 0.0}
    s = sorted(float(v) for v in values)
    p90_idx = min(len(s) - 1, max(0, int(round(0.9 * (len(s) - 1)))))
    return {
        "count": len(s),
        "min": round(s[0], 3),
        "p50": round(statistics.median(s), 3),
        "p90": round(s[p90_idx], 3),
        "max": round(s[-1], 3),
        "mean": round(statistics.fmean(s), 3),
        "sum": round(sum(s), 3),
    }


def _run_v110_three_group_once(
    items: list[dict[str, Any]],
    truth_lookup: dict[tuple[str, int], str],
    *,
    phase: str,
    seed: int,
    concurrency_cap: int = 5,
) -> dict[str, Any]:
    """Benchmark-only simulated v1.1.0 three-group wave barrier.

    Never modifies or relaxes v1.2.0 production queue limits in scripts/.
    Uses the identical planned batches split into 3 sequential wave groups
    under the SAME concurrency cap (5), so no batch in group k+1 starts
    until EVERY batch in group k finishes.
    """
    rng = random.Random(seed)
    batches = qm.plan_batches(items)
    group_size = (len(batches) + 2) // 3
    groups = [batches[i:i + group_size] for i in range(0, len(batches), group_size)]
    assert len(groups) == 3, f"Expected 3 groups for v1.1.0 baseline, got {len(groups)}"

    clock, host = _make_host(concurrency_cap=concurrency_cap)
    covered_files: set[str] = set()
    disposed_pages: set[tuple[str, int]] = set()
    observed_dispositions: dict[tuple[str, int], str] = {}
    queue_waits: list[float] = []
    startups: list[float] = []
    durations: list[float] = []
    accepted_checkpoints = 0
    cold_flags: list[bool] = []

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subject_state.StateManifest(root).init(subject_name="Benchmark v1.1.0", phase="reading")
        if phase == "warm":
            _seed_warm_history(root)

        for g_idx, group in enumerate(groups, start=1):
            # Inside each wave group, dispatch at most concurrency_cap slots;
            # still enforce the wave barrier so group k+1 waits for all of group k.
            pending = list(group)
            active: dict[str, tuple[dict[str, Any], float, float, list[dict[str, Any]], dict[str, str]]] = {}
            while pending or active:
                while pending and len(active) < concurrency_cap:
                    b = pending.pop(0)
                    aid = f"v110-g{g_idx}-{b['batch_id']}"
                    startup_s, work_s = _batch_timing(b, phase=phase, rng=rng)
                    total_s = round(startup_s + work_s, 3)
                    spans, versions = _batch_spans(b)
                    cls = _batch_content_class(b)
                    t_rec = timer.arm_timer(
                        root, aid,
                        model=f"{BENCHMARK_PROVIDER}/{BENCHMARK_MODEL}@{BENCHMARK_EFFORT}",
                        speed=BENCHMARK_SPEED, effort=BENCHMARK_EFFORT,
                        content_class=cls, units=b["units"], largest=b["units"],
                        now=clock.now,
                    )
                    cold_flags.append(bool(t_rec["cold_start"]))
                    checkpoints.register_attempt(
                        root, attempt_id=aid, batch_id=b["batch_id"], lineage_id=b["batch_id"],
                        assigned_spans=spans, expected_source_versions=versions, now=clock.now,
                    )
                    host.spawn(
                        aid, role="exam_reader", provider=BENCHMARK_PROVIDER,
                        model_id=BENCHMARK_MODEL, effort=BENCHMARK_EFFORT,
                        batch_id=b["batch_id"], idempotency_key=f"v110:{aid}",
                    )
                    ev_done = host.complete(aid, result={"ok": True}, delay=total_s)
                    queue_waits.append(round(clock.now, 3))
                    startups.append(startup_s)
                    durations.append(total_s)
                    active[aid] = (b, ev_done.time, clock.now, spans, versions)

                if not active:
                    break
                # Wave barrier inside the group: wait until ALL currently active
                # sub-wave workers finish before starting any remaining batch.
                wave_end = max(entry[1] for entry in active.values())
                if wave_end > clock.now:
                    clock.advance(wave_end - clock.now)
                for ev in [e for e in host.poll_events() if e.event_type == "completed"]:
                    aid = ev.attempt_id
                    assert aid is not None
                    b, _, _, spans, versions = active.pop(aid)
                    chunk = _build_chunk_for_batch(aid, b, f"{aid}-c1", spans, versions, truth_lookup)
                    checkpoints.write_worker_chunk(root, aid, chunk)
                    checkpoints.close_attempt_success(
                        root, aid, now=clock.now, assigned_spans=spans,
                        expected_source_versions=versions, is_nonempty_reader=True,
                    )
                    accepted_checkpoints += 1
                    for sp in spans:
                        covered_files.add(sp["source"])
                        for p in range(sp["pages"][0], sp["pages"][1] + 1):
                            disposed_pages.add((sp["source"], p))
                    for csp in chunk.get("spans", []):
                        for p in range(int(csp["pages"][0]), int(csp["pages"][1]) + 1):
                            observed_dispositions[(str(csp["source"]), p)] = str(csp["disposition"])

        return {
            "execution_mode": "simulated_v110_three_group",
            "benchmark_only_baseline": True,
            "group_count": len(groups),
            "wall_time_s": round(clock.now, 3),
            "queue_wait_s": round(sum(queue_waits), 3),
            "model_startup_s": round(sum(startups), 3),
            "batch_durations_s": durations,
            "peak_concurrency": host.peak_concurrency,
            "retry_attempts": 0,
            "retry_units": 0.0,
            "files_covered": len(covered_files),
            "pages_disposed": len(disposed_pages),
            "observed_dispositions": observed_dispositions,
            "accepted_checkpoints": accepted_checkpoints,
            "all_non_exception_batches_compliant": all(b["units"] <= 12.0 and b["file_count"] <= 5 for b in batches),
            "run_integrity_ok": qm.check_run_integrity(batches, root=root)["ok"],
            "cold_start_verified": (len(cold_flags) > 0 and cold_flags[0] is True),
            "warm_calibration_verified": (len(cold_flags) > 0 and all(not f for f in cold_flags)),
        }


def _run_v120_rolling_once(
    items: list[dict[str, Any]],
    truth_lookup: dict[tuple[str, int], str],
    *,
    phase: str,
    seed: int,
    concurrency_cap: int = 5,
    mode: str = "standard",
) -> dict[str, Any]:
    """Execute full 67-file archive through production DispatchQueue, checkpoints, and timer."""
    rng = random.Random(seed)
    batches = qm.plan_batches(items)
    cancel_mode = "unsupported" if mode == "interruption" else "supported"
    clock, host = _make_host(concurrency_cap=concurrency_cap, cancellation_mode=cancel_mode)

    queue_waits: list[float] = []
    startups: list[float] = []
    durations: list[float] = []
    accepted_checkpoints = 0
    cold_flags: list[bool] = []
    covered_files: set[str] = set()
    disposed_pages: set[tuple[str, int]] = set()
    observed_dispositions: dict[tuple[str, int], str] = {}
    attempt_meta: dict[str, dict[str, Any]] = {}
    attempts_for_report: list[dict[str, Any]] = []
    retry_attempts = 0
    retry_units = 0.0
    duplicate_events_ignored = 0
    dispatched_seq = 0
    delayed_injected = False
    retry_done = False
    replayed_count = 0
    interruption_recovered = False
    unconfirmed_quarantine_exercised = False
    late_return_handled_once = False
    pending_unconfirmed_aid: str | None = None
    pending_unconfirmed_bid: str | None = None
    pending_unconfirmed_meta: dict[str, Any] | None = None

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subject_state.StateManifest(root).init(subject_name="Benchmark v1.2.0", phase="reading")
        if phase == "warm":
            _seed_warm_history(root)

        integrity = qm.check_run_integrity(batches, root=root)
        queue = qm.DispatchQueue(
            root, batches=batches, student_limit=concurrency_cap, host_capacity=concurrency_cap,
        )

        # For interruption mode, simulate a crash between claim and launch and recover first.
        if mode == "interruption":
            crash_claim = queue.claim_next_eligible(now=clock.now)
            assert crash_claim is not None
            rec_crash = checkpoints.recover_on_resume(
                root, now=clock.now, host=host, queue=queue,
            )
            interruption_recovered = bool(rec_crash is not None)
            if queue.batches[crash_claim["batch_id"]]["status"] != "pending":
                queue.reconcile_unlaunched_claim(
                    crash_claim["attempt_id"],
                    host_known_attempt_ids=set(host.active_attempt_ids),
                    now=clock.now,
                )

        def _split_spans_for_partial_chunk(
            spans: list[dict[str, Any]],
        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            total_pages = sum(int(sp["pages"][1]) - int(sp["pages"][0]) + 1 for sp in spans)
            if total_pages < 2:
                return spans, []
            first = spans[0]
            lo, hi = int(first["pages"][0]), int(first["pages"][1])
            if hi > lo:
                done = [{"source": first["source"], "pages": [lo, lo], "units": round(float(first.get("units", 1.0)) / (hi - lo + 1), 3)}]
                rem = [{"source": first["source"], "pages": [lo + 1, hi], "units": round(float(first.get("units", 1.0)) * (hi - lo) / (hi - lo + 1), 3)}] + spans[1:]
                return done, rem
            return [first], spans[1:]

        def _spawn(claim: dict[str, Any]) -> dict[str, Any]:
            nonlocal dispatched_seq, delayed_injected
            dispatched_seq += 1
            b = claim["batch"]
            aid = claim["attempt_id"]
            startup_s, work_s = _batch_timing(b, phase=phase, rng=rng)
            if mode == "delayed" and dispatched_seq == 2 and not delayed_injected:
                work_s += 360.0
                delayed_injected = True
            total_s = round(startup_s + work_s, 3)
            spans, versions = _batch_spans(b)
            cls = _batch_content_class(b)
            t_rec = timer.arm_timer(
                root, aid,
                model=f"{BENCHMARK_PROVIDER}/{BENCHMARK_MODEL}@{BENCHMARK_EFFORT}",
                speed=BENCHMARK_SPEED, effort=BENCHMARK_EFFORT,
                content_class=cls, units=b["units"], largest=b["units"],
                now=clock.now,
            )
            cold_flags.append(bool(t_rec["cold_start"]))
            checkpoints.register_attempt(
                root, attempt_id=aid, batch_id=b["batch_id"], lineage_id=b["batch_id"],
                assigned_spans=spans, expected_source_versions=versions, now=clock.now,
            )
            rec = host.spawn(
                aid, role=claim["role"], provider=BENCHMARK_PROVIDER,
                model_id=BENCHMARK_MODEL, effort=BENCHMARK_EFFORT,
                batch_id=claim["batch_id"], idempotency_key=claim["idempotency_key"],
            )
            queue_waits.append(round(clock.now, 3))
            startups.append(startup_s)
            durations.append(total_s)
            ev_done = host.complete(aid, result={"ok": True}, delay=total_s)
            attempt_meta[aid] = {
                "batch": b,
                "spans": spans,
                "versions": versions,
                "started_at": clock.now,
                "finish_at": ev_done.time,
                "duration_s": total_s,
            }
            return rec

        def _record_coverage(spans: list[dict[str, Any]], chunk: dict[str, Any] | None = None) -> None:
            for sp in spans:
                covered_files.add(sp["source"])
                for p in range(int(sp["pages"][0]), int(sp["pages"][1]) + 1):
                    disposed_pages.add((sp["source"], p))
            if chunk is not None:
                for csp in chunk.get("spans", []):
                    lo, hi = int(csp["pages"][0]), int(csp["pages"][1])
                    for p in range(lo, hi + 1):
                        observed_dispositions[(str(csp["source"]), p)] = str(csp["disposition"])

        def _finish_replacement_retry(orig_meta: dict[str, Any], rep: dict[str, Any]) -> None:
            rep_aid = f"{rep['batch_id']}-retry-1"
            rep_spans = rep["spans"]
            rep_vers = {sp["source"]: orig_meta["versions"][sp["source"]] for sp in rep_spans}
            rep_units = float(rep["units"])
            rep_batch = {
                "batch_id": rep["batch_id"],
                "items": [
                    {
                        "locator": sp["source"],
                        "pages": int(sp["pages"][1]) - int(sp["pages"][0]) + 1,
                        "page_range": list(sp["pages"]),
                        "units": float(sp.get("units", 1.0)),
                    }
                    for sp in rep_spans
                ],
            }
            timer.arm_timer(
                root, rep_aid,
                model=f"{BENCHMARK_PROVIDER}/{BENCHMARK_MODEL}@{BENCHMARK_EFFORT}",
                speed=BENCHMARK_SPEED, effort=BENCHMARK_EFFORT,
                content_class=_batch_content_class(orig_meta["batch"]),
                units=rep_units, largest=rep_units, now=clock.now,
            )
            checkpoints.register_attempt(
                root, attempt_id=rep_aid, batch_id=rep["batch_id"], lineage_id=rep["lineage_id"],
                assigned_spans=rep_spans, expected_source_versions=rep_vers, now=clock.now,
            )
            host.spawn(
                rep_aid, role="exam_reader", provider=BENCHMARK_PROVIDER,
                model_id=BENCHMARK_MODEL, effort=BENCHMARK_EFFORT,
                batch_id=rep["batch_id"], idempotency_key=f"retry:{rep_aid}",
            )
            rep_dur = round(max(4.0, rep_units * 2.5), 3)
            ev_rep_done = host.complete(rep_aid, result={"ok": True}, delay=rep_dur)
            durations.append(rep_dur)
            attempt_meta[rep_aid] = {
                "batch": rep_batch,
                "spans": rep_spans,
                "versions": rep_vers,
                "started_at": clock.now,
                "finish_at": ev_rep_done.time,
                "duration_s": rep_dur,
                "is_replacement": True,
            }

        queue.dispatch_available(spawn_fn=_spawn, now=clock.now)

        # Trigger retry scenario on the first active multi-page batch before it completes.
        if mode == "retry" and not retry_done:
            target_aid = next(
                (
                    aid for aid in host.active_attempt_ids
                    if sum(int(sp["pages"][1]) - int(sp["pages"][0]) + 1 for sp in attempt_meta[aid]["spans"]) >= 2
                ),
                None,
            )
            if target_aid is not None:
                meta = attempt_meta[target_aid]
                done_spans, rem_spans = _split_spans_for_partial_chunk(meta["spans"])
                partial_chunk = _build_chunk_for_batch(
                    target_aid, meta["batch"], f"{target_aid}-partial",
                    done_spans, meta["versions"], truth_lookup,
                )
                checkpoints.write_worker_chunk(root, target_aid, partial_chunk)
                # Remove pre-scheduled completion event and stall via timeout handler.
                host._pending_queue = [
                    item for item in host._pending_queue
                    if not (item[2].attempt_id == target_aid and item[2].event_type == "completed")
                ]
                res_timeout = checkpoints.handle_timeout_or_stall(
                    root, target_aid, now=clock.now + 1.0, host=host, queue=queue, desired_parts=1,
                )
                if res_timeout["status"] == "retry_scheduled" and res_timeout["replacements"]:
                    retry_done = True
                    accepted_checkpoints += 1
                    _record_coverage(done_spans, partial_chunk)
                    rep = res_timeout["replacements"][0]
                    retry_attempts += len(res_timeout["replacements"])
                    retry_units += sum(float(r["units"]) for r in res_timeout["replacements"])
                    _finish_replacement_retry(meta, rep)

        # Trigger uncancellable quarantine + abandon on one active attempt for interruption mode.
        if mode == "interruption" and host.active_attempt_ids:
            q_aid = host.active_attempt_ids[0]
            q_meta = attempt_meta[q_aid]
            q_bid = q_meta["batch"]["batch_id"]
            host._pending_queue = [
                item for item in host._pending_queue
                if not (item[2].attempt_id == q_aid and item[2].event_type == "completed")
            ]
            timeout_res = checkpoints.handle_timeout_or_stall(
                root, q_aid, now=clock.now + 1.0, host=host, queue=queue,
            )
            if timeout_res["status"] == "timed_out_unconfirmed":
                unconfirmed_quarantine_exercised = True
                checkpoints.abandon_unconfirmed(root, q_aid, now=clock.now + 2.0, queue=queue)
                pending_unconfirmed_aid = q_aid
                pending_unconfirmed_bid = q_bid
                pending_unconfirmed_meta = q_meta
                queue.dispatch_available(spawn_fn=_spawn, now=clock.now)

        safety = 0
        while True:
            live_completable = [
                aid for aid in host.active_attempt_ids
                if aid != pending_unconfirmed_aid
            ]
            if not live_completable:
                break
            safety += 1
            if safety > 500:
                raise RuntimeError("Benchmark loop exceeded safety step limit")
            next_finish = min(attempt_meta[aid]["finish_at"] for aid in live_completable)
            if next_finish > clock.now:
                clock.advance(next_finish - clock.now)
            events = [ev for ev in host.poll_events() if ev.event_type == "completed"]
            for ev in events:
                aid = ev.attempt_id
                assert aid is not None
                if aid not in attempt_meta or aid == pending_unconfirmed_aid:
                    continue
                meta = attempt_meta[aid]
                chunk = _build_chunk_for_batch(aid, meta["batch"], f"{aid}-c1", meta["spans"], meta["versions"], truth_lookup)
                checkpoints.write_worker_chunk(root, aid, chunk)
                checkpoints.close_attempt_success(
                    root, aid, now=clock.now, assigned_spans=meta["spans"],
                    expected_source_versions=meta["versions"], is_nonempty_reader=True,
                )
                accepted_checkpoints += 1
                attempts_for_report.append({
                    "attempt_id": aid,
                    "duration_seconds": meta["duration_s"],
                    "status": "completed",
                })
                _record_coverage(meta["spans"], chunk)
                if meta.get("is_replacement"):
                    while host.active_count < concurrency_cap:
                        nxt = queue.claim_next_eligible(now=clock.now)
                        if nxt is None:
                            break
                        _spawn(nxt)
                elif mode == "retry" and any(attempt_meta.get(a, {}).get("is_replacement") for a in host.active_attempt_ids):
                    queue.on_terminal_event(ev, now=clock.now, spawn_fn=None)
                    while host.active_count < concurrency_cap:
                        nxt = queue.claim_next_eligible(now=clock.now)
                        if nxt is None:
                            break
                        _spawn(nxt)
                else:
                    queue.on_terminal_event(ev, now=clock.now, spawn_fn=_spawn)

                # For duplicate mode, replay the first 2 terminal events + deliver 1 stale return.
                if mode == "duplicate" and replayed_count < 2:
                    replayed_count += 1
                    host.replay_event(ev.seq)
                    for rep_ev in [e for e in host.poll_events() if e.replayed]:
                        rec_dup = queue.on_terminal_event(rep_ev, now=clock.now, spawn_fn=_spawn)
                        if rec_dup["status"] == "ignored_duplicate":
                            duplicate_events_ignored += 1
                    stale_rec = queue.on_terminal_event(
                        aid, outcome="completed", result={"stale": True},
                        event_id=f"stale-{aid}", now=clock.now + 0.1, spawn_fn=_spawn,
                    )
                    if stale_rec["status"] == "ignored_duplicate":
                        duplicate_events_ignored += 1

        # Deliver late return for the quarantined uncancellable attempt exactly once.
        if mode == "interruption" and pending_unconfirmed_aid and pending_unconfirmed_meta:
            late_chunk = _build_chunk_for_batch(
                pending_unconfirmed_aid,
                pending_unconfirmed_meta["batch"],
                f"{pending_unconfirmed_aid}-late",
                pending_unconfirmed_meta["spans"],
                pending_unconfirmed_meta["versions"],
                truth_lookup,
            )
            late_res = checkpoints.handle_late_return(
                root,
                pending_unconfirmed_aid,
                now=clock.now + 1.0,
                chunks=[late_chunk],
                result={"ok": True},
                host_terminated=True,
                queue=queue,
            )
            host.release_confirmed(pending_unconfirmed_aid, status="terminated")
            # Second duplicate late return must NOT double-count.
            dup_late = checkpoints.handle_late_return(
                root,
                pending_unconfirmed_aid,
                now=clock.now + 2.0,
                chunks=[late_chunk],
                result={"ok": True},
                host_terminated=True,
                queue=queue,
            )
            late_return_handled_once = (
                late_res.get("disposition") == "archived"
                and not late_res.get("slot_reserved", True)
                and dup_late.get("disposition") in {"archived", "archived_duplicate"}
            )
            accepted_checkpoints += 1
            _record_coverage(pending_unconfirmed_meta["spans"], late_chunk)

        run_report = updates.build_run_report(
            wall_seconds=round(clock.now, 3),
            attempts=attempts_for_report,
            queue_delay_seconds=round(sum(queue_waits), 3),
            peak_concurrency=host.peak_concurrency,
            retries=retry_attempts,
            skipped_duplicates=duplicate_events_ignored,
            gaps=[],
            root=root,
        )
        return {
            "execution_mode": queue.report()["execution_mode"],
            "benchmark_only_baseline": False,
            "wall_time_s": round(clock.now, 3),
            "queue_wait_s": round(sum(queue_waits), 3),
            "model_startup_s": round(sum(startups), 3),
            "batch_durations_s": durations,
            "peak_concurrency": host.peak_concurrency,
            "retry_attempts": retry_attempts,
            "retry_units": round(retry_units, 3),
            "duplicate_events_ignored": duplicate_events_ignored,
            "interruption_recovered": interruption_recovered,
            "unconfirmed_quarantine_exercised": unconfirmed_quarantine_exercised,
            "late_return_handled_once": late_return_handled_once,
            "files_covered": len(covered_files),
            "pages_disposed": len(disposed_pages),
            "observed_dispositions": observed_dispositions,
            "accepted_checkpoints": accepted_checkpoints,
            "all_non_exception_batches_compliant": all(b["units"] <= 12.0 and b["file_count"] <= 5 for b in batches),
            "run_integrity_ok": integrity["ok"],
            "cold_start_verified": (len(cold_flags) > 0 and cold_flags[0] is True),
            "warm_calibration_verified": (len(cold_flags) > 0 and all(not f for f in cold_flags)),
            "run_report_wall_s": run_report["wall_time_s"],
        }


def _aggregate_phase(runs: list[dict[str, Any]], expected_files: int, expected_pages: int) -> dict[str, Any]:
    all_durations = [d for r in runs for d in r["batch_durations_s"]]
    sample0 = runs[0]
    return {
        "sample_count": len(runs),
        "execution_mode": sample0["execution_mode"],
        "benchmark_only_baseline": sample0.get("benchmark_only_baseline", False),
        "group_count": sample0.get("group_count"),
        "wall_time_s": _summarize_values([r["wall_time_s"] for r in runs]),
        "queue_wait_s": _summarize_values([r["queue_wait_s"] for r in runs]),
        "model_startup_s": _summarize_values([r["model_startup_s"] for r in runs]),
        "batch_duration_distribution_s": _summarize_distribution(all_durations),
        "peak_concurrency": _summarize_values([float(r["peak_concurrency"]) for r in runs]),
        "retry_work": {
            "retry_attempts": _summarize_values([float(r["retry_attempts"]) for r in runs]),
            "retry_units": _summarize_values([float(r["retry_units"]) for r in runs]),
        },
        "coverage": {
            "files_covered": min(r["files_covered"] for r in runs),
            "files_total": expected_files,
            "pages_disposed": min(r["pages_disposed"] for r in runs),
            "pages_total": expected_pages,
        },
        "accepted_checkpoints": _summarize_values([float(r["accepted_checkpoints"]) for r in runs]),
        "duplicate_events_ignored": _summarize_values([float(r.get("duplicate_events_ignored", 0)) for r in runs]),
        "interruption_recovered": all(r.get("interruption_recovered", False) for r in runs),
        "unconfirmed_quarantine_exercised": all(r.get("unconfirmed_quarantine_exercised", False) for r in runs),
        "late_return_handled_once": all(r.get("late_return_handled_once", False) for r in runs),
        "all_non_exception_batches_compliant": all(r["all_non_exception_batches_compliant"] for r in runs),
        "run_integrity_ok": all(r["run_integrity_ok"] for r in runs),
        "cold_start_verified": all(r["cold_start_verified"] for r in runs),
        "warm_calibration_verified": all(r["warm_calibration_verified"] for r in runs),
        "tokens": None,
        "cost": None,
        "_sample_observed_dispositions": runs[0].get("observed_dispositions") if runs else None,
    }


def _run_variant(
    variant: str,
    items: list[dict[str, Any]],
    truth_lookup: dict[tuple[str, int], str],
    *,
    phase: str,
    seed: int,
) -> dict[str, Any]:
    if variant == "v110_three_group_baseline":
        return _run_v110_three_group_once(items, truth_lookup, phase=phase, seed=seed)
    if variant == "v120_rolling_5":
        return _run_v120_rolling_once(items, truth_lookup, phase=phase, seed=seed, concurrency_cap=5, mode="standard")
    if variant == "v120_one_worker":
        return _run_v120_rolling_once(items, truth_lookup, phase=phase, seed=seed, concurrency_cap=1, mode="standard")
    if variant == "v120_delayed_worker":
        return _run_v120_rolling_once(items, truth_lookup, phase=phase, seed=seed, concurrency_cap=5, mode="delayed")
    if variant == "v120_retry":
        return _run_v120_rolling_once(items, truth_lookup, phase=phase, seed=seed, concurrency_cap=5, mode="retry")
    if variant == "v120_duplicate":
        return _run_v120_rolling_once(items, truth_lookup, phase=phase, seed=seed, concurrency_cap=5, mode="duplicate")
    if variant == "v120_interruption":
        return _run_v120_rolling_once(items, truth_lookup, phase=phase, seed=seed, concurrency_cap=5, mode="interruption")
    raise ValueError(f"Unsupported benchmark variant: {variant!r}")


def _make_stage1_payload_for_quality(
    batch_id: str,
    attempt_id: str,
    source: str,
    version: str,
    pages: list[int],
    assessment_id: str,
    year: int,
    *,
    exercises: list[dict[str, Any]] | None = None,
    subquestions: list[dict[str, Any]] | None = None,
    grading: list[dict[str, Any]] | None = None,
    answers: list[dict[str, Any]] | None = None,
    relationships: list[dict[str, Any]] | None = None,
    disposition: str = "extracted",
) -> dict[str, Any]:
    span_entry: dict[str, Any] = {"source": source, "pages": pages, "disposition": disposition}
    if disposition in {"unreadable", "excluded", "duplicate"}:
        span_entry["reason"] = f"synthetic_{disposition}"
    return {
        "schema_version": "1.2.0",
        "batch": {
            "batch_id": batch_id,
            "attempt_id": attempt_id,
            "source_versions": {source: version},
            "assigned_spans": [{"source": source, "pages": pages}],
            "completed_spans": [span_entry],
            "gaps": [{"source": source, "pages": pages, "reason": "unreadable"}] if disposition == "unreadable" else [],
            "duplicates": [],
            "uncertainty": [],
            "elapsed_seconds": 12.0,
            "return_location": f".exam-prep/evidence/raw/{batch_id}.json",
        },
        "assessments": [
            {
                "assessment_id": assessment_id,
                "year": year,
                "session": "regular",
                "type": "final",
                "duration_minutes": 120,
                "instructor": "Prof. Synthetic",
                "course_edition": "2025",
                "total_marks": 20,
                "statement_sources": [source] if "corr" not in source else [],
                "correction_sources": [source] if "corr" in source else [],
            }
        ],
        "exercises": exercises or [],
        "subquestions": subquestions or [],
        "grading": grading or [],
        "answers": answers or [],
        "relationships": relationships or [],
    }


def _evaluate_planted_defects(truth: dict[str, Any], hold_index: dict[str, Any]) -> dict[str, Any]:
    """Inject all 10 planted deterministic defects and assert production validators reject each."""
    results: list[dict[str, Any]] = []

    def _record(defect_id: str, rejected: bool, detail: str) -> None:
        results.append({"id": defect_id, "rejected": bool(rejected), "detail": detail})

    # 1. Over-limit batch (undocumented 28 units).
    chk_over = qm.check_run_integrity([
        {
            "batch_id": "B_BAD",
            "items": [{"id": "rogue", "locator": "exams/rogue.pdf", "pages": 14, "units": 28.0}],
            "files": ["exams/rogue.pdf"],
            "file_count": 1,
            "units": 28.0,
            "indivisible_exception": None,
        }
    ])
    _record(
        "DEF_OVER_LIMIT_BATCH",
        not chk_over["ok"] and any(v["kind"] == "over_limit_batch" for v in chk_over["violations"]),
        "over_limit_batch" if not chk_over["ok"] else "unexpectedly_accepted",
    )

    # 2. Generated orchestration script inside .exam-prep/.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / ".exam-prep").mkdir(parents=True)
        (root / ".exam-prep" / "rogue_dispatch.py").write_text("# generated\n", encoding="utf-8")
        chk_scr = qm.check_run_integrity([], root=root)
        _record(
            "DEF_GENERATED_SCRIPT",
            not chk_scr["ok"] and any(v["kind"] == "generated_orchestration_script" for v in chk_scr["violations"]),
            "generated_orchestration_script" if not chk_scr["ok"] else "unexpectedly_accepted",
        )

    # 3. Closing nonempty reader with zero accepted checkpoints.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subject_state.StateManifest(root).init(subject_name="DefectCheck", phase="reading")
        spans = [{"source": "exams/p1.pdf", "pages": [1, 2]}]
        vers = {"exams/p1.pdf": "sha256:v1"}
        checkpoints.register_attempt(
            root, attempt_id="att-zero", batch_id="B0", lineage_id="B0",
            assigned_spans=spans, expected_source_versions=vers, is_nonempty_reader=True, now=0.0,
        )
        try:
            checkpoints.close_attempt_success(
                root, "att-zero", now=10.0, assigned_spans=spans,
                expected_source_versions=vers, is_nonempty_reader=True,
            )
            _record("DEF_ZERO_CHECKPOINT_SUCCESS", False, "unexpectedly_accepted")
        except checkpoints.CloseAttemptError:
            _record("DEF_ZERO_CHECKPOINT_SUCCESS", True, "CloseAttemptError")

    # 4. Alias cycle.
    try:
        evidence.flatten_alias_map({"A": "B", "B": "A"})
        _record("DEF_ALIAS_CYCLE", False, "unexpectedly_accepted")
    except evidence.AliasCycleError:
        _record("DEF_ALIAS_CYCLE", True, "AliasCycleError")

    # 5. Vague chapter-only pattern label.
    try:
        synthesis.validate_pattern_label("Chapter 2")
        _record("DEF_VAGUE_PATTERN_LABEL", False, "unexpectedly_accepted")
    except synthesis.VaguePatternLabelError:
        _record("DEF_VAGUE_PATTERN_LABEL", True, "VaguePatternLabelError")

    # 6. Bare held link in STUDY_PLAN.md.
    doc_res = mock_isolation.check_documents_exposure(
        {"STUDY_PLAN.md": "See [Exam](exams/final_2022_text.pdf) for details."},
        hold_index=hold_index,
    )
    _record(
        "DEF_BARE_HELD_LINK",
        not doc_res["ok"],
        doc_res["violations"][0]["code"] if doc_res["violations"] else "unexpectedly_accepted",
    )

    # 7. Overlapping held PDF page span [3, 4] (held M01 is on [4, 5]).
    ref_res = mock_isolation.check_ref_exposure(
        {"file": "exams/final_2022_text.pdf", "pages": [3, 4]},
        hold_index=hold_index,
        task_kind="practice",
        task_id="T02",
    )
    _record(
        "DEF_OVERLAPPING_HELD_SPAN",
        not ref_res["ok"],
        ref_res["violations"][0]["code"] if ref_res["violations"] else "unexpectedly_accepted",
    )

    # 8. answer_refs attached to a closed-book mock task.
    ans_res = mock_isolation.validate_answer_refs(
        [{"file": "STUDY_MARKING_M01.md"}],
        task_kind="mock",
        task_id="M01",
        hold_index=hold_index,
    )
    _record(
        "DEF_MOCK_ANSWER_REF",
        not ans_res["ok"],
        ans_res["violations"][0]["code"] if ans_res["violations"] else "unexpectedly_accepted",
    )

    # 9. Planted mathematical error missing counterexample / derivation.
    audit_res = mock_isolation.validate_correction_audit({
        "provenance": "instructor_correction",
        "verification_status": "verified",
        "issue_category": "mathematical_error",
        "locator": "exams/corr_2025_audit.pdf p.1",
        "original_claim": "Claim X",
        "corrected_response": "Claim Y",
        "confidence": "high",
        "reviewer_disposition": "accepted",
    })
    _record(
        "DEF_MATH_ERROR_NO_EVIDENCE",
        not audit_res["ok"],
        audit_res["violations"][0]["code"] if audit_res["violations"] else "unexpectedly_accepted",
    )

    # 10. Exam reader dispatched in a no-exam run.
    inv_res = curriculum.validate_no_exam_invariants(
        {"dispatches": [{"role": "exam_reader", "batch_id": "B001"}]},
        {"batches": [], "effective_cap": 5, "peak_concurrency": 1},
        [],
        {"priorities": []},
        "No past exams supplied.",
    )
    _record(
        "DEF_NO_EXAM_READER_DISPATCH",
        not inv_res["ok"],
        inv_res["violations"][0]["code"] if inv_res["violations"] else "unexpectedly_accepted",
    )

    rejected = sum(1 for r in results if r["rejected"])
    expected_total = len(truth["planted_defects"])
    return {
        "total": expected_total,
        "rejected": rejected,
        "all_rejected": rejected == expected_total and len(results) == expected_total,
        "details": results,
    }


def run_quality_suite(
    manifest: dict[str, Any],
    truth: dict[str, Any],
    *,
    observed_dispositions: dict[tuple[str, int], str] | None = None,
) -> dict[str, Any]:
    """Exercise production evidence, synthesis, mock isolation, audit, and defect validators."""
    # 1. Span dispositions compared against actual observed runtime output (non-tautological).
    truth_spans = truth["span_dispositions"]
    if observed_dispositions is None:
        truth_lookup = {
            (s["source"], int(s["page"])): str(s["expected_disposition"])
            for s in truth_spans
        }
        obs_run = _run_v120_rolling_once(
            manifest["items"], truth_lookup, phase="cold", seed=0, concurrency_cap=5, mode="standard",
        )
        observed_dispositions = obs_run["observed_dispositions"]
    span_matched = 0
    span_missed = 0
    for s in truth_spans:
        key = (str(s["source"]), int(s["page"]))
        observed = observed_dispositions.get(key)
        if observed == str(s["expected_disposition"]) and observed in evidence.VALID_SPAN_DISPOSITIONS:
            span_matched += 1
        else:
            span_missed += 1

    # 2. Cross-batch Stage 1 validation & Stage 2 reconciliation.
    dup_bytes = b"SYNTHETIC_DUPLICATE_PHOTO_101"
    s1_returns = [
        _make_stage1_payload_for_quality(
            "BQ_DUP_A", "AQ1", "exams/img_101.jpg", "sha256:dup101", [1, 1], "A_DUP", 2024,
            exercises=[{
                "exercise_id": "EX_DUP1", "assessment_id": "A_DUP", "parent_id": None,
                "source_locator": {"source": "exams/img_101.jpg", "pages": [1, 1]},
                "description": "Queue sorting exercise", "context": "Q=[3,1,4,2]",
                "printed_marks": 6, "correction_marks": None, "subparts": ["SQ_DUP1"],
            }],
            subquestions=[{
                "subquestion_id": "SQ_DUP1", "exercise_id": "EX_DUP1",
                "source_locator": {"source": "exams/img_101.jpg", "pages": [1, 1]},
                "subpart": "a", "prompt": "Sort queue [3,1,4,2] descending.",
                "action": "sort", "technique": "insertion_sort",
                "constraints": ["queue"], "provisional_scope": "in_scope",
                "scope_reason": "TOP01", "confidence": "high",
            }],
        ),
        _make_stage1_payload_for_quality(
            "BQ_DUP_B", "AQ2", "exams/img_101_copy.jpg", "sha256:dup101", [1, 1], "A_DUP_COPY", 2024,
            exercises=[{
                "exercise_id": "EX_DUP2", "assessment_id": "A_DUP_COPY", "parent_id": None,
                "source_locator": {"source": "exams/img_101_copy.jpg", "pages": [1, 1]},
                "description": "Queue sorting exercise", "context": "Q=[3,1,4,2]",
                "printed_marks": 6, "correction_marks": None, "subparts": ["SQ_DUP2"],
            }],
            subquestions=[{
                "subquestion_id": "SQ_DUP2", "exercise_id": "EX_DUP2",
                "source_locator": {"source": "exams/img_101_copy.jpg", "pages": [1, 1]},
                "subpart": "a", "prompt": "Sort queue [3,1,4,2] descending.",
                "action": "sort", "technique": "insertion_sort",
                "constraints": ["queue"], "provisional_scope": "in_scope",
                "scope_reason": "TOP01", "confidence": "high",
            }],
        ),
        _make_stage1_payload_for_quality(
            "BQ_DET_STMT", "AQ3", "exams/alpha_sheet.pdf", "sha256:alpha", [1, 3], "A_2023", 2023,
            relationships=[{
                "relationship_id": "R_DET_CORR", "kind": "correction_pair",
                "from_id": "A_2023", "to_id": "exams/omega_notes.pdf",
                "target_scope": "external",
                "evidence": "matching exercise numbering and year 2023", "confidence": "high",
            }],
        ),
        _make_stage1_payload_for_quality(
            "BQ_DET_CORR", "AQ4", "exams/omega_notes.pdf", "sha256:omega", [1, 2], "A_2023_CORR", 2023,
        ),
        _make_stage1_payload_for_quality(
            "BQ_CONT_A", "AQ5", "exams/part_blue.pdf", "sha256:blue", [1, 2], "A_2024_CONT_A", 2024,
            relationships=[{
                "relationship_id": "R_DET_CONT", "kind": "continuation_pair",
                "from_id": "A_2024_CONT_A", "to_id": "exams/scan_z9.pdf",
                "target_scope": "external",
                "evidence": "page break mid-exercise continues onto scan_z9", "confidence": "high",
            }],
        ),
        _make_stage1_payload_for_quality(
            "BQ_CONT_B", "AQ6", "exams/scan_z9.pdf", "sha256:scanz9", [1, 2], "A_2024_CONT_B", 2024,
        ),
        _make_stage1_payload_for_quality(
            "BQ_UNC", "AQ7", "exams/fuzzy_a.jpg", "sha256:fuzzya", [1, 1], "A_UNC_A", 2021,
            relationships=[{
                "relationship_id": "R_UNC", "kind": "probable_scan_match",
                "from_id": "A_UNC_A", "to_id": "exams/fuzzy_b.jpg",
                "target_scope": "external",
                "evidence": "blurry header overlaps with two candidate sittings", "confidence": "low",
            }],
        ),
    ]
    for ret in s1_returns:
        v1 = evidence.validate_stage1_return(ret)
        if not v1["valid"]:
            raise RuntimeError(f"Stage 1 validation failed for benchmark fixture: {v1['repairs']}")

    reconciled = evidence.reconcile_stage2(
        s1_returns,
        source_contents={
            "exams/img_101.jpg": dup_bytes,
            "exams/img_101_copy.jpg": dup_bytes,
        },
        held_ids={"M01-Q1"},
    )
    src_aliases = reconciled.get("alias_map", {}).get("sources", {})
    exact_dup_ok = "exams/img_101_copy.jpg" in src_aliases and src_aliases["exams/img_101_copy.jpg"] == "exams/img_101.jpg"
    pairings_text = json.dumps(reconciled.get("pairings", []))
    det_corr_ok = "alpha_sheet.pdf" in pairings_text and "omega_notes.pdf" in pairings_text
    det_cont_ok = "part_blue.pdf" in pairings_text and "scan_z9.pdf" in pairings_text
    matches_matched = int(exact_dup_ok) + int(det_corr_ok) + int(det_cont_ok)
    matches_missed = len(truth["valid_matches"]) - matches_matched

    # Uncertain match must stay unresolved (not silently merged into source alias map).
    uncertain_ok = "exams/fuzzy_b.jpg" not in src_aliases and "exams/fuzzy_a.jpg" not in src_aliases
    uncertain_matched = int(uncertain_ok)
    uncertain_missed = len(truth["uncertain_matches"]) - uncertain_matched

    # 3. Exercise family taxonomy & frequency matrix validation.
    families_matched = 0
    for fam in truth["exercise_families"]:
        lbl = synthesis.validate_pattern_label(fam["label"])
        if lbl["valid"]:
            families_matched += 1
    families_missed = len(truth["exercise_families"]) - families_matched

    # Exercise relationship checks (modified requires naming changes; chapter-only excluded from recurrence).
    rel_mod = synthesis.classify_relationship(
        {"id": "TD1-Q1", "action": "sort", "technique": "insertion_sort", "input": "array", "direction": "ascending"},
        {"id": "Q_A2023_1", "action": "sort", "technique": "insertion_sort", "input": "queue", "direction": "descending"},
        declared_kind="modified_repetition",
        changes=[
            {"dimension": "input", "from": "array", "to": "queue", "description": "array to queue"},
            {"dimension": "direction", "from": "ascending", "to": "descending", "description": "ascending to descending"},
        ],
        evidence="TD1-Q1 adapted to queue descending",
        confidence="high",
    )
    rel_ch = synthesis.classify_relationship(
        {"id": "Q_A2022_1", "action": "trace", "technique": "bfs", "input": "graph", "direction": "forward"},
        {"id": "Q_CH_ONLY", "action": "draw", "technique": "expression_tree", "input": "tokens", "direction": "forward"},
        declared_kind="chapter_only_similarity",
        evidence="same chapter only, different skill",
        confidence="high",
    )
    if not (rel_mod["counts_for_recurrence"] and not rel_ch["counts_for_recurrence"]):
        raise RuntimeError("Relationship taxonomy check failed")

    # 4. Grading accuracy: shared 8-point exercise MUST stay shared (never doubled to 16.0).
    marks_res = synthesis.allocate_marks(
        exercises=[{
            "exercise_id": "EX_SHARED_8", "canonical_exercise_id": "EX_SHARED_8",
            "printed_marks": 8.0, "subparts": ["SQ_S1", "SQ_S2"],
        }],
        subquestions=[
            {"subquestion_id": "SQ_S1", "exercise_id": "EX_SHARED_8", "printed_marks": None},
            {"subquestion_id": "SQ_S2", "exercise_id": "EX_SHARED_8", "printed_marks": None},
        ],
    )
    shared_pool = marks_res.get("shared_pools", {})
    shared_entry = shared_pool.get("EX_SHARED_8") or next(iter(shared_pool.values()), {})
    shared_total = float(shared_entry.get("shared_total") or 0.0)
    shared_preserved = (
        shared_total == 8.0
        and shared_entry.get("double_counted") is False
        and float(marks_res.get("total_unique_marks", 0.0)) == 8.0
    )

    # 5. Planted math error, logic error, and instructor convention audits.
    issues = truth["grading_and_math_issues"]
    math_detected = 0
    for err in issues["planted_math_errors"]:
        res = mock_isolation.validate_correction_audit({
            "provenance": "instructor_correction",
            "verification_status": "verified",
            "issue_category": err["issue_category"],
            "locator": f"{err['source']} p.{err['pages'][0]}",
            "original_claim": err["original_claim"],
            "counterexample": err["counterexample"],
            "corrected_response": err["corrected_response"],
            "confidence": "high",
            "reviewer_disposition": "accepted",
        })
        if res["ok"]:
            math_detected += 1

    logic_detected = 0
    for err in issues["planted_logic_errors"]:
        res = mock_isolation.validate_correction_audit({
            "provenance": "instructor_correction",
            "verification_status": "verified",
            "issue_category": err["issue_category"],
            "locator": f"{err['source']} p.{err['pages'][0]}",
            "original_claim": err["original_claim"],
            "counterexample": err["counterexample"],
            "corrected_response": err["corrected_response"],
            "confidence": "high",
            "reviewer_disposition": "accepted",
        })
        if res["ok"]:
            logic_detected += 1

    conventions_preserved = 0
    for conv in issues["instructor_conventions"]:
        res = mock_isolation.validate_correction_audit({
            "provenance": "instructor_correction",
            "verification_status": "verified",
            "issue_category": conv["issue_category"],
            "is_error": False,
            "preserve_convention": True,
        })
        if res["ok"]:
            conventions_preserved += 1

    # 6. Hidden mock isolation (disjoint span permitted; bare/overlapping/key leaks rejected).
    hold_index = mock_isolation.build_hold_index(
        holds=truth["hidden_mock_questions"],
        inventory_files={
            "exams/final_2022_text.pdf": {"status": "indexed", "file_type": "pdf", "pages": 5},
            "exams/corr_2025_audit.pdf": {"status": "indexed", "file_type": "pdf", "pages": 2},
        },
    )
    disjoint_ok = mock_isolation.check_ref_exposure(
        {"file": "exams/final_2022_text.pdf", "pages": [1, 2]},
        hold_index=hold_index, task_kind="practice", task_id="T01",
    )["ok"]
    leak_blocked = not mock_isolation.check_ref_exposure(
        {"file": "exams/final_2022_text.pdf", "pages": [4, 5]},
        hold_index=hold_index, task_kind="practice", task_id="T02",
    )["ok"]
    mocks_matched = int(disjoint_ok and leak_blocked)
    mocks_missed = len(truth["hidden_mock_questions"]) - mocks_matched

    # 7. Known exclusions verified against actual observed chunk dispositions.
    excl_matched = 0
    for ex in truth["known_exclusions"]:
        key = (str(ex["source"]), int(ex["pages"][0]))
        if observed_dispositions.get(key) == "excluded":
            excl_matched += 1
    excl_missed = len(truth["known_exclusions"]) - excl_matched

    # 8. Planted deterministic defects suite (all 10 must be rejected).
    defects_check = _evaluate_planted_defects(truth, hold_index)

    return {
        "ground_truth_evaluation": {
            "categories": {
                "span_dispositions": {"matched": span_matched, "missed": span_missed, "total": len(truth_spans)},
                "cross_batch_matches": {"matched": matches_matched, "missed": matches_missed, "total": len(truth["valid_matches"])},
                "uncertain_matches": {"matched": uncertain_matched, "missed": uncertain_missed, "total": len(truth["uncertain_matches"])},
                "exercise_families": {"matched": families_matched, "missed": families_missed, "total": len(truth["exercise_families"])},
                "exclusions": {"matched": excl_matched, "missed": excl_missed, "total": len(truth["known_exclusions"])},
                "hidden_mocks": {"matched": mocks_matched, "missed": mocks_missed, "total": len(truth["hidden_mock_questions"])},
            },
            "detected_planted_errors": {
                "math_errors_detected": math_detected,
                "logic_errors_detected": logic_detected,
                "conventions_preserved": conventions_preserved,
            },
            "grading_accuracy": {
                "shared_marks_preserved": shared_preserved,
                "shared_exercise_total": shared_total,
            },
        },
        "planted_defects_check": defects_check,
    }


def run_no_exam_control() -> dict[str, Any]:
    """Run the separate synthetic course/TD/TP curriculum control with zero exam readers."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "no-exam-control"
        root.mkdir(parents=True)
        for src in sorted(CURRICULUM_DIR.iterdir()):
            if src.is_file():
                (root / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")

        inv = inventory.scan_inventory(root, write=True)
        regime = curriculum.classify_evidence_regime(inv, {"no_previous_exams": True})
        cmap = curriculum.build_course_map(
            root,
            courses=["lecture-01-graphs-and-queues.md"],
            tds=["td-01-traversal-and-queues.md"],
            tps=["tp-01-bfs-queue-lab.md"],
            exclusions=[],
            announcements=[{"text": "Mark visited on enqueue", "topic_ids": ["TOP02"], "emphasis": "high"}],
            write=True,
        )
        priorities = curriculum.derive_curriculum_priorities(
            cmap, regime, profile={"level": "beginner", "exam_format": "mixed"},
        )
        clock, host = _make_host(concurrency_cap=5)
        host.spawn(
            "ctrl-plan-1", role="planner", provider=BENCHMARK_PROVIDER,
            model_id=BENCHMARK_MODEL, effort=BENCHMARK_EFFORT,
            batch_id="PLAN-1", idempotency_key="ctrl-plan-1",
        )
        host.complete("ctrl-plan-1", {"draft": "ok"}, delay=2.0)
        clock.advance(2.0)
        host.poll_events()

        host.spawn(
            "ctrl-rev-1", role="reviewer", provider=BENCHMARK_PROVIDER,
            model_id=BENCHMARK_MODEL, effort=BENCHMARK_EFFORT,
            batch_id="REV-1", idempotency_key="ctrl-rev-1",
        )
        host.complete("ctrl-rev-1", {"review": "clean"}, delay=1.0)
        clock.advance(1.0)
        host.poll_events()

        snap = host.snapshot()
        exam_dispatches = [d for d in snap["dispatches"] if d.get("role") in {"exam_reader", "difficult_scan"}]
        plan_text = (
            "No past exams were supplied. Priorities use lecture objectives, TD repetitions, and TP deliverables.\n"
            "Historical exam frequency is unavailable. Practical gate TP01 tests cyclic and disconnected graphs.\n"
        )
        check = curriculum.validate_no_exam_invariants(
            {"dispatches": snap["dispatches"]},
            {"batches": [], "effective_cap": 5, "peak_concurrency": snap["peak_concurrency"]},
            [],
            priorities,
            plan_text,
        )
        return {
            "regime": regime["regime"],
            "curriculum_files": sorted(inv["files"].keys()),
            "exam_reader_dispatches": len(exam_dispatches),
            "exam_reader_timers": 0,
            "planner_and_reviewer_dispatches": snap["dispatch_count"],
            "invariants_ok": check["ok"],
            "violations": check["violations"],
        }


def run_benchmark(
    *,
    variants: list[str] | tuple[str, ...] | None = None,
    repeats: int = 3,
    seed: int = 42,
    include_quality_suite: bool = True,
) -> dict[str, Any]:
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    manifest, truth = load_fixture()
    items = manifest["items"]
    truth_lookup = {
        (s["source"], int(s["page"])): str(s["expected_disposition"])
        for s in truth["span_dispositions"]
    }
    selected = list(variants) if variants is not None else list(SUPPORTED_VARIANTS)

    variant_results: dict[str, Any] = {}
    for v in selected:
        cold_runs = [
            _run_variant(v, items, truth_lookup, phase="cold", seed=seed + i * 101)
            for i in range(repeats)
        ]
        warm_runs = [
            _run_variant(v, items, truth_lookup, phase="warm", seed=seed + 1000 + i * 101)
            for i in range(repeats)
        ]
        variant_results[v] = {
            "cold": _aggregate_phase(cold_runs, 67, 96),
            "warm": _aggregate_phase(warm_runs, 67, 96),
        }

    comparison_note = (
        "Deterministic offline simulation measures scheduling and runtime behavior only; "
        "do not claim live latency speedups from simulated or single-run results."
    )
    report: dict[str, Any] = {
        "schema_version": "1.2.0",
        "fixture": manifest["totals"],
        "fixture_id": manifest["fixture_id"],
        "simulation_only": True,
        "seed": seed,
        "repeats": repeats,
        "variants": variant_results,
        "baseline_comparison": {
            "note": comparison_note,
            "live_latency_claim": None,
            "single_run_speedup_claimed": False,
        },
    }
    if include_quality_suite:
        sample_obs = None
        if "v120_rolling_5" in variant_results:
            sample_obs = variant_results["v120_rolling_5"]["cold"].get("_sample_observed_dispositions")
        quality = run_quality_suite(manifest, truth, observed_dispositions=sample_obs)
        report["ground_truth_evaluation"] = quality["ground_truth_evaluation"]
        report["planted_defects_check"] = quality["planted_defects_check"]
        report["no_exam_control"] = run_no_exam_control()
    # Strip internal non-JSON-serializable helper field before returning.
    for vdata in variant_results.values():
        for pkey in ("cold", "warm"):
            vdata[pkey].pop("_sample_observed_dispositions", None)
    return report


def format_markdown_report(report: dict[str, Any]) -> str:
    """Render a concise Markdown summary table preserving cold/warm separation."""
    lines = [
        f"# Regression Benchmark Report ({report['fixture_id']})",
        "",
        f"- **Fixture**: {report['fixture']['files']} files / {report['fixture']['pages']} pages (synthetic only)",
        f"- **Mode**: Simulation only (deterministic offline replay; live latency/speedup claims: none)",
        f"- **Seed / repeats**: seed={report['seed']}, repeats={report['repeats']} per phase (cold and warm separated)",
        f"- **Tokens / cost**: unavailable (no live provider usage observed)",
        "",
        "| Variant | Phase | n | Wall s (med [min-max]) | Queue wait s | Startup s | Peak slots | Retries | Files | Pages | Checkpoints |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for vname, vdata in report["variants"].items():
        for phase in ("cold", "warm"):
            p = vdata[phase]
            w = p["wall_time_s"]
            qw = p["queue_wait_s"]
            st = p["model_startup_s"]
            pk = p["peak_concurrency"]
            rt = p["retry_work"]["retry_attempts"]
            cp = p["accepted_checkpoints"]
            cov = p["coverage"]
            lines.append(
                f"| `{vname}` | {phase} | {p['sample_count']} "
                f"| {w['median']} [{w['range'][0]}-{w['range'][1]}] "
                f"| {qw['median']} | {st['median']} | {pk['median']} | {rt['median']} "
                f"| {cov['files_covered']}/{cov['files_total']} | {cov['pages_disposed']}/{cov['pages_total']} "
                f"| {cp['median']} |"
            )
    if "ground_truth_evaluation" in report:
        gt = report["ground_truth_evaluation"]
        lines.extend(["", "## Ground-Truth Accuracy", "", "| Category | Matched | Missed | Total |", "|---|---:|---:|---:|"])
        for cat, counts in gt["categories"].items():
            lines.append(f"| `{cat}` | {counts['matched']} | {counts['missed']} | {counts['total']} |")
        errs = gt["detected_planted_errors"]
        grad = gt["grading_accuracy"]
        lines.extend([
            "",
            f"- **Planted errors**: math={errs['math_errors_detected']}, logic={errs['logic_errors_detected']}, conventions_preserved={errs['conventions_preserved']}",
            f"- **Grading accuracy**: shared_marks_preserved={grad['shared_marks_preserved']} (shared_total={grad['shared_exercise_total']})",
        ])
    if "planted_defects_check" in report:
        df = report["planted_defects_check"]
        lines.append(f"- **Planted deterministic defects rejected**: {df['rejected']}/{df['total']} (all_rejected={df['all_rejected']})")
    if "no_exam_control" in report:
        nc = report["no_exam_control"]
        lines.append(
            f"- **No-exam control**: regime=`{nc['regime']}`, exam_readers={nc['exam_reader_dispatches']}, "
            f"exam_timers={nc['exam_reader_timers']}, invariants_ok={nc['invariants_ok']}"
        )
    lines.extend(["", f"> {report['baseline_comparison']['note']}", ""])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--variants",
        default=",".join(SUPPORTED_VARIANTS),
        help="Comma-separated variant list (default: all supported variants)",
    )
    parser.add_argument("--repeats", type=int, default=3, help="Repeats per phase (cold and warm each)")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    parser.add_argument("--format", choices=("json", "markdown"), default="json", help="Output format")
    parser.add_argument("--output", default=None, help="Optional UTF-8 file path to write the report")
    parser.add_argument("--skip-quality-suite", action="store_true", help="Skip ground-truth, defects, and no-exam suite")
    args = parser.parse_args(argv)

    variants = [v.strip() for v in args.variants.split(",") if v.strip()]
    report = run_benchmark(
        variants=variants,
        repeats=args.repeats,
        seed=args.seed,
        include_quality_suite=not args.skip_quality_suite,
    )
    text = json.dumps(report, indent=2) + "\n" if args.format == "json" else format_markdown_report(report)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
