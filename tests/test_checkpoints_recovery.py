"""Automated tests for durable checkpoints, calibrated timers, and recovery (#6).

Uses tests/sim_host.py (FakeClock + SimulatedHost) to verify scenarios
C05-C14 and C16 without wall-clock sleeps or real API calls.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import checkpoints, queue_manager as qm, subject_state, timer
from tests.sim_host import FakeClock, SimulatedHost

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def _run_py(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class CalibratedTimerTests(unittest.TestCase):
    """Scenarios C07 and C11: cold-start bands, calibration, and immovable deadlines."""

    def test_cold_start_bands_fractional_boundaries_and_dense_handwritten(self) -> None:
        # Light band: <= 5 units -> 180s idle / 480s hard (3 / 8 min).
        self.assertEqual(timer.cold_start_band(1.0, "text"), (180, 480))
        self.assertEqual(timer.cold_start_band(5.0, "ordinary_scan"), (180, 480))
        # Standard band: > 5 to 9 units -> 300s idle / 900s hard (5 / 15 min).
        self.assertEqual(timer.cold_start_band(5.01, "text"), (300, 900))
        self.assertEqual(timer.cold_start_band(9.0, "ordinary_scan"), (300, 900))
        # Heavy band: > 9 units OR dense_handwritten -> 480s idle / 1500s hard (8 / 25 min).
        self.assertEqual(timer.cold_start_band(9.01, "text"), (480, 1500))
        self.assertEqual(timer.cold_start_band(2.0, "dense_handwritten"), (480, 1500))
        self.assertEqual(timer.cold_start_band(3.5, "handwritten"), (480, 1500))

        # Cold-start budget matches exact bands at standard speed & medium effort.
        self.assertEqual(
            timer.budget(5.0, 5.0, "standard", "medium", [], content_class="text"),
            (180, 480),
        )
        self.assertEqual(
            timer.budget(5.5, 3.0, "standard", "medium", [], content_class="ordinary_scan"),
            (300, 900),
        )
        self.assertEqual(
            timer.budget(9.0, 4.5, "standard", "medium", [], content_class="text"),
            (300, 900),
        )
        self.assertEqual(
            timer.budget(9.5, 4.0, "standard", "medium", [], content_class="text"),
            (480, 1500),
        )
        self.assertEqual(
            timer.budget(2.5, 2.5, "standard", "medium", [], content_class="dense_handwritten"),
            (480, 1500),
        )

        # Model speed and effort scale budgets predictably.
        fast_low = timer.budget(7.0, 3.5, "fast", "low", [], content_class="text")
        std_med = timer.budget(7.0, 3.5, "standard", "medium", [], content_class="text")
        slow_high = timer.budget(7.0, 3.5, "slow", "high", [], content_class="text")
        self.assertLess(fast_low[0], std_med[0])
        self.assertLess(fast_low[1], std_med[1])
        self.assertGreater(slow_high[0], std_med[0])
        self.assertGreater(slow_high[1], std_med[1])

    def test_c11_compatible_median_calibration_ignores_text_failed_and_human_waits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "subject"
            work.mkdir()
            (work / ".exam-prep").mkdir()
            (work / ".exam-prep" / "state.json").write_text(
                json.dumps({"schema_version": "1.2.0", "subject_name": "Demo"}),
                encoding="utf-8",
            )
            clock = FakeClock(start=1000.0)

            # Fast text-only completed runs (10s/unit) MUST NOT lower scan estimates.
            for idx in range(4):
                timer.arm_timer(
                    work,
                    f"text-{idx}",
                    model="prov/m1@medium",
                    speed="standard",
                    effort="medium",
                    content_class="text",
                    units=6.0,
                    largest=3.0,
                    now=clock.now,
                )
                timer.close_timer(work, f"text-{idx}", outcome="done", now=clock.now + 60.0)

            # Failed scan run (huge duration) and human-wait-inflated scan run.
            timer.arm_timer(
                work,
                "scan-failed",
                model="prov/m1@medium",
                speed="standard",
                effort="medium",
                content_class="ordinary_scan",
                units=6.0,
                largest=3.0,
                now=clock.now,
            )
            timer.close_timer(work, "scan-failed", outcome="stop", now=clock.now + 3600.0)

            # Cold-start baseline for ordinary_scan with NO compatible done scan samples.
            scan_cold = timer.arm_timer(
                work,
                "scan-cold",
                model="prov/m1@medium",
                speed="standard",
                effort="medium",
                content_class="ordinary_scan",
                units=6.0,
                largest=3.0,
                now=clock.now,
            )
            self.assertEqual((scan_cold["idle_seconds"], scan_cold["hard_seconds"]), (300, 900))
            self.assertTrue(scan_cold["cold_start"])
            self.assertEqual(scan_cold["compatible_samples"], 0)
            # Close with 1800s elapsed including 1500s human approval wait -> 300s active (50s/unit).
            timer.close_timer(
                work,
                "scan-cold",
                outcome="done",
                now=clock.now + 1800.0,
                human_wait_seconds=1500.0,
            )

            # Next compatible scan run MUST see exactly 1 compatible sample (ignoring 4 text + 1 failed),
            # and adjust smoothly using robust median without blowing up from the 1500s human wait.
            scan_warm = timer.arm_timer(
                work,
                "scan-warm",
                model="prov/m1@medium",
                speed="standard",
                effort="medium",
                content_class="ordinary_scan",
                units=6.0,
                largest=3.0,
                now=clock.now + 2000.0,
            )
            self.assertFalse(scan_warm["cold_start"])
            self.assertEqual(scan_warm["compatible_samples"], 1)
            self.assertLess(scan_warm["hard_seconds"], 1200)

            # Different effort stays isolated too.
            scan_high = timer.arm_timer(
                work,
                "scan-high",
                model="prov/m1@medium",
                speed="standard",
                effort="high",
                content_class="ordinary_scan",
                units=6.0,
                largest=3.0,
                now=clock.now + 2000.0,
            )
            self.assertTrue(scan_high["cold_start"])
            self.assertEqual(scan_high["compatible_samples"], 0)

    def test_c07_idle_advances_only_on_new_progress_hard_and_ceiling_immovable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "subject"
            work.mkdir()
            clock = FakeClock(start=100.0)
            ceiling = 400.0  # stricter overall run ceiling than hard (480s)

            armed = timer.arm_timer(
                work,
                "att-1",
                model="prov/m1@medium",
                speed="standard",
                effort="medium",
                content_class="text",
                units=4.0,
                largest=2.0,
                now=clock.now,
                run_ceiling_epoch=ceiling,
            )
            self.assertEqual(armed["idle_seconds"], 180)
            self.assertEqual(armed["hard_seconds"], 480)
            # Immovable hard_epoch is clamped by run_ceiling_epoch.
            self.assertEqual(armed["hard_epoch"], 400.0)
            self.assertEqual(armed["next_epoch"], 280.0)

            # Advance to just before idle expiry (270s) and accept chunk 1.
            clock.advance(170.0)  # now = 270
            prog = timer.record_progress(work, "att-1", completed=1, now=clock.now, chunk_id="c1")
            self.assertEqual(prog["next_epoch"], 400.0)  # min(270 + 180=450, ceiling=400)
            self.assertEqual(prog["hard_epoch"], 400.0)

            # Delayed progress timestamp earlier than last progress must NOT move idle backwards.
            with self.assertRaises(ValueError):
                timer.record_progress(work, "att-1", completed=2, now=200.0, chunk_id="c2")

            # Advance past ceiling -> expired even though idle would be 450.
            clock.advance(135.0)  # now = 405
            st = timer.check_timer(work, "att-1", now=clock.now)
            self.assertEqual(st["action"], "hard")
            self.assertEqual(st["expired_reason"], "run_ceiling")

            # Worker role cannot mutate shared timer state.
            with self.assertRaises(subject_state.WriterOwnershipError):
                timer.record_progress(
                    work, "att-1", completed=2, now=clock.now, chunk_id="c2", owner_role="worker"
                )

    def test_timer_cli_root_content_class_now_and_largest_from_subdir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "subj"
            sub = work / "notes"
            sub.mkdir(parents=True)
            arm = _run_py(
                SCRIPTS / "timer.py",
                "arm", "cli-1",
                "--root", str(work),
                "--model", "prov/m1@medium",
                "--speed", "standard",
                "--effort", "medium",
                "--content-class", "dense_handwritten",
                "--units", "3",
                "--largest", "1.5",
                "--now", "1000",
                cwd=sub,
            )
            self.assertEqual(arm.returncode, 0, arm.stderr)
            data = json.loads(arm.stdout)
            self.assertEqual(data["idle_seconds"], 480)
            self.assertEqual(data["hard_seconds"], 1500)
            self.assertEqual(data["hard_epoch"], 2500.0)
            self.assertTrue((work / ".exam-prep" / "timers" / "cli-1.json").is_file())
            self.assertFalse((sub / ".exam-prep").exists())


def _make_valid_chunk(
    attempt_id: str,
    batch_id: str,
    chunk_id: str,
    *,
    source: str = "exams/p1.pdf",
    version: str = "sha256:aaa",
    pages: list[int] | None = None,
    disposition: str = "extracted",
    questions: list[dict] | None = None,
    chunk_version: int = 1,
    reason: str = "",
) -> dict:
    p_range = pages if pages is not None else [1, 2]
    span_entry: dict = {"source": source, "pages": p_range, "disposition": disposition}
    if reason:
        span_entry["reason"] = reason
    q_list = (
        questions
        if questions is not None
        else ([{"id": f"{chunk_id}-q1", "prompt": "Solve Ax=b"}] if disposition == "extracted" else [])
    )
    return {
        "schema_version": "1.2.0",
        "chunk_id": chunk_id,
        "attempt_id": attempt_id,
        "batch_id": batch_id,
        "version": chunk_version,
        "source_versions": {source: version},
        "spans": [span_entry],
        "questions": q_list,
        "coverage": {"span_count": 1, "question_count": len(q_list)},
    }


def _init_subject(tmp: str, name: str = "Linear Algebra") -> Path:
    work = Path(tmp) / "subject"
    work.mkdir(parents=True, exist_ok=True)
    subject_state.StateManifest(work).init(subject_name=name, phase="reading")
    return work


class CheckpointValidationAndReconciliationTests(unittest.TestCase):
    """Scenarios C05 (recovery half), C06, and C16."""

    def test_c06_rejects_invalid_heartbeat_empty_and_zero_checkpoint_close_allows_all_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=100.0)
            assigned = [
                {"source": "exams/p1.pdf", "pages": [1, 2]},
                {"source": "exams/p1.pdf", "pages": [3, 4]},
            ]
            versions = {"exams/p1.pdf": "sha256:v1"}

            timer.arm_timer(
                work, "b1-a1", model="prov/m1@medium", speed="standard", effort="medium",
                content_class="ordinary_scan", units=6.0, largest=3.0, now=clock.now,
            )
            checkpoints.register_attempt(
                work,
                attempt_id="b1-a1",
                batch_id="B001",
                lineage_id="B001", role="exam_reader",
                assigned_spans=assigned,
                expected_source_versions=versions,
                is_nonempty_reader=True,
                now=clock.now,
            )

            # Empty, malformed, heartbeat-only, wrong-version, and summary-without-questions chunks.
            cdir = checkpoints.chunk_dir(work, "b1-a1")
            cdir.mkdir(parents=True, exist_ok=True)
            (cdir / "bad_empty.json").write_text("", encoding="utf-8")
            (cdir / "bad_json.json").write_text("{not json", encoding="utf-8")
            checkpoints.write_worker_chunk(
                work, "b1-a1", {"chunk_id": "hb1", "attempt_id": "b1-a1", "kind": "heartbeat"},
            )
            checkpoints.write_worker_chunk(
                work, "b1-a1",
                _make_valid_chunk("b1-a1", "B001", "wrong_ver", version="sha256:OLD", pages=[1, 2]),
            )
            checkpoints.write_worker_chunk(
                work, "b1-a1",
                {
                    "schema_version": "1.2.0",
                    "chunk_id": "summary_only",
                    "attempt_id": "b1-a1",
                    "batch_id": "B001",
                    "version": 1,
                    "source_versions": versions,
                    "spans": [{"source": "exams/p1.pdf", "pages": [1, 2], "disposition": "covered"}],
                    "questions": [],
                    "coverage": {"span_count": 1, "question_count": 0},
                },
            )

            for cid, items in (("null", [None]), ("wrong", [{"title": "Rank", "topic_id": "rank"}]),
                               ("empty", [{}])):
                invalid = _make_valid_chunk("b1-a1", "B001", cid, version="sha256:v1", questions=[])
                invalid["topics"] = items
                checkpoints.write_worker_chunk(work, "b1-a1", invalid)
            for cid, item in (("null-question", None), ("empty-prompt", {"id": "q", "prompt": " "})):
                invalid = _make_valid_chunk("b1-a1", "B001", cid, version="sha256:v1", questions=[item])
                checkpoints.write_worker_chunk(work, "b1-a1", invalid)
            clock.advance(120.0)  # now = 220
            rec = checkpoints.reconcile_attempt_chunks(
                work, "b1-a1", now=clock.now, expected_batch_id="B001",
                expected_source_versions=versions, assigned_spans=assigned,
            )
            self.assertEqual(rec["accepted_count"], 0)
            self.assertFalse(rec["idle_advanced"])
            self.assertEqual(rec["new_next_epoch"], 400.0)  # unchanged: 100 + 300
            self.assertGreaterEqual(len(rec["rejected"]), 5)

            # Nonempty reader with zero accepted checkpoints CANNOT close successfully.
            with self.assertRaises(checkpoints.CloseAttemptError):
                checkpoints.close_attempt_success(
                    work, "b1-a1", now=clock.now, assigned_spans=assigned,
                    expected_source_versions=versions, is_nonempty_reader=True,
                )

            # Valid chunk 1 advances idle time; duplicate notification does NOT reset idle again.
            c1 = _make_valid_chunk("b1-a1", "B001", "c1", version="sha256:v1", pages=[1, 2])
            checkpoints.write_worker_chunk(work, "b1-a1", c1)
            rec1 = checkpoints.reconcile_attempt_chunks(
                work, "b1-a1", now=clock.now, expected_batch_id="B001",
                expected_source_versions=versions, assigned_spans=assigned,
            )
            self.assertEqual(rec1["accepted_count"], 1)
            self.assertTrue(rec1["idle_advanced"])
            self.assertEqual(rec1["new_next_epoch"], 520.0)  # 220 + 300

            # Duplicate chunk write with identical bytes is idempotent; different bytes rejected.
            checkpoints.write_worker_chunk(work, "b1-a1", c1)
            tampered = dict(c1, version=2)
            with self.assertRaises(FileExistsError):
                checkpoints.write_worker_chunk(work, "b1-a1", tampered)

            clock.advance(50.0)  # now = 270
            rec_dup = checkpoints.reconcile_attempt_chunks(
                work, "b1-a1", now=clock.now, expected_batch_id="B001",
                expected_source_versions=versions, assigned_spans=assigned,
            )
            self.assertFalse(rec_dup["idle_advanced"])
            self.assertEqual(rec_dup["new_next_epoch"], 520.0)

            # Cannot close while pages [3, 4] lack disposition.
            with self.assertRaises(checkpoints.CloseAttemptError):
                checkpoints.close_attempt_success(
                    work, "b1-a1", now=clock.now, assigned_spans=assigned,
                    expected_source_versions=versions, is_nonempty_reader=True,
                )

            # All-unreadable / non-question cover-sheet batch closes cleanly with 1 disposition chunk.
            unreadable_spans = [
                {"source": "exams/blur.pdf", "pages": [1, 1]},
                {"source": "exams/blur.pdf", "pages": [2, 2]},
            ]
            unreadable_ver = {"exams/blur.pdf": "sha256:blur1"}
            timer.arm_timer(
                work, "b2-a1", model="prov/m1@medium", speed="standard", effort="medium",
                content_class="ordinary_scan", units=4.0, largest=4.0, now=clock.now,
            )
            checkpoints.register_attempt(
                work,
                attempt_id="b2-a1",
                batch_id="B002",
                lineage_id="B002",
                assigned_spans=unreadable_spans,
                expected_source_versions=unreadable_ver,
                is_nonempty_reader=True,
                now=clock.now,
            )
            disp_chunk = {
                "schema_version": "1.2.0",
                "chunk_id": "disp-1",
                "attempt_id": "b2-a1",
                "batch_id": "B002",
                "version": 1,
                "source_versions": unreadable_ver,
                "spans": [
                    {"source": "exams/blur.pdf", "pages": [1, 1], "disposition": "unreadable", "reason": "blurred scan"},
                    {"source": "exams/blur.pdf", "pages": [2, 2], "disposition": "excluded", "reason": "cover sheet"},
                ],
                "questions": [],
                "coverage": {"span_count": 2, "question_count": 0},
            }
            checkpoints.write_worker_chunk(work, "b2-a1", disp_chunk)
            closed = checkpoints.close_attempt_success(
                work, "b2-a1", now=clock.now + 10.0, assigned_spans=unreadable_spans,
                expected_source_versions=unreadable_ver, is_nonempty_reader=True,
            )
            self.assertEqual(closed["outcome"], "done")
            self.assertEqual(len(closed["gaps"]), 1)
            self.assertEqual(closed["gaps"][0]["disposition"], "unreadable")
            self.assertEqual(len(closed["excluded_spans"]), 1)
            self.assertEqual(closed["excluded_spans"][0]["disposition"], "excluded")

    def test_c16_sole_writer_and_concurrent_five_worker_lost_notification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 5,
                    "shared_storage": True,
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            batches = qm.plan_batches([
                {"id": f"e{i}", "locator": f"exams/e{i}.pdf", "pages": 2, "content_class": "ordinary_scan"}
                for i in range(1, 6)
            ])
            queue = qm.DispatchQueue(work, batches=batches, host_capacity=5, student_limit=5)
            dispatched = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                    effort="medium", batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )
            self.assertEqual(len(dispatched), 5)

            # Worker MUST be rejected from mutating any shared state directly.
            with self.assertRaises(subject_state.WriterOwnershipError):
                checkpoints.reconcile_attempt_chunks(work, dispatched[0]["attempt_id"], now=clock.now, owner_role="worker")
            with self.assertRaises(subject_state.WriterOwnershipError):
                checkpoints.register_attempt(
                    work, attempt_id="x", batch_id="B001", lineage_id="B001",
                    assigned_spans=[], expected_source_versions={}, now=clock.now, owner_role="worker",
                )
            with self.assertRaises(subject_state.WriterOwnershipError):
                subject_state.StateManifest(work, owner_role="worker").update(phase="hacked")

            # All 5 workers write immutable chunks concurrently; drop notification for worker #2.
            for idx, claim in enumerate(dispatched):
                aid = claim["attempt_id"]
                bid = claim["batch_id"]
                loc = claim["batch"]["items"][0]["locator"]
                ver = {loc: f"sha256:s{idx}"}
                span = [{"source": loc, "pages": [1, 2]}]
                checkpoints.register_attempt(
                    work, attempt_id=aid, batch_id=bid, lineage_id=bid,
                    assigned_spans=span, expected_source_versions=ver, now=clock.now,
                )
                chunk = _make_valid_chunk(aid, bid, "c1", source=loc, version=f"sha256:s{idx}", pages=[1, 2])
                checkpoints.write_worker_chunk(work, aid, chunk, owner_role="worker")
                if idx != 1:
                    host.emit_chunk(aid, {"chunk_id": "c1"}, delay=10.0)

            # Non-shared storage path: parent persists returned chunk verbatim.
            non_shared_chunk = _make_valid_chunk(
                dispatched[1]["attempt_id"], dispatched[1]["batch_id"], "c2",
                source=dispatched[1]["batch"]["items"][0]["locator"],
                version="sha256:s1",
                pages=[1, 2],
            )
            with self.assertRaises(subject_state.WriterOwnershipError):
                checkpoints.persist_returned_chunk(work, dispatched[1]["attempt_id"], non_shared_chunk, owner_role="worker")
            checkpoints.persist_returned_chunk(work, dispatched[1]["attempt_id"], non_shared_chunk, owner_role="parent")

            clock.advance(15.0)
            events = host.poll_events()
            chunk_events = [e for e in events if e.event_type == "chunk"]
            self.assertEqual(len(chunk_events), 4)  # worker #2's notification was lost!

            # Parent reconciles all 5 attempts once — recovers worker #2's c1 and c2 without loss.
            totals = {}
            for claim in dispatched:
                aid = claim["attempt_id"]
                rec = checkpoints.reconcile_attempt_chunks(work, aid, now=clock.now)
                totals[aid] = rec["accepted_count"]
            self.assertEqual(totals[dispatched[0]["attempt_id"]], 1)
            self.assertEqual(totals[dispatched[1]["attempt_id"]], 2)
            self.assertEqual(sum(totals.values()), 6)

            # Second reconciliation is a pure idempotent no-op.
            rec_again = checkpoints.reconcile_attempt_chunks(work, dispatched[1]["attempt_id"], now=clock.now + 5.0)
            self.assertEqual(rec_again["newly_accepted"], [])
            self.assertEqual(rec_again["accepted_count"], 2)


class TimeoutRetryBudgetTests(unittest.TestCase):
    """Scenarios C05, C08, C12, and C13: stall handling, confirmed cancellation, and lineage retries."""

    def test_c05_reconciles_lost_notification_cancels_retries_only_uncovered_and_rejects_stale_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 2,
                    "cancellation_mode": "supported",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            assigned = [
                {"source": "exams/e1.pdf", "pages": [1, 2], "units": 4.0},
                {"source": "exams/e1.pdf", "pages": [3, 4], "units": 4.0},
                {"source": "exams/e1.pdf", "pages": [5, 6], "units": 4.0},
            ]
            versions = {"exams/e1.pdf": "sha256:e1"}
            batches = qm.plan_batches([
                {"id": "e1", "locator": "exams/e1.pdf", "pages": 6, "content_class": "ordinary_scan"},
            ])
            queue = qm.DispatchQueue(work, batches=batches, host_capacity=2)
            claim = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                    effort="medium", batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )[0]
            aid = claim["attempt_id"]
            bid = claim["batch_id"]
            timer.arm_timer(
                work, aid, model="prov/m1@medium", speed="standard", effort="medium",
                content_class="ordinary_scan", units=12.0, largest=4.0, now=clock.now,
            )
            checkpoints.register_attempt(
                work, attempt_id=aid, batch_id=bid, lineage_id=bid,
                assigned_spans=assigned, expected_source_versions=versions, max_retries=2, now=clock.now,
            )

            # Worker saves chunk 1 (notified) and chunk 2 (notification LOST), then stalls on pages 5-6.
            checkpoints.write_worker_chunk(
                work, aid, _make_valid_chunk(aid, bid, "c1", source="exams/e1.pdf", version="sha256:e1", pages=[1, 2]),
            )
            checkpoints.write_worker_chunk(
                work, aid, _make_valid_chunk(aid, bid, "c2", source="exams/e1.pdf", version="sha256:e1", pages=[3, 4]),
            )
            clock.advance(500.0)  # past heavy idle 480s

            res = checkpoints.handle_timeout_or_stall(
                work, aid, now=clock.now, host=host, queue=queue, desired_parts=1,
            )
            self.assertEqual(res["status"], "retry_scheduled")
            self.assertEqual(res["reconciled"]["accepted_count"], 2)  # both c1 & c2 recovered!
            self.assertTrue(res["cancellation_confirmed"])
            # Only uncovered pages [5, 6] are assigned to replacement!
            self.assertEqual(len(res["replacements"]), 1)
            self.assertEqual(res["replacements"][0]["spans"][0]["pages"], [5, 6])
            self.assertEqual(res["replacements"][0]["lineage_id"], bid)
            self.assertEqual(res["retries_remaining"], 1)
            self.assertEqual(queue.active_count, 0)

            # Original timer closed as stop (not done) with preserved original deadlines.
            t_rec = timer.load_timer(work, aid)
            self.assertEqual(t_rec["outcome"], "stop")
            self.assertEqual(t_rec["idle"], 480)
            self.assertEqual(t_rec["hard"], 1500)

            # Late stale chunk written to cancelled attempt is rejected without corrupting ledger.
            checkpoints.write_worker_chunk(
                work, aid, _make_valid_chunk(aid, bid, "c3_stale", source="exams/e1.pdf", version="sha256:e1", pages=[5, 6]),
            )
            stale_rec = checkpoints.reconcile_attempt_chunks(work, aid, now=clock.now + 10.0)
            self.assertEqual(stale_rec["newly_accepted"], [])
            self.assertEqual(stale_rec["accepted_count"], 2)

    def test_c05_racing_completion_accepted_without_cancelling_or_spending_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 1,
                    "cancellation_mode": "supported",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            assigned = [{"source": "exams/r1.pdf", "pages": [1, 2], "units": 4.0}]
            versions = {"exams/r1.pdf": "sha256:r1"}
            batches = qm.plan_batches([{"id": "r1", "locator": "exams/r1.pdf", "pages": 2, "content_class": "ordinary_scan"}])
            queue = qm.DispatchQueue(work, batches=batches, host_capacity=1)
            claim = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                    effort="medium", batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )[0]
            aid, bid = claim["attempt_id"], claim["batch_id"]
            timer.arm_timer(
                work, aid, model="prov/m1@medium", speed="standard", effort="medium",
                content_class="ordinary_scan", units=4.0, largest=4.0, now=clock.now,
            )
            checkpoints.register_attempt(
                work, attempt_id=aid, batch_id=bid, lineage_id=bid,
                assigned_spans=assigned, expected_source_versions=versions, now=clock.now,
            )
            checkpoints.write_worker_chunk(
                work, aid, _make_valid_chunk(aid, bid, "c1", source="exams/r1.pdf", version="sha256:r1", pages=[1, 2]),
            )
            host.complete(aid, result={"ok": True}, delay=0.0)
            clock.advance(200.0)  # idle expired, but completion raced on the host!

            res = checkpoints.handle_timeout_or_stall(work, aid, now=clock.now, host=host, queue=queue)
            self.assertEqual(res["status"], "completed_racing")
            self.assertEqual(res["retries_used"], 0)
            self.assertEqual(queue.batches[bid]["status"], "accepted")
            self.assertEqual(queue.active_count, 0)
            self.assertEqual(timer.load_timer(work, aid)["outcome"], "done")
            cancel_events = [e for e in host.event_history if e.event_type == "cancelled"]
            self.assertEqual(cancel_events, [])

    def test_c08_split_descendants_share_lineage_budget_and_exhaust_at_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 2,
                    "cancellation_mode": "supported",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            assigned = [
                {"source": "exams/big.pdf", "pages": [1, 2], "units": 4.0},
                {"source": "exams/big.pdf", "pages": [3, 4], "units": 4.0},
            ]
            versions = {"exams/big.pdf": "sha256:big"}
            batches = qm.plan_batches([{"id": "big", "locator": "exams/big.pdf", "pages": 4, "content_class": "ordinary_scan"}])
            queue = qm.DispatchQueue(work, batches=batches, host_capacity=2)
            claim = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                    effort="medium", batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )[0]
            root_aid, root_bid = claim["attempt_id"], claim["batch_id"]
            checkpoints.register_attempt(
                work, attempt_id=root_aid, batch_id=root_bid, lineage_id=root_bid,
                assigned_spans=assigned, expected_source_versions=versions, max_retries=2, now=clock.now,
            )

            # Fail root batch and split into 2 replacements -> consumes BOTH retries (remaining = 0).
            res_root = checkpoints.handle_timeout_or_stall(
                work, root_aid, now=clock.advance(400.0), host=host, queue=queue, desired_parts=2,
                split_candidates=assigned,
            )
            self.assertEqual(res_root["status"], "retry_scheduled")
            self.assertEqual(len(res_root["replacements"]), 2)
            self.assertEqual(res_root["retries_remaining"], 0)

            # Fail both descendant replacements -> NO further retries, marked exhausted + explicit gaps.
            for idx, rep in enumerate(res_root["replacements"], start=1):
                rep_aid = f"{root_bid}-r{idx}"
                host.spawn(
                    rep_aid, role="exam_reader", provider="prov", model_id="m1",
                    effort="medium", batch_id=rep["batch_id"], idempotency_key=f"k-{rep_aid}",
                )
                checkpoints.register_attempt(
                    work, attempt_id=rep_aid, batch_id=rep["batch_id"], lineage_id=rep["lineage_id"],
                    assigned_spans=rep["spans"], expected_source_versions=versions, now=clock.now,
                )
                rep_res = checkpoints.handle_timeout_or_stall(
                    work, rep_aid, now=clock.advance(400.0), host=host, desired_parts=2,
                )
                self.assertEqual(rep_res["status"], "exhausted")
                self.assertEqual(rep_res["replacements"], [])
                self.assertEqual(rep_res["retries_remaining"], 0)
                self.assertEqual(len(rep_res["gaps"]), 1)

            budget = checkpoints.load_ledger(work)["lineage_budgets"][root_bid]
            self.assertEqual(budget["used"], 2)
            self.assertEqual(budget["remaining"], 0)

    def test_c12_non_retryable_conditions_never_spend_retry_or_launch_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 2,
                    "cancellation_mode": "supported",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            for idx, reason in enumerate(("missing_key", "unsupported_input", "denied_access", "quota_exhausted", "spending_ceiling")):
                aid = f"nr-{idx}"
                bid = f"BNR{idx}"
                span = [{"source": f"exams/locked_{idx}.pdf", "pages": [1, 2], "units": 4.0}]
                host.spawn(aid, role="exam_reader", provider="prov", model_id="m1", effort="medium", batch_id=bid)
                checkpoints.register_attempt(
                    work, attempt_id=aid, batch_id=bid, lineage_id=bid,
                    assigned_spans=span, expected_source_versions={f"exams/locked_{idx}.pdf": "sha256:x"},
                    max_retries=2, now=clock.now,
                )
                res = checkpoints.handle_timeout_or_stall(
                    work, aid, now=clock.advance(10.0), host=host, non_retryable_reason=reason,
                )
                self.assertEqual(res["status"], "blocked_non_retryable")
                self.assertEqual(res["non_retryable_reason"], reason)
                self.assertEqual(res["replacements"], [])
                self.assertEqual(res["retries_used"], 0)
                self.assertEqual(len(res["gaps"]), 1)

    def test_c13_one_retry_left_for_three_part_split_issues_one_compliant_replacement_plus_gaps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 2,
                    "cancellation_mode": "supported",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            # Lineage already spent 1 retry, leaving exactly 1 retry left.
            bid = "B013"
            aid = "B013-a2"
            parts = [
                {"source": "exams/p13.pdf", "pages": [1, 5], "units": 15.0, "priority": 10},  # OVER 12.0 limit!
                {"source": "exams/p13.pdf", "pages": [6, 9], "units": 8.0, "priority": 9},    # compliant & highest priority
                {"source": "exams/p13.pdf", "pages": [10, 12], "units": 6.0, "priority": 5},  # becomes explicit gap
                {"source": "exams/p13.pdf", "pages": [13, 14], "units": 4.0, "priority": 3},  # becomes explicit gap
            ]
            host.spawn(aid, role="exam_reader", provider="prov", model_id="m1", effort="medium", batch_id=bid)
            checkpoints.register_attempt(
                work, attempt_id=aid, batch_id=bid, lineage_id=bid,
                assigned_spans=parts, expected_source_versions={"exams/p13.pdf": "sha256:p13"},
                max_retries=2, now=clock.now,
            )
            checkpoints.reserve_lineage_retries(
                work, bid, desired_parts=1, attempt_id="B013-a1", reason="first retry",
            )

            res = checkpoints.handle_timeout_or_stall(
                work, aid, now=clock.advance(400.0), host=host, desired_parts=3, split_candidates=parts,
            )
            self.assertEqual(res["status"], "retry_scheduled")
            self.assertEqual(len(res["replacements"]), 1)
            self.assertEqual(res["replacements"][0]["spans"][0]["pages"], [6, 9])
            self.assertLessEqual(res["replacements"][0]["units"], qm.MAX_BATCH_UNITS)
            self.assertLessEqual(res["replacements"][0]["file_count"], qm.MAX_BATCH_FILES)
            self.assertEqual(res["retries_remaining"], 0)
            # All other 3 candidate spans are explicitly recorded as gaps.
            gap_pages = [g["pages"] for g in res["gaps"]]
            self.assertIn([1, 5], gap_pages)
            self.assertIn([10, 12], gap_pages)
            self.assertIn([13, 14], gap_pages)


class UnconfirmedQuarantineAndRecoveryTests(unittest.TestCase):
    """Scenarios C09, C10, and C14: quarantine, abandon, disclosure, and crash recovery."""

    def test_c14_two_slot_and_one_slot_uncancellable_abandon_and_late_return(self) -> None:
        # Part 1: 2-slot uncancellable host -> free slot continues, abandon allows delegated planning.
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 2,
                    "cancellation_mode": "unsupported",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            batches = qm.plan_batches([
                {"id": "a", "locator": "exams/a.pdf", "pages": 2, "content_class": "ordinary_scan"},
                {"id": "b", "locator": "exams/b.pdf", "pages": 2, "content_class": "ordinary_scan"},
            ])
            queue = qm.DispatchQueue(work, batches=batches, host_capacity=2)
            dispatched = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                    effort="medium", batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )
            a_claim, b_claim = dispatched[0], dispatched[1]
            a_aid, a_bid = a_claim["attempt_id"], a_claim["batch_id"]
            b_aid, b_bid = b_claim["attempt_id"], b_claim["batch_id"]
            a_loc = a_claim["batch"]["items"][0]["locator"]
            b_loc = b_claim["batch"]["items"][0]["locator"]
            checkpoints.register_attempt(
                work, attempt_id=a_aid, batch_id=a_bid, lineage_id=a_bid,
                assigned_spans=[{"source": a_loc, "pages": [1, 2]}],
                expected_source_versions={a_loc: "sha256:a"}, now=clock.now,
            )
            checkpoints.register_attempt(
                work, attempt_id=b_aid, batch_id=b_bid, lineage_id=b_bid,
                assigned_spans=[{"source": b_loc, "pages": [1, 2]}],
                expected_source_versions={b_loc: "sha256:b"}, now=clock.now,
            )
            timer.arm_timer(
                work, a_aid, model="prov/m1@medium", speed="standard", effort="medium",
                content_class="ordinary_scan", units=4.0, largest=4.0, now=clock.now,
            )

            # Expire attempt A without confirmed cancellation -> timed_out_unconfirmed!
            clock.advance(200.0)
            exp = checkpoints.handle_timeout_or_stall(work, a_aid, now=clock.now, host=host, queue=queue)
            self.assertEqual(exp["status"], "timed_out_unconfirmed")
            self.assertTrue(exp["slot_reserved"])
            self.assertEqual(queue.active_count, 2)  # both slots still occupied
            self.assertEqual(queue.available_slots, 0)
            self.assertEqual(exp["choices"], ["resume_on_termination", "abandon_unconfirmed"])

            # Free slot B completes cleanly while A stays quarantined!
            checkpoints.write_worker_chunk(
                work, b_aid, _make_valid_chunk(b_aid, b_bid, "bc1", source=b_loc, version="sha256:b", pages=[1, 2]),
            )
            host.complete(b_aid, result={"ok": True}, delay=0.0)
            b_ev = [e for e in host.poll_events() if e.attempt_id == b_aid and e.event_type == "completed"][0]
            queue.on_terminal_event(b_ev, now=clock.now)
            self.assertEqual(queue.active_count, 1)  # ONLY A holds a slot now
            self.assertEqual(queue.available_slots, 1)
            self.assertFalse(queue.is_complete())

            # Abandon A on 2-slot host -> delegated planning allowed (1 free slot), queue completes with gaps!
            ab = checkpoints.abandon_unconfirmed(work, a_aid, now=clock.now, queue=queue)
            self.assertEqual(ab["status"], "abandoned_proceed_delegated")
            self.assertTrue(ab["delegated_planning_allowed"])
            self.assertEqual(ab["free_slots"], 1)
            self.assertTrue(ab["slot_reserved"])
            self.assertEqual(queue.active_count, 1)  # slot STILL reserved until host release!
            self.assertTrue(queue.is_complete())

            # Late return arriving after abandon is archived privately and slot stays held until host_terminated!
            late_chunk = _make_valid_chunk(a_aid, a_bid, "late1", source=a_loc, version="sha256:a", pages=[1, 2])
            lr1 = checkpoints.handle_late_return(
                work, a_aid, now=clock.advance(30.0), chunks=[late_chunk], host_terminated=False, queue=queue,
            )
            self.assertEqual(lr1["disposition"], "archived")
            self.assertTrue(lr1["slot_reserved"])
            self.assertEqual(queue.active_count, 1)
            self.assertEqual(queue.batches[a_bid]["status"], "exhausted")

            # Host confirms termination -> releases slot cleanly, duplicate replay ignored.
            host.release_confirmed(a_aid)
            lr2 = checkpoints.handle_late_return(
                work, a_aid, now=clock.advance(10.0), chunks=[late_chunk], host_terminated=True, queue=queue,
            )
            self.assertFalse(lr2["slot_reserved"])
            self.assertEqual(queue.active_count, 0)
            self.assertEqual(queue.batches[a_bid]["status"], "exhausted")

        # Part 2: 1-slot uncancellable host -> abandon blocks delegated planning (0 free slots), offers wait/manual.
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 1,
                    "cancellation_mode": "fail",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            batches = qm.plan_batches([
                {"id": "only", "locator": "exams/only.pdf", "pages": 2, "content_class": "ordinary_scan"},
            ])
            queue = qm.DispatchQueue(work, batches=batches, host_capacity=1)
            claim = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                    effort="medium", batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )[0]
            aid, bid = claim["attempt_id"], claim["batch_id"]
            loc = claim["batch"]["items"][0]["locator"]
            checkpoints.register_attempt(
                work, attempt_id=aid, batch_id=bid, lineage_id=bid,
                assigned_spans=[{"source": loc, "pages": [1, 1]}, {"source": loc, "pages": [2, 2]}],
                expected_source_versions={loc: "sha256:o"}, now=clock.now,
            )
            # Save partial progress on page 1 before expiring.
            checkpoints.write_worker_chunk(
                work, aid, _make_valid_chunk(aid, bid, "p1", source=loc, version="sha256:o", pages=[1, 1]),
            )
            exp = checkpoints.handle_timeout_or_stall(work, aid, now=clock.advance(200.0), host=host, queue=queue)
            self.assertEqual(exp["status"], "timed_out_unconfirmed")
            self.assertEqual(exp["cancel_status"], "cancel_failed")
            self.assertTrue(exp["blocked"])
            self.assertEqual(exp["free_slots"], 0)

            ab = checkpoints.abandon_unconfirmed(work, aid, now=clock.now, queue=queue)
            self.assertEqual(ab["status"], "abandoned_blocked_no_free_slot")
            self.assertFalse(ab["delegated_planning_allowed"])
            self.assertEqual(ab["free_slots"], 0)
            self.assertEqual(ab["saved_evidence"]["accepted_count"], 1)
            self.assertEqual(ab["choices"], ["wait_for_confirmed_termination", "export_guided_manual_handoff"])

        # Part 3: Unabandoned timed_out_unconfirmed late return accepted AT MOST ONCE!
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 1,
                    "cancellation_mode": "unsupported",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            batches = qm.plan_batches([{"id": "w1", "locator": "exams/w1.pdf", "pages": 2, "content_class": "ordinary_scan"}])
            queue = qm.DispatchQueue(work, batches=batches, host_capacity=1)
            claim = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                    effort="medium", batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )[0]
            aid, bid = claim["attempt_id"], claim["batch_id"]
            loc = claim["batch"]["items"][0]["locator"]
            checkpoints.register_attempt(
                work, attempt_id=aid, batch_id=bid, lineage_id=bid,
                assigned_spans=[{"source": loc, "pages": [1, 2]}],
                expected_source_versions={loc: "sha256:w1"}, now=clock.now,
            )
            checkpoints.handle_timeout_or_stall(work, aid, now=clock.advance(200.0), host=host, queue=queue)
            late_chunk = _make_valid_chunk(aid, bid, "lc1", source=loc, version="sha256:w1", pages=[1, 2])
            first = checkpoints.handle_late_return(
                work, aid, now=clock.advance(10.0), chunks=[late_chunk], host_terminated=False, queue=queue,
            )
            self.assertEqual(first["disposition"], "accepted_once")
            self.assertTrue(first["slot_reserved"])  # host not terminated yet!
            second = checkpoints.handle_late_return(
                work, aid, now=clock.advance(5.0), chunks=[late_chunk], host_terminated=True, queue=queue,
            )
            self.assertEqual(second["disposition"], "archived_duplicate")
            self.assertFalse(second["slot_reserved"])
            self.assertEqual(queue.active_count, 0)

    def test_c09_no_callback_no_cancel_disclosure_and_no_duplicate_on_resume(self) -> None:
        caps = {"callbacks_enabled": False, "cancellation_mode": "unsupported", "shared_storage": True}
        disc = checkpoints.disclose_host_limitations(caps)
        self.assertFalse(disc["active_watchdog_available"])
        self.assertTrue(disc["disclosure_required"])
        self.assertTrue(disc["smaller_batch_recommended"])
        self.assertLessEqual(disc["recommended_max_units"], 6.0)
        self.assertLessEqual(disc["recommended_max_files"], 3)
        self.assertEqual(disc["deadline_evaluation_mode"], "next_permitted_event_or_resume")
        self.assertNotIn("active watchdog enabled", disc["disclosure"].casefold())

        # Resume while an attempt is still live on host MUST NOT duplicate it.
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 1,
                    "callbacks_enabled": False,
                    "cancellation_mode": "unsupported",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            batches = qm.plan_batches([{"id": "live1", "locator": "exams/live1.pdf", "pages": 2, "content_class": "text"}])
            queue = qm.DispatchQueue(work, batches=batches, host_capacity=1)
            claim = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                    effort="medium", batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )[0]
            aid, bid = claim["attempt_id"], claim["batch_id"]
            checkpoints.register_attempt(
                work, attempt_id=aid, batch_id=bid, lineage_id=bid,
                assigned_spans=[{"source": "exams/live1.pdf", "pages": [1, 2]}],
                expected_source_versions={"exams/live1.pdf": "sha256:l1"}, now=clock.now,
            )
            rec = checkpoints.recover_on_resume(work, now=clock.advance(500.0), host=host, queue=queue)
            self.assertIn(aid, rec["still_live_attempts"])
            self.assertEqual(len(host.dispatches), 1)  # NEVER duplicated!

            # Now late completion arrives on next permitted event.
            checkpoints.write_worker_chunk(
                work, aid, _make_valid_chunk(aid, bid, "lc1", source="exams/live1.pdf", version="sha256:l1", pages=[1, 2]),
            )
            host.complete(aid, result={"ok": True}, delay=0.0)
            rec2 = checkpoints.recover_on_resume(work, now=clock.advance(10.0), host=host, queue=queue)
            self.assertIn(aid, rec2["published_completions"])
            self.assertEqual(queue.batches[bid]["status"], "accepted")
            self.assertEqual(queue.active_count, 0)

    def test_c10_crash_recovery_all_four_points_and_nested_state_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            subject_state.StateManifest(work).update(output_revision=3, phase="reading")
            clock = FakeClock(start=0.0)
            host = SimulatedHost(
                {
                    "concurrency_cap": 5,
                    "cancellation_mode": "supported",
                    "providers": [{"provider": "prov", "model_id": "m1", "supported_efforts": ["medium"]}],
                },
                clock=clock,
            )
            batches = qm.plan_batches([
                {"id": f"c{i}", "locator": f"exams/c{i}.pdf", "pages": 2, "content_class": "text"}
                for i in range(1, 4)
            ])
            queue = qm.DispatchQueue(work, batches=batches, host_capacity=5)

            # 1) Crash after claim (before host launch) for batch 1.
            c1 = queue.claim_next_eligible(now=clock.now)
            assert c1 is not None
            spent_key = c1["idempotency_key"]

            # 2) Crash after launch (still live on host) for batch 2.
            c2 = queue.claim_next_eligible(now=clock.now)
            assert c2 is not None
            host.spawn(
                c2["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                effort="medium", batch_id=c2["batch_id"], idempotency_key=c2["idempotency_key"],
            )
            queue.mark_launched(c2["attempt_id"], host_task_id=c2["attempt_id"], now=clock.now)
            checkpoints.register_attempt(
                work, attempt_id=c2["attempt_id"], batch_id=c2["batch_id"], lineage_id=c2["batch_id"],
                assigned_spans=[{"source": "exams/c2.pdf", "pages": [1, 2]}],
                expected_source_versions={"exams/c2.pdf": "sha256:c2"}, now=clock.now,
            )

            # 3) Crash during commit (leftover .tmp file) + 4) crash between validation and publication for batch 3.
            c3 = queue.claim_next_eligible(now=clock.now)
            assert c3 is not None
            host.spawn(
                c3["attempt_id"], role="exam_reader", provider="prov", model_id="m1",
                effort="medium", batch_id=c3["batch_id"], idempotency_key=c3["idempotency_key"],
            )
            queue.mark_launched(c3["attempt_id"], host_task_id=c3["attempt_id"], now=clock.now)
            checkpoints.register_attempt(
                work, attempt_id=c3["attempt_id"], batch_id=c3["batch_id"], lineage_id=c3["batch_id"],
                assigned_spans=[{"source": "exams/c3.pdf", "pages": [1, 2]}],
                expected_source_versions={"exams/c3.pdf": "sha256:c3"}, now=clock.now,
            )
            timer.arm_timer(
                work, c3["attempt_id"], model="prov/m1@medium", speed="standard", effort="medium",
                content_class="text", units=2.0, largest=2.0, now=clock.now,
            )
            c3_dir = checkpoints.chunk_dir(work, c3["attempt_id"])
            c3_dir.mkdir(parents=True, exist_ok=True)
            (c3_dir / "partial.json.tmp").write_text("{interrupted", encoding="utf-8")
            checkpoints.write_worker_chunk(
                work, c3["attempt_id"],
                _make_valid_chunk(c3["attempt_id"], c3["batch_id"], "ch1", source="exams/c3.pdf", version="sha256:c3", pages=[1, 2]),
            )
            host.complete(c3["attempt_id"], result={"ok": True}, delay=0.0)

            # Plant an unknown nested .exam-prep directory and an orphaned timer file.
            nested = work / "subdir" / ".exam-prep"
            nested.mkdir(parents=True)
            (nested / "unknown.txt").write_text("keep me", encoding="utf-8")
            orphan_timer = work / ".exam-prep" / "timers" / "orphan-att.json"
            orphan_timer.parent.mkdir(parents=True, exist_ok=True)
            orphan_timer.write_text(json.dumps({"attempt": "orphan-att", "start": 0, "progress": 0, "idle": 180, "hard": 480}), encoding="utf-8")

            # Resume recovers all 4 crash points cleanly!
            rec = checkpoints.recover_on_resume(work, now=clock.advance(50.0), host=host, queue=queue)
            self.assertIn(c1["attempt_id"], rec["released_unlaunched_claims"])
            self.assertIn(spent_key, queue.idempotency_keys)  # spent key stays spent
            self.assertEqual(queue.batches[c1["batch_id"]]["status"], "pending")
            self.assertIn(c2["attempt_id"], rec["still_live_attempts"])
            self.assertEqual(queue.batches[c2["batch_id"]]["status"], "active")
            self.assertIn(c3["attempt_id"], rec["published_completions"])
            self.assertEqual(queue.batches[c3["batch_id"]]["status"], "accepted")
            self.assertEqual(timer.load_timer(work, c3["attempt_id"])["outcome"], "done")
            self.assertEqual(len(rec["temp_files_found"]), 1)
            self.assertEqual(rec["nested_state_roots"], ["subdir/.exam-prep"])
            self.assertTrue((nested / "unknown.txt").is_file())  # NEVER deleted automatically!
            self.assertIn("orphan-att", rec["orphaned_timers"])
            # Prior good output revision preserved untouched.
            self.assertEqual(subject_state.StateManifest(work).load()["output_revision"], 3)

    def test_checkpoints_cli_validate_reconcile_close_disclose_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = _init_subject(tmp)
            caps_path = work / "caps.json"
            caps_path.write_text(json.dumps({"callbacks_enabled": False, "cancellation_mode": "unsupported"}), encoding="utf-8")
            disc = _run_py(SCRIPTS / "checkpoints.py", "disclose", "--capabilities", str(caps_path), "--json", cwd=work)
            self.assertEqual(disc.returncode, 0, disc.stdout + disc.stderr)
            self.assertFalse(json.loads(disc.stdout)["active_watchdog_available"])

            chunk = _make_valid_chunk("cli-a1", "B001", "c1", source="exams/x.pdf", version="sha256:x", pages=[1, 2])
            chunk_path = work / "c1.json"
            chunk_path.write_text(json.dumps(chunk), encoding="utf-8")
            val = _run_py(SCRIPTS / "checkpoints.py", "validate-chunk", "--attempt", "cli-a1", "--input", str(chunk_path), "--json", cwd=work)
            self.assertEqual(val.returncode, 0, val.stdout + val.stderr)
            self.assertTrue(json.loads(val.stdout)["ok"])

            checkpoints.register_attempt(
                work, attempt_id="cli-a1", batch_id="B001", lineage_id="B001",
                assigned_spans=[{"source": "exams/x.pdf", "pages": [1, 2]}],
                expected_source_versions={"exams/x.pdf": "sha256:x"}, now=0.0,
            )
            checkpoints.write_worker_chunk(work, "cli-a1", chunk)
            rec = _run_py(SCRIPTS / "checkpoints.py", "reconcile", "--root", str(work), "--attempt", "cli-a1", "--now", "10", "--json", cwd=work)
            self.assertEqual(rec.returncode, 0, rec.stdout + rec.stderr)
            self.assertEqual(json.loads(rec.stdout)["accepted_count"], 1)

            cls = _run_py(SCRIPTS / "checkpoints.py", "close", "--root", str(work), "--attempt", "cli-a1", "--now", "20", "--json", cwd=work)
            self.assertEqual(cls.returncode, 0, cls.stdout + cls.stderr)
            self.assertEqual(json.loads(cls.stdout)["outcome"], "done")

            st = _run_py(SCRIPTS / "checkpoints.py", "status", "--root", str(work), "--attempt", "cli-a1", "--json", cwd=work)
            self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
            self.assertEqual(json.loads(st.stdout)["attempt"]["outcome"], "done")


if __name__ == "__main__":
    unittest.main()
