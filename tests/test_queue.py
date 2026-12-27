"""Automated unit and simulated-host tests for workload estimation and rolling dispatch (#5)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import queue_manager as qm, subject_state
from tests.sim_host import FakeClock, SimulatedHost

ROOT = Path(__file__).resolve().parent.parent


class WorkloadEstimationTests(unittest.TestCase):
    def test_estimate_units_scoring_and_shared_context(self) -> None:
        self.assertEqual(qm.estimate_units({"id": "t1", "pages": 6, "content_class": "text"}), 6.0)
        self.assertEqual(qm.estimate_units({"id": "s1", "pages": 4, "content_class": "ordinary_scan"}), 8.0)
        self.assertEqual(qm.estimate_units({"id": "d1", "pages": 3, "content_class": "dense"}), 9.0)
        self.assertEqual(qm.estimate_units({"id": "h1", "pages": 2, "handwritten": True}), 6.0)
        # Worked example from D04: 5 dense correction pages cost 17.5 units.
        self.assertEqual(
            qm.estimate_units({"id": "c1", "pages": 5, "content_class": "dense", "is_correction": True}),
            17.5,
        )
        # Correction inferred from role field.
        self.assertEqual(
            qm.estimate_units({"id": "c2", "pages": 4, "content_class": "ordinary_scan", "role": "correction"}),
            10.0,
        )
        # Mixed page breakdown.
        self.assertEqual(
            qm.estimate_units({
                "id": "m1",
                "text_pages": 2,
                "ordinary_scan_pages": 1,
                "dense_pages": 1,
                "correction_pages": 2,
            }),
            8.0,
        )
        # Shared context counted once across items when seen_context_ids is shared.
        seen: set[str] = set()
        first = qm.estimate_units(
            {"id": "q1", "pages": 2, "content_class": "text", "shared_context_id": "ctx-a", "shared_context_units": 2.5},
            seen_context_ids=seen,
        )
        second = qm.estimate_units(
            {"id": "q2", "pages": 2, "content_class": "text", "shared_context_id": "ctx-a", "shared_context_units": 2.5},
            seen_context_ids=seen,
        )
        self.assertEqual(first, 4.5)
        self.assertEqual(second, 2.0)

        with self.assertRaises(ValueError):
            qm.estimate_units({"id": "bad", "pages": -1, "content_class": "text"})

    def test_plan_batches_splits_oversized_and_enforces_exceptions(self) -> None:
        # 5 dense correction pages (17.5 units) -> split into 3 pages (10.5) and 2 pages (7.0).
        dense_corr = {
            "id": "corr5",
            "locator": "exams/corr5.pdf",
            "pages": 5,
            "content_class": "dense",
            "is_correction": True,
        }
        batches = qm.plan_batches([dense_corr])
        self.assertEqual(len(batches), 2)
        self.assertEqual([b["units"] for b in batches], [10.5, 7.0])
        self.assertEqual([b["original_units"] for b in batches], [10.5, 7.0])
        self.assertEqual([b["items"][0]["page_range"] for b in batches], [[1, 3], [4, 5]])
        self.assertTrue(all(b["file_count"] == 1 for b in batches))

        # 14-page ordinary scan compilation (28.0 units) -> 5 + 5 + 4 pages (10, 10, 8).
        comp14 = {
            "id": "comp14",
            "locator": "exams/compilation_14p.pdf",
            "pages": 14,
            "content_class": "ordinary_scan",
        }
        comp_batches = qm.plan_batches([comp14])
        self.assertEqual([b["units"] for b in comp_batches], [10.0, 10.0, 8.0])
        self.assertEqual([b["items"][0]["page_range"] for b in comp_batches], [[1, 5], [6, 10], [11, 14]])
        self.assertTrue(all(b["units"] <= 12.0 and b["file_count"] <= 5 for b in comp_batches))

        # Indivisible oversized item rejected without valid exception.
        huge_single = {
            "id": "huge1",
            "locator": "exams/huge_sheet.pdf",
            "pages": 5,
            "content_class": "dense",
            "indivisible": True,
        }
        with self.assertRaises(qm.BatchLimitError):
            qm.plan_batches([huge_single])

        # Incomplete exception (missing checkpoint_plan) still rejected.
        with self.assertRaises(qm.BatchLimitError):
            qm.plan_batches(
                [huge_single],
                exceptions={"huge1": {"reason": "Single multi-page proof", "coverage_boundary": "Q1 (pp 1-5)"}},
            )

        # Complete exception accepted and recorded cleanly.
        exc = {
            "reason": "Single indivisible derivation across 5 pages",
            "coverage_boundary": "Q1 (pp 1-5)",
            "checkpoint_plan": "Checkpoint after setup, lemma, and final proof",
        }
        exc_batches = qm.plan_batches([huge_single], exceptions={"huge1": exc})
        self.assertEqual(len(exc_batches), 1)
        self.assertEqual(exc_batches[0]["units"], 15.0)
        self.assertEqual(exc_batches[0]["original_units"], 15.0)
        self.assertEqual(exc_batches[0]["indivisible_exception"], exc)

    def test_plan_batches_grouping_boundaries_tiny_archive_and_priority(self) -> None:
        items = [
            # Explicit grouping: statement + correction kept in one batch.
            {"id": "s_old", "locator": "exams/old_stmt.pdf", "pages": 2, "content_class": "text", "role": "exam", "year": 2021, "relevant": True},
            {"id": "c_old", "locator": "exams/old_key.pdf", "pages": 2, "content_class": "text", "role": "correction", "year": 2021, "relevant": True},
            # Unambiguous stem match: exam + correction grouped automatically.
            {"id": "stem_e", "locator": "exams/final_2024_exam.pdf", "pages": 3, "content_class": "ordinary_scan", "role": "exam", "year": 2024},
            {"id": "stem_c", "locator": "exams/final_2024_correction.pdf", "pages": 2, "content_class": "ordinary_scan", "role": "correction", "year": 2024},
            # Pair link via correction_of.
            {"id": "pair_e", "locator": "exams/midterm_2023.pdf", "pages": 2, "content_class": "text", "role": "exam", "year": 2023},
            {"id": "pair_c", "locator": "exams/sol_xyz.pdf", "pages": 2, "content_class": "text", "role": "correction", "correction_of": "pair_e", "year": 2023},
            # Uncertain scan should be sampled early.
            {"id": "unc1", "locator": "exams/blurry_photo.jpg", "pages": 1, "content_class": "ordinary_scan", "uncertain_scan": True, "year": 2022},
            # Large compilation with coherent boundaries (4+4+6 = 14 text pages -> [1-8] and [9-14], NOT [1-7]/[8-14]).
            {
                "id": "book",
                "locator": "exams/multi_year.pdf",
                "pages": 14,
                "content_class": "text",
                "year": 2025,
                "boundaries": [
                    {"start_page": 1, "end_page": 4, "label": "2020 Final"},
                    {"start_page": 5, "end_page": 8, "label": "2021 Final"},
                    {"start_page": 9, "end_page": 14, "label": "2022 Final"},
                ],
            },
            # Low-relevance item goes behind relevant items.
            {"id": "irrel", "locator": "exams/legacy_2018.pdf", "pages": 2, "content_class": "text", "year": 2018, "relevant": False},
        ]
        batches = qm.plan_batches(items, groupings=[["s_old", "c_old"]])

        def batch_item_ids(b: dict) -> set[str]:
            return {it.get("parent_item_id") or it["id"] for it in b["items"]}

        # Statements and matching corrections landed in the same batch.
        self.assertTrue(any({"s_old", "c_old"} == batch_item_ids(b) for b in batches))
        self.assertTrue(any({"stem_e", "stem_c"} == batch_item_ids(b) for b in batches))
        self.assertTrue(any({"pair_e", "pair_c"} == batch_item_ids(b) for b in batches))

        # Compilation split cleanly along coherent boundary [1, 8] and [9, 14].
        book_ranges = [b["items"][0]["page_range"] for b in batches if "book" in batch_item_ids(b)]
        self.assertEqual(sorted(book_ranges), [[1, 8], [9, 14]])

        # All batches obey hard limits.
        self.assertTrue(all(b["units"] <= 12.0 and b["file_count"] <= 5 for b in batches))

        # Uncertain scan comes first; low-relevance item comes last.
        self.assertEqual(batch_item_ids(batches[0]), {"unc1"})
        self.assertEqual(batch_item_ids(batches[-1]), {"irrel"})

        # 6 ordinary photo files in one group must split into <= 5 files per batch (3 + 3 balanced).
        photos = [
            {"id": f"ph{i}", "locator": f"exams/p{i}.jpg", "pages": 1, "content_class": "ordinary_scan", "assessment_id": "A2024"}
            for i in range(1, 7)
        ]
        photo_batches = qm.plan_batches(photos)
        self.assertEqual(len(photo_batches), 2)
        self.assertEqual(sorted(b["file_count"] for b in photo_batches), [3, 3])
        self.assertTrue(all(b["units"] == 6.0 for b in photo_batches))

        # Tiny archive is never artificially split just to fill 5 slots.
        tiny = [
            {"id": "tiny1", "locator": "exams/t1.pdf", "pages": 1, "content_class": "text"},
            {"id": "tiny2", "locator": "exams/t2.pdf", "pages": 2, "content_class": "text"},
        ]
        tiny_batches = qm.plan_batches(tiny)
        self.assertEqual(len(tiny_batches), 2)
        self.assertLess(len(tiny_batches), 5)


def _make_host(
    *,
    concurrency_cap: int = 5,
    delivery_mode: str = "event_driven",
    cancellation_mode: str = "supported",
) -> SimulatedHost:
    return SimulatedHost(
        {
            "concurrency_cap": concurrency_cap,
            "delivery_mode": delivery_mode,
            "cancellation_mode": cancellation_mode,
            "providers": [
                {
                    "provider": "openai",
                    "model_id": "reader-fast",
                    "supported_efforts": ["low", "medium", "high"],
                    "vision": True,
                    "available": True,
                }
            ],
        },
        clock=FakeClock(),
    )


def _spawn_on_host(host: SimulatedHost):
    def _spawn(claim: dict) -> dict:
        return host.spawn(
            claim["attempt_id"],
            role=claim["role"],
            provider="openai",
            model_id="reader-fast",
            effort="medium",
            batch_id=claim["batch_id"],
            idempotency_key=claim["idempotency_key"],
            payload={"units": claim["units"]},
        )

    return _spawn


class DispatchQueueHostTests(unittest.TestCase):
    def test_c01_rolling_five_slot_refill_13_batches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            host = _make_host(concurrency_cap=5)
            items = [
                {
                    "id": f"exam_{i:02d}",
                    "assessment_id": f"A{i:02d}",
                    "locator": f"exams/exam_{i:02d}.pdf",
                    "pages": 6,
                    "content_class": "text",
                    "year": 2026 - (i // 4),
                }
                for i in range(1, 14)
            ]
            batches = qm.plan_batches(items)
            self.assertEqual(len(batches), 13)

            queue = qm.DispatchQueue(root, batches=batches, student_limit=5, host_capacity=5)
            self.assertEqual(queue.effective_cap, 5)
            self.assertTrue((root / ".exam-prep" / "queue.json").is_file())

            # Non-parent writer and worker delegation must be rejected.
            worker_view = qm.DispatchQueue(root, owner_role="exam_reader")
            with self.assertRaises(subject_state.WriterOwnershipError):
                worker_view.claim_next_eligible()
            with self.assertRaises(subject_state.WriterOwnershipError):
                queue.claim_next_eligible(requester_role="exam_reader")

            spawn_fn = _spawn_on_host(host)
            initial = queue.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now)
            self.assertEqual(len(initial), 5)
            self.assertEqual(host.active_count, 5)
            self.assertEqual(host.peak_concurrency, 5)

            initial_ids = [c["attempt_id"] for c in initial]
            third_attempt = initial_ids[2]
            remaining_four = set(initial_ids) - {third_attempt}

            # Worker 3 finishes first at t=30; batch 6 starts immediately while the other 4 run.
            host.clock.advance(30)
            host.complete(third_attempt, result={"ok": True, "spans": ["1-6"]}, delay=0.0)
            events = host.poll_events()
            terminal = [e for e in events if e.event_type == "completed"]
            self.assertEqual(len(terminal), 1)
            receipt = queue.on_terminal_event(
                terminal[0],
                now=host.clock.now,
                spawn_fn=spawn_fn,
            )
            self.assertEqual(receipt["status"], "processed")
            self.assertTrue(receipt["released"])
            self.assertEqual(len(receipt["dispatched"]), 1)
            self.assertEqual(receipt["dispatched"][0]["batch_id"], "B006")
            self.assertEqual(host.active_count, 5)
            self.assertTrue(remaining_four.issubset(set(host.active_attempt_ids)))

            # Complete all remaining batches one by one as earliest finishes.
            step = 0
            while not queue.is_complete():
                step += 1
                self.assertLess(step, 40)
                active_id = host.active_attempt_ids[0]
                host.clock.advance(10)
                host.complete(active_id, result={"ok": True}, delay=0.0)
                for ev in host.poll_events():
                    if ev.event_type == "completed":
                        queue.on_terminal_event(ev, now=host.clock.now, spawn_fn=spawn_fn)

            self.assertEqual(host.peak_concurrency, 5)
            self.assertEqual(len(host.dispatches), 13)
            self.assertEqual(host.active_count, 0)
            self.assertTrue(queue.is_complete())
            report = queue.report()
            self.assertEqual(report["accepted_batches"], 13)
            self.assertEqual(report["peak_concurrency"], 5)
            self.assertEqual(report["execution_mode"], "event_driven")

            # Verify persisted queue.json uses UTF-8 LF and matches final state.
            raw = (root / ".exam-prep" / "queue.json").read_bytes()
            self.assertNotIn(b"\r\n", raw)
            persisted = json.loads(raw.decode("utf-8"))
            self.assertEqual(persisted["owner_role"], "parent")
            self.assertEqual(len(persisted["batches"]), 13)

    def test_anti_starvation_promotes_older_skipped_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = [
                {"id": "old_1", "assessment_id": "OLD", "locator": "exams/old.pdf", "pages": 2, "content_class": "text", "year": 2018, "relevant": False},
                {"id": "new_1", "assessment_id": "N1", "locator": "exams/n1.pdf", "pages": 9, "content_class": "text", "year": 2025},
                {"id": "new_2", "assessment_id": "N2", "locator": "exams/n2.pdf", "pages": 9, "content_class": "text", "year": 2025},
                {"id": "new_3", "assessment_id": "N3", "locator": "exams/n3.pdf", "pages": 9, "content_class": "text", "year": 2025},
                {"id": "new_4", "assessment_id": "N4", "locator": "exams/n4.pdf", "pages": 9, "content_class": "text", "year": 2025},
                {"id": "new_5", "assessment_id": "N5", "locator": "exams/n5.pdf", "pages": 9, "content_class": "text", "year": 2025},
            ]
            batches = qm.plan_batches(items)
            queue = qm.DispatchQueue(root, batches=batches, student_limit=1, host_capacity=1, starvation_threshold=2)
            order: list[str] = []
            while True:
                claim = queue.claim_next_eligible()
                if claim is None:
                    break
                order.append(claim["batch"]["items"][0]["id"])
                queue.on_terminal_event(claim["attempt_id"], outcome="completed", result={"ok": True})
            # old_1 is skipped at most starvation_threshold times before running ahead of remaining newer items.
            self.assertLessEqual(order.index("old_1"), 2)

    def test_c02_simultaneous_completions_replay_delayed_and_claim_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            host = _make_host(concurrency_cap=5)
            items = [
                {"id": f"ex_{i:02d}", "assessment_id": f"A{i:02d}", "locator": f"exams/ex_{i:02d}.pdf", "pages": 6, "content_class": "text"}
                for i in range(1, 10)
            ]
            queue = qm.DispatchQueue(root, batches=qm.plan_batches(items), student_limit=5, host_capacity=5)
            spawn_fn = _spawn_on_host(host)
            initial = queue.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now)
            self.assertEqual(len(initial), 5)

            # Complete two workers simultaneously at t=25.
            a0, a1 = initial[0]["attempt_id"], initial[1]["attempt_id"]
            host.clock.advance(25)
            ev0 = host.complete(a0, result={"marker": "authoritative-0"}, delay=0.0)
            host.complete(a1, result={"marker": "authoritative-1"}, delay=0.0)
            due = [e for e in host.poll_events() if e.event_type == "completed"]
            self.assertEqual(len(due), 2)

            # Expensive reconciliation hook must NOT block slot refill.
            batch_receipt = queue.on_terminal_events(due, now=host.clock.now, spawn_fn=spawn_fn)
            self.assertEqual(batch_receipt["released_count"], 2)
            self.assertEqual(len(batch_receipt["dispatched"]), 2)
            self.assertEqual(host.active_count, 5)
            self.assertEqual(host.peak_concurrency, 5)
            self.assertEqual(queue.report()["pending_reconciliation"], 2)

            # Replay ev0 -> must NOT release another slot, dispatch a 6th worker, or overwrite coverage.
            host.replay_event(ev0.seq)
            replayed_events = [e for e in host.poll_events() if e.event_type == "completed"]
            self.assertEqual(len(replayed_events), 1)
            replay_receipt = queue.on_terminal_event(replayed_events[0], now=host.clock.now, spawn_fn=spawn_fn)
            self.assertEqual(replay_receipt["status"], "ignored_duplicate")
            self.assertFalse(replay_receipt["released"])
            self.assertEqual(replay_receipt["dispatched"], [])
            self.assertEqual(host.active_count, 5)
            self.assertEqual(host.peak_concurrency, 5)

            # Delayed stale return with a new event_id cannot overwrite accepted evidence.
            delayed = queue.on_terminal_event(
                a0,
                outcome="completed",
                result={"marker": "stale-overwrite"},
                event_id="late-999",
                now=host.clock.now + 5,
                spawn_fn=spawn_fn,
            )
            self.assertEqual(delayed["status"], "ignored_duplicate")
            self.assertEqual(queue.batches[initial[0]["batch_id"]]["coverage"]["marker"], "authoritative-0")

            # Duplicate idempotency_key cannot be claimed twice.
            existing_key = initial[0]["idempotency_key"]
            host.complete(initial[2]["attempt_id"], result={"marker": "ok"}, delay=0.0)
            for ev in host.poll_events():
                if ev.event_type == "completed":
                    queue.on_terminal_event(ev, now=host.clock.now)
            with self.assertRaises(qm.DuplicateClaimError):
                queue.claim_next_eligible(now=host.clock.now, idempotency_key=existing_key)

            # Simulate crash between claim and launch: reconcile unlaunched claim releases slot, spends key.
            crash_claim = queue.claim_next_eligible(now=host.clock.now)
            self.assertIsNotNone(crash_claim)
            assert crash_claim is not None
            reloaded = qm.DispatchQueue.load(root)
            self.assertIn(crash_claim["idempotency_key"], reloaded.idempotency_keys)
            rec = reloaded.reconcile_unlaunched_claim(
                crash_claim["attempt_id"],
                host_known_attempt_ids=set(host.active_attempt_ids),
                now=host.clock.now,
            )
            self.assertEqual(rec["action"], "released_unlaunched")
            self.assertEqual(reloaded.batches[crash_claim["batch_id"]]["status"], "pending")
            self.assertIn(crash_claim["idempotency_key"], reloaded.idempotency_keys)
            with self.assertRaises(qm.DuplicateClaimError):
                reloaded.claim_next_eligible(now=host.clock.now, idempotency_key=crash_claim["idempotency_key"])

    def test_c03_caps_two_one_zero_and_mixed_roles(self) -> None:
        items = [
            {"id": "c1", "assessment_id": "C1", "locator": "course/ch1.pdf", "pages": 6, "content_class": "text", "worker_role": "course_reader"},
            {"id": "t1", "assessment_id": "T1", "locator": "td/td1.pdf", "pages": 6, "content_class": "text", "worker_role": "td_tp_reader"},
            {"id": "r1", "assessment_id": "R1", "locator": "exams/r1.pdf", "pages": 6, "content_class": "text", "worker_role": "exam_reader"},
            {"id": "r2", "assessment_id": "R2", "locator": "exams/r2.pdf", "pages": 6, "content_class": "text", "worker_role": "exam_reader"},
        ]

        # Cap 2 (host limit) across course reader, TD/TP reader, exam readers, and a retry.
        with tempfile.TemporaryDirectory() as tmp:
            host = _make_host(concurrency_cap=2)
            queue = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items), student_limit=5, host_capacity=2)
            self.assertEqual(queue.effective_cap, 2)
            spawn_fn = _spawn_on_host(host)
            launched = queue.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now)
            self.assertEqual(len(launched), 2)
            self.assertEqual({c["role"] for c in launched}, {"course_reader", "td_tp_reader"})

            # Fail first attempt -> retry shares the exact same global 2-slot cap.
            first_attempt = launched[0]["attempt_id"]
            host.clock.advance(10)
            host.fail(first_attempt, "transient", delay=0.0)
            for ev in host.poll_events():
                if ev.event_type == "failed":
                    rec = queue.on_terminal_event(ev, now=host.clock.now, spawn_fn=spawn_fn)
                    self.assertEqual(len(rec["dispatched"]), 1)
            while not queue.is_complete():
                aid = host.active_attempt_ids[0]
                host.clock.advance(10)
                host.complete(aid, result={"ok": True}, delay=0.0)
                for ev in host.poll_events():
                    if ev.event_type == "completed":
                        queue.on_terminal_event(ev, now=host.clock.now, spawn_fn=spawn_fn)
            self.assertEqual(host.peak_concurrency, 2)
            self.assertEqual(queue.report()["peak_concurrency"], 2)

        # Cap 1 (student limit).
        with tempfile.TemporaryDirectory() as tmp:
            host = _make_host(concurrency_cap=5)
            queue = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items), student_limit=1, host_capacity=5)
            self.assertEqual(queue.effective_cap, 1)
            spawn_fn = _spawn_on_host(host)
            queue.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now)
            while not queue.is_complete():
                aid = host.active_attempt_ids[0]
                host.clock.advance(10)
                host.complete(aid, result={"ok": True}, delay=0.0)
                for ev in host.poll_events():
                    if ev.event_type == "completed":
                        queue.on_terminal_event(ev, now=host.clock.now, spawn_fn=spawn_fn)
            self.assertEqual(host.peak_concurrency, 1)

        # Global ceiling of 5 even when student/host/resource limits exceed 5.
        with tempfile.TemporaryDirectory() as tmp:
            q_max = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items), student_limit=12, host_capacity=10, resource_limit=8)
            self.assertEqual(q_max.effective_cap, 5)
            q_res = qm.DispatchQueue(Path(tmp) / "res", batches=qm.plan_batches(items), student_limit=5, host_capacity=5, resource_limit=2)
            self.assertEqual(q_res.effective_cap, 2)

        # Zero-slot host -> 0 dispatches, guided manual fallback offered explicitly.
        with tempfile.TemporaryDirectory() as tmp:
            host = _make_host(concurrency_cap=0)
            queue = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items), student_limit=5, host_capacity=0)
            self.assertEqual(queue.effective_cap, 0)
            launched = queue.dispatch_available(spawn_fn=_spawn_on_host(host), now=host.clock.now)
            self.assertEqual(launched, [])
            self.assertEqual(host.peak_concurrency, 0)
            report = queue.report()
            self.assertEqual(report["execution_mode"], "guided_manual_fallback")
            self.assertTrue(report["manual_fallback_required"])
            self.assertTrue(report["manual_fallback_message"])
            self.assertTrue(any(r["reason"] == "zero_slot_manual_fallback" for r in report["idle_reasons"]))

    def test_c12_blockers_pending_approvals_missing_grants_and_budget_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            host = _make_host(concurrency_cap=5)
            items = [
                {"id": "b1", "assessment_id": "A1", "locator": "exams/a1.pdf", "pages": 6, "content_class": "text"},
                {"id": "b2", "assessment_id": "A2", "locator": "exams/a2.pdf", "pages": 6, "content_class": "text", "required_grant": "provider_b"},
                {"id": "b3", "assessment_id": "A3", "locator": "exams/a3.pdf", "pages": 6, "content_class": "text"},
                {"id": "b4", "assessment_id": "A4", "locator": "exams/a4.pdf", "pages": 6, "content_class": "text"},
            ]
            queue = qm.DispatchQueue(root, batches=qm.plan_batches(items), student_limit=5, host_capacity=5)
            spawn_fn = _spawn_on_host(host)

            # 1. Pending approval halts dispatch completely.
            queue.set_blocker("pending_approvals", ["course_map"], detail="Waiting for course_map approval")
            self.assertEqual(queue.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now), [])
            self.assertTrue(any(r["reason"] == "pending_approval" for r in queue.idle_reasons))
            reloaded = qm.DispatchQueue.load(root)
            self.assertTrue(any(r["reason"] == "pending_approval" for r in reloaded.idle_reasons))

            # Clear approval, set missing grant for provider_b -> b1, b3, b4 run; b2 stays idle with missing_grant.
            reloaded.clear_blocker("pending_approvals")
            reloaded.set_blocker("missing_grants", ["provider_b"], detail="No sharing grant for provider_b")
            launched = reloaded.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now)
            self.assertEqual(len(launched), 3)
            self.assertTrue(any(r["reason"] == "missing_grant" and "provider_b" in r["detail"] for r in reloaded.idle_reasons))

            # 2. Trigger spending/quota ceiling mid-run: in-flight completions accepted, NO new work launched.
            reloaded.set_blocker("spending_ceiling", True, detail="Provider quota exhausted")
            for attempt_id in list(host.active_attempt_ids)[:2]:
                host.clock.advance(5)
                host.complete(attempt_id, result={"saved": True}, delay=0.0)
            for ev in host.poll_events():
                if ev.event_type == "completed":
                    rec = reloaded.on_terminal_event(ev, now=host.clock.now, spawn_fn=spawn_fn)
                    self.assertEqual(rec["dispatched"], [])

            # Also grant provider_b while spending ceiling stays set -> STILL blocked!
            reloaded.clear_blocker("missing_grants")
            self.assertEqual(reloaded.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now), [])

            # Finish last in-flight attempt.
            last_aid = host.active_attempt_ids[0]
            host.clock.advance(5)
            host.complete(last_aid, result={"saved": True}, delay=0.0)
            for ev in host.poll_events():
                if ev.event_type == "completed":
                    reloaded.on_terminal_event(ev, now=host.clock.now, spawn_fn=spawn_fn)

            report = reloaded.report()
            self.assertEqual(report["accepted_batches"], 3)
            self.assertEqual(len(report["pending_batch_ids"]), 1)
            self.assertEqual(report["stop_reason"], "spending_ceiling")
            self.assertIn("quota", report["stop_detail"].lower())
            self.assertFalse(report["complete"])
            self.assertTrue(any(r["reason"] == "spending_ceiling" for r in report["idle_reasons"]))

            # 3. Runtime ceiling behaves identically.
            r2 = Path(tmp) / "rt"
            q_rt = qm.DispatchQueue(r2, batches=qm.plan_batches(items[:2]), student_limit=2, host_capacity=2)
            q_rt.set_blocker("runtime_ceiling", True, detail="AI elapsed limit reached")
            self.assertIsNone(q_rt.claim_next_eligible(now=100.0))
            self.assertEqual(q_rt.report()["stop_reason"], "runtime_ceiling")

    def test_c15_group_only_vs_event_driven_host(self) -> None:
        items = [
            {"id": "d_fast1", "assessment_id": "F1", "locator": "exams/f1.pdf", "pages": 2, "content_class": "text"},
            {"id": "d_fast2", "assessment_id": "F2", "locator": "exams/f2.pdf", "pages": 2, "content_class": "text"},
            {"id": "d_fast3", "assessment_id": "F3", "locator": "exams/f3.pdf", "pages": 3, "content_class": "text"},
            {"id": "d_slow1", "assessment_id": "S1", "locator": "exams/s1.pdf", "pages": 11, "content_class": "text"},
            {"id": "d_slow2", "assessment_id": "S2", "locator": "exams/s2.pdf", "pages": 12, "content_class": "text"},
        ]

        # 1. Group-only host: disclosure required, matched-duration groups, no mid-group refill.
        with tempfile.TemporaryDirectory() as tmp:
            host = _make_host(concurrency_cap=3, delivery_mode="group_only")
            q_grp = qm.DispatchQueue(
                Path(tmp),
                batches=qm.plan_batches(items),
                student_limit=3,
                host_capacity=3,
                delivery_mode="group_only",
            )
            spawn_fn = _spawn_on_host(host)
            with self.assertRaises(qm.QueueStateError):
                q_grp.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now)

            disclosure = q_grp.disclose_group_only()
            self.assertIn("group", disclosure.lower())
            g1 = q_grp.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now)
            # Matched-duration group must NOT mix a 2-unit batch with a 12-unit batch.
            g1_units = sorted(c["units"] for c in g1)
            self.assertLessEqual(max(g1_units) - min(g1_units), 1.0)
            gid1 = g1[0]["group_id"]
            self.assertTrue(all(c["group_id"] == gid1 for c in g1))

            # Completing member 0 buffers inside group_only host; no refill before flush.
            host.clock.advance(10)
            host.complete(g1[0]["attempt_id"], result={"ok": True}, delay=0.0, group_id=gid1)
            self.assertEqual([e for e in host.poll_events() if e.event_type == "completed"], [])
            self.assertEqual(q_grp.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now), [])
            self.assertEqual(len(host.dispatches), len(g1))

            # Complete rest of group 1 and flush group return.
            for c in g1[1:]:
                host.complete(c["attempt_id"], result={"ok": True}, delay=0.0, group_id=gid1)
            host.flush_group(gid1)
            flushed = [e for e in host.poll_events() if e.event_type == "completed"]
            rec = q_grp.on_terminal_events(flushed, now=host.clock.now, spawn_fn=spawn_fn)
            self.assertGreater(len(rec["dispatched"]), 0)
            gid2 = rec["dispatched"][0]["group_id"]
            self.assertNotEqual(gid1, gid2)

            # Flush second group to finish.
            for c in rec["dispatched"]:
                host.complete(c["attempt_id"], result={"ok": True}, delay=0.0, group_id=gid2)
            host.flush_group(gid2)
            flushed2 = [e for e in host.poll_events() if e.event_type == "completed"]
            q_grp.on_terminal_events(flushed2, now=host.clock.now, spawn_fn=spawn_fn)

            # Handle any remaining group (if g1 picked [11, 12] of size 2 and g2 picked [2, 2, 3]).
            while not q_grp.is_complete():
                active = list(host.active_attempt_ids)
                cur_gid = q_grp.attempts[active[0]]["group_id"]
                for aid in active:
                    host.complete(aid, result={"ok": True}, delay=0.0, group_id=cur_gid)
                host.flush_group(cur_gid)
                ev_list = [e for e in host.poll_events() if e.event_type == "completed"]
                q_grp.on_terminal_events(ev_list, now=host.clock.now, spawn_fn=spawn_fn)

            grp_report = q_grp.report()
            self.assertEqual(grp_report["execution_mode"], "group_only")
            self.assertFalse(grp_report["per_worker_refill_claimed"])
            self.assertTrue(grp_report["group_only_disclosed"])
            self.assertGreaterEqual(len(grp_report["group_history"]), 2)

        # 2. Event-driven host immediately refills on the very first child completion.
        with tempfile.TemporaryDirectory() as tmp:
            host = _make_host(concurrency_cap=3, delivery_mode="event_driven")
            q_ev = qm.DispatchQueue(
                Path(tmp),
                batches=qm.plan_batches(items),
                student_limit=3,
                host_capacity=3,
                delivery_mode="event_driven",
            )
            spawn_fn = _spawn_on_host(host)
            initial = q_ev.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now)
            self.assertEqual(len(initial), 3)
            host.clock.advance(5)
            host.complete(initial[0]["attempt_id"], result={"ok": True}, delay=0.0)
            ev_list = [e for e in host.poll_events() if e.event_type == "completed"]
            rec = q_ev.on_terminal_event(ev_list[0], now=host.clock.now, spawn_fn=spawn_fn)
            self.assertEqual(len(rec["dispatched"]), 1)
            self.assertEqual(host.active_count, 3)
            ev_report = q_ev.report()
            self.assertEqual(ev_report["execution_mode"], "event_driven")
            self.assertTrue(ev_report["per_worker_refill_claimed"])

    def test_c04_integrity_67_files_96_pages_and_script_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Register student-provided practical (TP) code in inventory so it is NOT flagged.
            (root / "tp").mkdir(parents=True)
            tp_code = root / "tp" / "tp1_queue_sim.py"
            tp_code.write_text("# Student TP code implementing a queue exercise\nprint('ok')\n", encoding="utf-8")
            (root / ".exam-prep").mkdir(parents=True)
            subject_state.atomic_write_json(
                root / ".exam-prep" / "inventory.json",
                {
                    "schema_version": "1.2.0",
                    "files": {
                        "tp/tp1_queue_sim.py": {"source_id": "S001", "role": "tp", "file_type": "code"}
                    },
                },
            )

            # Build 67 synthetic assessment files spanning exactly 96 pages:
            # - 1 x 14-page ordinary scan compilation (14p)
            # - 1 x 5-page dense correction (5p -> 17.5 units, splits into 3+2)
            # - 1 x 4-page ordinary scan statement + 1 x 3-page ordinary scan correction (7p)
            # - 7 x 1-page dense handwritten pages (7p)
            # - 56 x 1-page ordinary photographed exam pages in 14 assessments of 4 photos each (56p)
            # - 1 x 7-page text PDF (7p)
            # Total files = 1+1+2+7+56+1 = 68? Adjust: 55 photos -> 13 groups of 4 (52) + 1 group of 3 (3) = 55 files (55p)
            # Total files: 1 + 1 + 2 + 7 + 55 + 1 = 67 files!
            # Total pages: 14 + 5 + 4 + 3 + 7 + 55 + 7 = 95 -> make text PDF 8 pages => 96 pages!
            items: list[dict] = [
                {"id": "comp_14", "locator": "exams/compilation_14p.pdf", "pages": 14, "content_class": "ordinary_scan", "year": 2024},
                {"id": "dense_corr_5", "locator": "exams/dense_corr_5p.pdf", "pages": 5, "content_class": "dense", "is_correction": True, "year": 2025},
                {"id": "det_stmt", "locator": "exams/final_2023_exam.pdf", "pages": 4, "content_class": "ordinary_scan", "role": "exam", "year": 2023},
                {"id": "det_corr", "locator": "exams/final_2023_correction.pdf", "pages": 3, "content_class": "ordinary_scan", "role": "correction", "year": 2023},
                {"id": "text_8", "locator": "exams/midterm_text_8p.pdf", "pages": 8, "content_class": "text", "year": 2022},
            ]
            for i in range(1, 8):
                items.append({
                    "id": f"hw_{i}",
                    "assessment_id": f"HW{i}",
                    "locator": f"exams/hw_{i}.jpg",
                    "pages": 1,
                    "content_class": "handwritten",
                    "uncertain_scan": i == 1,
                    "year": 2021,
                })
            for i in range(1, 56):
                grp = (i - 1) // 4 + 1
                items.append({
                    "id": f"photo_{i:02d}",
                    "assessment_id": f"P{grp:02d}",
                    "locator": f"exams/p{grp:02d}_page_{i:02d}.jpg",
                    "pages": 1,
                    "content_class": "ordinary_scan",
                    "year": 2020 + (grp % 5),
                })

            self.assertEqual(len(items), 67)
            self.assertEqual(sum(it["pages"] for it in items), 96)

            batches = qm.plan_batches(items)
            # Full page accounting across all 96 pages.
            total_pages_planned = sum(it["pages"] for b in batches for it in b["items"])
            self.assertEqual(total_pages_planned, 96)
            self.assertTrue(all(b["units"] <= 12.0 and b["file_count"] <= 5 for b in batches))

            # Clean run-integrity check passes with student TP code present.
            integrity = qm.check_run_integrity(batches, root=root)
            self.assertTrue(integrity["ok"], integrity)
            self.assertEqual(integrity["violations"], [])

            # Tampered undocumented over-limit batch fails integrity.
            bad_batches = list(batches) + [{
                "batch_id": "B999",
                "items": [{"id": "rogue", "locator": "exams/rogue.pdf", "pages": 14, "units": 28.0}],
                "files": ["exams/rogue.pdf"],
                "file_count": 1,
                "units": 28.0,
                "indivisible_exception": None,
            }]
            bad_check = qm.check_run_integrity(bad_batches, root=root)
            self.assertFalse(bad_check["ok"])
            self.assertTrue(any(v["kind"] == "over_limit_batch" for v in bad_check["violations"]))

            # Runner-created orchestration script inside .exam-prep/ fails integrity.
            bad_internal = root / ".exam-prep" / "run_batches.py"
            bad_internal.write_text("# generated orchestrator\n", encoding="utf-8")
            int_check = qm.check_run_integrity(batches, root=root)
            self.assertFalse(int_check["ok"])
            self.assertTrue(any(v["kind"] == "generated_orchestration_script" for v in int_check["violations"]))
            bad_internal.unlink()

            # Unregistered root orchestration script fails integrity while student TP code remains clean.
            bad_root_script = root / "dispatch_exams.py"
            bad_root_script.write_text("from scripts import queue_manager\n", encoding="utf-8")
            root_check = qm.check_run_integrity(batches, root=root)
            self.assertFalse(root_check["ok"])
            self.assertEqual(len(root_check["violations"]), 1)
            self.assertEqual(root_check["violations"][0]["path"], "dispatch_exams.py")
            bad_root_script.unlink()

            # Execute full 67-file batch queue on 5-slot SimulatedHost.
            host = _make_host(concurrency_cap=5)
            queue = qm.DispatchQueue(root, batches=batches, student_limit=5, host_capacity=5)
            spawn_fn = _spawn_on_host(host)
            queue.dispatch_available(spawn_fn=spawn_fn, now=host.clock.now)
            while not queue.is_complete():
                aid = host.active_attempt_ids[0]
                host.clock.advance(5)
                host.complete(aid, result={"ok": True}, delay=0.0)
                for ev in host.poll_events():
                    if ev.event_type == "completed":
                        queue.on_terminal_event(ev, now=host.clock.now, spawn_fn=spawn_fn)
            self.assertEqual(host.peak_concurrency, 5)
            self.assertTrue(queue.is_complete())

    def test_cli_plan_status_and_check_integrity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items_path = root / "items.json"
            items_path.write_text(
                json.dumps([
                    {"id": "e1", "assessment_id": "E1", "locator": "exams/e1.pdf", "pages": 6, "content_class": "text"},
                    {"id": "e2", "assessment_id": "E2", "locator": "exams/e2.pdf", "pages": 5, "content_class": "dense", "is_correction": True},
                ]),
                encoding="utf-8",
            )
            script = str(ROOT / "scripts" / "queue_manager.py")
            plan_res = subprocess.run(
                [sys.executable, script, "plan", "--root", str(root), "--input", str(items_path), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            plan_data = json.loads(plan_res.stdout)
            self.assertTrue(plan_data["ok"])
            self.assertEqual(plan_data["batch_count"], 3)
            self.assertTrue((root / ".exam-prep" / "queue.json").is_file())

            status_res = subprocess.run(
                [sys.executable, script, "status", "--root", str(root), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            status_data = json.loads(status_res.stdout)
            self.assertTrue(status_data["ok"])
            self.assertEqual(status_data["total_batches"], 3)
            self.assertEqual(status_data["effective_cap"], 5)

            chk_res = subprocess.run(
                [sys.executable, script, "check-integrity", "--root", str(root), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            chk_data = json.loads(chk_res.stdout)
            self.assertTrue(chk_data["ok"])


if __name__ == "__main__":
    unittest.main()
