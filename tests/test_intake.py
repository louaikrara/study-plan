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
    def test_single_form_infers_module_lists_names_efforts_and_suggests_roles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "POO"
            root.mkdir()
            inv = make_exam_inventory(needs_visual=True)
            caps = make_base_capabilities()

            form = intake.build_intake_form(
                profile={},
                inventory=inv,
                capabilities=caps,
                root=root,
                persist=True,
            )
            self.assertEqual(form["inferred_module_name"], "POO")
            self.assertEqual(form["module_name_source"], "folder")
            self.assertNotIn("mode", form)
            self.assertNotIn("presets", form)
            self.assertNotIn("model_setup", form["key_to_number"])

            # Sequential numbering with zero duplicates
            keys = [q["key"] for q in form["questions"]]
            numbers = [q["number"] for q in form["questions"]]
            self.assertEqual(numbers, list(range(1, len(numbers) + 1)))
            self.assertEqual(len(keys), len(set(keys)))

            # All 6 applicable worker roles appear in the compact table with independent supported suggestions (no codes)
            expected_roles = (
                "course_reader",
                "td_tp_reader",
                "exam_reader",
                "difficult_scan",
                "reviewer",
                "final_checker",
            )
            self.assertEqual(tuple(form["applicable_roles"]), expected_roles)
            self.assertIn("role_assignments", keys)
            table_roles = {row["role"] for row in form["role_assignment_table"]}
            for role in expected_roles:
                self.assertNotIn(f"role_{role}", keys)
                self.assertIn(role, table_roles)
                sugg = form["suggested_roles"][role]
                self.assertIsNotNone(sugg)
                self.assertNotIn("code", sugg)
                self.assertIn(sugg["display_name"], {"Alpha Lite", "Alpha Core", "Alpha Deep", "Beta Review"})
            # difficult_scan must receive a vision-capable model
            scan_sugg = form["suggested_roles"]["difficult_scan"]
            self.assertNotEqual(scan_sugg["model_id"], "alpha-lite")

            # No model codes in catalog
            for entry in form["model_catalog"]:
                self.assertNotIn("code", entry)

            # Retired questions and roles must never appear (nor any prior-knowledge question)
            retired = {
                "strategy",
                "model_setup",
                "role_solution_specialist",
                "availability_windows",
                "availability_net_gross",
                "exam_date",
                "exam_duration",
                "runtime_limit",
                "diagnostic",
                "solution_depth",
                "answer_visibility",
                "pattern_report",
                "phone_layout",
                "render_retention",
                "target_mark",
                "exam_difficulty",
                "current_level",
                "topic_mastery",
                "mastered_topics",
                "prior_knowledge",
                "seen_exposure",
                "materials_allowed",
            }
            self.assertEqual(set(keys) & retired, set())

            # Required guidance/preference keys exist
            for req_key in (
                "module_name",
                "execution",
                "output_language",
                "professor_messages",
                "scope_topics",
                "exclusions",
                "exam_format",
                "spending_limit",
            ):
                self.assertIn(req_key, keys)

            # Read-only main agent & fresh planner rows shown separately
            ro = {r["role"]: r for r in form["read_only_roles"]}
            self.assertTrue(ro["main_agent"]["read_only"])
            self.assertTrue(ro["fresh_planner"]["read_only"])
            self.assertEqual(ro["fresh_planner"]["status_label"], "inherited")
            self.assertEqual(ro["fresh_planner"]["display_name"], "Alpha Core")

            rendered = intake.render_intake_form(form)
            self.assertIn("Main orchestrator", rendered)
            self.assertIn("Fresh planner", rendered)
            self.assertIn("| Role | Target effort | Suggested model | Provider |", rendered)
            self.assertIn("| Model | Supported efforts |", rendered)
            self.assertIn("| Alpha Lite | low, medium |", rendered)
            self.assertIn("| Beta Review | medium, high |", rendered)
            self.assertNotIn("M1", rendered)
            self.assertNotIn("Economy", rendered)
            self.assertNotIn("Balanced", rendered)
            self.assertNotIn("Maximum quality", rendered)
            self.assertNotIn("Quick", rendered)
            self.assertNotIn("Advanced", rendered)
            self.assertNotIn("solution specialist", rendered.lower())
            self.assertNotIn("Study strategy?", rendered)
            self.assertNotIn("80/20", rendered)
            self.assertNotIn("Excellence", rendered)
            self.assertIn("Arabic", rendered)
            self.assertIn("English", rendered)
            self.assertIn("French", rendered)
            self.assertIn("A Arabic · B English · C French", rendered)
            self.assertNotIn("Custom", rendered)

            # Persisted intake map
            saved = intake.load_intake_map(root)
            self.assertIsNotNone(saved)
            self.assertEqual(saved["inferred_module_name"], "POO")
            self.assertNotIn("strategy", saved["key_to_number"])

    def test_conditional_roles_conflicts_unavailable_models_and_resume(self) -> None:
        caps = make_base_capabilities()
        caps["providers"].append({
            "provider": "alpha",
            "model_id": "alpha-retired",
            "display_name": "Alpha Retired",
            "supported_efforts": ["low"],
            "vision": False,
            "cost_tier": "low",
            "available": False,
        })

        # Course + TD/TP without exams omits exam_reader, difficult_scan, instructor_continuity
        course_only = make_course_only_inventory()
        form_no_exam = intake.build_intake_form({}, course_only, caps)
        self.assertEqual(
            form_no_exam["applicable_roles"],
            ["course_reader", "td_tp_reader", "reviewer", "final_checker"],
        )
        ne_keys = {q["key"] for q in form_no_exam["questions"]}
        self.assertNotIn("role_exam_reader", ne_keys)
        self.assertNotIn("role_difficult_scan", ne_keys)
        self.assertNotIn("instructor_continuity", ne_keys)
        # Unavailable model omitted from available-models table
        rendered_ne = intake.render_intake_form(form_no_exam)
        self.assertNotIn("Alpha Retired", rendered_ne)

        # Course + text-only exam (no TD/TP) omits td_tp_reader and difficult_scan
        text_exam_only = {
            "files": {
                "course_ch1.pdf": {
                    "source_id": "S001", "locator": "course_ch1.pdf", "file_type": "pdf", "role": "course",
                },
                "exam_2025.pdf": {
                    "source_id": "S002", "locator": "exam_2025.pdf", "file_type": "pdf", "role": "exam",
                    "needs_visual_escalation": False,
                },
            }
        }
        form_text_exam = intake.build_intake_form({}, text_exam_only, caps)
        self.assertEqual(
            form_text_exam["applicable_roles"],
            ["course_reader", "exam_reader", "reviewer", "final_checker"],
        )
        self.assertNotIn("role_td_tp_reader", form_text_exam["key_to_number"])
        self.assertNotIn("role_difficult_scan", form_text_exam["key_to_number"])

        # Name conflict + destination conflict + ambiguous source appear in the same numbered form
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "POO"
            root.mkdir()
            (root / "STUDY_PLAN.md").write_text("# Other\n", encoding="utf-8", newline="\n")
            conflicts = subject_state.detect_destination_conflict(root, expected_subject_name="POO")
            ambig_inv = make_course_only_inventory()
            ambig_inv["files"]["scan_001.jpg"] = {
                "source_id": "S010",
                "locator": "scan_001.jpg",
                "file_type": "image",
                "role": "ambiguous",
                "role_ambiguous": True,
            }
            conflict_form = intake.build_intake_form(
                {"subject": "POO"},
                ambig_inv,
                caps,
                conflicts=conflicts,
                root=root,
                saved_state={"subject_name": "Physics"},
            )
            ckeys = [q["key"] for q in conflict_form["questions"]]
            self.assertIn("destination_conflict", ckeys)
            self.assertIn("module_name", ckeys)
            self.assertIn("source_role:S010", ckeys)
            mod_q = next(q for q in conflict_form["questions"] if q["key"] == "module_name")
            self.assertTrue(mod_q["required"])
            self.assertIsNone(mod_q["default"])
            self.assertEqual([o["value"] for o in mod_q["options"]], ["POO", "Physics"])

            # Unrelated file untouched
            self.assertEqual((root / "STUDY_PLAN.md").read_text(encoding="utf-8"), "# Other\n")

        # Resume ignores retired saved strategy and asks ONLY unresolved blockers
        settled_profile = {
            "module_name": "POO",
            "strategy": "legacy_excellence",
            "execution": "autonomous",
            "output_language": "arabic",
            "professor_messages": "Focus on polymorphism",
            "scope_topics": "Chapters 1-5",
            "exclusions": "Threads",
            "exam_format": "written",
            "max_workers": 4,
            "retry_limit": 2,
            "final_check_policy": "automatic",
            "fallbacks": {},
            "spending_limit": "existing_only",
            "grants": {"beta": "granted"},
            "role_selections": {
                "course_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "td_tp_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "reviewer": {"provider": "beta", "model_id": "beta-review", "effort": "medium"},
                "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
            },
        }
        resumed_clean = intake.build_intake_form(settled_profile, course_only, caps)
        self.assertEqual(resumed_clean["questions"], [])
        self.assertFalse(resumed_clean["follow_up_required"])
        self.assertNotIn("strategy", resumed_clean["key_to_number"])
        self.assertNotIn("strategy", resumed_clean["reused_keys"])
        self.assertIn("role_course_reader", {s["key"] for s in resumed_clean["suppressed_keys"]})

        # Adding a past exam on resume asks ONLY role_assignments (for exam_reader) plus instructor_continuity
        resumed_exam = intake.build_intake_form(
            settled_profile, make_exam_inventory(needs_visual=False), caps
        )
        rkeys = [q["key"] for q in resumed_exam["questions"]]
        self.assertEqual(rkeys, ["role_assignments", "instructor_continuity"])
        role_q = next(q for q in resumed_exam["questions"] if q["key"] == "role_assignments")
        self.assertEqual(role_q["meta"]["pending_roles"], ["exam_reader"])
        self.assertTrue(resumed_exam["follow_up_required"])


class TestIntakeParsing(unittest.TestCase):
    def test_one_message_accept_suggestions_overrides_language_and_guidance(self) -> None:
        caps = make_base_capabilities()
        inv = make_exam_inventory(needs_visual=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "POO"
            root.mkdir()
            form = intake.build_intake_form({}, inv, caps, root=root)

            lang_q = next(q for q in form["questions"] if q["key"] == "output_language")
            self.assertEqual(
                [(opt["code"], opt["value"]) for opt in lang_q["options"]],
                [("A", "arabic"), ("B", "english"), ("C", "french")],
            )
            self.assertNotIn("mix", lang_q["prompt"].casefold())

            reply = (
                "accept suggestions, "
                "reviewer Beta Review high, "
                "td/tp reader Alpha Core medium, "
                "execution autonomous, "
                "language arabic, "
                "professor messages: Exam focuses on polymorphism and tracing output, "
                "scope: Chapters 1-5, "
                "exclusions: Multithreading, "
                "format: written, "
                "continuity: 2023-2025 same instructor"
            )
            parsed = intake.parse_intake_reply(form, reply, {}, caps)
            ans = parsed["answers"]
            roles = parsed["role_selections"]

            self.assertEqual(ans["module_name"], "POO")
            self.assertNotIn("strategy", ans)
            self.assertEqual(ans["execution"], "autonomous")
            self.assertEqual(ans["output_language"], "arabic")
            self.assertNotIn("language_mix_instructions", ans)
            self.assertEqual(ans["professor_messages"], "Exam focuses on polymorphism and tracing output")
            self.assertEqual(ans["scope_topics"], "Chapters 1-5")
            self.assertEqual(ans["exclusions"], "Multithreading")
            self.assertEqual(ans["exam_format"], "written")
            self.assertEqual(ans["instructor_continuity"], "2023-2025 same instructor")
            self.assertEqual(ans["spending_limit"], "existing_only")
            self.assertEqual(ans["final_check_policy"], "automatic")

            # Overridden roles use exact requested model + effort; other roles keep suggestions
            self.assertEqual(roles["reviewer"]["provider"], "beta")
            self.assertEqual(roles["reviewer"]["model_id"], "beta-review")
            self.assertEqual(roles["reviewer"]["effort"], "high")
            self.assertEqual(roles["td_tp_reader"]["model_id"], "alpha-core")
            self.assertEqual(roles["td_tp_reader"]["effort"], "medium")
            self.assertEqual(roles["course_reader"]["model_id"], form["suggested_roles"]["course_reader"]["model_id"])
            self.assertEqual(roles["exam_reader"]["model_id"], form["suggested_roles"]["exam_reader"]["model_id"])
            self.assertEqual(roles["difficult_scan"]["model_id"], form["suggested_roles"]["difficult_scan"]["model_id"])
            self.assertEqual(roles["final_checker"]["model_id"], form["suggested_roles"]["final_checker"]["model_id"])
            self.assertEqual(parsed["grants"].get("beta"), "default_denied")
            self.assertEqual(parsed["unresolved_required"], [])
            self.assertEqual(parsed["conflicts"], [])

            # Single-language shortcuts work cleanly
            for lang_reply, expected in (
                ("language Arabic", "arabic"),
                ("language English", "english"),
                ("language French", "french"),
            ):
                lp = intake.parse_intake_reply(
                    form,
                    f"accept suggestions, execution interactive, {lang_reply}",
                    {},
                    caps,
                )
                self.assertEqual(lp["answers"]["output_language"], expected)
                self.assertNotIn("strategy", lp["answers"])
                self.assertEqual(lp["answers"]["execution"], "interactive")

    def test_partial_reply_rejects_custom_mix_conflicts_and_resume(self) -> None:
        caps = make_base_capabilities()
        inv = make_course_only_inventory()
        profile = {"module_name": "Algorithms"}
        form = intake.build_intake_form(profile, inv, caps)

        # Missing required decisions + retired "custom" option keep output_language unresolved (never language_mix_instructions)
        for bad_lang in (
            "accept suggestions, language custom",
            "accept suggestions, language custom: Arabic prose with French terms",
        ):
            partial = intake.parse_intake_reply(form, bad_lang, profile, caps)
            unresolved = {item["key"] for item in partial["unresolved_required"]}
            self.assertEqual(unresolved, {"execution", "output_language"})
            self.assertEqual(set(partial["follow_ups_needed"]), {"execution", "output_language"})
            self.assertNotIn("language_mix_instructions", partial["answers"])

        # Conflicting values are surfaced instead of silently overwritten
        enum = form["key_to_number"]["execution"]
        conflict = intake.parse_intake_reply(form, f"{enum} A, {enum} B", profile, caps)
        self.assertEqual(len(conflict["conflicts"]), 1)
        self.assertEqual(conflict["conflicts"][0]["key"], "execution")

        # Model codes like M4 are NOT resolved as catalog entries
        code_reply = intake.parse_intake_reply(
            form,
            "accept suggestions, reviewer M4 medium, execution A, language English",
            profile,
            caps,
        )
        self.assertEqual(code_reply["role_selections"]["reviewer"]["model_id"], "M4")
        self.assertNotIn("provider", code_reply["role_selections"]["reviewer"])

        # Resume ignores retired saved strategy and reuses settled choices including role_selections
        settled = {
            "module_name": "Algorithms",
            "strategy": "B",
            "execution": "autonomous",
            "output_language": "french",
            "exclusions": "Graphs",
            "role_selections": {
                "course_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "td_tp_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "high"},
                "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
            },
        }
        resumed = intake.parse_intake_reply(form, "exclusions: Dynamic programming", settled, caps)
        self.assertEqual(resumed["answers"]["exclusions"], "Dynamic programming")
        self.assertNotIn("strategy", resumed["answers"])
        self.assertEqual(resumed["answers"]["output_language"], "french")
        self.assertEqual(resumed["role_selections"]["reviewer"]["effort"], "high")
        self.assertNotIn("strategy", resumed["reused_keys"])
        self.assertIn("exclusions", resumed["explicit_keys"])
        self.assertEqual(resumed["conflicts"], [])

    def test_opportunistic_mastered_topics_parsed_separately_from_exclusions_and_merged(self) -> None:
        caps = make_base_capabilities()
        inv = make_course_only_inventory()
        form = intake.build_intake_form({"module_name": "Trees"}, inv, caps)

        # Zero mandatory or optional prior-knowledge questions exist in the form
        self.assertFalse(any(
            term in q["prompt"].lower()
            for q in form["questions"]
            for term in ("prior knowledge", "prior-knowledge", "already know", "mastered")
        ))

        reply = (
            "accept suggestions, execution autonomous, language English, "
            "exclusions: Serialization, "
            "I already know basic tree terminology, "
            "mastered topics: Recursion, Classes and Encapsulation"
        )
        parsed = intake.parse_intake_reply(form, reply, {"module_name": "Trees"}, caps)
        self.assertEqual(parsed["conflicts"], [])
        self.assertEqual(parsed["answers"]["exclusions"], "Serialization")
        self.assertEqual(
            parsed["answers"]["mastered_topics"],
            ["basic tree terminology", "Recursion", "Classes and Encapsulation"],
        )

        validated = intake.validate_model_and_consent(
            {**parsed["answers"], "roles": parsed["role_selections"]},
            caps,
            parsed["grants"],
            consent=parsed["consent"],
            has_courses=form["has_courses"],
            has_td_tp=form["has_td_tp"],
            has_exams=bool(parsed["has_exams"]),
            needs_visual_escalation=form["needs_visual_escalation"],
            role_fallbacks=parsed["fallbacks"],
        )
        self.assertTrue(validated["ok"], validated["blockers"])
        self.assertEqual(validated["effective_settings"]["exclusions"], "Serialization")
        self.assertEqual(
            validated["effective_settings"]["mastered_topics"],
            ["basic tree terminology", "Recursion", "Classes and Encapsulation"],
        )

        # Subsequent update merges newly declared mastered topics without losing prior ones
        updated = intake.parse_intake_reply(
            form,
            "already mastered Linked Lists, Recursion",
            {"module_name": "Trees", "execution": "autonomous", "output_language": "english", "mastered_topics": ["basic tree terminology", "Recursion"]},
            caps,
        )
        self.assertEqual(updated["conflicts"], [])
        self.assertEqual(
            updated["answers"]["mastered_topics"],
            ["basic tree terminology", "Recursion", "Linked Lists"],
        )


class TestNoExamAndClarifications(unittest.TestCase):
    def test_no_exam_strips_stale_readers_keeps_course_td_tp_and_records_promised_upload(self) -> None:
        caps = make_base_capabilities(concurrency_cap=3)
        exam_inv = make_exam_inventory(needs_visual=True)
        form = intake.build_intake_form({"module_name": "Algorithms"}, exam_inv, caps)

        parsed = intake.parse_intake_reply(
            form,
            "accept suggestions, exam reader Alpha Lite low, no previous exams, "
            "will upload past papers later, workers 1, retries 0, execution A, language English",
            {"module_name": "Algorithms"},
            caps,
        )
        self.assertIs(parsed["has_exams"], False)
        self.assertTrue(parsed["promised_future_exams"])
        self.assertTrue(parsed["promised_future_uploads"])
        self.assertNotIn("exam_reader", parsed["role_selections"])
        self.assertNotIn("difficult_scan", parsed["role_selections"])
        self.assertIn("exam_reader", parsed["ignored_stale_roles"])
        self.assertIn("course_reader", parsed["role_selections"])
        self.assertIn("td_tp_reader", parsed["role_selections"])
        self.assertIn("reviewer", parsed["role_selections"])
        self.assertIn("final_checker", parsed["role_selections"])
        self.assertEqual(parsed["answers"]["max_workers"], 1)
        self.assertEqual(parsed["answers"]["retry_limit"], 0)

    def test_ambiguous_filenames_and_destination_conflict_cannot_be_defaulted_away(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Physics"
            root.mkdir()
            unrelated_plan = root / "STUDY_PLAN.md"
            unrelated_plan.write_text("# Other Subject\n", encoding="utf-8", newline="\n")
            conflicts = subject_state.detect_destination_conflict(root, expected_subject_name="Physics")

            inv = make_course_only_inventory()
            inv["files"]["scan_001.jpg"] = {
                "source_id": "S010",
                "locator": "scan_001.jpg",
                "file_type": "image",
                "role": "ambiguous",
                "role_ambiguous": True,
                "role_reason": "no role indicator in filename",
            }
            caps = make_base_capabilities()
            form = intake.build_intake_form({"module_name": "Physics"}, inv, caps, conflicts=conflicts, root=root)
            parsed = intake.parse_intake_reply(form, "accept defaults", {"module_name": "Physics"}, caps)
            unresolved_keys = {item["key"] for item in parsed["unresolved_required"]}
            self.assertIn("destination_conflict", unresolved_keys)
            self.assertIn("source_role:S010", unresolved_keys)
            self.assertEqual(unrelated_plan.read_text(encoding="utf-8"), "# Other Subject\n")


class TestModelValidationAndConsent(unittest.TestCase):
    def test_validates_applicable_roles_without_presets_and_blocks_missing_or_ambiguous(self) -> None:
        caps = make_base_capabilities()
        selections = {
            "module_name": "POO",
            "roles": {
                "course_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "td_tp_reader": {"provider": "alpha", "model_id": "alpha-core", "effort": "low"},
                "exam_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "medium"},
                "difficult_scan": {"provider": "alpha", "model_id": "alpha-core", "effort": "high"},
                "reviewer": {"provider": "beta", "model_id": "beta-review", "effort": "medium"},
                "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "high"},
            },
            "strategy": "A",
            "execution": "autonomous",
            "output_language": "arabic",
            "professor_messages": "Focus on polymorphism",
            "scope_topics": "Chapters 1-5",
            "exclusions": "Threads",
            "exam_format": "written",
        }
        res = intake.validate_model_and_consent(selections, caps, {"beta": "granted"})
        self.assertTrue(res["ok"], res["blockers"])
        eff = res["effective_settings"]
        self.assertNotIn("preset", eff)
        self.assertNotIn("solution_depth", eff)
        self.assertNotIn("answer_visibility", eff)
        self.assertNotIn("diagnostic", eff)
        self.assertNotIn("strategy", eff)
        self.assertNotIn("language_mix_instructions", eff)
        self.assertEqual(eff["module_name"], "POO")
        self.assertEqual(eff["execution"], "autonomous")
        self.assertEqual(eff["output_language"], "arabic")
        self.assertEqual(eff["professor_messages"], "Focus on polymorphism")
        self.assertEqual(eff["scope_topics"], "Chapters 1-5")
        self.assertEqual(eff["exclusions"], "Threads")
        self.assertEqual(eff["exam_format"], "written")
        self.assertNotIn("solution_specialist", res["resolved_roles"])

        # Missing active role is always blocked (no preset bypass)
        incomplete = {
            "roles": {
                "course_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
            },
        }
        inc_res = intake.validate_model_and_consent(incomplete, caps, {}, has_exams=True)
        self.assertFalse(inc_res["ok"])
        missing_roles = {b["role"] for b in inc_res["blockers"] if b["code"] == "missing_role"}
        self.assertEqual(
            missing_roles,
            {"td_tp_reader", "exam_reader", "difficult_scan", "reviewer", "final_checker"},
        )

        # Missing effort when model reports supported_efforts is blocked
        no_effort = dict(
            selections,
            roles={
                **selections["roles"],
                "course_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": None},
            },
        )
        ne_res = intake.validate_model_and_consent(no_effort, caps, {"beta": "granted"})
        self.assertFalse(ne_res["ok"])
        me_blocker = next(b for b in ne_res["blockers"] if b["code"] == "missing_effort")
        self.assertEqual(me_blocker["alternatives"], ["low", "medium"])

        # Model code M4 is rejected as unavailable_model
        code_sel = dict(
            selections,
            roles={
                **selections["roles"],
                "reviewer": {"model_id": "M4", "effort": "medium"},
            },
        )
        code_res = intake.validate_model_and_consent(code_sel, caps, {"beta": "granted"})
        self.assertFalse(code_res["ok"])
        self.assertTrue(any(b["code"] == "unavailable_model" and b["role"] == "reviewer" for b in code_res["blockers"]))

        # Ambiguous display name across providers is blocked instead of silently picking one
        dup_caps = make_base_capabilities()
        dup_caps["providers"].append({
            "provider": "beta",
            "model_id": "beta-core",
            "display_name": "Alpha Core",
            "supported_efforts": ["medium"],
            "vision": True,
            "cost_tier": "medium",
            "available": True,
        })
        ambig_res = intake.validate_model_and_consent(
            {
                "roles": {
                    "course_reader": {
                        "display_name": "Alpha Core",
                        "effort": "medium",
                        "ambiguous_matches": [
                            {"provider": "alpha", "model_id": "alpha-core"},
                            {"provider": "beta", "model_id": "beta-core"},
                        ],
                    },
                    "td_tp_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                    "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
                    "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
                },
            },
            dup_caps,
            {},
            has_exams=False,
        )
        self.assertFalse(ambig_res["ok"])
        self.assertTrue(any(b["code"] == "ambiguous_model_name" for b in ambig_res["blockers"]))

    def test_unsupported_effort_unavailable_provider_vision_and_inheritance_modes(self) -> None:
        caps = make_base_capabilities()
        sel_bad = {
            "roles": {
                "course_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "td_tp_reader": {"provider": "gamma", "model_id": "gamma-x", "effort": "medium"},
                "exam_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "high"},
                "difficult_scan": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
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
        self.assertEqual(effort_blocker["alternatives"], ["low", "medium"])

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
            "roles": {
                "course_reader": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                "td_tp_reader": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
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

        # zero delegation slots -> discloses limitation and offers manual workflow
        zero_res = intake.validate_model_and_consent(
            ok_sel, make_base_capabilities(concurrency_cap=0), {}, has_exams=False
        )
        self.assertFalse(zero_res["ok"])
        self.assertTrue(zero_res["offer_manual_workflow"])
        self.assertTrue(any(b["code"] == "no_delegation" for b in zero_res["blockers"]))

    def test_cross_provider_consent_cross_role_fallback_and_disappearing_model(self) -> None:
        host = SimulatedHost(make_base_capabilities())
        caps = host.discover_capabilities()

        base_roles = {
            "course_reader": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
            "td_tp_reader": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
            "reviewer": {"provider": "beta", "model_id": "beta-review", "effort": "medium"},
            "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
        }

        # Default denial + cross-provider -> blocked + 1 targeted clarification
        def_res = intake.validate_model_and_consent(
            {"roles": base_roles},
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
            {"roles": base_roles},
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
                "roles": {
                    **base_roles,
                    "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
                },
                "new_spending_required": True,
                "destructive_action_requested": True,
            },
            caps,
            {},
            consent={"new_spending": False, "destructive_actions": False},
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
            [{"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"}],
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


class TestApprovalGates(unittest.TestCase):
    def test_interactive_gates_persist_and_reject_invalidates_only_downstream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            intake.init_approval_gates(root, execution="interactive", revision=1)
            status = intake.get_gate_status(root)
            self.assertEqual(status["current_gate"], "intake")
            self.assertEqual(status["approvals"]["intake"]["status"], "pending")
            self.assertEqual(status["approvals"]["course_map"]["status"], "not_started")
            self.assertNotIn("diagnostic_mode", status)
            self.assertNotIn("diagnostic_status", status)

            for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
                intake.approve_gate(root, stage, revision=1)
            self.assertEqual(intake.get_gate_status(root)["current_gate"], "adjudicated_plan")
            intake.assert_gate_approved(root, "draft", revision=1)
            with self.assertRaises(intake.GateBlockedError):
                intake.assert_gate_approved(root, "draft", revision=2)
            with self.assertRaises(intake.GateBlockedError):
                intake.assert_gate_approved(root, "checklists", revision=1)

            intake.reject_gate(root, "draft", revision=1, note="priority mismatch")
            after = intake.get_gate_status(root)
            self.assertEqual(after["current_gate"], "draft")
            for upstream in ("intake", "course_map", "evidence_synthesis"):
                self.assertEqual(after["approvals"][upstream]["status"], "approved")
            self.assertEqual(after["approvals"]["draft"]["status"], "rejected")
            self.assertEqual(after["approvals"]["adjudicated_plan"]["status"], "invalidated")
            self.assertEqual(after["approvals"]["checklists"]["status"], "invalidated")

            with self.assertRaises(subject_state.WriterOwnershipError):
                intake.approve_gate(root, "draft", revision=2, owner_role="worker")

    def test_autonomous_skips_routine_approvals_without_diagnostic_pause(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            intake.init_approval_gates(root, execution="autonomous", revision=1)
            for stage in intake.APPROVAL_STAGES:
                intake.assert_gate_approved(root, stage, revision=1)
            self.assertFalse(hasattr(intake, "complete_live_diagnostic"))


class TestIntakeCLI(unittest.TestCase):
    def test_cli_build_reply_validate_gates_and_hygiene(self) -> None:
        script = str(REPO_ROOT / "scripts" / "intake.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Analysis"
            root.mkdir()
            caps_path = root / "caps.json"
            inv_path = root / "inv.json"
            caps_path.write_text(json.dumps(make_base_capabilities()), encoding="utf-8", newline="\n")
            inv_path.write_text(json.dumps(make_course_only_inventory()), encoding="utf-8", newline="\n")

            res1 = subprocess.run(
                [sys.executable, script, "--root", str(root),
                 "--capabilities", str(caps_path), "--inventory", str(inv_path), "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res1.returncode, 0, res1.stderr)
            form = json.loads(res1.stdout)
            self.assertEqual(form["inferred_module_name"], "Analysis")
            self.assertNotIn("mode", form)
            self.assertNotIn("presets", form)
            self.assertTrue((root / ".exam-prep" / "intake-map.json").is_file())

            # Removed CLI flags are rejected
            for retired_flag in ("--mode", "--expand", "--ambiguous-net-gross", "--diagnostic", "--no-curriculum"):
                bad = subprocess.run(
                    [sys.executable, script, "--root", str(root), retired_flag],
                    capture_output=True, text=True, encoding="utf-8",
                )
                self.assertNotEqual(bad.returncode, 0, f"{retired_flag} should be removed")

            res2 = subprocess.run(
                [sys.executable, script, "--root", str(root),
                 "--capabilities", str(caps_path), "--inventory", str(inv_path),
                 "--reply", "accept suggestions, execution interactive, language Arabic",
                 "--validate", "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            parsed = json.loads(res2.stdout)
            self.assertEqual(parsed["answers"]["output_language"], "arabic")
            self.assertEqual(parsed["answers"]["execution"], "interactive")
            self.assertTrue(parsed["validation"]["ok"], parsed["validation"]["blockers"])

            res3 = subprocess.run(
                [sys.executable, script, "--root", str(root), "--init-gates", "interactive",
                 "--gate-revision", "1", "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res3.returncode, 0, res3.stderr)
            res4 = subprocess.run(
                [sys.executable, script, "--root", str(root), "--approve-gate", "intake",
                 "--gate-revision", "1", "--json"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res4.returncode, 0, res4.stderr)
            self.assertEqual(json.loads(res4.stdout)["current_gate"], "course_map")

            res_unsafe = subprocess.run(
                [sys.executable, script, "--gate-status", "--json"],
                cwd=str(root / ".exam-prep"),
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(res_unsafe.returncode, 2)

            src = (REPO_ROOT / "scripts" / "intake.py").read_text(encoding="utf-8").lower()
            for vendor in ("openai", "anthropic", "gemini", "claude", "chatgpt", "sonnet", "opus"):
                self.assertNotIn(vendor, src)


class TestEffortMatchingAndCapabilityRanking(unittest.TestCase):
    def test_exact_effort_label_matching_ignores_list_order_and_case(self) -> None:
        caps = make_base_capabilities(
            main_agent={
                "provider": "alpha",
                "model_id": "alpha-main",
                "display_name": "Alpha Main",
                "effort": "Medium",
                "observed_effort": "Medium",
            },
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "alpha-unordered",
                    "display_name": "Alpha Unordered",
                    # Deliberately scrambled order and mixed casing
                    "supported_efforts": ["XHigh", "Low", "High", "Minimal", "Medium"],
                    "vision": True,
                    "reasoning_tier": "high",
                    "extraction_reliability": "high",
                    "context_window": 200000,
                    "cost_tier": "medium",
                    "available": True,
                }
            ],
        )
        form = intake.build_intake_form({}, make_exam_inventory(needs_visual=True), caps)
        sugg = form["suggested_roles"]
        self.assertEqual(sugg["course_reader"]["effort"], "Medium")
        self.assertEqual(sugg["td_tp_reader"]["effort"], "Medium")
        self.assertEqual(sugg["exam_reader"]["effort"], "High")
        self.assertEqual(sugg["difficult_scan"]["effort"], "High")
        self.assertEqual(sugg["reviewer"]["effort"], "High")
        self.assertEqual(sugg["final_checker"]["effort"], "Medium")
        self.assertEqual(form["disclosures"], [])

        # Validation accepts case-insensitive exact label and preserves catalog casing
        val = intake.validate_model_and_consent(
            {
                "roles": {
                    "course_reader": {"provider": "alpha", "model_id": "alpha-unordered", "effort": "medium"},
                    "td_tp_reader": {"provider": "alpha", "model_id": "alpha-unordered", "effort": "MEDIUM"},
                    "exam_reader": {"provider": "alpha", "model_id": "alpha-unordered", "effort": "high"},
                    "difficult_scan": {"provider": "alpha", "model_id": "alpha-unordered", "effort": "HIGH"},
                    "reviewer": {"provider": "alpha", "model_id": "alpha-unordered", "effort": "high"},
                    "final_checker": {"provider": "alpha", "model_id": "alpha-unordered", "effort": "Medium"},
                }
            },
            caps,
            {},
            has_exams=True,
            needs_visual_escalation=True,
        )
        self.assertTrue(val["ok"], val["blockers"])
        self.assertEqual(val["resolved_roles"]["course_reader"]["resolved"]["effort"], "Medium")
        self.assertEqual(val["resolved_roles"]["exam_reader"]["resolved"]["effort"], "High")

    def test_effort_ladder_fallbacks_and_empty_efforts_disclosure(self) -> None:
        # High omitted -> nearest higher tier (xhigh / max), NOT lower (medium)
        caps_high_gap = make_base_capabilities(
            main_agent={"provider": "alpha", "model_id": "m", "display_name": "M", "effort": "medium", "observed_effort": "medium"},
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "m-gap",
                    "display_name": "Gap Model",
                    "supported_efforts": ["minimal", "low", "xhigh"],
                    "vision": True,
                    "available": True,
                }
            ],
        )
        form_gap = intake.build_intake_form({}, make_exam_inventory(needs_visual=True), caps_high_gap)
        self.assertEqual(form_gap["suggested_roles"]["exam_reader"]["effort"], "xhigh")
        self.assertEqual(form_gap["suggested_roles"]["difficult_scan"]["effort"], "xhigh")
        self.assertEqual(form_gap["suggested_roles"]["reviewer"]["effort"], "xhigh")
        # Medium omitted with [minimal, low, xhigh] -> nearest tier is low (dist 1 vs xhigh dist 2)
        self.assertEqual(form_gap["suggested_roles"]["course_reader"]["effort"], "low")
        self.assertEqual(form_gap["suggested_roles"]["td_tp_reader"]["effort"], "low")
        self.assertEqual(form_gap["suggested_roles"]["final_checker"]["effort"], "low")
        self.assertTrue(any("xhigh" in d and "Gap Model" in d for d in form_gap["disclosures"]))
        self.assertTrue(any("low" in d and "Gap Model" in d for d in form_gap["disclosures"]))

        # High omitted with only lower tiers -> nearest lower (medium)
        caps_max_med = make_base_capabilities(
            main_agent={"provider": "alpha", "model_id": "m", "display_name": "M", "effort": "medium", "observed_effort": "medium"},
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "m-med",
                    "display_name": "Med Max",
                    "supported_efforts": ["minimal", "low", "medium"],
                    "vision": True,
                    "available": True,
                }
            ],
        )
        form_med = intake.build_intake_form({}, make_exam_inventory(needs_visual=True), caps_max_med)
        self.assertEqual(form_med["suggested_roles"]["exam_reader"]["effort"], "medium")
        self.assertEqual(form_med["suggested_roles"]["course_reader"]["effort"], "medium")

        # High present alongside max -> picks exact high; Medium equidistant between [low, high] -> tie-breaks to high
        caps_max_alias = make_base_capabilities(
            main_agent={"provider": "alpha", "model_id": "m", "display_name": "M", "effort": "medium", "observed_effort": "medium"},
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "m-max",
                    "display_name": "Max Model",
                    "supported_efforts": ["low", "high", "max"],
                    "vision": True,
                    "available": True,
                }
            ],
        )
        form_max = intake.build_intake_form({}, make_exam_inventory(needs_visual=True), caps_max_alias)
        self.assertEqual(form_max["suggested_roles"]["exam_reader"]["effort"], "high")
        self.assertEqual(form_max["suggested_roles"]["course_reader"]["effort"], "high")

        # High omitted with max -> picks nearest higher tier (max)
        caps_high_to_max = make_base_capabilities(
            main_agent={"provider": "alpha", "model_id": "m", "display_name": "M", "effort": "medium", "observed_effort": "medium"},
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "m-max-only",
                    "display_name": "Max Only",
                    "supported_efforts": ["low", "max"],
                    "vision": True,
                    "available": True,
                }
            ],
        )
        form_high_to_max = intake.build_intake_form({}, make_exam_inventory(needs_visual=True), caps_high_to_max)
        self.assertEqual(form_high_to_max["suggested_roles"]["exam_reader"]["effort"], "max")

        # Empty supported_efforts -> None (provider default) with explicit disclosure
        caps_empty = make_base_capabilities(
            main_agent={"provider": "alpha", "model_id": "m", "display_name": "M", "effort": "medium", "observed_effort": "medium"},
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "m-empty",
                    "display_name": "No Efforts",
                    "supported_efforts": [],
                    "vision": True,
                    "available": True,
                }
            ],
        )
        form_empty = intake.build_intake_form({}, make_exam_inventory(needs_visual=True), caps_empty)
        for role in form_empty["applicable_roles"]:
            self.assertIsNone(form_empty["suggested_roles"][role]["effort"])
        self.assertTrue(
            any("provider default" in d.lower() and "No Efforts" in d for d in form_empty["disclosures"])
        )
        rendered = intake.render_intake_form(form_empty)
        self.assertIn("provider default", rendered.lower())

    def test_capability_ranking_prioritizes_role_profiles_and_defaults_missing_fields(self) -> None:
        caps = make_base_capabilities(
            main_agent={
                "provider": "alpha",
                "model_id": "expensive-weak",
                "display_name": "Expensive Weak",
                "effort": "medium",
                "observed_effort": "medium",
            },
            providers=[
                {
                    # High cost but weak reasoning and extraction
                    "provider": "alpha",
                    "model_id": "expensive-weak",
                    "display_name": "Expensive Weak",
                    "supported_efforts": ["low", "medium", "high"],
                    "reasoning_tier": "low",
                    "vision": False,
                    "context_window": 32000,
                    "extraction_reliability": "low",
                    "cost_tier": "high",
                    "available": True,
                },
                {
                    # Low cost, high reasoning, no vision -> best for exam_reader and reviewer
                    "provider": "alpha",
                    "model_id": "cheap-reasoner",
                    "display_name": "Cheap Reasoner",
                    "supported_efforts": ["low", "medium", "high"],
                    "reasoning_tier": "high",
                    "vision": False,
                    "context_window": 128000,
                    "extraction_reliability": "medium",
                    "cost_tier": "low",
                    "available": True,
                },
                {
                    # Medium cost, high extraction + large context, vision -> best for course/td_tp/final_checker
                    "provider": "alpha",
                    "model_id": "doc-vision",
                    "display_name": "Doc Vision",
                    "supported_efforts": ["low", "medium", "high"],
                    "reasoning_tier": "medium",
                    "vision": True,
                    "context_window": 256000,
                    "extraction_reliability": "high",
                    "cost_tier": "medium",
                    "available": True,
                },
                {
                    # High cost, high reasoning, vision -> best for difficult_scan
                    "provider": "alpha",
                    "model_id": "vision-reasoner",
                    "display_name": "Vision Reasoner",
                    "supported_efforts": ["medium", "high"],
                    "reasoning_tier": "high",
                    "vision": True,
                    "context_window": 200000,
                    "extraction_reliability": "high",
                    "cost_tier": "high",
                    "available": True,
                },
                {
                    # Legacy host entry omitting newer capability fields
                    "provider": "alpha",
                    "model_id": "legacy-entry",
                    "display_name": "Legacy Entry",
                    "supported_efforts": ["low", "medium", "high"],
                    "cost_tier": "low",
                    "available": True,
                },
            ],
        )
        form = intake.build_intake_form({}, make_exam_inventory(needs_visual=True), caps)
        sugg = form["suggested_roles"]

        # Exam reader prioritizes reasoning strength + extraction over cost tier alone (beats expensive-weak & doc-vision)
        self.assertEqual(sugg["exam_reader"]["model_id"], "vision-reasoner")
        self.assertEqual(sugg["exam_reader"]["effort"], "high")
        # Independent reviewer prioritizes reasoning strength (high) and differs from exam_reader when tied
        self.assertEqual(sugg["reviewer"]["model_id"], "cheap-reasoner")
        self.assertEqual(sugg["reviewer"]["effort"], "high")
        # Difficult scan requires vision + prioritizes reasoning & extraction
        self.assertEqual(sugg["difficult_scan"]["model_id"], "vision-reasoner")
        self.assertEqual(sugg["difficult_scan"]["effort"], "high")
        # Course & TD/TP prioritize extraction reliability + context window + cost over weak/missing entries
        self.assertEqual(sugg["course_reader"]["model_id"], "doc-vision")
        self.assertEqual(sugg["course_reader"]["effort"], "medium")
        self.assertEqual(sugg["td_tp_reader"]["model_id"], "doc-vision")
        self.assertEqual(sugg["td_tp_reader"]["effort"], "medium")
        # Final checker prefers vision + extraction at Medium (picks doc-vision over vision-reasoner on cost tie/balance)
        self.assertEqual(sugg["final_checker"]["model_id"], "doc-vision")
        self.assertEqual(sugg["final_checker"]["effort"], "medium")

        # Catalog exposes normalized optional capability fields with deterministic defaults for legacy entries
        legacy = next(e for e in form["model_catalog"] if e["model_id"] == "legacy-entry")
        self.assertEqual(legacy["reasoning_tier"], "low")
        self.assertIsNone(legacy["vision"])
        self.assertIsNone(legacy["context_window"])
        self.assertIsNone(legacy["extraction_reliability"])
        self.assertEqual(legacy["cost_tier"], "low")

        # Even when a host omits reasoning_tier on ALL models, cost_tier fallback ranks deterministically
        legacy_caps = make_base_capabilities()
        legacy_form = intake.build_intake_form({}, make_exam_inventory(needs_visual=True), legacy_caps)
        ls = legacy_form["suggested_roles"]
        self.assertEqual(ls["course_reader"]["effort"], "medium")
        self.assertEqual(ls["td_tp_reader"]["effort"], "medium")
        self.assertEqual(ls["exam_reader"]["model_id"], "alpha-deep")
        self.assertEqual(ls["exam_reader"]["effort"], "high")
        self.assertEqual(ls["difficult_scan"]["model_id"], "alpha-deep")
        self.assertEqual(ls["difficult_scan"]["effort"], "high")
        self.assertEqual(ls["reviewer"]["model_id"], "alpha-deep")
        self.assertEqual(ls["reviewer"]["effort"], "high")
        self.assertEqual(ls["final_checker"]["effort"], "medium")
        self.assertNotEqual(ls["final_checker"]["model_id"], "alpha-lite")

    def test_difficult_scan_active_across_all_source_roles_including_no_exam_subjects(self) -> None:
        caps = make_base_capabilities()

        cases = (
            ("course_scanned", "course", {"classification": "scanned"}),
            ("course_diagram_heavy", "course", {"classification": "diagram_heavy"}),
            ("course_handwritten_flag", "course", {"handwritten": True}),
            ("course_diagram_flag", "course", {"diagram_heavy": True}),
            ("course_needs_vision_flag", "course", {"needs_vision": True}),
            ("course_ordinary_scan_cc", "course", {"content_class": "ordinary_scan"}),
            ("course_dense_handwritten_cc", "course", {"content_class": "dense_handwritten"}),
            ("course_photo_cc", "course", {"content_class": "photo"}),
            ("course_image", "course", {"file_type": "image"}),
            ("td_scanned", "td", {"classification": "scanned"}),
            ("tp_diagram_heavy", "tp", {"classification": "diagram_heavy"}),
            ("course_mixed", "course", {"classification": "mixed"}),
            ("correction_scanned", "correction", {"classification": "scanned"}),
        )
        for name, role, extra in cases:
            with self.subTest(case=name):
                entry = {
                    "source_id": "S001",
                    "locator": f"{name}.pdf",
                    "file_type": "pdf",
                    "role": role,
                    "role_ambiguous": False,
                    "pages": 4,
                    **extra,
                }
                form = intake.build_intake_form(
                    {"module_name": "Signals"},
                    {"files": {entry["locator"]: entry}},
                    caps,
                )
                self.assertIn("difficult_scan", form["applicable_roles"])
                self.assertIn("role_assignments", form["key_to_number"])
                self.assertIn("difficult_scan", {r["role"] for r in form["role_assignment_table"]})
                self.assertTrue(form["needs_visual_escalation"])
                scan_sugg = form["suggested_roles"]["difficult_scan"]
                self.assertIsNotNone(scan_sugg)
                self.assertEqual(scan_sugg["effort"], "high")
                self.assertNotEqual(scan_sugg["model_id"], "alpha-lite")

        # Course-only description mentions all source roles, not only exams
        course_scan_inv = {
            "files": {
                "notes_handwritten.pdf": {
                    "source_id": "S001",
                    "locator": "notes_handwritten.pdf",
                    "file_type": "pdf",
                    "role": "course",
                    "classification": "scanned",
                }
            }
        }
        form_course = intake.build_intake_form(
            {"module_name": "Optics", "promised_future_exams": True},
            course_scan_inv,
            caps,
        )
        self.assertEqual(
            form_course["applicable_roles"],
            ["course_reader", "difficult_scan", "reviewer", "final_checker"],
        )
        # difficult_scan is already active for the scanned course, so do not defer it to future exams
        self.assertEqual(form_course["conditional_exam_settings"], ["role_exam_reader", "instructor_continuity"])
        scan_row = next(r for r in form_course["role_assignment_table"] if r["role"] == "difficult_scan")
        for role_word in ("course", "td", "tp", "exam", "correction"):
            self.assertIn(role_word, scan_row["description"].lower())

        # Replying "no previous exams" on a mixed folder with a scanned COURSE keeps difficult_scan
        mixed_inv = make_exam_inventory(needs_visual=False)
        mixed_inv["files"]["course_ch1.pdf"]["classification"] = "diagram_heavy"
        form_mixed = intake.build_intake_form({"module_name": "Circuits"}, mixed_inv, caps)
        self.assertTrue(form_mixed["non_exam_visual_escalation"])
        parsed_no_exam = intake.parse_intake_reply(
            form_mixed,
            "accept suggestions, no previous exams, execution autonomous, language English",
            {"module_name": "Circuits"},
            caps,
        )
        self.assertIs(parsed_no_exam["has_exams"], False)
        self.assertNotIn("exam_reader", parsed_no_exam["role_selections"])
        self.assertIn("difficult_scan", parsed_no_exam["role_selections"])
        val = intake.validate_model_and_consent(
            {**parsed_no_exam["answers"], "roles": parsed_no_exam["role_selections"]},
            caps,
            parsed_no_exam["grants"],
            has_courses=True,
            has_td_tp=True,
            has_exams=False,
            needs_visual_escalation=form_mixed["non_exam_visual_escalation"],
        )
        self.assertTrue(val["ok"], val["blockers"])
        self.assertIn("difficult_scan", val["resolved_roles"])
        self.assertNotIn("exam_reader", val["resolved_roles"])

        # CLI --validate preserves difficult_scan for scanned course when replying "no previous exams"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Circuits"
            root.mkdir()
            caps_path = root / "caps.json"
            inv_path = root / "inv.json"
            caps_path.write_text(json.dumps(caps), encoding="utf-8", newline="\n")
            inv_path.write_text(json.dumps(mixed_inv), encoding="utf-8", newline="\n")
            cli = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "intake.py"),
                    "--root", str(root),
                    "--capabilities", str(caps_path),
                    "--inventory", str(inv_path),
                    "--reply", "accept suggestions, no previous exams, execution autonomous, language English",
                    "--validate", "--json",
                ],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(cli.returncode, 0, cli.stderr)
            cli_payload = json.loads(cli.stdout)
            self.assertTrue(cli_payload["validation"]["ok"], cli_payload["validation"]["blockers"])
            self.assertIn("difficult_scan", cli_payload["validation"]["resolved_roles"])
            self.assertNotIn("exam_reader", cli_payload["validation"]["resolved_roles"])

        # Backward compatibility: saved profile using internal key "difficult_scan" loads cleanly
        saved_profile = {
            "module_name": "Optics",
            "execution": "autonomous",
            "output_language": "english",
            "role_selections": {
                "course_reader": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                "difficult_scan": {"provider": "alpha", "model_id": "alpha-deep", "effort": "high"},
                "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "high"},
                "final_checker": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
            },
        }
        resumed = intake.build_intake_form(saved_profile, course_scan_inv, caps)
        self.assertIn("role_difficult_scan", resumed["reused_keys"])
        self.assertNotIn("role_difficult_scan", resumed["key_to_number"])

    def test_missing_vision_discloses_evidence_gaps_and_degrades_final_checker(self) -> None:
        caps_no_vision = make_base_capabilities(
            main_agent={
                "provider": "alpha",
                "model_id": "nv-fast",
                "display_name": "NV Fast",
                "effort": "medium",
                "observed_effort": "medium",
            },
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "nv-fast",
                    "display_name": "NV Fast",
                    "supported_efforts": ["low", "medium"],
                    "vision": False,
                    "reasoning_tier": "low",
                    "extraction_reliability": "low",
                    "context_window": 32000,
                    "cost_tier": "low",
                    "available": True,
                },
                {
                    "provider": "alpha",
                    "model_id": "nv-strong",
                    "display_name": "NV Strong",
                    "supported_efforts": ["low", "medium", "high"],
                    "vision": False,
                    "reasoning_tier": "high",
                    "extraction_reliability": "high",
                    "context_window": 200000,
                    "cost_tier": "medium",
                    "available": True,
                },
            ],
        )
        # Case A: scanned course with no past exams and no vision model
        scanned_course_inv = {
            "files": {
                "ch1_scan.pdf": {
                    "source_id": "S001",
                    "locator": "ch1_scan.pdf",
                    "file_type": "pdf",
                    "role": "course",
                    "classification": "scanned",
                }
            }
        }
        form_scan = intake.build_intake_form({"module_name": "Topology"}, scanned_course_inv, caps_no_vision)
        self.assertIsNone(form_scan["suggested_roles"]["difficult_scan"])
        self.assertIn("no_vision_model_available", form_scan["limitations"])
        self.assertIn("final_checker_manual_preview_required", form_scan["limitations"])
        self.assertTrue(
            any("evidence gap" in d.lower() and "difficult scan reader" in d.lower() for d in form_scan["disclosures"]),
            form_scan["disclosures"],
        )
        fc_sugg = form_scan["suggested_roles"]["final_checker"]
        self.assertIsNotNone(fc_sugg)
        self.assertEqual(fc_sugg["model_id"], "nv-strong")
        self.assertEqual(fc_sugg["effort"], "medium")
        self.assertTrue(fc_sugg.get("manual_preview_check_required"))
        self.assertTrue(
            any("manual preview check" in d.lower() and "final checker" in d.lower() for d in form_scan["disclosures"]),
            form_scan["disclosures"],
        )
        rendered = intake.render_intake_form(form_scan)
        self.assertIn("evidence gap", rendered.lower())
        self.assertIn("manual preview check", rendered.lower())

        # Case B: text-only course with no vision model still degrades final_checker with manual-preview disclosure
        form_text = intake.build_intake_form({"module_name": "Logic"}, make_course_only_inventory(), caps_no_vision)
        self.assertNotIn("difficult_scan", form_text["applicable_roles"])
        self.assertNotIn("no_vision_model_available", form_text["limitations"])
        self.assertIn("final_checker_manual_preview_required", form_text["limitations"])
        self.assertEqual(form_text["suggested_roles"]["final_checker"]["model_id"], "nv-strong")
        self.assertEqual(form_text["suggested_roles"]["final_checker"]["effort"], "medium")
        self.assertTrue(form_text["suggested_roles"]["final_checker"].get("manual_preview_check_required"))
        self.assertTrue(
            any("manual preview check" in d.lower() and "final checker" in d.lower() for d in form_text["disclosures"]),
            form_text["disclosures"],
        )

        # Case C: non-vision final_checker omitting "medium" interpolates actual resolved effort (not hardcoded "medium")
        caps_nv_no_med = make_base_capabilities(
            main_agent={"provider": "alpha", "model_id": "nv-hi", "display_name": "NV Hi", "effort": "high", "observed_effort": "high"},
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "nv-hi",
                    "display_name": "NV Hi",
                    "supported_efforts": ["low", "high"],
                    "vision": False,
                    "available": True,
                }
            ],
        )
        form_nv_hi = intake.build_intake_form({"module_name": "Algebra"}, make_course_only_inventory(), caps_nv_no_med)
        self.assertEqual(form_nv_hi["suggested_roles"]["final_checker"]["effort"], "high")
        self.assertTrue(
            any("at high effort" in d.lower() and "manual preview check" in d.lower() for d in form_nv_hi["disclosures"]),
            form_nv_hi["disclosures"],
        )

        # Case D: vision model exists only cross-provider -> disclosure explains sharing consent instead of "no vision model"
        caps_cross_vision = make_base_capabilities(
            main_agent={"provider": "alpha", "model_id": "nv-a", "display_name": "NV A", "effort": "medium", "observed_effort": "medium"},
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "nv-a",
                    "display_name": "NV A",
                    "supported_efforts": ["low", "medium", "high"],
                    "vision": False,
                    "available": True,
                },
                {
                    "provider": "beta",
                    "model_id": "vis-b",
                    "display_name": "Vis B",
                    "supported_efforts": ["medium", "high"],
                    "vision": True,
                    "available": True,
                },
            ],
        )
        form_cross = intake.build_intake_form({"module_name": "Geometry"}, scanned_course_inv, caps_cross_vision)
        self.assertEqual(form_cross["suggested_roles"]["difficult_scan"]["model_id"], "vis-b")
        self.assertEqual(form_cross["suggested_roles"]["final_checker"]["model_id"], "nv-a")
        self.assertTrue(
            any("sharing consent" in d.lower() and "final checker" in d.lower() for d in form_cross["disclosures"]),
            form_cross["disclosures"],
        )


class TestFreshPlannerIntake(unittest.TestCase):
    def test_intake_suggests_planner_matching_main_agent_and_v2_profile_defaults(self) -> None:
        caps_high = make_base_capabilities(
            main_agent={
                "provider": "alpha",
                "model_id": "alpha-deep",
                "display_name": "Alpha Deep",
                "effort": "xhigh",
                "observed_effort": "xhigh",
            },
        )
        inv = make_course_only_inventory()
        form = intake.build_intake_form({}, inv, caps_high)

        self.assertIn("planner", form["suggested_roles"])
        planner_sugg = form["suggested_roles"]["planner"]
        self.assertEqual(planner_sugg["provider"], "alpha")
        self.assertEqual(planner_sugg["model_id"], "alpha-deep")
        self.assertEqual(planner_sugg["display_name"], "Alpha Deep")
        self.assertEqual(planner_sugg["effort"], "xhigh")
        self.assertTrue(planner_sugg["matches_main_agent"])
        self.assertFalse(planner_sugg["overridden"])

        planner_row = next((r for r in form["role_assignment_table"] if r["role"] == "planner"), None)
        self.assertIsNotNone(planner_row)
        self.assertFalse(planner_row["read_only"])
        self.assertEqual(planner_row["suggested_model"], "Alpha Deep")
        self.assertEqual(planner_row["suggested_effort"], "xhigh")
        self.assertIn("role_assignments", form["key_to_number"])
        self.assertNotIn("role_planner", form["key_to_number"])

        rendered = intake.render_intake_form(form)
        self.assertIn("Fresh planner", rendered)
        self.assertIn("Alpha Deep", rendered)
        self.assertIn("xhigh", rendered)

        # Existing v2.0.0 saved profile lacking an explicit planner entry loads cleanly
        # and defaults to main-agent matching without prompting for role_planner.
        v2_profile = {
            "module_name": "Linear Algebra",
            "execution": "autonomous",
            "output_language": "english",
            "professor_messages": "none",
            "scope_topics": "confirmed_syllabus",
            "exclusions": "none",
            "exam_format": "written",
            "max_workers": 4,
            "retry_limit": 2,
            "final_check_policy": "automatic",
            "fallbacks": {},
            "spending_limit": "existing_only",
            "grants": {"beta": "granted"},
            "role_selections": {
                "course_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "td_tp_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                "reviewer": {"provider": "beta", "model_id": "beta-review", "effort": "high"},
                "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
            },
        }
        resumed = intake.build_intake_form(v2_profile, inv, caps_high)
        self.assertEqual(resumed["questions"], [])
        self.assertFalse(resumed["follow_up_required"])
        self.assertEqual(resumed["suggested_roles"]["planner"]["model_id"], "alpha-deep")
        self.assertEqual(resumed["suggested_roles"]["planner"]["effort"], "xhigh")

        val = intake.validate_model_and_consent(
            {**v2_profile, "roles": v2_profile["role_selections"]},
            caps_high,
            v2_profile["grants"],
            has_exams=False,
        )
        self.assertTrue(val["ok"], val["blockers"])
        self.assertEqual(val["resolved_roles"]["planner"]["resolved"]["provider"], "alpha")
        self.assertEqual(val["resolved_roles"]["planner"]["resolved"]["model_id"], "alpha-deep")
        self.assertEqual(val["resolved_roles"]["planner"]["resolved"]["effort"], "xhigh")
        self.assertFalse(val["resolved_roles"]["planner"]["overridden"])
        self.assertTrue(val["resolved_roles"]["planner"]["matches_main_agent"])

    def test_planner_reply_default_match_override_consent_and_spending(self) -> None:
        caps = make_base_capabilities()
        caps["providers"].append({
            "provider": "gamma",
            "model_id": "gamma-paid",
            "display_name": "Gamma Paid",
            "supported_efforts": ["high"],
            "vision": True,
            "cost_tier": "high",
            "new_spending_required": True,
            "available": True,
        })
        inv = make_course_only_inventory()
        form = intake.build_intake_form({}, inv, caps)

        # Bulk accept without mentioning planner preserves default exact main-agent match.
        default_parsed = intake.parse_intake_reply(
            form,
            "accept suggestions, execution autonomous, language english",
            {},
            caps,
        )
        planner_sel = default_parsed["role_selections"]["planner"]
        self.assertEqual(planner_sel["provider"], "alpha")
        self.assertEqual(planner_sel["model_id"], "alpha-core")
        self.assertEqual(planner_sel["effort"], "medium")
        self.assertTrue(planner_sel["matches_main_agent"])
        self.assertFalse(planner_sel["overridden"])

        # Explicit same-provider override changes effort cleanly (via natural language).
        eff_parsed = intake.parse_intake_reply(
            form,
            "accept suggestions, override planner Alpha Core high, execution autonomous, language english",
            {},
            caps,
        )
        self.assertTrue(eff_parsed["role_selections"]["planner"]["overridden"])
        self.assertFalse(eff_parsed["role_selections"]["planner"]["matches_main_agent"])
        self.assertEqual(eff_parsed["role_selections"]["planner"]["effort"], "high")
        eff_val = intake.validate_model_and_consent(
            {**eff_parsed["answers"], "roles": eff_parsed["role_selections"]},
            caps,
            eff_parsed["grants"],
            consent=eff_parsed["consent"],
            has_exams=False,
        )
        self.assertTrue(eff_val["ok"], eff_val["blockers"])
        self.assertTrue(eff_val["resolved_roles"]["planner"]["overridden"])
        self.assertEqual(eff_val["resolved_roles"]["planner"]["resolved"]["effort"], "high")
        planner_ro = next(r for r in eff_val["read_only_roles"] if r["role"] == "fresh_planner")
        self.assertEqual(planner_ro["status_label"], "overridden")
        self.assertEqual(planner_ro["requested_effort"], "high")

        # Cross-provider override without sharing grant is blocked.
        beta_parsed = intake.parse_intake_reply(
            form,
            "accept suggestions, fresh planner Beta Review high, execution autonomous, language english",
            {},
            caps,
        )
        self.assertTrue(beta_parsed["role_selections"]["planner"]["overridden"])
        beta_blocked = intake.validate_model_and_consent(
            {**beta_parsed["answers"], "roles": beta_parsed["role_selections"]},
            caps,
            beta_parsed["grants"],
            consent=beta_parsed["consent"],
            has_exams=False,
        )
        self.assertFalse(beta_blocked["ok"])
        self.assertTrue(
            any(b["code"] == "missing_sharing_grant" and b["role"] == "planner" for b in beta_blocked["blockers"]),
            beta_blocked["blockers"],
        )

        # Granting sharing unlocks the cross-provider override.
        grant_q_num = form["key_to_number"]["provider_grant:beta"]
        beta_consented = intake.parse_intake_reply(
            form,
            f"accept suggestions, planner Beta Review high, {grant_q_num} B, execution autonomous, language english",
            {},
            caps,
        )
        beta_ok = intake.validate_model_and_consent(
            {**beta_consented["answers"], "roles": beta_consented["role_selections"]},
            caps,
            beta_consented["grants"],
            consent=beta_consented["consent"],
            has_exams=False,
        )
        self.assertTrue(beta_ok["ok"], beta_ok["blockers"])
        self.assertEqual(beta_ok["resolved_roles"]["planner"]["resolved"]["provider"], "beta")
        self.assertEqual(beta_ok["resolved_roles"]["planner"]["resolved"]["effort"], "high")

        # Override requiring new spending blocks without spending consent and passes with it.
        gamma_grant_num = form["key_to_number"]["provider_grant:gamma"]
        spend_num = form["key_to_number"]["spending_limit"]
        gamma_no_spend = intake.parse_intake_reply(
            form,
            f"accept suggestions, planner Gamma Paid high, {gamma_grant_num} B, execution autonomous, language english",
            {},
            caps,
        )
        gamma_blocked = intake.validate_model_and_consent(
            {**gamma_no_spend["answers"], "roles": gamma_no_spend["role_selections"]},
            caps,
            gamma_no_spend["grants"],
            consent=gamma_no_spend["consent"],
            has_exams=False,
        )
        self.assertFalse(gamma_blocked["ok"])
        self.assertTrue(
            any(b["code"] == "missing_spending_consent" for b in gamma_blocked["blockers"]),
            gamma_blocked["blockers"],
        )

        gamma_with_spend = intake.parse_intake_reply(
            form,
            f"accept suggestions, planner Gamma Paid high, {gamma_grant_num} B, {spend_num} B, execution autonomous, language english",
            {},
            caps,
        )
        gamma_ok = intake.validate_model_and_consent(
            {**gamma_with_spend["answers"], "roles": gamma_with_spend["role_selections"]},
            caps,
            gamma_with_spend["grants"],
            consent=gamma_with_spend["consent"],
            has_exams=False,
        )
        self.assertTrue(gamma_ok["ok"], gamma_ok["blockers"])

        # Numbered clause override works too, and explicit override clears session_inheritance_unavailable.
        caps_unavail = make_base_capabilities(session_inheritance="unavailable")
        form_unavail = intake.build_intake_form({}, inv, caps_unavail)
        pnum = form_unavail["key_to_number"]["role_assignments"]
        num_parsed = intake.parse_intake_reply(
            form_unavail,
            f"accept suggestions, {pnum} planner: Beta Review high, execution autonomous, language english",
            {},
            caps_unavail,
        )
        unavail_ok = intake.validate_model_and_consent(
            {**num_parsed["answers"], "roles": num_parsed["role_selections"]},
            caps_unavail,
            {"beta": "granted"},
            has_exams=False,
        )
        self.assertTrue(unavail_ok["ok"], unavail_ok["blockers"])
        self.assertEqual(unavail_ok["resolved_roles"]["planner"]["resolved"]["model_id"], "beta-review")

        # Saved planner override is reused on resume without re-asking.
        saved_with_override = {
            "module_name": "Algebra",
            "execution": "autonomous",
            "output_language": "english",
            "role_selections": {
                "planner": {
                    "provider": "beta",
                    "model_id": "beta-review",
                    "display_name": "Beta Review",
                    "effort": "high",
                    "overridden": True,
                },
            },
        }
        resumed = intake.build_intake_form(saved_with_override, inv, caps)
        self.assertIn("role_planner", resumed["reused_keys"])
        resumed_parsed = intake.parse_intake_reply(resumed, "accept suggestions", saved_with_override, caps)
        self.assertEqual(resumed_parsed["role_selections"]["planner"]["model_id"], "beta-review")
        self.assertTrue(resumed_parsed["role_selections"]["planner"]["overridden"])

        # Unsupported effort on planner override is rejected.
        bad_eff = intake.parse_intake_reply(
            form,
            "accept suggestions, planner Beta Review low, execution autonomous, language english",
            {},
            caps,
        )
        bad_val = intake.validate_model_and_consent(
            {**bad_eff["answers"], "roles": bad_eff["role_selections"]},
            caps,
            {"beta": "granted"},
            has_exams=False,
        )
        self.assertFalse(bad_val["ok"])
        self.assertTrue(
            any(b["code"] == "unsupported_effort" and b["role"] == "planner" for b in bad_val["blockers"]),
            bad_val["blockers"],
        )

    def test_planner_rejects_unapproved_mismatch_preserves_reuse_override_and_avoids_pinning_default(self) -> None:
        caps = make_base_capabilities()
        inv = make_course_only_inventory()
        form = intake.build_intake_form({}, inv, caps)

        # Unapproved mismatched planner without overridden=True is rejected even when same-provider.
        unapproved = intake.validate_model_and_consent(
            {
                "roles": {
                    "course_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                    "td_tp_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                    "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "high"},
                    "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
                    "planner": {"provider": "alpha", "model_id": "alpha-deep", "effort": "high"},
                },
            },
            caps,
            {},
            has_exams=False,
        )
        self.assertFalse(unapproved["ok"])
        self.assertTrue(
            any(b["code"] == "unapproved_planner_mismatch" and b["role"] == "planner" for b in unapproved["blockers"]),
            unapproved["blockers"],
        )

        # reuse_from on an explicit planner override preserves overridden=True and updates fresh_planner row.
        reused_val = intake.validate_model_and_consent(
            {
                "roles": {
                    "course_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                    "td_tp_reader": {"provider": "alpha", "model_id": "alpha-lite", "effort": "low"},
                    "reviewer": {"provider": "alpha", "model_id": "alpha-deep", "effort": "high"},
                    "final_checker": {"provider": "alpha", "model_id": "alpha-deep", "effort": "medium"},
                    "planner": {"reuse_from": "reviewer", "overridden": True},
                },
            },
            caps,
            {},
            has_exams=False,
        )
        self.assertTrue(reused_val["ok"], reused_val["blockers"])
        self.assertTrue(reused_val["resolved_roles"]["planner"]["overridden"])
        self.assertEqual(reused_val["resolved_roles"]["planner"]["resolved"]["model_id"], "alpha-deep")
        planner_ro = next(r for r in reused_val["read_only_roles"] if r["role"] == "fresh_planner")
        self.assertEqual(planner_ro["status_label"], "overridden")

        # Explicitly naming the exact main-agent model and effort keeps overridden=False (tracks main agent).
        same_parsed = intake.parse_intake_reply(
            form,
            "accept suggestions, planner Alpha Core medium, execution autonomous, language english",
            {},
            caps,
        )
        self.assertTrue(same_parsed["role_selections"]["planner"]["matches_main_agent"])
        self.assertFalse(same_parsed["role_selections"]["planner"]["overridden"])


class TestCompactRoleAssignmentTable(unittest.TestCase):
    def test_renders_compact_table_and_single_numbered_question(self) -> None:
        caps = make_base_capabilities()
        inv = make_exam_inventory(needs_visual=True)
        form = intake.build_intake_form({"module_name": "Linear Algebra"}, inv, caps)

        keys = [q["key"] for q in form["questions"]]
        # Separate per-role numbered questions are replaced by one role_assignments question.
        for role in (*intake.ROLES, intake.PLANNER_ROLE):
            self.assertNotIn(f"role_{role}", keys)
        self.assertIn("role_assignments", keys)
        self.assertEqual(keys.count("role_assignments"), 1)

        table = form["role_assignment_table"]
        expected_order = [
            ("main_agent", "Main orchestrator", "medium"),
            ("course_reader", "Course reader", "medium"),
            ("td_tp_reader", "TD/TP reader", "medium"),
            ("exam_reader", "Exam reader", "high"),
            ("difficult_scan", "Difficult scan reader", "high"),
            ("planner", "Fresh planner", "medium"),
            ("reviewer", "Independent reviewer", "high"),
            ("final_checker", "Final checker", "medium"),
        ]
        self.assertEqual(
            [(r["role"], r["label"], r["target_effort"]) for r in table],
            expected_order,
        )
        for row in table:
            self.assertIn("suggested_model", row)
            self.assertIn("provider", row)
        self.assertTrue(table[0]["read_only"])

        rendered = intake.render_intake_form(form)
        self.assertIn("| Role | Target effort | Suggested model | Provider |", rendered)
        for _, label, _ in expected_order:
            self.assertIn(f"| {label} |", rendered)
        role_q = next(q for q in form["questions"] if q["key"] == "role_assignments")
        self.assertIn(f"**{role_q['number']}. ", rendered)

    def test_single_numbered_reply_accepts_all_or_parses_oneline_overrides(self) -> None:
        caps = make_base_capabilities()
        inv = make_exam_inventory(needs_visual=True)
        form = intake.build_intake_form({"module_name": "Linear Algebra"}, inv, caps)
        role_num = form["key_to_number"]["role_assignments"]
        exec_num = form["key_to_number"]["execution"]
        lang_num = form["key_to_number"]["output_language"]
        workers_num = form["key_to_number"]["max_workers"]

        # 1. Accept-all via single numbered reply assigns all suggested roles without defaulting non-role questions.
        accepted = intake.parse_intake_reply(form, f"{role_num} A", {"module_name": "Linear Algebra"}, caps)
        for role in (*intake.ROLES, intake.PLANNER_ROLE):
            self.assertEqual(
                accepted["role_selections"][role]["model_id"],
                form["suggested_roles"][role]["model_id"],
            )
            self.assertEqual(
                accepted["role_selections"][role]["effort"],
                form["suggested_roles"][role]["effort"],
            )
        self.assertNotIn("execution", accepted["answers"])
        self.assertNotIn("output_language", accepted["answers"])
        self.assertNotIn("max_workers", accepted["answers"])
        self.assertNotIn("spending_limit", accepted["answers"])
        self.assertEqual(accepted["grants"].get("beta"), "default_denied")
        self.assertFalse(accepted["consent"]["new_spending"])

        # 2. One-line multi-role override including planner and difficult_scan + non-role numbered replies.
        reply = (
            f"{role_num} exam_reader: Alpha Core high, "
            "difficult_scan: Alpha Core high, "
            "planner: Alpha Deep high, "
            "reviewer: Beta Review high, "
            f"{workers_num} 3, {exec_num} A, {lang_num} B"
        )
        overridden = intake.parse_intake_reply(form, reply, {"module_name": "Linear Algebra"}, caps)
        self.assertEqual(overridden["conflicts"], [])
        self.assertEqual(overridden["unresolved_required"], [])
        roles = overridden["role_selections"]
        self.assertEqual(roles["exam_reader"]["model_id"], "alpha-core")
        self.assertEqual(roles["exam_reader"]["effort"], "high")
        self.assertEqual(roles["difficult_scan"]["model_id"], "alpha-core")
        self.assertEqual(roles["difficult_scan"]["effort"], "high")
        self.assertEqual(roles["planner"]["model_id"], "alpha-deep")
        self.assertEqual(roles["planner"]["effort"], "high")
        self.assertTrue(roles["planner"]["overridden"])
        self.assertEqual(roles["reviewer"]["provider"], "beta")
        self.assertEqual(roles["reviewer"]["model_id"], "beta-review")
        self.assertEqual(roles["reviewer"]["effort"], "high")
        # Unspecified roles keep their suggested defaults.
        self.assertEqual(roles["course_reader"]["model_id"], form["suggested_roles"]["course_reader"]["model_id"])
        self.assertEqual(roles["td_tp_reader"]["model_id"], form["suggested_roles"]["td_tp_reader"]["model_id"])
        self.assertEqual(roles["final_checker"]["model_id"], form["suggested_roles"]["final_checker"]["model_id"])
        # Non-role numbered replies remain intact.
        self.assertEqual(overridden["answers"]["max_workers"], 3)
        self.assertEqual(overridden["answers"]["execution"], "autonomous")
        self.assertEqual(overridden["answers"]["output_language"], "english")
        self.assertEqual(overridden["grants"].get("beta"), "default_denied")

        # 3. Legacy numbered role_selections form continues to parse legacy role numbers cleanly.
        legacy_form = {
            "schema_version": "1.2.0",
            "has_exams": True,
            "applicable_roles": list(intake.ROLES),
            "suggested_roles": form["suggested_roles"],
            "model_catalog": form["model_catalog"],
            "questions": [
                {"key": "role_exam_reader", "number": 1, "kind": "model_effort", "prompt": "Exam reader", "options": [], "default": "Alpha Deep high", "required": False},
                {"key": "execution", "number": 2, "kind": "single_choice", "prompt": "Execution?", "options": [{"code": "A", "label": "Autonomous", "value": "autonomous"}], "default": None, "required": True},
            ],
            "key_to_number": {"role_exam_reader": 1, "execution": 2},
            "number_to_key": {"1": "role_exam_reader", "2": "execution"},
        }
        legacy_parsed = intake.parse_intake_reply(legacy_form, "1 Alpha Core high, 2 A", {}, caps)
        self.assertEqual(legacy_parsed["role_selections"]["exam_reader"]["model_id"], "alpha-core")
        self.assertEqual(legacy_parsed["role_selections"]["exam_reader"]["effort"], "high")
        self.assertEqual(legacy_parsed["answers"]["execution"], "autonomous")

        # 4. Unknown role or read-only main_agent override inside role_assignments reports a conflict.
        bad_role = intake.parse_intake_reply(
            form,
            f"{role_num} bogus_role: Alpha Core high, main_agent: Alpha Deep high",
            {"module_name": "Linear Algebra"},
            caps,
        )
        conflict_keys = {c["key"] for c in bad_role["conflicts"]}
        self.assertIn("role_assignments", conflict_keys)
        self.assertIn("role_main_agent", conflict_keys)

        # 5. Table display-name aliases, short aliases ("course:", "scan:"), and option value "accept_suggested".
        alias_parsed = intake.parse_intake_reply(
            form,
            f"{role_num} Difficult scan reader: Alpha Core high, Independent reviewer: Alpha Deep high, course: Alpha Core medium",
            {"module_name": "Linear Algebra"},
            caps,
        )
        self.assertEqual(alias_parsed["conflicts"], [])
        self.assertEqual(alias_parsed["role_selections"]["difficult_scan"]["model_id"], "alpha-core")
        self.assertEqual(alias_parsed["role_selections"]["reviewer"]["model_id"], "alpha-deep")
        self.assertEqual(alias_parsed["role_selections"]["course_reader"]["model_id"], "alpha-core")

        scan_parsed = intake.parse_intake_reply(
            form,
            f"{role_num} scan: Alpha Core high",
            {"module_name": "Linear Algebra"},
            caps,
        )
        self.assertEqual(scan_parsed["conflicts"], [])
        self.assertEqual(scan_parsed["role_selections"]["difficult_scan"]["model_id"], "alpha-core")

        opt_val_parsed = intake.parse_intake_reply(
            form,
            f"{role_num} accept_suggested",
            {"module_name": "Linear Algebra"},
            caps,
        )
        self.assertEqual(opt_val_parsed["conflicts"], [])
        self.assertEqual(
            opt_val_parsed["role_selections"]["exam_reader"]["model_id"],
            form["suggested_roles"]["exam_reader"]["model_id"],
        )

        # 5b. "accept suggested roles except ..." and "accept all except ..." stay scoped to roles.
        for phrase in ("accept suggested roles except", "accept all except"):
            exc_parsed = intake.parse_intake_reply(
                form,
                f"{role_num} {phrase} exam_reader: Alpha Core high",
                {"module_name": "Linear Algebra"},
                caps,
            )
            self.assertEqual(exc_parsed["conflicts"], [])
            self.assertEqual(exc_parsed["role_selections"]["exam_reader"]["model_id"], "alpha-core")
            self.assertEqual(
                exc_parsed["role_selections"]["reviewer"]["model_id"],
                form["suggested_roles"]["reviewer"]["model_id"],
            )
            self.assertNotIn("execution", exc_parsed["answers"])
            self.assertNotIn("max_workers", exc_parsed["answers"])
            self.assertNotIn("spending_limit", exc_parsed["answers"])

        # 6. Accept-all when difficult_scan has no vision suggestion keeps role_assignments unresolved.
        no_vis_caps = make_base_capabilities(
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "nv-only",
                    "display_name": "NV Only",
                    "supported_efforts": ["low", "medium", "high"],
                    "vision": False,
                    "available": True,
                }
            ]
        )
        no_vis_form = intake.build_intake_form({"module_name": "Optics"}, inv, no_vis_caps)
        nv_num = no_vis_form["key_to_number"]["role_assignments"]
        nv_q = next(q for q in no_vis_form["questions"] if q["key"] == "role_assignments")
        self.assertTrue(nv_q["required"])
        self.assertIsNone(nv_q["default"])
        nv_parsed = intake.parse_intake_reply(no_vis_form, f"{nv_num} A", {"module_name": "Optics"}, no_vis_caps)
        self.assertTrue(any(item["key"] == "role_assignments" for item in nv_parsed["unresolved_required"]))

    def test_consent_and_spending_cannot_be_bypassed_by_defaults_or_oneline_overrides(self) -> None:
        caps = make_base_capabilities()
        caps["providers"].append({
            "provider": "gamma",
            "model_id": "gamma-paid",
            "display_name": "Gamma Paid",
            "supported_efforts": ["high"],
            "vision": True,
            "reasoning_tier": "high",
            "extraction_reliability": "high",
            "context_window": 200000,
            "cost_tier": "high",
            "new_spending_required": True,
            "available": True,
        })
        inv = make_exam_inventory(needs_visual=True)
        form = intake.build_intake_form({"module_name": "Physics"}, inv, caps)
        role_num = form["key_to_number"]["role_assignments"]
        beta_grant_num = form["key_to_number"]["provider_grant:beta"]
        gamma_grant_num = form["key_to_number"]["provider_grant:gamma"]
        spend_num = form["key_to_number"]["spending_limit"]

        # Sharing consent and spending authorization stay separate numbered questions.
        self.assertNotEqual(beta_grant_num, role_num)
        self.assertNotEqual(gamma_grant_num, role_num)
        self.assertNotEqual(spend_num, role_num)

        # 1. One-line override to paid cross-provider model without sharing or spending consent is blocked.
        no_consent = intake.parse_intake_reply(
            form,
            f"{role_num} exam_reader: Gamma Paid high, execution autonomous, language english",
            {"module_name": "Physics"},
            caps,
        )
        blocked = intake.validate_model_and_consent(
            {**no_consent["answers"], "roles": no_consent["role_selections"]},
            caps,
            no_consent["grants"],
            consent=no_consent["consent"],
            has_exams=True,
            needs_visual_escalation=True,
        )
        self.assertFalse(blocked["ok"])
        bcodes = {(b["code"], b["role"]) for b in blocked["blockers"]}
        self.assertIn(("missing_sharing_grant", "exam_reader"), bcodes)
        self.assertIn(("missing_spending_consent", "exam_reader"), bcodes)

        # 2. Granting sharing alone does NOT unlock new spending for non-planner override.
        share_only = intake.parse_intake_reply(
            form,
            f"{role_num} exam_reader: Gamma Paid high, {gamma_grant_num} B, execution autonomous, language english",
            {"module_name": "Physics"},
            caps,
        )
        spend_blocked = intake.validate_model_and_consent(
            {**share_only["answers"], "roles": share_only["role_selections"]},
            caps,
            share_only["grants"],
            consent=share_only["consent"],
            has_exams=True,
            needs_visual_escalation=True,
        )
        self.assertFalse(spend_blocked["ok"])
        self.assertIn(
            ("missing_spending_consent", "exam_reader"),
            {(b["code"], b["role"]) for b in spend_blocked["blockers"]},
        )

        # 3. Smuggling consent/spending flags inside the role_assignments line is rejected, not honored.
        smuggled = intake.parse_intake_reply(
            form,
            f"{role_num} accept, provider_grant:gamma: true, spending_limit: B",
            {"module_name": "Physics"},
            caps,
        )
        self.assertEqual(smuggled["grants"].get("gamma"), "default_denied")
        self.assertFalse(smuggled["consent"]["new_spending"])
        smuggled_details = " ".join(c["detail"] for c in smuggled["conflicts"])
        self.assertNotIn("'accept'", smuggled_details)
        self.assertIn("provider_grant", smuggled_details)
        self.assertIn("spending_limit", smuggled_details)

        # 4. Explicit separate confirmations unlock the override cleanly.
        approved = intake.parse_intake_reply(
            form,
            (
                f"{role_num} exam_reader: Gamma Paid high, "
                f"{gamma_grant_num} B, {spend_num} B, "
                "execution autonomous, language english"
            ),
            {"module_name": "Physics"},
            caps,
        )
        ok_res = intake.validate_model_and_consent(
            {**approved["answers"], "roles": approved["role_selections"]},
            caps,
            approved["grants"],
            consent=approved["consent"],
            has_exams=True,
            needs_visual_escalation=True,
        )
        self.assertTrue(ok_res["ok"], ok_res["blockers"])

        # 5. Default suggestion triggering cross-provider sharing or new spending is still blocked without explicit consent.
        cross_default_caps = make_base_capabilities(
            providers=[
                {
                    "provider": "alpha",
                    "model_id": "alpha-nv",
                    "display_name": "Alpha NV",
                    "supported_efforts": ["medium", "high"],
                    "vision": False,
                    "available": True,
                },
                {
                    "provider": "gamma",
                    "model_id": "gamma-vis-paid",
                    "display_name": "Gamma Vis Paid",
                    "supported_efforts": ["medium", "high"],
                    "vision": True,
                    "new_spending_required": True,
                    "available": True,
                },
            ]
        )
        cd_form = intake.build_intake_form({"module_name": "Biology"}, inv, cross_default_caps)
        self.assertEqual(cd_form["suggested_roles"]["difficult_scan"]["provider"], "gamma")
        cd_num = cd_form["key_to_number"]["role_assignments"]
        cd_parsed = intake.parse_intake_reply(
            cd_form,
            f"{cd_num} A, accept defaults, execution autonomous, language english",
            {"module_name": "Biology"},
            cross_default_caps,
        )
        self.assertEqual(cd_parsed["grants"].get("gamma"), "default_denied")
        self.assertFalse(cd_parsed["consent"]["new_spending"])
        cd_val = intake.validate_model_and_consent(
            {**cd_parsed["answers"], "roles": cd_parsed["role_selections"]},
            cross_default_caps,
            cd_parsed["grants"],
            consent=cd_parsed["consent"],
            has_exams=True,
            needs_visual_escalation=True,
        )
        self.assertFalse(cd_val["ok"])
        cd_codes = {(b["code"], b["role"]) for b in cd_val["blockers"]}
        self.assertIn(("missing_sharing_grant", "difficult_scan"), cd_codes)
        self.assertIn(("missing_spending_consent", "difficult_scan"), cd_codes)


if __name__ == "__main__":
    unittest.main()
