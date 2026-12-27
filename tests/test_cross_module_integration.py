"""End-to-end cross-module contract tests for v1.2.0 review fixes (C1, C2, C3)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import curriculum, intake, mock_isolation, schedule, subject_state
from tests.test_intake import make_base_capabilities

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestIntakeToDownstreamContracts(unittest.TestCase):
    def test_max_quality_self_scored_max_hints_and_answers_flow_end_to_end(self) -> None:
        inventory = {
            "files": {
                "course.md": {
                    "source_id": "S1",
                    "locator": "course.md",
                    "role": "course",
                    "file_type": "text",
                    "status": "indexed",
                },
                "td1.md": {
                    "source_id": "S2",
                    "locator": "td1.md",
                    "role": "td",
                    "file_type": "text",
                    "status": "indexed",
                },
            }
        }
        # Legacy v1.2.0 downstream settings passed directly (retired from #19 intake).
        effective = {
            "preset": "max_quality",
            "strategy": "A",
            "execution": "autonomous",
            "solution_depth": "max",
            "answer_visibility": "hints_and_answers",
            "diagnostic": "self_scored",
            "max_workers": 5,
            "retry_limit": 2,
        }

        # 1. curriculum.plan_td_tp_solution_batches accepts intake solution_depth="max".
        course_map = {
            "topics": [{"topic_id": "matrices", "emphasized": True}],
            "tds": [
                {
                    "exercise_id": "TD1-E1",
                    "source_id": "S2",
                    "locator": "td1.md",
                    "span": "Ex 1",
                    "topic_ids": ["matrices"],
                    "answered": False,
                    "worked": False,
                }
            ],
            "tps": [],
        }
        sol_plan = curriculum.plan_td_tp_solution_batches(
            course_map,
            solution_depth=effective["solution_depth"],
            student_limit=effective["max_workers"],
            host_capacity=5,
            retry_limit=effective["retry_limit"],
        )
        self.assertEqual(sol_plan["exam_reader_dispatches"], 0)
        self.assertEqual(len(sol_plan["batches"]), 1)

        # 2. mock_isolation.validate_solution_config accepts intake preset/depth/visibility values.
        sol_cfg = mock_isolation.validate_solution_config(
            effective["solution_depth"],
            effective["answer_visibility"],
            model_setup=effective["preset"],
            raise_on_error=True,
        )
        self.assertTrue(sol_cfg["ok"])
        self.assertTrue(sol_cfg["emit_solutions_file"])
        self.assertEqual(sol_cfg["model_setup"], "maximum_quality")
        self.assertEqual(sol_cfg["solution_depth"], "maximum")
        self.assertEqual(sol_cfg["answer_visibility"], "hints_answers")

        # 3. schedule.validate_schedule authorizes diagnostic="self_scored" and rejects unauthorized values.
        availability = schedule.normalize_availability({
            "timezone": "UTC",
            "availability_mode": "net",
            "days": [
                {
                    "day_id": "D1",
                    "windows": [
                        {
                            "window_id": "W1",
                            "start": "09:00",
                            "end": "11:00",
                            "net_min": 120,
                        }
                    ],
                }
            ],
        })
        profile_for_downstream = {
            "schema_version": "1.2.0",
            "subject": "Linear Algebra",
            "preset": effective["preset"],
            "strategy": effective["strategy"],
            "execution": effective["execution"],
            "solution_depth": effective["solution_depth"],
            "answer_visibility": effective["answer_visibility"],
            "diagnostic": effective["diagnostic"],
            "topics": ["matrices"],
            "excluded": [],
            "completed": [],
            "held": [],
            "aliases": {},
            "availability": availability,
        }
        tasks_doc = {
            "schema_version": "1.2.0",
            "revision": 1,
            "title": "Linear Algebra Plan",
            "tasks": [
                {
                    "id": "T01",
                    "day": "D1",
                    "window": "W1",
                    "start": 0,
                    "end": 20,
                    "min": 20,
                    "kind": "diagnostic",
                    "action": "Complete the self-scored baseline check on matrix multiplication.",
                    "topics": ["matrices"],
                    "needs": [],
                    "refs": [
                        {
                            "file": "course.md",
                            "part": "Section 1",
                            "qid": "diag-1",
                        }
                    ],
                    "done": "Score self-check items against criteria.",
                    "stuck": "Re-read definition of matrix product.",
                },
                {
                    "id": "T02",
                    "day": "D1",
                    "window": "W1",
                    "start": 20,
                    "end": 45,
                    "min": 25,
                    "kind": "practice",
                    "action": "Multiply the two matrices in Exercise 1.",
                    "topics": ["matrices"],
                    "needs": [],
                    "refs": [
                        {
                            "file": "td1.md",
                            "part": "Ex 1",
                            "qid": "td1-e1",
                        }
                    ],
                    "answer_refs": [
                        {
                            "file": "STUDY_SOLUTIONS.md",
                            "part": "T02",
                        }
                    ],
                    "done": "Produce the product and verify dimensions.",
                    "stuck": "After 5 min, check inner dimension alignment first.",
                },
            ],
        }
        plan_text = "\n".join([
            "# Linear Algebra Plan",
            "",
            "- T01 | D1/W1 | 0–20 | 20 min",
            "- T02 | D1/W1 | 20–45 | 25 min",
            "- D1 | 45/120 min",
            "- +0 min",
            "",
        ])

        sched_res = schedule.validate_schedule(
            availability,
            tasks_doc,
            plan_text=plan_text,
            profile=profile_for_downstream,
        )
        self.assertTrue(sched_res["ok"], sched_res["violations"])

        # Live diagnostic is also authorized, while false/none/no/empty/None are rejected.
        live_profile = dict(profile_for_downstream, diagnostic="live")
        self.assertTrue(
            schedule.validate_schedule(availability, tasks_doc, plan_text=plan_text, profile=live_profile)["ok"]
        )
        for denied_val in (False, None, "none", "no", ""):
            denied_profile = dict(profile_for_downstream, diagnostic=denied_val)
            denied_res = schedule.validate_schedule(availability, tasks_doc, plan_text=plan_text, profile=denied_profile)
            self.assertFalse(denied_res["ok"], f"diagnostic={denied_val!r} must be rejected")
            self.assertTrue(
                any(v["code"] == "diagnostic_not_authorized" for v in denied_res["violations"]),
                denied_res["violations"],
            )

        # 4. checklist.py build and verify succeed end-to-end with the exact intake profile.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "linear-algebra"
            root.mkdir()
            (root / "course.md").write_text("# Course\n\nMatrix multiplication.\n", encoding="utf-8", newline="\n")
            (root / "td1.md").write_text("# TD 1\n\nEx 1: Multiply two 2x2 matrices.\n", encoding="utf-8", newline="\n")
            (root / "STUDY_SOLUTIONS.md").write_text(
                "# Study Solutions\n\n## T02\n\n- Hint: Multiply row by column.\n- Final answer: Check dimensions.\n",
                encoding="utf-8",
                newline="\n",
            )
            (root / "STUDY_PLAN.md").write_text(plan_text, encoding="utf-8", newline="\n")
            state_dir = subject_state.ensure_state_dir(root)
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile_for_downstream)
            subject_state.atomic_write_json(state_dir / "inventory.json", inventory)
            subject_state.atomic_write_json(state_dir / "tasks.json", tasks_doc)
            reg = subject_state.ArtifactRegistry(root)
            reg.register(
                artifact_id="A-SOL",
                kind="STUDY_SOLUTIONS.md",
                locator="STUDY_SOLUTIONS.md",
                revision=1,
                status="active",
                dependencies=["S2"],
            )

            build_proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "checklist.py"), "build", "--root", str(root)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(build_proc.returncode, 0, build_proc.stdout + build_proc.stderr)

            verify_proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "checklist.py"), "verify", "--root", str(root)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(verify_proc.returncode, 0, verify_proc.stdout + verify_proc.stderr)

    def test_simplified_intake_one_message_flow_to_gates(self) -> None:
        caps = make_base_capabilities()
        inventory = {
            "files": {
                "course.md": {
                    "source_id": "S1",
                    "locator": "course.md",
                    "role": "course",
                    "file_type": "text",
                    "status": "indexed",
                },
                "td1.md": {
                    "source_id": "S2",
                    "locator": "td1.md",
                    "role": "td",
                    "file_type": "text",
                    "status": "indexed",
                },
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "POO"
            root.mkdir()
            form = intake.build_intake_form({}, inventory, caps, root=root, persist=True)
            self.assertEqual(form["inferred_module_name"], "POO")
            self.assertEqual(
                form["applicable_roles"],
                ["course_reader", "td_tp_reader", "reviewer", "final_checker"],
            )
            reply = (
                "accept suggestions, "
                "reviewer Alpha Deep high, "
                "strategy Excellence, "
                "execution interactive, "
                "language Arabic, "
                "professor messages: Focus on inheritance, "
                "exclusions: Serialization"
            )
            parsed = intake.parse_intake_reply(form, reply, {}, caps)
            self.assertEqual(parsed["unresolved_required"], [])
            self.assertEqual(parsed["conflicts"], [])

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
            self.assertEqual(validated["effective_settings"]["module_name"], "POO")
            self.assertEqual(validated["effective_settings"]["strategy"], "B")
            self.assertEqual(validated["effective_settings"]["output_language"], "arabic")
            self.assertEqual(validated["effective_settings"]["exclusions"], "Serialization")

            intake.init_approval_gates(root, execution=parsed["answers"]["execution"], revision=1)
            self.assertEqual(intake.get_gate_status(root)["current_gate"], "intake")


class TestEvidenceToMockIsolationAuditContracts(unittest.TestCase):
    def test_evidence_issue_categories_flow_directly_into_mock_isolation(self) -> None:
        from scripts import evidence

        math_finding = {
            "provenance": "instructor_correction",
            "verification_status": "verified",
            "issue_category": "math_error",
            "locator": "corr-2024.pdf p. 2 Ex 1",
            "original_claim": "det([[1,2],[3,4]]) = 2",
            "derivation_or_counterexample": "1*4 - 2*3 = 4 - 6 = -2",
            "corrected_response": "-2",
            "confidence": "high",
            "reviewer_disposition": "accepted",
        }
        logic_finding = {
            "provenance": "instructor_correction",
            "verification_status": "disputed",
            "issue_category": "logic_error",
            "locator": "corr-2024.pdf p. 3 Ex 2",
            "original_claim": "Converse holds without invertibility.",
            "counterexample": "Zero matrix satisfies the condition without being invertible.",
            "corrected_response": "Require invertibility before applying the converse.",
            "confidence": "high",
            "reviewer_disposition": "pending",
        }
        gen_finding = {
            "provenance": "generated",
            "verification_status": "awaiting_verification",
            "issue_category": "generated_unverified",
        }

        audit_res = mock_isolation.validate_correction_audit(
            {"qid": "2024-q1", "findings": [math_finding, logic_finding, gen_finding]}
        )
        self.assertTrue(audit_res["ok"], audit_res["violations"])
        self.assertEqual(
            audit_res["categories"],
            ["mathematical_error", "logical_error", "generated_awaiting_verification"],
        )

        # Missing evidence on math_error must still be rejected just like mathematical_error.
        incomplete_math = {
            "provenance": "instructor_correction",
            "verification_status": "verified",
            "issue_category": "math_error",
        }
        self.assertFalse(mock_isolation.validate_audit_finding(incomplete_math)["ok"])

        # generated_unverified must still reject verification_status="verified".
        bad_gen = {
            "provenance": "generated",
            "verification_status": "verified",
            "issue_category": "generated_unverified",
        }
        bad_gen_res = mock_isolation.validate_audit_finding(bad_gen)
        self.assertFalse(bad_gen_res["ok"])
        self.assertTrue(any(v["code"] == "awaiting_cannot_be_verified" for v in bad_gen_res["violations"]))

        # Long names from mock_isolation are also valid in evidence.VALID_AUDIT_STATUSES.
        for cat in ("mathematical_error", "logical_error", "generated_awaiting_verification"):
            self.assertIn(cat, evidence.VALID_AUDIT_STATUSES)

        # Badge rendering handles generated_unverified identically to generated_awaiting_verification.
        rendered = mock_isolation.render_study_solutions_md(
            [
                {
                    "task_id": "T02",
                    "title": "Practice",
                    "provenance": "generated",
                    "verification_status": "verified",
                    "issue_category": "generated_unverified",
                    "hints": ["Start from dimensions."],
                }
            ],
            solution_depth="max",
            answer_visibility="hints_and_answers",
        )
        self.assertIsNotNone(rendered)
        self.assertIn("Unverified — awaiting verification", rendered or "")


if __name__ == "__main__":
    unittest.main()
