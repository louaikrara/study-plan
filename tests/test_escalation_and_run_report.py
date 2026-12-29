"""Tests for approved-only adaptive escalation and honest run-report metrics (#69)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import intake, queue_manager as qm, updates  # noqa: E402
from tests.sim_host import FakeClock, SimulatedHost  # noqa: E402


def _make_role_assignments() -> dict[str, dict[str, object]]:
    return {
        "course_reader": {
            "provider": "alpha",
            "model_id": "alpha-fast",
            "effort": "medium",
            "vision": False,
            "reasoning_tier": "low",
            "cost_tier": "low",
        },
        "td_tp_reader": {
            "provider": "alpha",
            "model_id": "alpha-fast",
            "effort": "medium",
            "vision": False,
            "reasoning_tier": "low",
            "cost_tier": "low",
        },
        "exam_reader": {
            "provider": "alpha",
            "model_id": "alpha-std",
            "effort": "high",
            "vision": False,
            "reasoning_tier": "medium",
            "cost_tier": "medium",
        },
        "difficult_scan": {
            "provider": "alpha",
            "model_id": "alpha-vision",
            "effort": "high",
            "vision": True,
            "reasoning_tier": "high",
            "cost_tier": "high",
        },
    }


def _make_host_caps() -> dict[str, object]:
    return {
        "concurrency_cap": 3,
        "cancellation_mode": "supported",
        "providers": [
            {"provider": "alpha", "model_id": "alpha-fast", "supported_efforts": ["medium"], "vision": False, "available": True},
            {"provider": "alpha", "model_id": "alpha-std", "supported_efforts": ["high"], "vision": False, "available": True},
            {"provider": "alpha", "model_id": "alpha-vision", "supported_efforts": ["high"], "vision": True, "available": True},
        ],
    }


def _spawn_claim(host: SimulatedHost, claim: dict) -> None:
    assignment = claim["assignment"]
    host.spawn(
        claim["attempt_id"], role=claim["role"], provider=assignment["provider"],
        model_id=assignment["model_id"], effort=assignment["effort"],
        batch_id=claim["batch_id"], idempotency_key=claim["idempotency_key"],
    )


class TestApprovedAdaptiveEscalation(unittest.TestCase):
    def test_queue_rejects_an_override_supplied_outside_escalation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            batches = qm.plan_batches([{"id": "S1", "locator": "notes.pdf", "role": "course", "pages": 1}])
            batches[0]["assignment_override"] = {"provider": "outside", "model_id": "paid"}
            queue = qm.DispatchQueue(Path(tmp), batches=batches, role_assignments=_make_role_assignments())
            with self.assertRaisesRegex(qm.QueueStateError, "unapproved"):
                queue.claim_next_eligible(now=0)
            self.assertEqual(queue.report()["attempts"], [])

    def test_searchable_exam_does_not_trade_reasoning_for_vision(self):
        roles = _make_role_assignments()
        roles["difficult_scan"].update(reasoning_tier="low", effort="low")
        with tempfile.TemporaryDirectory() as tmp:
            queue = qm.DispatchQueue(Path(tmp), role_assignments=roles, batches=qm.plan_batches([
                {"id": "S1", "locator": "exam.pdf", "role": "exam", "pages": 1},
            ]))
            self.assertFalse(queue.escalate_slice("B001", reason="repeated_failure")["escalated"])

    def test_extra_high_effort_alias(self):
        self.assertEqual(intake.match_supported_effort(["extra high"], "xhigh"), "extra high")

    def test_only_approved_capabilities_can_justify_a_promotion(self) -> None:
        roles = _make_role_assignments()
        roles["difficult_scan"]["approved"] = False
        roles["exam_reader"] = dict(roles["course_reader"])
        with tempfile.TemporaryDirectory() as tmp:
            queue = qm.DispatchQueue(Path(tmp), role_assignments=roles, batches=qm.plan_batches([
                {"id": "S1", "locator": "notes.pdf", "role": "course", "pages": 1},
            ]))
            for target in ({"target_role": "difficult_scan"}, {"target_role": "exam_reader"},
                           {"target_assignment": dict(roles["course_reader"], effort="max")}, {}):
                with self.subTest(target=target):
                    result = queue.escalate_slice("B001", reason="repeated_failure", **target)
                    self.assertFalse(result["escalated"])
                    self.assertTrue(result["disclosure"])

    def test_escalates_failing_course_slice_to_approved_difficult_scan_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = FakeClock()
            host = SimulatedHost(_make_host_caps(), clock=clock)
            items = [
                {"id": "S1", "locator": "course/notes.pdf", "role": "course", "page_range": [1, 4], "pages": 4, "content_class": "text"},
            ]
            batches = qm.plan_batches(items)
            q = qm.DispatchQueue(
                root,
                batches=batches,
                role_assignments=_make_role_assignments(),
                approved_spending_tier="existing_only",
                host_capacity=2,
            )

            spawn_fn = partial(_spawn_claim, host)

            c1 = q.dispatch_available(spawn_fn=spawn_fn, now=clock.now)[0]
            self.assertEqual(c1["role"], "course_reader")
            self.assertEqual(c1["assignment"]["model_id"], "alpha-fast")

            host.fail(c1["attempt_id"], reason="garbled diagram extraction", delay=0.0)
            ev1 = [e for e in host.poll_events() if e.event_type == "failed"][0]
            q.on_terminal_event(ev1, now=clock.advance(8.0))

            esc = q.escalate_slice(
                c1["batch_id"],
                reason="visual_uncertainty",
                target_role="difficult_scan",
                now=clock.now,
            )
            self.assertTrue(esc["ok"])
            self.assertTrue(esc["escalated"])
            self.assertEqual(esc["from_role"], "course_reader")
            self.assertEqual(esc["to_role"], "difficult_scan")
            self.assertEqual(esc["to_assignment"]["model_id"], "alpha-vision")

            reloaded = qm.DispatchQueue.load(root)
            self.assertEqual(reloaded.report()["escalation_count"], 1)
            reloaded.set_blocker("missing_grants", ["alpha"])
            self.assertEqual(reloaded.dispatch_available(spawn_fn=spawn_fn, now=clock.now), [])
            reloaded.clear_blocker("missing_grants")
            c2 = reloaded.dispatch_available(spawn_fn=spawn_fn, now=clock.now)[0]
            self.assertEqual(c2["role"], "difficult_scan")
            self.assertEqual(c2["assignment"]["model_id"], "alpha-vision")
            self.assertTrue(c2["escalated"])

            host.complete(c2["attempt_id"], result={"topics": ["T1"]}, delay=0.0)
            ev2 = [e for e in host.poll_events() if e.event_type == "completed"][0]
            reloaded.on_terminal_event(ev2, now=clock.advance(12.0))
            self.assertTrue(reloaded.is_complete())
            self.assertEqual(len(reloaded.report()["escalations"]), 1)
            self.assertEqual(reloaded.report()["escalation_count"], 1)

    def test_rejects_unapproved_provider_model_spending_tier_and_grant_with_evidence_gap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = [{"id": "S1", "locator": "course/notes.pdf", "role": "course", "page_range": [1, 3], "pages": 3, "content_class": "text"}]
            q = qm.DispatchQueue(
                root,
                batches=qm.plan_batches(items),
                role_assignments=_make_role_assignments(),
                approved_spending_tier="existing_only",
                host_capacity=1,
            )
            claim = q.claim_next_eligible(now=0.0)
            assert claim is not None
            q.on_terminal_event(claim["attempt_id"], outcome="failed", now=5.0)
            bid = claim["batch_id"]

            bad_provider = q.escalate_slice(
                bid,
                reason="repeated_failure",
                target_assignment={"provider": "unapproved_cloud", "model_id": "huge-v9", "effort": "high"},
                now=6.0,
            )
            self.assertFalse(bad_provider["ok"])
            self.assertFalse(bad_provider["escalated"])
            self.assertEqual(bad_provider["reason_code"], "unapproved_provider")
            self.assertIn("unapproved_cloud", bad_provider["disclosure"])
            self.assertEqual(bad_provider["evidence_gap"]["kind"], "escalation_rejected")

            bad_model = q.escalate_slice(
                bid,
                reason="repeated_failure",
                target_assignment={"provider": "alpha", "model_id": "alpha-secret-ultra", "effort": "high"},
                now=7.0,
            )
            self.assertFalse(bad_model["ok"])
            self.assertEqual(bad_model["reason_code"], "unapproved_model")

            bad_spend = q.escalate_slice(
                bid,
                reason="repeated_failure",
                target_assignment={
                    "provider": "alpha",
                    "model_id": "alpha-vision",
                    "effort": "high",
                    "new_spending_required": True,
                },
                now=8.0,
            )
            self.assertFalse(bad_spend["ok"])
            self.assertEqual(bad_spend["reason_code"], "unapproved_spending_tier")

            bad_tier = q.escalate_slice(
                bid,
                reason="repeated_failure",
                target_assignment={
                    "provider": "alpha",
                    "model_id": "alpha-vision",
                    "effort": "high",
                    "spending_tier": "new_paid_approved",
                },
                now=9.0,
            )
            self.assertFalse(bad_tier["ok"])
            self.assertEqual(bad_tier["reason_code"], "unapproved_spending_tier")

            bad_effort = q.escalate_slice(
                bid,
                reason="repeated_failure",
                target_assignment={"provider": "alpha", "model_id": "alpha-std", "effort": "xhigh"},
                now=10.0,
            )
            self.assertFalse(bad_effort["ok"])
            self.assertEqual(bad_effort["reason_code"], "unapproved_effort")

            not_stronger = q.escalate_slice(
                bid,
                reason="repeated_failure",
                target_role="td_tp_reader",
                now=11.0,
            )
            self.assertFalse(not_stronger["ok"])
            self.assertEqual(not_stronger["reason_code"], "not_stronger_than_current")

            q.set_blocker("missing_grants", ["alpha"], detail="Revoked sharing grant")
            no_grant = q.escalate_slice(
                bid,
                reason="repeated_failure",
                target_role="difficult_scan",
                now=12.0,
            )
            self.assertFalse(no_grant["ok"])
            self.assertEqual(no_grant["reason_code"], "missing_sharing_grant")

            # Batch must NOT have silently escalated.
            self.assertEqual(q.batches[bid]["role"], "course_reader")
            self.assertEqual(q.report()["escalation_count"], 0)
            self.assertEqual(q.report()["rejected_escalation_count"], 7)
            self.assertEqual(len(q.report()["evidence_gaps"]), 7)

            # Persists cleanly across reload.
            reloaded = qm.DispatchQueue.load(root)
            self.assertEqual(reloaded.report()["rejected_escalation_count"], 7)
            self.assertEqual(len(reloaded.report()["evidence_gaps"]), 7)

    def test_on_terminal_event_auto_escalates_after_repeated_failures_and_respects_bound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = [{"id": "S1", "locator": "course/ch1.pdf", "role": "course", "page_range": [1, 3], "pages": 3, "content_class": "text"}]
            q = qm.DispatchQueue(
                root,
                batches=qm.plan_batches(items),
                role_assignments=_make_role_assignments(),
                approved_spending_tier="existing_only",
                max_escalations_per_slice=1,
                escalation_failure_threshold=2,
                host_capacity=1,
            )
            c1 = q.claim_next_eligible(now=0.0)
            assert c1 is not None
            r1 = q.on_terminal_event(
                c1["attempt_id"],
                outcome="failed",
                usage={"input_tokens": 200, "output_tokens": 50, "subscription_percent": 90},
                now=5.0,
            )
            self.assertFalse(r1.get("escalated", False))
            self.assertEqual(q.report()["escalation_count"], 0)

            # Second failure triggers bounded adaptive escalation to strongest approved model.
            c2 = q.claim_next_eligible(now=6.0)
            assert c2 is not None
            r2 = q.on_terminal_event(
                c2["attempt_id"],
                outcome="failed",
                usage={"input_tokens": 210, "output_tokens": 60, "estimated_tokens": 9999},
                now=11.0,
            )
            self.assertTrue(r2["escalated"])
            self.assertEqual(q.report()["escalation_count"], 1)
            c3 = q.claim_next_eligible(now=12.0)
            assert c3 is not None
            self.assertEqual(c3["role"], "difficult_scan")
            self.assertEqual(c3["assignment"]["model_id"], "alpha-vision")

            # Third failure hits max_escalations_per_slice=1 and rejects further escalation honestly.
            r3 = q.on_terminal_event(c3["attempt_id"], outcome="failed", now=20.0)
            self.assertFalse(r3.get("escalated", False))
            self.assertTrue(r3.get("escalation_rejected", False))
            self.assertEqual(r3["escalation_rejection"]["reason_code"], "escalation_limit_reached")
            self.assertEqual(q.report()["escalation_count"], 1)
            self.assertEqual(q.report()["rejected_escalation_count"], 1)

            # Check sanitized per-attempt usage was captured without subscription/estimated fields.
            attempts = q.report()["attempts"]
            self.assertEqual(attempts[0]["usage"], {"input_tokens": 200, "output_tokens": 50})
            self.assertEqual(attempts[1]["usage"], {"input_tokens": 210, "output_tokens": 60})
            self.assertNotIn("usage", attempts[2])

    def test_mixed_failure_promotes_all_and_only_uncertain_slices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            items = [{"id": f"S{i}", "locator": "notes.pdf", "role": "course",
                      "pages": 1, "page_range": [i, i], "group_id": "g"} for i in range(1, 4)]
            queue = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items),
                                     role_assignments=_make_role_assignments(), host_capacity=2)
            first = queue.claim_next_eligible(now=0)
            queue.on_terminal_event(first["attempt_id"], outcome="completed", now=1,
                validate_fn=lambda _: {"uncertain_slices": ["S1", "S2"], "rejected_slices": ["S3"]})
            claims = queue.dispatch_available(now=2, spawn_fn=lambda _: None)
            self.assertEqual({claim["role"]: [item["id"] for item in claim["batch"]["items"]]
                              for claim in claims}, {"difficult_scan": ["S1", "S2"], "course_reader": ["S3"]})
            self.assertEqual(queue.report()["retried_slices"], 3)
            for claim in claims:
                queue.on_terminal_event(claim["attempt_id"], outcome="completed", now=3)
            self.assertEqual([item["slice_id"] for item in queue.reconcile_lineage_slices("B001")["slices"]],
                             ["S1", "S2", "S3"])

    def test_a_sibling_failure_does_not_trigger_early_escalation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            items = [{"id": f"S{i}", "locator": "notes.pdf", "role": "course",
                      "pages": 1, "page_range": [i, i], "group_id": "g"} for i in range(1, 4)]
            queue = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items),
                                     role_assignments=_make_role_assignments(), host_capacity=2)
            queue.escalate_slice("B001", slice_id="S2", reason="visual_uncertainty")
            claims = queue.dispatch_available(now=2, spawn_fn=lambda _: None)
            self.assertEqual(len(claims), 2)
            for claim in claims:
                queue.on_terminal_event(claim["attempt_id"], outcome="failed", now=3)
            self.assertEqual(queue.report()["escalation_count"], 1)
            self.assertEqual(queue.report()["rejected_escalation_count"], 0)

    def test_visual_batch_escalation_keeps_vision_priority_on_default_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            roles = {
                "course_reader": {"provider": "alpha", "model_id": "base-text", "effort": "medium", "reasoning_tier": "medium", "vision": False},
                "difficult_scan": {"provider": "alpha", "model_id": "base-scan", "effort": "medium", "reasoning_tier": "medium", "vision": False},
            }
            approved = [
                {"provider": "alpha", "model_id": "higher-text", "effort": "high", "reasoning_tier": "high", "vision": False},
                {"provider": "alpha", "model_id": "vision-scan", "effort": "medium", "reasoning_tier": "medium", "vision": True},
            ]
            items = [
                {
                    "id": "SCAN1",
                    "locator": "notes_scan.pdf",
                    "role": "course",
                    "pages": 1,
                    "page_range": [1, 1],
                    "needs_vision": True,
                    "content_class": "scanned",
                }
            ]
            q = qm.DispatchQueue(
                Path(tmp),
                batches=qm.plan_batches(items),
                role_assignments=roles,
                approved_models=approved,
                host_capacity=1,
            )
            res = q.escalate_slice("B001", reason="repeated_failure", now=1.0)
            self.assertTrue(res["escalated"], res)
            self.assertEqual(res["to_assignment"]["model_id"], "vision-scan")
            self.assertEqual(res["to_role"], "difficult_scan")

    def test_partial_validation_escalates_only_uncertain_slice_and_keeps_accepted_slice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = [
                {"id": "S1", "locator": "course/ch1.pdf", "role": "course", "page_range": [1, 2], "pages": 2, "content_class": "text", "group_id": "g1"},
                {"id": "S2", "locator": "course/ch1.pdf", "role": "course", "page_range": [3, 4], "pages": 2, "content_class": "text", "group_id": "g1"},
            ]
            q = qm.DispatchQueue(
                root,
                batches=qm.plan_batches(items),
                role_assignments=_make_role_assignments(),
                approved_spending_tier="existing_only",
                max_escalations_per_slice=1,
                host_capacity=1,
            )
            c1 = q.claim_next_eligible(now=0.0)
            assert c1 is not None
            rec = q.on_terminal_event(
                c1["attempt_id"],
                outcome="completed",
                result={"slices": ["S1", "S2"]},
                now=10.0,
                validate_fn=lambda _ev: {
                    "ok": False,
                    "accepted_slices": ["S1"],
                    "uncertain_slices": ["S2"],
                    "escalation_reason": "visual_uncertainty",
                    "accepted_coverage": {"S1": {"topics": ["T1"]}},
                },
            )
            self.assertTrue(rec["partial"])
            self.assertEqual(rec["accepted_slice_ids"], ["S1"])
            self.assertEqual(rec["retry_slice_ids"], ["S2"])
            self.assertTrue(rec["escalated"])
            c2 = q.claim_next_eligible(now=11.0)
            assert c2 is not None
            self.assertEqual([it["id"] for it in c2["batch"]["items"]], ["S2"])
            self.assertEqual(c2["role"], "difficult_scan")
            self.assertEqual(c2["assignment"]["model_id"], "alpha-vision")

            q.on_terminal_event(c2["attempt_id"], outcome="completed", result={"topics": ["T2"]}, now=21.0)
            recon = q.reconcile_lineage_slices("B001")
            self.assertTrue(recon["ok"])
            self.assertEqual([s["slice_id"] for s in recon["slices"]], ["S1", "S2"])
            self.assertEqual(recon["covered_pages"], {"course/ch1.pdf": [1, 2, 3, 4]})

    def test_on_terminal_event_rejects_unapproved_requested_escalation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = [{"id": "S1", "locator": "course/ch1.pdf", "role": "course", "page_range": [1, 2], "pages": 2, "content_class": "text"}]
            q = qm.DispatchQueue(
                root,
                batches=qm.plan_batches(items),
                role_assignments=_make_role_assignments(),
                approved_spending_tier="existing_only",
                host_capacity=1,
            )
            c1 = q.claim_next_eligible(now=0.0)
            assert c1 is not None
            rec = q.on_terminal_event(
                c1["attempt_id"],
                outcome="completed",
                result={},
                now=5.0,
                validate_fn=lambda _ev: {
                    "ok": False,
                    "uncertain_slices": ["S1"],
                    "escalate_to": {"provider": "paid_vendor", "model_id": "opus-99", "spending_tier": "new_paid_approved"},
                },
            )
            self.assertFalse(rec.get("escalated", False))
            self.assertTrue(rec["escalation_rejected"])
            self.assertEqual(rec["escalation_rejection"]["reason_code"], "unapproved_spending_tier")
            self.assertEqual(q.batches[c1["batch_id"]]["role"], "course_reader")
            self.assertEqual(q.report()["escalation_count"], 0)
            self.assertEqual(q.report()["rejected_escalation_count"], 1)

    def test_legacy_queue_json_without_escalation_fields_loads_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = [{"id": "S1", "locator": "course/ch1.pdf", "role": "course", "pages": 2, "content_class": "text"}]
            qm.DispatchQueue(root, batches=qm.plan_batches(items), host_capacity=1)
            q_path = root / ".exam-prep" / "queue.json"
            raw = json.loads(q_path.read_text(encoding="utf-8"))
            for key in (
                "approved_models",
                "approved_spending_tier",
                "max_escalations_per_slice",
                "escalation_failure_threshold",
                "cache_hits",
                "escalations",
                "rejected_escalations",
                "evidence_gaps",
                "slice_escalation_counts",
                "lineage_failure_counts",
            ):
                raw.pop(key, None)
            q_path.write_text(json.dumps(raw), encoding="utf-8")

            legacy = qm.DispatchQueue.load(root)
            self.assertEqual(legacy.approved_spending_tier, "existing_only")
            self.assertEqual(legacy.escalations, [])
            self.assertEqual(legacy.rejected_escalations, [])
            self.assertEqual(legacy.evidence_gaps, [])
            self.assertIsNone(legacy.cache_hits)


class TestRunReportHonestMetrics(unittest.TestCase):
    def test_aggregates_queue_report_with_cache_hits_duplicates_retries_escalations_and_usage(self) -> None:
        report = updates.build_run_report(
            wall_seconds=40,
            queue_report={
                "peak_concurrency": 2,
                "duplicate_count": 2,
                "cache_hits": 3,
                "slice_retries": 1,
                "escalation_count": 1,
                "escalations": [{"batch_id": "B001", "from_role": "course_reader", "to_role": "difficult_scan", "reason": "visual_uncertainty"}],
                "rejected_escalation_count": 1,
                "rejected_escalations": [{"batch_id": "B002", "reason_code": "unapproved_provider", "disclosure": "Provider 'evil' not approved."}],
                "evidence_gaps": [{"message": "Provider 'evil' not approved."}],
                "attempts": [
                    {"attempt_id": "a1", "role": "course_reader", "started_at": 0.0, "finished_at": 15.0,
                     "usage": {"input_tokens": 1000, "output_tokens": 200, "cost": 0.15, "cost_unit": "USD"}},
                    {"attempt_id": "a2", "role": "difficult_scan", "started_at": 10.0, "finished_at": 40.0,
                     "usage": {"input_tokens": 500, "output_tokens": 100, "cached_tokens": 50, "estimated_cost": 9.99, "subscription_percent": 70}},
                ],
            },
        )
        self.assertEqual(report["wall_time_s"], 40)
        self.assertEqual(report["summed_worker_time_s"], 45)
        self.assertEqual(report["peak_concurrency"], 2)
        self.assertEqual(report["cache_hits"], 3)
        self.assertEqual(report["skipped_duplicates"], 2)
        self.assertEqual(report["slice_retries"], 1)
        self.assertEqual(report["escalation_count"], 1)
        self.assertEqual(report["rejected_escalation_count"], 1)
        self.assertIn("Provider 'evil' not approved.", report["gaps"])

        self.assertEqual(report["usage"]["input_tokens"]["value"], 1500)
        self.assertEqual(report["usage"]["input_tokens"]["status"], "provider_reported")
        self.assertEqual(report["usage"]["output_tokens"]["value"], 300)
        self.assertEqual(report["usage"]["cached_tokens"]["value"], 50)
        self.assertEqual(report["usage"]["cost"]["value"], 0.15)
        self.assertEqual(report["usage"]["cost"]["unit"], "USD")
        self.assertIn("Cache hits: 3", report["summary_text"])
        self.assertIn("Skipped duplicates: 2", report["summary_text"])
        self.assertIn("Slice retries: 1", report["summary_text"])
        self.assertIn("Escalations: 1", report["summary_text"])
        self.assertIn("Rejected escalations: 1", report["summary_text"])

    def test_unlabelled_cost_is_never_assigned_another_attempts_currency(self) -> None:
        report = updates.build_run_report(provider_usage=[
            {"cost": 1, "cost_unit": "USD"}, {"cost": 2},
        ])
        self.assertEqual(report["usage"]["cost"]["value"], 1)
        self.assertEqual(report["usage"]["cost"]["missing_count"], 1)

    def test_never_fabricates_estimates_and_rejects_negative_or_estimated_usage(self) -> None:
        report = updates.build_run_report(
            wall_seconds=12,
            attempts=[{"attempt_id": "a1", "duration_s": 10, "status": "completed"}],
            provider_usage=[
                {"source": "estimated", "input_tokens": 5000, "output_tokens": 1000, "cost": 1.23, "cost_unit": "USD"},
                {"estimated": True, "input_tokens": 2000},
                {"input_tokens": -50, "output_tokens": True, "approx_tokens": 300},
            ],
        )
        for field in ("input_tokens", "output_tokens", "cached_tokens", "cost"):
            self.assertEqual(report["usage"][field]["status"], "unavailable", field)
            self.assertIsNone(report["usage"][field]["value"], field)
        self.assertIsNone(report["cache_hits"])
        self.assertIn("Cache hits: unavailable", report["summary_text"])

    def test_end_to_end_intake_prep_queue_escalation_and_cli_run_report(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            caps = {
                "main_agent": {"provider": "alpha", "model_id": "alpha-std", "effort": "high"},
                "session_inheritance": "guaranteed_with_effort",
                "concurrency_cap": 2,
                "cancellation_mode": "supported",
                "providers": [
                    {"provider": "alpha", "model_id": "alpha-fast", "supported_efforts": ["medium"], "vision": False, "cost_tier": "low", "reasoning_tier": "low", "extraction_reliability": "medium", "available": True},
                    {"provider": "alpha", "model_id": "alpha-std", "supported_efforts": ["high"], "vision": False, "cost_tier": "medium", "reasoning_tier": "medium", "extraction_reliability": "high", "available": True},
                    {"provider": "alpha", "model_id": "alpha-vision", "supported_efforts": ["high"], "vision": True, "cost_tier": "high", "reasoning_tier": "high", "extraction_reliability": "high", "available": True},
                ],
            }
            val = intake.validate_model_and_consent(
                {
                    "execution": "autonomous",
                    "output_language": "english",
                    "spending_limit": "existing_only",
                    "roles": {
                        "course_reader": {"provider": "alpha", "model_id": "alpha-fast", "effort": "medium"},
                        "td_tp_reader": {"provider": "alpha", "model_id": "alpha-fast", "effort": "medium"},
                        "exam_reader": {"provider": "alpha", "model_id": "alpha-std", "effort": "high"},
                        "difficult_scan": {"provider": "alpha", "model_id": "alpha-vision", "effort": "high"},
                        "reviewer": {"provider": "alpha", "model_id": "alpha-std", "effort": "high"},
                        "final_checker": {"provider": "alpha", "model_id": "alpha-std", "effort": "high"},
                    },
                },
                caps,
                {},
                has_courses=True,
                has_td_tp=False,
                has_exams=True,
                needs_visual_escalation=True,
            )
            self.assertTrue(val["ok"], val["blockers"])
            with self.assertRaisesRegex(ValueError, "blocked"):
                qm.approved_escalation_config_from_intake(dict(val, ok=False, blockers=[{"code": "missing_grant"}]))
            esc_cfg = qm.approved_escalation_config_from_intake(val)
            self.assertEqual(esc_cfg["role_assignments"]["difficult_scan"]["reasoning_tier"], "high")
            self.assertEqual(esc_cfg["approved_spending_tier"], "existing_only")

            prep_manifest = {
                "cache_hits": 2,
                "files": {
                    "course/ch1.pdf": {
                        "locator": "course/ch1.pdf",
                        "source_id": "c1",
                        "role": "course",
                        "sha256": "a" * 64,
                        "classification": "searchable",
                        "cache_hit": True,
                        "slices": [
                            {"slice_id": "S1", "start_page": 1, "end_page": 2, "classification": "searchable", "estimated_units": 2.0},
                            {"slice_id": "S2", "start_page": 3, "end_page": 4, "classification": "searchable", "estimated_units": 2.0},
                        ],
                    },
                    "mirror/ch1_dup.pdf": {
                        "locator": "mirror/ch1_dup.pdf",
                        "source_id": "c1_dup",
                        "role": "course",
                        "sha256": "a" * 64,
                        "duplicate_of": "course/ch1.pdf",
                        "cache_hit": True,
                        "slices": [],
                    },
                },
            }
            plan = qm.build_queue_plan_from_prep(prep_manifest, groupings=[["c1#S1", "c1#S2"]])
            self.assertEqual(plan["cache_hits"], 2)
            self.assertEqual(len(plan["skipped_duplicates"]), 1)

            q = qm.DispatchQueue(
                root,
                batches=plan["batches"],
                skipped_duplicates=plan["skipped_duplicates"],
                cache_hits=plan["cache_hits"],
                host_capacity=2,
                **esc_cfg,
            )
            clock = FakeClock()
            host = SimulatedHost(caps, clock=clock)
            spawn_fn = partial(_spawn_claim, host)

            # Attempt 1: S1 accepted (with reported usage), S2 marked uncertain -> approved escalation to difficult_scan.
            c1 = q.dispatch_available(spawn_fn=spawn_fn, now=clock.now)[0]
            host.complete(c1["attempt_id"], result={"slices": ["S1", "S2"]}, delay=0.0)
            ev1 = [e for e in host.poll_events() if e.event_type == "completed"][0]
            rec1 = q.on_terminal_event(
                ev1,
                now=clock.advance(10.0),
                usage={"input_tokens": 800, "output_tokens": 150, "cost": 0.1, "cost_unit": "USD"},
                validate_fn=lambda _ev: {
                    "ok": False,
                    "accepted_slices": ["S1"],
                    "uncertain_slices": ["S2"],
                    "escalation_reason": "visual_uncertainty",
                    "accepted_coverage": {"S1": {"topics": ["T1"]}},
                },
            )
            self.assertTrue(rec1["escalated"])
            self.assertEqual(rec1["escalation"]["to_role"], "difficult_scan")

            # Attempt to escalate S2 further to an unapproved paid provider -> deterministically rejected.
            rej = q.escalate_slice(
                rec1["retry_batch_id"],
                reason="visual_uncertainty",
                target_assignment={"provider": "ext_paid", "model_id": "mega-v1", "spending_tier": "new_paid_approved"},
                now=clock.now,
            )
            self.assertFalse(rej["ok"])
            self.assertEqual(rej["reason_code"], "unapproved_spending_tier")

            # Attempt 2 (escalated S2): finishes with unreported provider usage.
            c2 = q.dispatch_available(spawn_fn=spawn_fn, now=clock.now)[0]
            self.assertEqual(c2["role"], "difficult_scan")
            self.assertEqual(c2["assignment"]["model_id"], "alpha-vision")
            host.complete(c2["attempt_id"], result={"topics": ["T2"]}, delay=0.0)
            ev2 = [e for e in host.poll_events() if e.event_type == "completed"][0]
            q.on_terminal_event(ev2, now=clock.advance(15.0))
            self.assertTrue(q.is_complete())

            q_rep = q.report()
            self.assertEqual(q_rep["cache_hits"], 2)
            self.assertEqual(q_rep["duplicate_count"], 1)
            self.assertEqual(q_rep["slice_retries"], 1)
            self.assertEqual(q_rep["escalation_count"], 1)
            self.assertEqual(q_rep["rejected_escalation_count"], 1)

            # Generate run report via updates.py CLI passing queue_report.
            inp = root / "report_input.json"
            inp.write_text(json.dumps({"wall_seconds": clock.now, "queue_report": q_rep}), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "updates.py"), "report", "--root", str(root), "--input", str(inp)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            saved = json.loads((root / ".exam-prep" / "run-report.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["wall_time_s"], 25)
            self.assertEqual(saved["summed_worker_time_s"], 25)
            self.assertEqual(saved["cache_hits"], 2)
            self.assertEqual(saved["skipped_duplicates"], 1)
            self.assertEqual(saved["slice_retries"], 1)
            self.assertEqual(saved["escalation_count"], 1)
            self.assertEqual(saved["rejected_escalation_count"], 1)
            self.assertEqual(saved["usage"]["input_tokens"]["value"], 800)
            self.assertEqual(saved["usage"]["input_tokens"]["status"], "provider_reported")
            self.assertEqual(saved["usage"]["input_tokens"]["reported_count"], 1)
            self.assertEqual(saved["usage"]["input_tokens"]["missing_count"], 1)
            self.assertEqual(saved["usage"]["cached_tokens"]["status"], "unavailable")
            self.assertIsNone(saved["usage"]["cached_tokens"]["value"])
            self.assertEqual(saved["usage"]["cost"]["value"], 0.1)
            self.assertEqual(saved["usage"]["cost"]["unit"], "USD")
            summary_md = (root / ".exam-prep" / "run-summary.md").read_text(encoding="utf-8")
            self.assertIn("Input tokens: 800 (tokens, 1 of 2 attempts reported)", summary_md)
            self.assertIn("Retries: 1", summary_md)
            self.assertIn("Cache hits: 2", summary_md)
            self.assertIn("Escalations: 1", summary_md)
            self.assertIn("Rejected escalations: 1", summary_md)


if __name__ == "__main__":
    unittest.main()
