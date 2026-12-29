"""Simulated-host tests for course, TD/TP, and exam worker dispatch and reconciliation (#20)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts import checkpoints, curriculum, queue_manager as qm, subject_state, timer
from tests.sim_host import FakeClock, SimulatedHost


def _mixed_capabilities(*, concurrency_cap: int = 5, delivery_mode: str = "event_driven", cancellation_mode: str = "supported") -> dict:
    return {
        "concurrency_cap": concurrency_cap,
        "delivery_mode": delivery_mode,
        "cancellation_mode": cancellation_mode,
        "callbacks_enabled": True,
        "shared_storage": True,
        "providers": [
            {
                "provider": "alpha",
                "model_id": "alpha-course",
                "supported_efforts": ["low", "medium", "high"],
                "vision": True,
                "available": True,
            },
            {
                "provider": "alpha",
                "model_id": "alpha-tdtp",
                "supported_efforts": ["low", "medium", "high"],
                "vision": False,
                "available": True,
            },
            {
                "provider": "beta",
                "model_id": "beta-exam",
                "supported_efforts": ["low", "medium"],
                "vision": True,
                "available": True,
            },
            {
                "provider": "beta",
                "model_id": "beta-scan",
                "supported_efforts": ["medium", "high"],
                "vision": True,
                "available": True,
            },
        ],
    }


def _default_assignments() -> dict[str, dict[str, str]]:
    return {
        "course_reader": {"provider": "alpha", "model_id": "alpha-course", "effort": "high"},
        "td_tp_reader": {"provider": "alpha", "model_id": "alpha-tdtp", "effort": "medium"},
        "exam_reader": {"provider": "beta", "model_id": "beta-exam", "effort": "low"},
        "difficult_scan": {"provider": "beta", "model_id": "beta-scan", "effort": "high"},
    }


class WorkerRoleRoutingAndAssignmentTests(unittest.TestCase):
    def test_routes_course_td_tp_exam_and_scan_with_configured_assignments_and_rejects_solution_specialist(self) -> None:
        items = [
            {"id": "c1", "locator": "course/ch1.pdf", "pages": 4, "content_class": "text", "role": "course", "group_id": "shared"},
            {"id": "td1", "locator": "td/td1.pdf", "pages": 3, "content_class": "text", "role": "td", "group_id": "shared"},
            {"id": "tp1", "locator": "tp/tp1.pdf", "pages": 2, "content_class": "text", "role": "tp", "group_id": "shared"},
            {"id": "ex1", "locator": "exams/ex2024.pdf", "pages": 3, "content_class": "ordinary_scan", "role": "exam", "year": 2024},
            {"id": "sc1", "locator": "exams/blur2023.jpg", "pages": 1, "content_class": "handwritten", "role": "exam", "needs_visual_escalation": True, "year": 2023},
        ]
        batches = qm.plan_batches(items)
        roles = [b["role"] for b in batches]
        self.assertEqual(sorted(roles), ["course_reader", "difficult_scan", "exam_reader", "td_tp_reader"])
        # Shared group_id must never collapse course_reader and td_tp_reader into one batch.
        by_role = {b["role"]: b for b in batches}
        self.assertEqual([it["id"] for it in by_role["course_reader"]["items"]], ["c1"])
        self.assertEqual(sorted(it["id"] for it in by_role["td_tp_reader"]["items"]), ["td1", "tp1"])
        self.assertEqual([it["id"] for it in by_role["exam_reader"]["items"]], ["ex1"])
        self.assertEqual([it["id"] for it in by_role["difficult_scan"]["items"]], ["sc1"])

        # Retired solution_specialist must be rejected at batch planning, queue init, and integrity check.
        with self.assertRaises(qm.QueueStateError):
            qm.plan_batches([{"id": "s1", "locator": "td/td1.pdf", "pages": 2, "worker_role": "solution_specialist"}])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(qm.QueueStateError):
                qm.DispatchQueue(
                    root,
                    batches=[{"batch_id": "B001", "role": "solution_specialist", "items": [], "files": ["td/td1.pdf"], "file_count": 1, "units": 2.0}],
                )

            integrity = qm.check_run_integrity(
                [{"batch_id": "B001", "role": "solution_specialist", "items": [], "files": ["td/td1.pdf"], "file_count": 1, "units": 2.0}],
                root=root,
            )
            self.assertFalse(integrity["ok"])
            self.assertTrue(any(v["kind"] == "retired_worker_role" for v in integrity["violations"]))

            # Missing assignment for a role in a configured queue fails fast instead of guessing a model.
            incomplete_assignments = {"course_reader": _default_assignments()["course_reader"]}
            q_missing = qm.DispatchQueue(
                root / "missing",
                batches=batches,
                role_assignments=incomplete_assignments,
                host_capacity=4,
            )
            with self.assertRaises(qm.QueueStateError):
                q_missing.dispatch_available(now=0.0)

            # Dispatch attaches exact configured assignment per role and reports accurate role counts.
            clock = FakeClock()
            host = SimulatedHost(_mixed_capabilities(concurrency_cap=4), clock=clock)
            assignments = _default_assignments()
            q = qm.DispatchQueue(
                root / "ok",
                batches=batches,
                role_assignments=assignments,
                host_capacity=4,
            )
            launched = q.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"],
                    role=c["role"],
                    provider=c["assignment"]["provider"],
                    model_id=c["assignment"]["model_id"],
                    effort=c["assignment"]["effort"],
                    batch_id=c["batch_id"],
                    idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )
            self.assertEqual(len(launched), 4)
            dispatched_by_role = {d["role"]: (d["provider"], d["model_id"], d["effort"]) for d in host.snapshot()["dispatches"]}
            self.assertEqual(
                dispatched_by_role,
                {
                    "course_reader": ("alpha", "alpha-course", "high"),
                    "td_tp_reader": ("alpha", "alpha-tdtp", "medium"),
                    "exam_reader": ("beta", "beta-exam", "low"),
                    "difficult_scan": ("beta", "beta-scan", "high"),
                },
            )
            rep = q.report()
            self.assertEqual(rep["roles_dispatched"], ["course_reader", "difficult_scan", "exam_reader", "td_tp_reader"])
            self.assertEqual(rep["exam_worker_dispatches"], 2)


class MaterialChunkAndTimerTests(unittest.TestCase):
    def test_validates_course_and_td_tp_chunks_guards_timers_and_preserves_role_on_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = FakeClock(start=100.0)
            host = SimulatedHost(_mixed_capabilities(concurrency_cap=2), clock=clock)

            # No-exam timer guards and retired solution_specialist rejection.
            with self.assertRaises(ValueError):
                timer.arm_timer(
                    root, "bad-sol", model="alpha/alpha-tdtp@medium", units=2.0,
                    role="solution_specialist", now=clock.now,
                )
            with self.assertRaises(ValueError):
                timer.arm_timer(
                    root, "bad-exam", model="beta/beta-exam@low", units=2.0,
                    role="exam_reader", has_exams=False, now=clock.now,
                )
            t_course = timer.arm_timer(
                root, "B001-a1", model="alpha/alpha-course@high", units=4.0,
                role="course_reader", has_exams=False, now=clock.now,
            )
            self.assertEqual(t_course["action"], "continue")
            self.assertEqual(timer.load_timer(root, "B001-a1")["role"], "course_reader")

            # register_attempt rejects retired role and absent-exam role.
            with self.assertRaises(ValueError):
                checkpoints.register_attempt(
                    root, attempt_id="bad-reg-1", batch_id="B099", role="solution_specialist", now=clock.now,
                )
            # Track 3 (#62): non-exam difficult_scan remains permitted when past papers are absent.
            non_exam_scan = checkpoints.register_attempt(
                root, attempt_id="ok-scan-no-exam", batch_id="B098", role="difficult_scan", has_exams=False, now=clock.now,
            )
            self.assertEqual(non_exam_scan["role"], "difficult_scan")

            # Course chunk with topics (no questions) is valid; empty summary-only chunk is rejected.
            course_chunk = {
                "schema_version": "1.2.0",
                "chunk_id": "ch1",
                "attempt_id": "B001-a1",
                "batch_id": "B001",
                "version": 1,
                "source_versions": {"course/ch1.pdf": "sha256:c1"},
                "spans": [{"source": "course/ch1.pdf", "pages": [1, 2], "disposition": "extracted"}],
                "topics": [{"topic_id": "TOP01", "title": "Inheritance", "prerequisites": []}],
                "coverage": {"span_count": 1, "topic_count": 1},
            }
            ok, errs = checkpoints.validate_chunk(
                course_chunk,
                expected_attempt_id="B001-a1",
                expected_batch_id="B001",
                expected_source_versions={"course/ch1.pdf": "sha256:c1"},
                assigned_spans=[{"source": "course/ch1.pdf", "pages": [1, 4]}],
            )
            self.assertTrue(ok, errs)

            empty_material_chunk = {
                "schema_version": "1.2.0",
                "chunk_id": "ch-empty",
                "attempt_id": "B001-a1",
                "batch_id": "B001",
                "version": 1,
                "source_versions": {"course/ch1.pdf": "sha256:c1"},
                "spans": [{"source": "course/ch1.pdf", "pages": [3, 4], "disposition": "extracted"}],
                "topics": [],
                "exercises": [],
                "tps": [],
                "coverage": {"span_count": 1, "topic_count": 0},
            }
            ok_empty, _ = checkpoints.validate_chunk(
                empty_material_chunk,
                expected_attempt_id="B001-a1",
                expected_batch_id="B001",
            )
            self.assertFalse(ok_empty)

            # Timeout on course_reader saves partial chunk and preserves role="course_reader" on replacement.
            batches = qm.plan_batches(
                [{"id": "c1", "locator": "course/ch1.pdf", "pages": 4, "content_class": "text", "role": "course"}],
                has_exams=False,
            )
            q = qm.DispatchQueue(root, batches=batches, role_assignments={"course_reader": _default_assignments()["course_reader"]}, has_exams=False, host_capacity=2)
            claim = q.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"],
                    role=c["role"],
                    provider=c["assignment"]["provider"],
                    model_id=c["assignment"]["model_id"],
                    effort=c["assignment"]["effort"],
                    batch_id=c["batch_id"],
                    idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )[0]
            checkpoints.register_attempt(
                root,
                attempt_id=claim["attempt_id"],
                batch_id=claim["batch_id"],
                role=claim["role"],
                has_exams=False,
                assigned_spans=[
                    {"source": "course/ch1.pdf", "pages": [1, 2], "units": 2.0},
                    {"source": "course/ch1.pdf", "pages": [3, 4], "units": 2.0},
                ],
                expected_source_versions={"course/ch1.pdf": "sha256:c1"},
                now=clock.now,
            )
            checkpoints.write_worker_chunk(root, claim["attempt_id"], course_chunk, owner_role="worker")
            res = checkpoints.handle_timeout_or_stall(
                root, claim["attempt_id"], now=clock.advance(400.0), host=host, queue=q, desired_parts=1,
            )
            self.assertEqual(res["status"], "retry_scheduled")
            self.assertEqual(len(res["replacements"]), 1)
            self.assertEqual(res["replacements"][0]["role"], "course_reader")
            self.assertEqual(res["replacements"][0]["spans"][0]["pages"], [3, 4])

            # Missing host snapshot on resume must NOT falsely release a timed_out_unconfirmed slot.
            root2 = root / "unconf"
            root2.mkdir()
            b2 = qm.plan_batches([{"id": "td1", "locator": "td/td1.pdf", "pages": 2, "content_class": "text", "role": "td"}], has_exams=False)
            q2 = qm.DispatchQueue(root2, batches=b2, has_exams=False, host_capacity=1)
            c2 = q2.claim_next_eligible(now=0.0)
            assert c2 is not None
            q2.mark_launched(c2["attempt_id"], now=0.0)
            checkpoints.register_attempt(
                root2, attempt_id=c2["attempt_id"], batch_id=c2["batch_id"], role="td_tp_reader",
                assigned_spans=[{"source": "td/td1.pdf", "pages": [1, 2]}],
                expected_source_versions={"td/td1.pdf": "sha256:t1"}, now=0.0,
            )
            checkpoints.handle_timeout_or_stall(root2, c2["attempt_id"], now=200.0, host=None, queue=q2)
            rec_no_host = checkpoints.recover_on_resume(root2, now=300.0, host=None, queue=q2)
            self.assertIn(c2["attempt_id"], rec_no_host["unconfirmed_blocked"])
            self.assertEqual(rec_no_host["released_unconfirmed"], [])
            self.assertEqual(q2.active_count, 1)


class MaterialReconciliationAndNoSolutionSpecialistTests(unittest.TestCase):
    def test_parent_reconciles_independent_material_chunks_with_exam_evidence_and_flags_issues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subject_state.StateManifest(root).init(subject_name="POO", phase="reading")
            inv = {
                "files": {
                    "course/ch1.pdf": {"source_id": "S001", "role": "course", "pages": 6},
                    "course/ch2.pdf": {"source_id": "S002", "role": "course", "pages": 6},
                    "td/td1.pdf": {"source_id": "S003", "role": "td", "pages": 4},
                    "tp/tp1.pdf": {"source_id": "S004", "role": "tp", "pages": 3},
                    "exams/exam2025.pdf": {"source_id": "S005", "role": "exam", "pages": 4},
                }
            }

            # Register accepted course_reader and td_tp_reader attempts (plus an unreadable page).
            checkpoints.register_attempt(
                root, attempt_id="c1-a1", batch_id="B001", role="course_reader",
                assigned_spans=[{"source": "course/ch1.pdf", "pages": [1, 6]}],
                expected_source_versions={"course/ch1.pdf": "sha256:c1"}, now=0.0,
            )
            c1_chunk = {
                "schema_version": "1.2.0",
                "chunk_id": "c1-ch1",
                "attempt_id": "c1-a1",
                "batch_id": "B001",
                "version": 1,
                "source_versions": {"course/ch1.pdf": "sha256:c1"},
                "spans": [
                    {"source": "course/ch1.pdf", "pages": [1, 5], "disposition": "extracted"},
                    {"source": "course/ch1.pdf", "pages": [6, 6], "disposition": "unreadable", "reason": "smudged diagram"},
                ],
                "topics": [
                    {
                        "topic_id": "TOP01",
                        "title": "Classes and Objects",
                        "locator": "course/ch1.pdf",
                        "span": {"kind": "page", "start": 1, "end": 3},
                        "prerequisites": [],
                        "required_methods": ["encapsulation"],
                    },
                    {
                        "topic_id": "TOP02",
                        "title": "Inheritance",
                        "locator": "course/ch1.pdf",
                        "span": {"kind": "page", "start": 4, "end": 5},
                        "prerequisites": ["TOP01", "TOP00"],  # TOP00 missing!
                        "required_methods": ["method_overriding"],
                        "uncertainty": ["Diagram arrow on p. 5 partially clipped"],
                    },
                ],
                "coverage": {"span_count": 2, "topic_count": 2},
            }
            c1_path = checkpoints.write_worker_chunk(root, "c1-a1", c1_chunk, owner_role="worker")
            c1_bytes_before = c1_path.read_bytes()
            checkpoints.close_attempt_success(root, "c1-a1", now=10.0)

            # Second course batch has conflicting title for TOP01 and a topic missing its source locator.
            checkpoints.register_attempt(
                root, attempt_id="c2-a1", batch_id="B002", role="course_reader",
                assigned_spans=[{"source": "course/ch2.pdf", "pages": [1, 4]}],
                expected_source_versions={"course/ch2.pdf": "sha256:c2"}, now=0.0,
            )
            c2_chunk = {
                "schema_version": "1.2.0",
                "chunk_id": "c2-ch1",
                "attempt_id": "c2-a1",
                "batch_id": "B002",
                "version": 1,
                "source_versions": {"course/ch2.pdf": "sha256:c2"},
                "spans": [{"source": "course/ch2.pdf", "pages": [1, 4], "disposition": "extracted"}],
                "topics": [
                    {
                        "topic_id": "TOP01",
                        "title": "Objects and Encapsulation",
                        "locator": "course/ch2.pdf",
                        "span": {"kind": "page", "start": 1, "end": 2},
                        "prerequisites": [],
                    },
                    {
                        "topic_id": "TOP03",
                        "title": "Polymorphism",
                        "locator": "",  # missing locator!
                        "prerequisites": ["TOP02"],
                        "required_methods": ["dynamic_dispatch"],
                    },
                ],
                "coverage": {"span_count": 1, "topic_count": 2},
            }
            checkpoints.write_worker_chunk(root, "c2-a1", c2_chunk, owner_role="worker")
            checkpoints.close_attempt_success(root, "c2-a1", now=12.0)

            # TD/TP batch references TOP02 (resolved across batches) and TOP99 (missing!).
            checkpoints.register_attempt(
                root, attempt_id="td1-a1", batch_id="B003", role="td_tp_reader",
                assigned_spans=[
                    {"source": "td/td1.pdf", "pages": [1, 4]},
                    {"source": "tp/tp1.pdf", "pages": [1, 3]},
                ],
                expected_source_versions={"td/td1.pdf": "sha256:td1", "tp/tp1.pdf": "sha256:tp1"},
                now=0.0,
            )
            td_chunk = {
                "schema_version": "1.2.0",
                "chunk_id": "td1-ch1",
                "attempt_id": "td1-a1",
                "batch_id": "B003",
                "version": 1,
                "source_versions": {"td/td1.pdf": "sha256:td1", "tp/tp1.pdf": "sha256:tp1"},
                "spans": [
                    {"source": "td/td1.pdf", "pages": [1, 4], "disposition": "extracted"},
                    {"source": "tp/tp1.pdf", "pages": [1, 3], "disposition": "extracted"},
                ],
                "exercises": [
                    {
                        "exercise_id": "TD1-EX2",
                        "title": "Override hierarchy",
                        "locator": "td/td1.pdf",
                        "span": {"kind": "page", "start": 2, "end": 3},
                        "topic_ids": ["TOP02"],
                        "methods": ["method_overriding"],
                    },
                    {
                        "exercise_id": "TD1-EX9",
                        "title": "Orphan exercise",
                        "locator": "td/missing.pdf",  # not in inventory!
                        "span": {"kind": "page", "start": 1, "end": 1},
                        "topic_ids": ["TOP99"],  # missing topic!
                    },
                ],
                "tps": [
                    {
                        "tp_id": "TP01",
                        "title": "Dispatch lab",
                        "locator": "tp/tp1.pdf",
                        "span": {"kind": "page", "start": 1, "end": 3},
                        "topic_ids": ["TOP02"],
                        "deliverables": ["working hierarchy"],
                    },
                ],
                "coverage": {"span_count": 2, "exercise_count": 2, "tp_count": 1},
            }
            checkpoints.write_worker_chunk(root, "td1-a1", td_chunk, owner_role="worker")
            checkpoints.close_attempt_success(root, "td1-a1", now=15.0)

            # Plant a rejected/stale chunk file in c1-a1 that MUST NOT leak into reconciled map.
            checkpoints.write_worker_chunk(
                root,
                "c1-a1",
                {
                    "schema_version": "1.2.0",
                    "chunk_id": "c1-stale",
                    "attempt_id": "c1-a1",
                    "batch_id": "B001",
                    "version": 1,
                    "source_versions": {"course/ch1.pdf": "sha256:WRONG"},
                    "spans": [{"source": "course/ch1.pdf", "pages": [1, 1], "disposition": "extracted"}],
                    "topics": [{"topic_id": "TOP-LEAK", "title": "Should Not Appear"}],
                    "coverage": {"span_count": 1, "topic_count": 1},
                },
                owner_role="worker",
            )

            # Workers cannot mutate/reconcile shared course map.
            with self.assertRaises(subject_state.WriterOwnershipError):
                curriculum.reconcile_material_findings(root, owner_role="worker", write=True)

            exam_evidence = {
                "question_bank": [
                    {
                        "canonical_id": "EX2025-Q1",
                        "source_locator": "exams/exam2025.pdf",
                        "span": {"kind": "page", "start": 1, "end": 2},
                        "topic_ids": ["TOP02"],
                        "technique": "method_overriding",
                        "final_scope": "in_scope",
                    },
                    {
                        "canonical_id": "EX2025-Q2",
                        "source_locator": "exams/exam2025.pdf",
                        "span": {"kind": "page", "start": 3, "end": 4},
                        "topic_ids": ["TOP03"],  # no TD/TP exercise!
                        "technique": "dynamic_dispatch",
                        "final_scope": "in_scope",
                    },
                    {
                        "canonical_id": "EX2025-Q3",
                        "source_locator": "exams/missing-exam.pdf",  # missing in inventory
                        "topic_ids": ["TOP88"],  # missing topic!
                        "final_scope": "unresolved",
                    },
                ],
                "unresolved_gaps": [{"reason": "Cut-off footer on exam2025 p. 4"}],
            }

            reconciled = curriculum.reconcile_material_findings(
                root,
                exam_evidence=exam_evidence,
                inventory=inv,
                owner_role="parent",
                write=True,
            )

            # Worker chunk stayed byte-for-byte immutable.
            self.assertEqual(c1_path.read_bytes(), c1_bytes_before)
            self.assertTrue((root / ".exam-prep" / "course-map.json").is_file())
            self.assertEqual(reconciled["reconciled_attempts"], ["c1-a1", "c2-a1", "td1-a1"])
            self.assertTrue(reconciled["exam_evidence_present"])

            # Cross-batch topics & TD/TP links resolved, stale chunk excluded.
            topic_ids = {t["topic_id"] for t in reconciled["topics"]}
            self.assertEqual(topic_ids, {"TOP01", "TOP02", "TOP03"})
            self.assertNotIn("TOP-LEAK", topic_ids)
            top02 = next(t for t in reconciled["topics"] if t["topic_id"] == "TOP02")
            self.assertEqual([lnk["td_id"] for lnk in top02["td_links"]], ["TD1-EX2"])
            self.assertEqual([lnk["tp_id"] for lnk in top02["tp_links"]], ["TP01"])
            self.assertIn("c1-a1:c1-ch1", top02["source_chunks"])

            # Prerequisite issues, missing references, conflicts, gaps, and unmatched exams flagged.
            self.assertFalse(reconciled["prerequisite_validation"]["valid"])
            missing_kinds = {m["kind"] for m in reconciled["missing_references"]}
            self.assertIn("missing_prerequisite", missing_kinds)
            self.assertIn("missing_topic_reference", missing_kinds)
            self.assertIn("missing_source_locator", missing_kinds)
            self.assertIn("source_not_in_inventory", missing_kinds)
            self.assertIn("missing_exam_topic", missing_kinds)
            self.assertTrue(any(c["kind"] == "conflicting_topic_definition" and c["topic_id"] == "TOP01" for c in reconciled["conflicts"]))
            self.assertTrue(any(g.get("reason") == "smudged diagram" for g in reconciled["gaps"]))
            self.assertTrue(any("Cut-off footer" in str(g) for g in reconciled["gaps"]))
            unmatched_qids = {u["canonical_id"] for u in reconciled["unmatched_exam_questions"]}
            self.assertIn("EX2025-Q2", unmatched_qids)
            self.assertIn("EX2025-Q3", unmatched_qids)
            self.assertTrue(any("partially clipped" in u for u in reconciled["uncertainty"]))

            # Solution specialist helper is removed and rejected by invariant validator.
            self.assertFalse(hasattr(curriculum, "plan_td_tp_solution_batches"))
            inv_check = curriculum.validate_no_exam_invariants(
                {"dispatches": [{"attempt_id": "s1", "role": "solution_specialist"}]},
                {"batches": [{"batch_id": "B01", "role": "course_reader"}]},
                [{"timer_id": "tm-1", "role": "td_tp_reader"}],
                {},
                "No past exams supplied.",
            )
            self.assertFalse(inv_check["ok"])
            self.assertIn("retired_worker_role", {v["code"] for v in inv_check["violations"]})


class SimulatedHostMixedWorkflowTests(unittest.TestCase):
    def test_mixed_workload_resource_cap_refill_failure_timeout_resume_and_reconcile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subject_state.StateManifest(root).init(subject_name="POO", phase="reading")
            clock = FakeClock(start=1000.0)
            host = SimulatedHost(_mixed_capabilities(concurrency_cap=5), clock=clock)
            assignments = _default_assignments()

            items = [
                {"id": "c1", "locator": "course/ch1.pdf", "pages": 4, "content_class": "text", "role": "course"},
                {"id": "td1", "locator": "td/td1.pdf", "pages": 4, "content_class": "text", "role": "td"},
                {"id": "tp1", "locator": "tp/tp1.pdf", "pages": 2, "content_class": "text", "role": "tp"},
                {"id": "ex1", "locator": "exams/ex2024.pdf", "pages": 3, "content_class": "ordinary_scan", "role": "exam", "year": 2024},
            ]
            batches = qm.plan_batches(items)
            # Enforce shared cap via resource_limit=2 across all worker roles and retries.
            queue = qm.DispatchQueue(
                root,
                batches=batches,
                student_limit=5,
                host_capacity=5,
                resource_limit=2,
                role_assignments=assignments,
            )
            self.assertEqual(queue.effective_cap, 2)

            def spawn_fn(claim: dict) -> dict:
                a = claim["assignment"]
                rec = host.spawn(
                    claim["attempt_id"],
                    role=claim["role"],
                    provider=a["provider"],
                    model_id=a["model_id"],
                    effort=a["effort"],
                    batch_id=claim["batch_id"],
                    idempotency_key=claim["idempotency_key"],
                )
                batch = claim["batch"]
                spans = []
                vers = {}
                for it in batch.get("items") or []:
                    loc = it["locator"]
                    pages = it.get("page_range") or [1, int(it.get("pages", 1))]
                    spans.append({"source": loc, "pages": pages, "units": float(it.get("units", 1.0))})
                    vers[loc] = f"sha256:{it['id']}"
                if not spans:
                    for sp in batch.get("spans") or []:
                        loc = sp["source"]
                        spans.append(sp)
                        vers[loc] = f"sha256:{Path(loc).stem}"
                timer.arm_timer(
                    root, claim["attempt_id"],
                    model=f"{a['provider']}/{a['model_id']}@{a['effort']}",
                    effort=a["effort"],
                    content_class="text",
                    units=max(1.0, float(claim["units"])),
                    role=claim["role"],
                    now=clock.now,
                )
                checkpoints.register_attempt(
                    root,
                    attempt_id=claim["attempt_id"],
                    batch_id=claim["batch_id"],
                    lineage_id=batch.get("lineage_id") or claim["batch_id"],
                    role=claim["role"],
                    assigned_spans=spans,
                    expected_source_versions=vers,
                    max_retries=2,
                    now=clock.now,
                )
                return rec

            def write_chunk_for_attempt(claim_or_attempt_id: str, batch: dict, *, partial: bool = False) -> None:
                att_id = claim_or_attempt_id
                bid = batch["batch_id"]
                items_or_spans = batch.get("items") or batch.get("spans") or []
                entry = items_or_spans[0]
                loc = entry.get("locator") or entry.get("source")
                raw_pages = entry.get("page_range") or entry.get("pages") or 1
                pages = list(raw_pages) if isinstance(raw_pages, list) else [1, int(raw_pages)]
                if partial:
                    pages = [pages[0], pages[0]]
                ver_key = entry.get("id") or Path(loc).stem
                role = batch["role"]
                payload: dict = {
                    "schema_version": "1.2.0",
                    "chunk_id": f"{att_id}-c1",
                    "attempt_id": att_id,
                    "batch_id": bid,
                    "version": 1,
                    "source_versions": {loc: f"sha256:{ver_key}"},
                    "spans": [{"source": loc, "pages": pages, "disposition": "extracted"}],
                }
                if role == "course_reader":
                    payload["topics"] = [{"topic_id": "TOP01", "title": "Inheritance", "locator": loc, "span": {"kind": "page", "start": pages[0], "end": pages[1]}, "prerequisites": []}]
                    payload["coverage"] = {"span_count": 1, "topic_count": 1}
                elif role == "td_tp_reader":
                    if loc.startswith("td/"):
                        payload["exercises"] = [{"exercise_id": "TD01", "title": "Override ex", "locator": loc, "span": {"kind": "page", "start": pages[0], "end": pages[1]}, "topic_ids": ["TOP01"]}]
                        payload["coverage"] = {"span_count": 1, "exercise_count": 1}
                    else:
                        payload["tps"] = [{"tp_id": "TP01", "title": "Lab 1", "locator": loc, "span": {"kind": "page", "start": pages[0], "end": pages[1]}, "topic_ids": ["TOP01"]}]
                        payload["coverage"] = {"span_count": 1, "tp_count": 1}
                else:
                    payload["questions"] = [{"id": "Q1", "prompt": "Explain overriding"}]
                    payload["coverage"] = {"span_count": 1, "question_count": 1}
                checkpoints.write_worker_chunk(root, att_id, payload, owner_role="worker")

            # Initial wave fills exactly 2 slots (capped by resource_limit=2).
            first_wave = queue.dispatch_available(spawn_fn=spawn_fn, now=clock.now)
            self.assertEqual(len(first_wave), 2)
            self.assertEqual(host.active_count, 2)

            # First worker finishes -> immediate dynamic refill launches batch #3.
            w0 = first_wave[0]
            write_chunk_for_attempt(w0["attempt_id"], w0["batch"])
            clock.advance(20.0)
            host.complete(w0["attempt_id"], result={"ok": True}, delay=0.0)
            checkpoints.close_attempt_success(root, w0["attempt_id"], now=clock.now)
            ev0 = [e for e in host.poll_events() if e.attempt_id == w0["attempt_id"] and e.event_type == "completed"][0]
            rec0 = queue.on_terminal_event(ev0, now=clock.now, spawn_fn=spawn_fn)
            self.assertEqual(len(rec0["dispatched"]), 1)
            self.assertEqual(host.peak_concurrency, 2)

            # Second worker fails transiently -> retried within shared cap.
            w1 = first_wave[1]
            clock.advance(10.0)
            host.fail(w1["attempt_id"], reason="transient error", delay=0.0)
            ev1 = [e for e in host.poll_events() if e.attempt_id == w1["attempt_id"] and e.event_type == "failed"][0]
            rec1 = queue.on_terminal_event(ev1, now=clock.now, spawn_fn=spawn_fn)
            self.assertEqual(len(rec1["dispatched"]), 1)
            self.assertEqual(rec1["dispatched"][0]["batch_id"], w1["batch_id"])
            self.assertEqual(rec1["dispatched"][0]["role"], w1["role"])
            self.assertEqual(host.peak_concurrency, 2)

            # Stall the currently active attempt of batch #3 (partial chunk saved) -> confirmed cancel + role-preserving replacement.
            w2 = rec0["dispatched"][0]
            write_chunk_for_attempt(w2["attempt_id"], w2["batch"], partial=True)
            clock.advance(400.0)
            stall_res = checkpoints.handle_timeout_or_stall(
                root, w2["attempt_id"], now=clock.now, host=host, queue=queue, desired_parts=1,
            )
            self.assertEqual(stall_res["status"], "retry_scheduled")
            self.assertEqual(stall_res["replacements"][0]["role"], w2["role"])
            queue.enqueue_replacement(stall_res["replacements"][0], replaces_batch_id=w2["batch_id"])

            # Finish all remaining active and queued attempts.
            steps = 0
            completed_batches: set[str] = {w0["batch_id"]}
            while not queue.is_complete():
                steps += 1
                self.assertLess(steps, 20)
                queue.dispatch_available(spawn_fn=spawn_fn, now=clock.now)
                if not host.active_attempt_ids:
                    break
                aid = host.active_attempt_ids[0]
                att = queue.attempts[aid]
                write_chunk_for_attempt(aid, queue.batches[att["batch_id"]])
                clock.advance(10.0)
                host.complete(aid, result={"ok": True}, delay=0.0)
                if steps == 2:
                    # Simulate crash/resume right after a host completion before queue publication.
                    resume_rec = checkpoints.recover_on_resume(root, now=clock.now, host=host, queue=queue)
                    self.assertIn(aid, resume_rec["published_completions"])
                    completed_batches.add(att["batch_id"])
                    continue
                checkpoints.close_attempt_success(root, aid, now=clock.now)
                for ev in host.poll_events():
                    if ev.event_type == "completed":
                        queue.on_terminal_event(ev, now=clock.now, spawn_fn=spawn_fn)
                        completed_batches.add(queue.attempts[ev.attempt_id]["batch_id"])

            # Completed initial batch was NEVER re-dispatched after resume.
            w0_dispatches = [d for d in host.snapshot()["dispatches"] if d["batch_id"] == w0["batch_id"]]
            self.assertEqual(len(w0_dispatches), 1)
            self.assertEqual(host.peak_concurrency, 2)
            self.assertTrue(queue.is_complete())

            reconciled = curriculum.reconcile_material_findings(
                root,
                exam_evidence={
                    "question_bank": [
                        {"canonical_id": "EX2024-Q1", "source_locator": "exams/ex2024.pdf", "topic_ids": ["TOP01"], "final_scope": "in_scope"}
                    ]
                },
                write=True,
            )
            self.assertEqual([t["topic_id"] for t in reconciled["topics"]], ["TOP01"])
            self.assertTrue(reconciled["exam_evidence_present"])
            self.assertEqual(len(reconciled["exam_links"]), 1)

    def test_group_only_and_zero_slot_hosts_report_capabilities_honestly(self) -> None:
        items = [
            {"id": "c1", "locator": "course/ch1.pdf", "pages": 2, "content_class": "text", "role": "course"},
            {"id": "td1", "locator": "td/td1.pdf", "pages": 2, "content_class": "text", "role": "td"},
            {"id": "ex1", "locator": "exams/ex1.pdf", "pages": 2, "content_class": "text", "role": "exam"},
        ]
        batches = qm.plan_batches(items)
        assignments = _default_assignments()

        # Group-only host: requires disclosure, no mid-group refill, accurate reporting.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = FakeClock()
            host = SimulatedHost(_mixed_capabilities(concurrency_cap=2, delivery_mode="group_only"), clock=clock)
            q = qm.DispatchQueue(root, batches=batches, host_capacity=2, delivery_mode="group_only", role_assignments=assignments)
            spawn_fn = lambda c: host.spawn(
                c["attempt_id"], role=c["role"], provider=c["assignment"]["provider"],
                model_id=c["assignment"]["model_id"], effort=c["assignment"]["effort"],
                batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
            )
            with self.assertRaises(qm.QueueStateError):
                q.dispatch_available(spawn_fn=spawn_fn, now=clock.now)
            q.disclose_group_only()
            g1 = q.dispatch_available(spawn_fn=spawn_fn, now=clock.now)
            self.assertEqual(len(g1), 2)
            gid1 = g1[0]["group_id"]
            host.complete(g1[0]["attempt_id"], result={"ok": True}, group_id=gid1)
            self.assertEqual([e for e in host.poll_events() if e.event_type == "completed"], [])
            self.assertEqual(q.dispatch_available(spawn_fn=spawn_fn, now=clock.now), [])
            host.complete(g1[1]["attempt_id"], result={"ok": True}, group_id=gid1)
            host.flush_group(gid1)
            ev1 = [e for e in host.poll_events() if e.event_type == "completed"]
            res1 = q.on_terminal_events(ev1, now=clock.advance(5.0), spawn_fn=spawn_fn)
            self.assertEqual(len(res1["dispatched"]), 1)
            g2 = res1["dispatched"][0]
            host.complete(g2["attempt_id"], result={"ok": True}, group_id=g2["group_id"])
            host.flush_group(g2["group_id"])
            ev2 = [e for e in host.poll_events() if e.event_type == "completed"]
            q.on_terminal_events(ev2, now=clock.advance(5.0), spawn_fn=spawn_fn)

            rep = q.report()
            self.assertEqual(rep["execution_mode"], "group_only")
            self.assertFalse(rep["per_worker_refill_claimed"])
            self.assertTrue(rep["group_only_disclosed"])
            self.assertEqual(rep["roles_dispatched"], ["course_reader", "exam_reader", "td_tp_reader"])
            self.assertEqual(rep["exam_worker_dispatches"], 1)

        # Zero-slot host: 0 dispatches and explicit guided manual fallback.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            host = SimulatedHost(_mixed_capabilities(concurrency_cap=0), clock=FakeClock())
            q = qm.DispatchQueue(root, batches=batches, host_capacity=0, role_assignments=assignments)
            launched = q.dispatch_available(now=0.0)
            self.assertEqual(launched, [])
            rep = q.report()
            self.assertEqual(rep["execution_mode"], "guided_manual_fallback")
            self.assertTrue(rep["manual_fallback_required"])
            self.assertFalse(rep["per_worker_refill_claimed"])
            self.assertEqual(rep["exam_worker_dispatches"], 0)
            self.assertEqual(host.snapshot()["dispatch_count"], 0)

    def test_no_exam_end_to_end_skips_exam_workers_and_timers_and_keeps_unconfirmed_slot_reserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subject_state.StateManifest(root).init(subject_name="Algebre", phase="reading")
            clock = FakeClock()
            host = SimulatedHost(_mixed_capabilities(concurrency_cap=2, cancellation_mode="unsupported"), clock=clock)
            assignments = {
                "course_reader": _default_assignments()["course_reader"],
                "td_tp_reader": _default_assignments()["td_tp_reader"],
            }
            items = [
                {"id": "c1", "locator": "course/ch1.pdf", "pages": 2, "content_class": "text", "role": "course"},
                {"id": "td1", "locator": "td/td1.pdf", "pages": 2, "content_class": "text", "role": "td"},
                {"id": "ignored", "locator": "exams/old.pdf", "pages": 2, "content_class": "text", "role": "exam"},
            ]
            batches = qm.plan_batches(items, has_exams=False)
            self.assertEqual(sorted(b["role"] for b in batches), ["course_reader", "td_tp_reader"])
            q = qm.DispatchQueue(root, batches=batches, host_capacity=2, role_assignments=assignments, has_exams=False)
            dispatched = q.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role=c["role"], provider=c["assignment"]["provider"],
                    model_id=c["assignment"]["model_id"], effort=c["assignment"]["effort"],
                    batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )
            self.assertEqual(len(dispatched), 2)
            for c in dispatched:
                loc = c["batch"]["items"][0]["locator"]
                timer.arm_timer(
                    root, c["attempt_id"],
                    model=f"{c['assignment']['provider']}/{c['assignment']['model_id']}@{c['assignment']['effort']}",
                    effort=c["assignment"]["effort"], content_class="text", units=2.0,
                    role=c["role"], has_exams=False, now=clock.now,
                )
                checkpoints.register_attempt(
                    root, attempt_id=c["attempt_id"], batch_id=c["batch_id"], role=c["role"], has_exams=False,
                    assigned_spans=[{"source": loc, "pages": [1, 2]}],
                    expected_source_versions={loc: "sha256:x"}, now=clock.now,
                )

            course_c = next(c for c in dispatched if c["role"] == "course_reader")
            td_c = next(c for c in dispatched if c["role"] == "td_tp_reader")

            # Unconfirmed timeout on course_reader keeps its slot reserved while td_tp_reader completes.
            clock.advance(250.0)
            exp = checkpoints.handle_timeout_or_stall(root, course_c["attempt_id"], now=clock.now, host=host, queue=q)
            self.assertEqual(exp["status"], "timed_out_unconfirmed")
            self.assertTrue(exp["slot_reserved"])
            self.assertEqual(q.active_count, 2)

            checkpoints.write_worker_chunk(
                root, td_c["attempt_id"],
                {
                    "schema_version": "1.2.0",
                    "chunk_id": "td-c1",
                    "attempt_id": td_c["attempt_id"],
                    "batch_id": td_c["batch_id"],
                    "version": 1,
                    "source_versions": {"td/td1.pdf": "sha256:x"},
                    "spans": [{"source": "td/td1.pdf", "pages": [1, 2], "disposition": "extracted"}],
                    "exercises": [{"exercise_id": "TD01", "title": "Basis", "locator": "td/td1.pdf", "span": {"kind": "page", "start": 1, "end": 2}, "topic_ids": ["TOP01"]}],
                    "coverage": {"span_count": 1, "exercise_count": 1},
                },
                owner_role="worker",
            )
            host.complete(td_c["attempt_id"], result={"ok": True}, delay=0.0)
            checkpoints.close_attempt_success(root, td_c["attempt_id"], now=clock.now)
            td_ev = [e for e in host.poll_events() if e.attempt_id == td_c["attempt_id"] and e.event_type == "completed"][0]
            q.on_terminal_event(td_ev, now=clock.now)
            self.assertEqual(q.active_count, 1)  # course_reader STILL holds its slot!

            rec = checkpoints.recover_on_resume(root, now=clock.advance(30.0), host=host, queue=q)
            self.assertIn(course_c["attempt_id"], rec["unconfirmed_blocked"])
            self.assertEqual(q.active_count, 1)
            self.assertEqual(q.report()["exam_worker_dispatches"], 0)
            self.assertEqual(q.report()["roles_dispatched"], ["course_reader", "td_tp_reader"])

            # Verify no-exam invariants pass against persisted timers and queue state.
            timers = [timer.load_timer(root, c["attempt_id"]) for c in dispatched]
            inv_check = curriculum.validate_no_exam_invariants(
                {"dispatches": host.snapshot()["dispatches"]},
                q.to_dict(),
                timers,
                {},
                "No past exams supplied; course and TD/TP readers used.",
            )
            self.assertTrue(inv_check["ok"], inv_check["violations"])

            # Reconciling with no exam evidence yields clean flags for missing TOP01 and course gap.
            reconciled = curriculum.reconcile_material_findings(root, write=True)
            self.assertFalse(reconciled["exam_evidence_present"])
            self.assertEqual(reconciled["exam_links"], [])
            self.assertTrue(reconciled["theory_gaps"])
            self.assertTrue(any(m["kind"] == "missing_topic_reference" for m in reconciled["missing_references"]))


if __name__ == "__main__":
    unittest.main()
