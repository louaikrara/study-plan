"""Offline CI and simulated-host tests for Ticket #3 (intake, routing, gates)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import intake, subject_state
from tests.sim_host import FakeClock, ModelUnavailableError, SimulatedCrashError, SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent


def make_base_capabilities(**overrides: object) -> dict:
    caps: dict = {
        "main_agent": {
            "provider": "alpha",
            "model_id": "alpha-core",
            "display_name": "Alpha Core",
            "effort": "medium",
            "observed_effort": "medium",
        },
        "session_inheritance": "guaranteed_with_effort",
        "concurrency_cap": 5,
        "delivery_mode": "event_driven",
        "cancellation_mode": "supported",
        "callbacks_enabled": True,
        "shared_storage": True,
        "strict_spending_cap_enforced": True,
        "providers": [
            {
                "provider": "alpha",
                "model_id": "alpha-lite",
                "display_name": "Alpha Lite",
                "supported_efforts": ["low", "medium"],
                "vision": False,
                "cost_tier": "low",
                "price": None,
                "available": True,
                "supports_cancellation": True,
            },
            {
                "provider": "alpha",
                "model_id": "alpha-core",
                "display_name": "Alpha Core",
                "supported_efforts": ["low", "medium", "high"],
                "vision": True,
                "cost_tier": "medium",
                "price": None,
                "available": True,
                "supports_cancellation": True,
            },
            {
                "provider": "alpha",
                "model_id": "alpha-deep",
                "display_name": "Alpha Deep",
                "supported_efforts": ["medium", "high"],
                "vision": True,
                "cost_tier": "high",
                "price": None,
                "available": True,
                "supports_cancellation": True,
            },
            {
                "provider": "beta",
                "model_id": "beta-review",
                "display_name": "Beta Review",
                "supported_efforts": ["medium", "high"],
                "vision": True,
                "cost_tier": "high",
                "price": None,
                "available": True,
                "supports_cancellation": True,
            },
        ],
    }
    caps.update(overrides)
    return caps


class TestSimulatedHost(unittest.TestCase):
    def test_clock_events_cancellation_and_model_disappearance(self) -> None:
        clock = FakeClock(start=10.0)
        host = SimulatedHost(make_base_capabilities(concurrency_cap=2, cancellation_mode="fail"), clock=clock)

        host.spawn("a1", role="exam_reader", provider="alpha", model_id="alpha-lite", effort="low", batch_id="b1")
        host.spawn("a2", role="exam_reader", provider="alpha", model_id="alpha-lite", effort="low", batch_id="b2")
        with self.assertRaises(RuntimeError):
            host.spawn("a3", role="exam_reader", provider="alpha", model_id="alpha-lite", effort="low", batch_id="b3")
        self.assertEqual(host.peak_concurrency, 2)

        # Failed cancellation keeps slot reserved
        cancel_res = host.cancel("a1")
        self.assertFalse(cancel_res["confirmed"])
        self.assertEqual(host.active_count, 2)
        prior_events = host.poll_events()
        self.assertEqual([e.event_type for e in prior_events], ["spawned", "spawned", "cancel_failed"])

        # Delayed / out-of-order completion and replay
        ev2 = host.complete("a2", {"ok": True}, delay=5.0)
        host.complete("a1", {"ok": True}, delay=1.0)
        self.assertEqual(host.poll_events(), [])
        clock.advance(2.0)
        first = host.poll_events()
        self.assertEqual([e.attempt_id for e in first], ["a1"])
        clock.advance(4.0)
        second = host.poll_events()
        self.assertEqual([e.attempt_id for e in second], ["a2"])
        replay = host.replay_event(ev2.seq)
        self.assertTrue(replay.replayed)
        self.assertEqual(host.poll_events()[0].attempt_id, "a2")

        # Model disappearance blocks new spawn
        host.set_model_available("beta", "beta-review", False)
        caps = host.discover_capabilities()
        beta = [p for p in caps["providers"] if p["model_id"] == "beta-review"][0]
        self.assertFalse(beta["available"])
        with self.assertRaises(ModelUnavailableError):
            host.spawn("a4", role="reviewer", provider="beta", model_id="beta-review", effort="medium")

        # Crash injection triggers once
        host.inject_crash("after_claim", count=1)
        with self.assertRaises(SimulatedCrashError):
            host.maybe_crash("after_claim")
        host.maybe_crash("after_claim")

        # Group-only delivery buffers until flushed
        ghost = SimulatedHost(make_base_capabilities(delivery_mode="group_only", callbacks_enabled=False), clock=clock)
        self.assertFalse(ghost.schedule_callback(5.0, "cb1"))
        ghost.spawn("g1", role="exam_reader", provider="alpha", model_id="alpha-lite", effort="low")
        ghost.spawn("g2", role="exam_reader", provider="alpha", model_id="alpha-lite", effort="low")
        ghost.poll_events()
        ghost.complete("g1", {"ok": True}, group_id="grp1")
        self.assertEqual(ghost.poll_events(), [])
        ghost.flush_group("grp1")
        self.assertEqual([e.attempt_id for e in ghost.poll_events()], ["g1"])


def make_course_only_inventory() -> dict:
    return {
        "schema_version": "1.2.0",
        "files": {
            "course_ch1.pdf": {
                "source_id": "S001",
                "locator": "course_ch1.pdf",
                "file_type": "pdf",
                "role": "course",
                "role_ambiguous": False,
                "pages": 8,
                "spans": [{"kind": "page", "start": 1, "end": 8}],
            },
            "td1.pdf": {
                "source_id": "S002",
                "locator": "td1.pdf",
                "file_type": "pdf",
                "role": "td",
                "role_ambiguous": False,
                "pages": 4,
                "spans": [{"kind": "page", "start": 1, "end": 4}],
            },
            "tp1.md": {
                "source_id": "S003",
                "locator": "tp1.md",
                "file_type": "markdown",
                "role": "tp",
                "role_ambiguous": False,
                "spans": [{"kind": "line", "start": 1, "end": 60}],
            },
        },
        "duplicates": {},
        "delta": {"added": [], "removed": [], "changed": [], "renamed": []},
    }


def make_exam_inventory(*, needs_visual: bool = True) -> dict:
    inv = make_course_only_inventory()
    inv["files"]["exam_2025.pdf"] = {
        "source_id": "S004",
        "locator": "exam_2025.pdf",
        "file_type": "image" if needs_visual else "pdf",
        "role": "exam",
        "role_ambiguous": False,
        "pages": 3,
        "needs_visual_escalation": needs_visual,
        "spans": [{"kind": "page", "start": 1, "end": 3}],
    }
    return inv


class TestIntakeForm(unittest.TestCase):
    def test_quick_and_expand_advanced_preserve_numbers_and_suppress_dup_net_gross(self) -> None:
        # A01 & A09 structure
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = {"subject": "Linear Algebra"}
            caps = make_base_capabilities()
            inv = make_course_only_inventory()

            quick = intake.build_intake_form(
                "quick", profile, inv, caps, root=root, persist=True
            )
            self.assertEqual(
                [q["key"] for q in quick["questions"]],
                [
                    "model_setup",
                    "availability_windows",
                    "scope_topics",
                    "current_level",
                    "strategy",
                    "execution",
                    "diagnostic",
                ],
            )
            self.assertEqual([q["number"] for q in quick["questions"]], [1, 2, 3, 4, 5, 6, 7])
            self.assertTrue(quick["questions"][1].get("covers_net_gross"))
            self.assertEqual(quick["questions"][3]["default"], "unknown")

            # Read-only main agent & fresh planner rows
            roles = {r["role"]: r for r in quick["read_only_roles"]}
            self.assertTrue(roles["main_agent"]["read_only"])
            self.assertTrue(roles["fresh_planner"]["read_only"])
            self.assertEqual(roles["fresh_planner"]["status_label"], "inherited")
            self.assertEqual(roles["fresh_planner"]["model_id"], "alpha-core")

            # Compact model codes M1.. and rendered view
            self.assertTrue(all(m["code"].startswith("M") for m in quick["model_catalog"]))
            rendered = intake.render_intake_form(quick)
            self.assertIn("Main agent", rendered)
            self.assertIn("Fresh planner", rendered)
            self.assertIn("Economy", rendered)
            self.assertIn("Balanced", rendered)
            self.assertIn("Maximum quality", rendered)
            self.assertIn("Manual", rendered)
            self.assertIn("1.", rendered)
            self.assertIn("7.", rendered)
            self.assertIn("E Unknown (default)", rendered)

            # Persisted intake map
            saved = intake.load_intake_map(root)
            self.assertIsNotNone(saved)
            self.assertEqual(saved["key_to_number"]["current_level"], 4)

            # Expand Quick -> Advanced without ambiguity: no duplicate keys, no duplicate net/gross
            expanded = intake.build_intake_form(
                "advanced",
                profile,
                inv,
                caps,
                prior_form=saved,
                root=root,
                persist=True,
                ambiguous_net_gross=False,
            )
            numbers = [q["number"] for q in expanded["questions"]]
            keys = [q["key"] for q in expanded["questions"]]
            self.assertEqual(numbers, list(range(1, len(numbers) + 1)))
            self.assertEqual(len(keys), len(set(keys)))
            self.assertEqual(keys[:7], [q["key"] for q in quick["questions"]])
            self.assertNotIn("availability_net_gross", keys)
            self.assertIn("solution_depth", keys)
            self.assertIn("answer_visibility", keys)
            self.assertIn("pattern_report", keys)
            self.assertIn("phone_layout", keys)

            # Expand with ambiguous net/gross appends exactly 1 follow-up without renumbering
            followup = intake.build_intake_form(
                "advanced",
                profile,
                inv,
                caps,
                prior_form=saved,
                root=root,
                persist=True,
                ambiguous_net_gross=True,
            )
            fkeys = [q["key"] for q in followup["questions"]]
            self.assertEqual(fkeys[:7], [q["key"] for q in quick["questions"]])
            self.assertEqual(fkeys[-1], "availability_net_gross")
            self.assertEqual(fkeys.count("availability_net_gross"), 1)
            self.assertEqual(
                [q["number"] for q in followup["questions"]],
                list(range(1, len(fkeys) + 1)),
            )


class TestIntakeParsing(unittest.TestCase):
    def test_quick_expand_rest_defaults_resolves_q4_and_keeps_required_unresolved(self) -> None:
        # Scenario A09
        caps = make_base_capabilities()
        inv = make_course_only_inventory()
        profile = {"subject": "Linear Algebra"}
        quick = intake.build_intake_form("quick", profile, inv, caps)
        expanded = intake.build_intake_form("advanced", profile, inv, caps, prior_form=quick)

        reply = "1 B, 2 Saturday 9–11 and 14–16 net, 3 none, 5 B, 6 A, 7 A, rest defaults"
        parsed = intake.parse_intake_reply(expanded, reply, profile, caps)
        ans = parsed["answers"]
        self.assertEqual(ans["model_setup"], "balanced")
        self.assertEqual(ans["current_level"], "unknown")
        self.assertEqual(ans["availability_net_gross"], "net")
        self.assertFalse(parsed["net_gross_ambiguous"])
        self.assertEqual(ans["strategy"], "B")
        self.assertEqual(ans["execution"], "autonomous")
        self.assertEqual(ans["diagnostic"], "none")
        self.assertEqual(ans["fallbacks"], {})
        self.assertEqual(ans["answer_visibility"], "hints")
        self.assertFalse(ans["pattern_report"])
        self.assertEqual(ans["phone_layout"], "detailed")
        self.assertEqual(ans["render_retention"], "remove")
        self.assertEqual(ans["spending_limit"], "existing_only")
        self.assertEqual(parsed["grants"].get("beta"), "default_denied")
        self.assertEqual(parsed["unresolved_required"], [])
        self.assertEqual(parsed["conflicts"], [])

        # Missing required decisions stay unresolved even with "rest defaults"
        partial = intake.parse_intake_reply(quick, "1 B, 2 Saturday 9–11, rest defaults", profile, caps)
        missing_keys = {item["key"] for item in partial["unresolved_required"]}
        self.assertEqual(missing_keys, {"strategy", "execution"})
        self.assertTrue(partial["net_gross_ambiguous"])
        self.assertIn("availability_net_gross", partial["follow_ups_needed"])

    def test_balanced_single_role_override_conflicts_and_resume_reuse(self) -> None:
        # Scenarios A03 & A07
        caps = make_base_capabilities()
        inv = make_course_only_inventory()
        profile = {"subject": "Linear Algebra"}
        form = intake.build_intake_form("advanced", profile, inv, caps)

        parsed = intake.parse_intake_reply(
            form,
            "1 B, reviewer M4 medium, windows Saturday 9-11 net, strategy A, execution A, rest defaults",
            profile,
            caps,
        )
        roles = parsed["role_selections"]
        self.assertEqual(roles["reviewer"]["provider"], "beta")
        self.assertEqual(roles["reviewer"]["model_id"], "beta-review")
        self.assertEqual(roles["reviewer"]["effort"], "medium")
        balanced_solver = form["presets"]["balanced"]["roles"]["solution_specialist"]
        self.assertEqual(roles["solution_specialist"]["model_id"], balanced_solver["model_id"])
        self.assertEqual(parsed["grants"].get("beta"), "default_denied")

        # Real conflict surfaced instead of silently overwritten
        conflict_parsed = intake.parse_intake_reply(form, "1 B, 1 C", profile, caps)
        self.assertEqual(len(conflict_parsed["conflicts"]), 1)
        self.assertEqual(conflict_parsed["conflicts"][0]["key"], "model_setup")

        # Known profile + one changed deadline reuses settled values
        settled = {
            "subject": "Linear Algebra",
            "model_setup": "balanced",
            "strategy": "B",
            "execution": "autonomous",
            "current_level": "intermediate",
            "exam_date": "2026-06-10 09:00 UTC",
            "availability_windows": "Sat 9-11 net",
            "availability_net_gross": "net",
            "answer_visibility": "hints_and_answers",
        }
        resumed = intake.parse_intake_reply(form, "exam date 2026-06-20 09:00 UTC", settled, caps)
        self.assertEqual(resumed["answers"]["exam_date"], "2026-06-20 09:00 UTC")
        self.assertEqual(resumed["answers"]["strategy"], "B")
        self.assertEqual(resumed["answers"]["answer_visibility"], "hints_and_answers")
        self.assertIn("strategy", resumed["reused_keys"])
        self.assertIn("exam_date", resumed["explicit_keys"])
        self.assertEqual(resumed["conflicts"], [])

        # "accept defaults except ..." syntax
        excepted = intake.parse_intake_reply(
            form,
            "accept defaults except strategy B, execution B, windows Sat 9-12 net",
            profile,
            caps,
        )
        self.assertEqual(excepted["answers"]["strategy"], "B")
        self.assertEqual(excepted["answers"]["execution"], "interactive")
        self.assertEqual(excepted["answers"]["phone_layout"], "detailed")


class TestNoExamAndClarifications(unittest.TestCase):
    def test_no_exam_suppresses_readers_keeps_solver_and_records_promised_upload(self) -> None:
        # Scenario B10 intake + A13 promised upload
        caps = make_base_capabilities(concurrency_cap=3)
        inv = make_course_only_inventory()
        profile = {"subject": "Algorithms"}
        form = intake.build_intake_form("advanced", profile, inv, caps)
        keys = [q["key"] for q in form["questions"]]

        self.assertNotIn("role_exam_reader", keys)
        self.assertNotIn("role_difficult_scan", keys)
        self.assertNotIn("instructor_continuity", keys)
        self.assertNotIn("seen_exposure", keys)
        self.assertIn("role_solution_specialist", keys)
        self.assertIn("max_workers", keys)
        self.assertIn("retry_limit", keys)

        # Even if an exam inventory existed earlier, "no previous exams" ignores stale reader choices
        exam_inv = make_exam_inventory(needs_visual=True)
        exam_form = intake.build_intake_form("advanced", profile, exam_inv, caps)
        parsed = intake.parse_intake_reply(
            exam_form,
            "1 B, exam_reader M1 low, no previous exams, will upload past papers later, "
            "solution depth max, workers 1, retries 0, strategy A, execution A, windows Sat 9-11 net, rest defaults",
            profile,
            caps,
        )
        self.assertIs(parsed["has_exams"], False)
        self.assertTrue(parsed["promised_future_exams"])
        self.assertTrue(parsed["promised_future_uploads"])
        self.assertNotIn("exam_reader", parsed["role_selections"])
        self.assertNotIn("difficult_scan", parsed["role_selections"])
        self.assertIn("solution_specialist", parsed["role_selections"])
        self.assertIn("exam_reader", parsed["ignored_stale_roles"])
        self.assertEqual(parsed["answers"]["solution_depth"], "max")
        self.assertEqual(parsed["answers"]["max_workers"], 1)
        self.assertEqual(parsed["answers"]["retry_limit"], 0)

        # Text-only exam suppresses difficult_scan while keeping exam_reader
        text_exam_inv = make_exam_inventory(needs_visual=False)
        text_exam_form = intake.build_intake_form("advanced", profile, text_exam_inv, caps)
        tkeys = [q["key"] for q in text_exam_form["questions"]]
        self.assertIn("role_exam_reader", tkeys)
        self.assertNotIn("role_difficult_scan", tkeys)

    def test_ambiguous_filenames_and_destination_conflict_prompt_before_writes(self) -> None:
        # Scenario A13
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            unrelated_plan = root / "STUDY_PLAN.md"
            unrelated_plan.write_text("# Other Subject\n", encoding="utf-8", newline="\n")
            conflicts = subject_state.detect_destination_conflict(root, expected_subject_name="Physics")
            self.assertTrue(conflicts)

            inv = make_course_only_inventory()
            inv["files"]["scan_001.jpg"] = {
                "source_id": "S010",
                "locator": "scan_001.jpg",
                "file_type": "image",
                "role": "ambiguous",
                "role_ambiguous": True,
                "role_reason": "no role indicator in filename",
                "spans": [{"kind": "page", "start": 1, "end": 1}],
            }
            caps = make_base_capabilities()
            form = intake.build_intake_form("quick", {"subject": "Physics"}, inv, caps, conflicts=conflicts)
            keys = [q["key"] for q in form["questions"]]
            self.assertIn("destination_conflict", keys)
            self.assertIn("source_role:S010", keys)
            # Required clarifications cannot be skipped by "rest defaults"
            parsed = intake.parse_intake_reply(form, "rest defaults", {"subject": "Physics"}, caps)
            unresolved_keys = {item["key"] for item in parsed["unresolved_required"]}
            self.assertIn("destination_conflict", unresolved_keys)
            self.assertIn("source_role:S010", unresolved_keys)
            # Unrelated plan remains untouched
            self.assertEqual(unrelated_plan.read_text(encoding="utf-8"), "# Other Subject\n")


class TestModelValidationAndConsent(unittest.TestCase):
    def test_manual_distinct_roles_and_independent_settings(self) -> None:
        # Scenarios A02 & A08
        caps = make_base_capabilities()
        inv = make_exam_inventory(needs_visual=True)
        form = intake.build_intake_form("advanced", {"subject": "Math"}, inv, caps)
        role_keys = [
            "role_exam_reader",
            "role_difficult_scan",
            "role_solution_specialist",
            "role_reviewer",
            "role_final_checker",
        ]
        role_numbers = [form["key_to_number"][k] for k in role_keys]
        self.assertEqual(len(set(role_numbers)), 5)

        selections = {
            "preset": "manual",
            "roles": {
                "exam_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "difficult_scan": {"provider": "alpha", "model_id": "alpha-core", "effort": "high"},
                "solution_specialist": {"provider": "alpha", "model_id": "alpha-deep", "effort": "high"},
                "reviewer": {"provider": "beta", "model_id": "beta-review", "effort": "medium"},
                "final_checker": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
            },
            "strategy": "A",
            "execution": "autonomous",
            "solution_depth": "max",
            "answer_visibility": "none",
            "diagnostic": "self_scored",
        }
        res = intake.validate_model_and_consent(selections, caps, {"beta": "granted"})
        self.assertTrue(res["ok"], res["blockers"])
        self.assertEqual(res["effective_settings"]["strategy"], "A")
        self.assertEqual(res["effective_settings"]["execution"], "autonomous")
        self.assertEqual(res["effective_settings"]["solution_depth"], "max")
        self.assertEqual(res["effective_settings"]["answer_visibility"], "none")
        self.assertEqual(res["effective_settings"]["diagnostic"], "self_scored")

        # Cross all strategy x execution x depth x visibility combinations
        for strat in ("A", "B"):
            for exec_mode in ("autonomous", "interactive"):
                for depth in ("economy", "balanced", "max"):
                    for vis in ("none", "hints", "hints_and_answers", "full"):
                        sel = dict(selections, strategy=strat, execution=exec_mode, solution_depth=depth, answer_visibility=vis)
                        out = intake.validate_model_and_consent(sel, caps, {"beta": "granted"})
                        self.assertTrue(out["ok"])
                        eff = out["effective_settings"]
                        self.assertEqual((eff["strategy"], eff["execution"], eff["solution_depth"], eff["answer_visibility"]), (strat, exec_mode, depth, vis))

        # Manual with missing active role is blocked
        incomplete = {
            "preset": "manual",
            "roles": {
                "exam_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
            },
        }
        inc_res = intake.validate_model_and_consent(incomplete, caps, {})
        self.assertFalse(inc_res["ok"])
        self.assertTrue(any(b["code"] == "missing_manual_role" for b in inc_res["blockers"]))

    def test_validate_model_and_consent_accepts_parse_intake_reply_model_setup(self) -> None:
        caps = make_base_capabilities()
        inv = make_exam_inventory(needs_visual=True)
        form = intake.build_intake_form("quick", {"subject": "Math"}, inv, caps)

        # Feeding parse_intake_reply output directly for Manual must enforce missing_manual_role
        parsed_manual = intake.parse_intake_reply(
            form,
            "1 D, 2 Mon 9-11 net, 3 none, 4 A, 5 A, 6 A, 7 A",
            {"subject": "Math"},
            caps,
        )
        self.assertEqual(parsed_manual["answers"]["model_setup"], "manual")
        manual_res = intake.validate_model_and_consent(
            parsed_manual["answers"],
            caps,
            parsed_manual["grants"],
            consent=parsed_manual["consent"],
            has_exams=parsed_manual["has_exams"],
        )
        self.assertFalse(manual_res["ok"])
        self.assertEqual(manual_res["effective_settings"]["preset"], "manual")
        missing_roles = {b["role"] for b in manual_res["blockers"] if b["code"] == "missing_manual_role"}
        self.assertEqual(missing_roles, set(intake.ROLES))

        # Feeding parse_intake_reply output for Maximum quality (and raw "maximum_quality") normalizes to "max_quality"
        parsed_max = intake.parse_intake_reply(
            form,
            "1 C, 2 Mon 9-11 net, 3 none, 4 A, 5 A, 6 A, 7 A",
            {"subject": "Math"},
            caps,
        )
        max_payload = dict(parsed_max["answers"], roles=parsed_max["role_selections"])
        max_res = intake.validate_model_and_consent(
            max_payload,
            caps,
            parsed_max["grants"],
            consent=parsed_max["consent"],
            has_exams=parsed_max["has_exams"],
        )
        self.assertEqual(max_res["effective_settings"]["preset"], "max_quality")

        raw_max_res = intake.validate_model_and_consent(
            {
                "model_setup": "maximum_quality",
                "roles": {
                    "solution_specialist": {"provider": "alpha", "model_id": "alpha-deep", "effort": "high"},
                    "reviewer": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                    "final_checker": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                },
            },
            caps,
            {},
            has_exams=False,
        )
        self.assertTrue(raw_max_res["ok"], raw_max_res["blockers"])
        self.assertEqual(raw_max_res["effective_settings"]["preset"], "max_quality")

    def test_unsupported_effort_unavailable_provider_and_inheritance_modes(self) -> None:
        # Scenarios A04 & A11
        caps = make_base_capabilities()
        sel_bad = {
            "preset": "manual",
            "roles": {
                "exam_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "high"},
                "difficult_scan": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "solution_specialist": {"provider": "gamma", "model_id": "gamma-x", "effort": "medium"},
                "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
                "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
            },
        }
        res = intake.validate_model_and_consent(sel_bad, caps, {})
        self.assertFalse(res["ok"])
        codes = {b["code"] for b in res["blockers"]}
        self.assertIn("unsupported_effort", codes)
        self.assertIn("unavailable_model", codes)
        self.assertIn("missing_vision_support", codes)
        effort_blocker = next(b for b in res["blockers"] if b["code"] == "unsupported_effort")
        self.assertIn("low", effort_blocker["alternatives"])
        self.assertIn("medium", effort_blocker["alternatives"])

        # guaranteed_effort_unreported -> valid with observed_effort=None
        caps_hidden = make_base_capabilities(
            session_inheritance="guaranteed_effort_unreported",
            main_agent={
                "provider": "alpha",
                "model_id": "alpha-core",
                "display_name": "Alpha Core",
                "effort": None,
                "observed_effort": None,
            },
        )
        ok_sel = {
            "preset": "balanced",
            "roles": {
                "solution_specialist": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
                "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
            },
        }
        hidden_res = intake.validate_model_and_consent(ok_sel, caps_hidden, {}, has_exams=False)
        self.assertTrue(hidden_res["ok"], hidden_res["blockers"])
        planner_row = next(r for r in hidden_res["read_only_roles"] if r["role"] == "fresh_planner")
        self.assertEqual(planner_row["status_label"], "inherited, effort unreported")
        self.assertIsNone(planner_row["observed_effort"])

        # unavailable inheritance -> discloses limitation and offers manual workflow
        caps_unavail = make_base_capabilities(session_inheritance="unavailable")
        unavail_res = intake.validate_model_and_consent(ok_sel, caps_unavail, {}, has_exams=False)
        self.assertFalse(unavail_res["ok"])
        self.assertTrue(unavail_res["offer_manual_workflow"])
        self.assertTrue(any(b["code"] == "session_inheritance_unavailable" for b in unavail_res["blockers"]))

    def test_cross_provider_consent_cross_role_fallback_and_disappearing_model(self) -> None:
        # Scenarios A05 & A10
        host = SimulatedHost(make_base_capabilities())
        caps = host.discover_capabilities()

        base_roles = {
            "solution_specialist": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
            "reviewer": {"provider": "beta", "model_id": "beta-review", "effort": "medium"},
            "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
        }

        # Default denial + cross-provider -> blocked + 1 targeted clarification
        def_res = intake.validate_model_and_consent(
            {"preset": "balanced", "roles": base_roles},
            caps,
            {"beta": "default_denied"},
            has_exams=False,
        )
        self.assertFalse(def_res["ok"])
        self.assertTrue(any(b["code"] == "missing_sharing_grant" for b in def_res["blockers"]))
        self.assertEqual(len(def_res["clarifications"]), 1)
        self.assertEqual(def_res["clarifications"][0]["provider"], "beta")

        # Explicit denial stands -> blocked, NO permission re-ask clarification
        den_res = intake.validate_model_and_consent(
            {"preset": "balanced", "roles": base_roles},
            caps,
            {"beta": "denied"},
            has_exams=False,
        )
        self.assertFalse(den_res["ok"])
        exp_b = next(b for b in den_res["blockers"] if b["code"] == "explicit_sharing_denial")
        self.assertTrue(exp_b["standing_denial"])
        self.assertEqual(den_res["clarifications"], [])

        # Cross-role fallback rejected
        cross_fb = {
            "preset": "balanced",
            "roles": {
                **base_roles,
                "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
            },
            "fallbacks": {
                "reviewer": [
                    {"provider": "alpha", "model_id": "alpha-lite", "effort": "low", "from_role": "exam_reader"},
                ]
            },
        }
        fb_res = intake.validate_model_and_consent(cross_fb, caps, {}, has_exams=False)
        self.assertFalse(fb_res["ok"])
        self.assertTrue(any(b["code"] == "cross_role_fallback" for b in fb_res["blockers"]))

        # Declined new spending and destructive action without explicit consent are blocked
        consent_res = intake.validate_model_and_consent(
            {
                "preset": "balanced",
                "roles": {
                    "solution_specialist": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                    "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
                    "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
                },
                "new_spending_required": True,
                "destructive_action_requested": True,
            },
            caps,
            {},
            consent={"new_spending": False, "destructive_actions": False, "diagnostic": False},
            has_exams=False,
        )
        self.assertFalse(consent_res["ok"])
        ccodes = {b["code"] for b in consent_res["blockers"]}
        self.assertIn("missing_spending_consent", ccodes)
        self.assertIn("missing_destructive_consent", ccodes)

        # Disappearing model mid-run: picks only approved compatible role-scoped fallback, else pauses role
        host.set_model_available("beta", "beta-review", False)
        caps_after = host.discover_capabilities()
        pick = intake.select_compatible_fallback(
            "reviewer",
            "beta",
            "beta-review",
            [
                {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
            ],
            caps_after,
            {},
        )
        self.assertEqual(pick["status"], "fallback_selected")
        self.assertEqual(pick["selected"]["model_id"], "alpha-deep")

        none_pick = intake.select_compatible_fallback(
            "reviewer",
            "beta",
            "beta-review",
            [
                {"provider": "beta", "model_id": "beta-review", "effort": "medium"},
                {"provider": "alpha", "model_id": "alpha-lite", "effort": "low", "from_role": "exam_reader"},
            ],
            caps_after,
            {"beta": "denied"},
        )
        self.assertEqual(none_pick["status"], "paused_role")
        self.assertIn("recovery", none_pick)


class TestApprovalGatesAndDiagnostic(unittest.TestCase):
    def test_interactive_gates_persist_and_reject_invalidates_only_downstream(self) -> None:
        # Scenario A06
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            intake.init_approval_gates(root, execution="interactive", diagnostic="none", revision=1)
            status = intake.get_gate_status(root)
            self.assertEqual(status["current_gate"], "intake")
            self.assertEqual(status["approvals"]["intake"]["status"], "pending")
            self.assertEqual(status["approvals"]["course_map"]["status"], "not_started")

            for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
                intake.approve_gate(root, stage, revision=1)
            self.assertEqual(intake.get_gate_status(root)["current_gate"], "adjudicated_plan")
            intake.assert_gate_approved(root, "draft", revision=1)
            with self.assertRaises(intake.GateBlockedError):
                intake.assert_gate_approved(root, "draft", revision=2)
            with self.assertRaises(intake.GateBlockedError):
                intake.assert_gate_approved(root, "checklists", revision=1)

            # Reject draft -> upstream stays approved, draft rejected, downstream invalidated
            intake.reject_gate(root, "draft", revision=1, note="priority mismatch")
            after = intake.get_gate_status(root)
            self.assertEqual(after["current_gate"], "draft")
            for upstream in ("intake", "course_map", "evidence_synthesis"):
                self.assertEqual(after["approvals"][upstream]["status"], "approved")
            self.assertEqual(after["approvals"]["draft"]["status"], "rejected")
            self.assertEqual(after["approvals"]["adjudicated_plan"]["status"], "invalidated")
            self.assertEqual(after["approvals"]["checklists"]["status"], "invalidated")

            # Non-parent writer cannot mutate gates
            with self.assertRaises(subject_state.WriterOwnershipError):
                intake.approve_gate(root, "draft", revision=2, owner_role="worker")

    def test_autonomous_skips_routine_approvals_except_live_diagnostic(self) -> None:
        # Scenarios A06 (autonomous) & A12
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            intake.init_approval_gates(root, execution="autonomous", diagnostic="none", revision=1)
            for stage in intake.APPROVAL_STAGES:
                intake.assert_gate_approved(root, stage, revision=1)

            # Opted-in live diagnostic pauses ONLY after course_map before evidence_synthesis
            intake.init_approval_gates(
                root, execution="autonomous", diagnostic="live", has_curriculum=True, revision=1
            )
            intake.assert_gate_approved(root, "intake", revision=1)
            intake.assert_gate_approved(root, "course_map", revision=1)
            with self.assertRaises(intake.GateBlockedError):
                intake.assert_gate_approved(root, "evidence_synthesis", revision=1)
            intake.complete_live_diagnostic(root, summary="2/3 concepts verified")
            for stage in intake.APPROVAL_STAGES:
                intake.assert_gate_approved(root, stage, revision=1)

            # No usable curriculum -> diagnostic unavailable, run continues without pause
            intake.init_approval_gates(
                root, execution="autonomous", diagnostic="live", has_curriculum=False, revision=1
            )
            self.assertEqual(intake.get_gate_status(root)["diagnostic_status"], "unavailable")
            for stage in intake.APPROVAL_STAGES:
                intake.assert_gate_approved(root, stage, revision=1)

            # Self-scored diagnostic never pauses autonomous run
            intake.init_approval_gates(
                root, execution="autonomous", diagnostic="self_scored", has_curriculum=True, revision=1
            )
            self.assertEqual(intake.get_gate_status(root)["diagnostic_status"], "self_scored_embedded")
            for stage in intake.APPROVAL_STAGES:
                intake.assert_gate_approved(root, stage, revision=1)


class TestIntakeCLI(unittest.TestCase):
    def test_cli_build_expand_reply_and_gates(self) -> None:
        script = str(REPO_ROOT / "scripts" / "intake.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            caps_path = root / "caps.json"
            prof_path = root / "profile.json"
            caps_path.write_text(json.dumps(make_base_capabilities()), encoding="utf-8", newline="\n")
            prof_path.write_text(json.dumps({"subject": "Analysis"}), encoding="utf-8", newline="\n")

            res1 = subprocess.run(
                [sys.executable, script, "--root", str(root), "--mode", "quick",
                 "--capabilities", str(caps_path), "--profile", str(prof_path), "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res1.returncode, 0, res1.stderr)
            quick = json.loads(res1.stdout)
            self.assertEqual(quick["mode"], "quick")
            self.assertEqual(len(quick["questions"]), 7)
            self.assertTrue((root / ".exam-prep" / "intake-map.json").is_file())

            res2 = subprocess.run(
                [sys.executable, script, "--root", str(root), "--mode", "advanced", "--expand",
                 "--capabilities", str(caps_path), "--profile", str(prof_path), "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            expanded = json.loads(res2.stdout)
            self.assertEqual([q["key"] for q in expanded["questions"][:7]], [q["key"] for q in quick["questions"]])

            res3 = subprocess.run(
                [sys.executable, script, "--root", str(root), "--reply",
                 "1 B, 2 Mon 9-11 net, 3 none, 5 A, 6 B, 7 A, rest defaults", "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res3.returncode, 0, res3.stderr)
            parsed = json.loads(res3.stdout)
            self.assertEqual(parsed["answers"]["current_level"], "unknown")
            self.assertEqual(parsed["answers"]["execution"], "interactive")

            # Gate init and approve via CLI
            res4 = subprocess.run(
                [sys.executable, script, "--root", str(root), "--init-gates", "interactive",
                 "--gate-revision", "1", "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res4.returncode, 0, res4.stderr)
            res5 = subprocess.run(
                [sys.executable, script, "--root", str(root), "--approve-gate", "intake",
                 "--gate-revision", "1", "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res5.returncode, 0, res5.stderr)
            self.assertEqual(json.loads(res5.stdout)["current_gate"], "course_map")

            # Running inside .exam-prep without --root fails safely
            res_unsafe = subprocess.run(
                [sys.executable, script, "--gate-status", "--json"],
                cwd=str(root / ".exam-prep"),
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res_unsafe.returncode, 2)

            # Zero-slot host blocks delegation and offers manual workflow
            zero_res = intake.validate_model_and_consent(
                {"preset": "balanced", "roles": {}},
                make_base_capabilities(concurrency_cap=0),
                {},
                has_exams=False,
            )
            self.assertFalse(zero_res["ok"])
            self.assertTrue(zero_res["offer_manual_workflow"])

            # No hardcoded vendor names in scripts/intake.py
            src = (REPO_ROOT / "scripts" / "intake.py").read_text(encoding="utf-8").lower()
            for vendor in ("openai", "anthropic", "gemini", "claude", "chatgpt", "sonnet", "opus"):
                self.assertNotIn(vendor, src)


if __name__ == "__main__":
    unittest.main()
