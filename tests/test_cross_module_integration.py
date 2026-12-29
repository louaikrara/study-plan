"""End-to-end module workflows and legacy compatibility contracts."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import curriculum, intake, mock_isolation, queue_manager, schedule, subject_state
from scripts import checklist, checkpoints, evidence, inventory, progress, review_flow, synthesis, updates
from tests.sim_host import FakeClock, SimulatedHost
from tests.test_evidence import _make_stage1_payload
from tests.test_intake import make_base_capabilities

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestStudyPlanWorkflow(unittest.TestCase):
    def test_mixed_interactive_plan(self):
        self.run_subject(True, "interactive", "French")

    def test_course_only_autonomous_plan(self):
        self.run_subject(False, "autonomous", "Arabic")

    def run_subject(self, mixed, execution, language):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "Algebra"
        sources = {"Courses/Course Rank [رتبة].pdf": "course", "TD/TD 1.pdf": "td"}
        if mixed:
            sources["exams/final_2024.pdf"] = "exam"
        for loc in sources:
            path = root / loc
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"%PDF-1.4\n%" + loc.encode() + b"\n%%EOF\n")
        inv = inventory.scan_inventory(root, write=True)
        clock = FakeClock()
        host = SimulatedHost(make_base_capabilities(concurrency_cap=2), clock=clock)
        caps = host.discover_capabilities()
        form = intake.build_intake_form({}, inv, caps, root=root, persist=True)
        self.assertEqual(form["has_exams"], mixed)
        parsed = intake.parse_intake_reply(
            form, f"accept suggestions, execution {execution}, "
            f"language {language}, professor messages: Focus on Rank"
            + (", instructor continuity: same teacher" if mixed else ""), {}, caps)
        self.assertFalse(parsed["unresolved_required"])
        self.assertFalse(parsed["conflicts"])
        settings = intake.validate_model_and_consent(
            {**parsed["answers"], "roles": parsed["role_selections"]}, caps, parsed["grants"],
            consent=parsed["consent"], has_courses=form["has_courses"], has_td_tp=form["has_td_tp"],
            has_exams=mixed, needs_visual_escalation=form["needs_visual_escalation"])
        self.assertTrue(settings["ok"], settings["blockers"])
        profile = settings["effective_settings"]
        if mixed:
            profile["final_check_policy"] = "always"
        self.assertEqual(profile["output_language"], language.lower())
        state = root / ".exam-prep"
        subject_state.atomic_write_json(state / "student-profile.json", profile)
        intake.init_approval_gates(root, execution=execution)

        def approve(stage):
            if execution == "interactive":
                self.assertEqual(intake.get_gate_status(root)["current_gate"], stage)
                intake.approve_gate(root, stage, revision=1)

        approve("intake")
        items = [{"id": inv["files"][loc]["source_id"], "locator": loc, "role": role,
                  "content_class": "text", "pages": 2} for loc, role in sources.items()]
        queue = queue_manager.DispatchQueue(
            root, batches=queue_manager.plan_batches(items, has_exams=mixed),
            student_limit=profile["max_workers"], host_capacity=caps["concurrency_cap"],
            resource_limit=2, role_assignments={role: cfg["resolved"] for role, cfg in settings["resolved_roles"].items()
                                                if role.endswith("_reader") or role == "difficult_scan"})
        returns = []

        def spawn(claim):
            aid, bid = claim["attempt_id"], claim["batch_id"]
            role, assignment = claim["role"], claim["assignment"]
            record = host.spawn(aid, batch_id=bid, role=role, provider=assignment["provider"],
                                model_id=assignment["model_id"], effort=assignment["effort"])
            item = claim["batch"]["items"][0]
            loc = item["locator"]
            versions = {loc: inv["files"][loc]["sha256"]}
            span = {"source": loc, "pages": [1, 2]}
            if role == "exam_reader":
                payload = _make_stage1_payload(batch_id=bid, attempt_id=aid, source_versions=versions,
                                               relationships=[])
            else:
                checkpoints.register_attempt(root, attempt_id=aid, batch_id=bid, role=role, now=clock.now,
                                             assigned_spans=[span], expected_source_versions=versions)
                payload = {"schema_version": "1.2.0", "chunk_id": aid + "-1", "attempt_id": aid,
                           "batch_id": bid, "version": 1, "source_versions": versions,
                           "spans": [dict(span, disposition="extracted")]}
                entry = {"locator": loc, "source_id": item["id"],
                         "span": {"kind": "page", "start": 1, "end": 2}}
                if role == "course_reader":
                    payload["topics"] = [dict(entry, topic_id="rank", title="Rank", prerequisites=[],
                                              without_it="Without row reduction the student cannot count pivots to compute rank in TD 1.",
                                              required_methods=["gaussian_elimination"])]
                    payload["coverage"] = {"span_count": 1, "topic_count": 1}
                else:
                    payload["exercises"] = [dict(entry, exercise_id="TD1", title="Compute rank",
                                                 topic_ids=["rank"], exercise="Exercise 1")]
                    payload["coverage"] = {"span_count": 1, "exercise_count": 1}
                checkpoints.write_worker_chunk(root, aid, payload, owner_role="worker")
            host.complete(aid, result=payload, delay=1)
            return record

        queue.dispatch_available(spawn_fn=spawn, now=clock.now)
        while not queue.is_complete():
            clock.advance(1)
            self.assertLess(clock.now, 5)
            for event in host.poll_events():
                if event.event_type != "completed":
                    continue
                if event.role == "exam_reader":
                    result = evidence.validate_stage1_return(event.payload["result"])
                    self.assertTrue(result["valid"], result["repairs"])
                    returns.append(result)
                else:
                    checkpoints.close_attempt_success(root, event.attempt_id, now=clock.now)
                queue.on_terminal_event(event, now=clock.now, spawn_fn=spawn)
        self.assertEqual(host.peak_concurrency, 2)
        self.assertEqual(len(returns), int(mixed))
        course = curriculum.reconcile_material_findings(root, inventory=inv, write=True)
        self.assertIn("count pivots", course["topics"][0]["without_it"])
        approve("course_map")
        reconciled = evidence.reconcile_stage2(returns, inventory=inv, course_map=course, root=root, write=True)
        products = synthesis.synthesize_evidence(reconciled, course_map=course, profile=profile, root=root, write=True)
        approve("evidence_synthesis")
        helpers = Path(tmp.name) / "helpers"
        helpers.mkdir()
        for helper in (REPO_ROOT / "scripts").glob("*.py"):
            if helper.name not in {"schedule.py", "mock_isolation.py"}:
                (helpers / helper.name).write_bytes(helper.read_bytes())

        def run_cli(script, command, *options):
            result = subprocess.run([sys.executable, str(helpers / script), command, *options,
                                     "--root", str(root)], cwd=root, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return json.loads(result.stdout)

        run_cli("synthesis.py", "plan", "--write", "--json")
        plan = json.loads((state / "planning/study-plan.json").read_text(encoding="utf-8"))
        self.assertNotIn("strategy", plan)
        self.assertEqual(plan["plan_model"], "progressive")
        opt_topic_ids = [t["id"] for blk in plan["optional_topics"] for t in blk["tasks"]]
        self.assertEqual([t["id"] for t in plan["optional_tasks"]], opt_topic_ids)
        self.assertEqual({t["kind"] for t in plan["tasks"] + plan["optional_tasks"]},
                         {"read", "td_tp"} | ({"exam_practice"} if mixed else set()))
        brief = run_cli("synthesis.py", "brief", "--write", "--json")
        self.assertNotIn("strategy", brief)
        self.assertNotIn("strategy", brief["study_plan_summary"])
        self.assertEqual(brief["study_plan_summary"]["plan_model"], "progressive")
        self.assertEqual(brief["exam_guidance"]["professor_messages"], "Focus on Rank")
        if mixed:
            self.assertEqual(brief["effective_profile"]["instructor_continuity"], "same teacher")
        else:
            self.assertNotIn("instructor_continuity", brief["effective_profile"])
        dispatch = review_flow.prepare_planner_dispatch(root, brief=brief, capabilities=caps, write=True)

        def receive(role, assignment, request, reply):
            host.spawn(role, role=role, provider=assignment["provider"], model_id=assignment["model_id"],
                       effort=assignment["effort"], payload=request)
            host.complete(role, result=reply, delay=1)
            clock.advance(1)
            event, = [event for event in host.poll_events() if event.event_type == "completed"]
            return event.payload["result"]

        draft = receive(dispatch["role"], dispatch["resolved"], brief, {
            "author_role": "fresh_planner", "planning_mode": "simplified", "complete": True,
            "study_plan": plan, "omissions": [], "tradeoffs": ["Read before solving TD 1."],
        })
        approve("draft")
        bundle = review_flow.prepare_reviewer_bundle(
            root, draft=draft, student_requirements=profile, course_map=course, evidence_products=products,
            raw_subparts=reconciled["question_bank"], planner_context_id=dispatch["context_id"], write=True)
        from tests.publication_fixture import FIVE_AUDITS, READING_AUDIT
        review = receive("reviewer", settings["resolved_roles"]["reviewer"]["resolved"], bundle, {
            "audits": FIVE_AUDITS,
            "reading_minimality_audit": READING_AUDIT,
            "findings": [], "checked_evidence": [{"target": "rank", "ref": "TD 1 p. 1",
                                                 "check": "Rank exercise follows reading"}],
        })
        decision = review_flow.record_adjudication(root, review_output=review, decisions=[], draft=draft,
                                                   budget_free=True, write=True)
        self.assertFalse(decision["requires_rereview"])
        approve("adjudicated_plan")
        staged, _ = checklist.render_module_outputs(module_name="Algebra", study_plan=draft["study_plan"],
                                                    synthesis_products=products, root=root)
        self.assertTrue(checklist.validate_module_parity(staged["Algebra plan.md"], staged["Algebra plan mobile.txt"])["ok"])
        route = review_flow.decide_final_check_route(profile["final_check_policy"], draft_review_completed=True)
        if mixed:
            route = review_flow.decide_final_check_route("always", draft_review_completed=True)
            failed = review_flow.record_final_check_outcome(root, route_decision=route, outcome="timed_out")
            self.assertEqual(failed["status"], "unverified_final_check")
            approve("checklists")
            with self.assertRaisesRegex(ValueError, "unverified_final_check"):
                checklist.publish_module_outputs(root, module_name="Algebra", study_plan=plan,
                                                 synthesis_products=products)
            self.assertFalse((root / "Algebra plan.md").exists())
            review_flow.record_final_check_outcome(root, route_decision=route, outcome="retry_approved",
                                                   retry_approved=True)
        else:
            self.assertFalse(route["run_final_checker"])
        outcome = "passed"
        if mixed:
            retry = receive("final_checker", settings["resolved_roles"]["final_checker"]["resolved"],
                            staged, {"outcome": "passed"})
            outcome = retry["outcome"]
        checked = review_flow.record_final_check_outcome(root, route_decision=route, outcome=outcome)
        self.assertTrue(checked["overall_success"])

        check_path = state / "planning/final-check.json"
        saved = check_path.read_bytes()
        check_path.unlink()
        with self.assertRaisesRegex(ValueError, "final check"):
            checklist.publish_module_outputs(root, module_name="Algebra", study_plan=plan,
                                             synthesis_products=products)
        if mixed:
            missing = json.loads(check_path.read_bytes())["outcome"]
            self.assertEqual(missing["status"], "unverified_final_check")
            self.assertTrue(missing["retry_offered"])
            review_flow.record_final_check_outcome(root, route_decision=route, outcome="passed")
        else:
            check_path.write_bytes(saved)
        published = run_cli("checklist.py", "publish-module")
        self.assertEqual(published["include_report"], mixed)
        desktop = root / "Algebra plan.md"
        mobile = root / "Algebra plan mobile.txt"
        report = root / "Algebra exam patterns.md"
        self.assertEqual(report.exists(), mixed)
        md = desktop.read_text(encoding="utf-8")
        self.assertEqual(md, staged[desktop.name])
        self.assertIn("%5D.pdf#page=1", md)
        self.assertIn("TD%201.pdf#page=1", md)
        self.assertIn("Exercise 1", md)
        self.assertIs(progress.parse_essential_milestone_checked(md), False)
        self.assertIs(progress.parse_essential_milestone_checked(mobile.read_text(encoding="utf-8")), False)
        if mixed:
            self.assertIn("Essentiel — 80/20", md)
            self.assertIn("Au-delà du 80/20 — Vers l'excellence", md)
            self.assertIn("1/1", md)
            self.assertIn("final_2024.pdf#page=1", report.read_text(encoding="utf-8"))
        else:
            md_plain = md.replace("\u2066", "").replace("\u2069", "")
            self.assertIn("الأساسي — 80/20", md_plain)
            self.assertIn("ما بعد 80/20 — نحو التميز", md_plain)
            self.assertIn("ص.", md)
            self.assertNotIn("0/0", md)
        mobile.write_text(mobile.read_text(encoding="utf-8").replace("[ ]", "[x]", 1), encoding="utf-8")
        progress.apply_import(root)
        self.assertIn("T01", run_cli("checklist.py", "publish-module")["preserved_checked"])
        self.assertIn("[x]", desktop.read_text(encoding="utf-8"))
        self.assertEqual(run_cli("checklist.py", "progress"), ["T01"])
        before = desktop.read_bytes()
        self.assertTrue(run_cli("checklist.py", "verify")["ok"])
        self.assertEqual(desktop.read_bytes(), before)
        resumed = updates.rescan_and_plan(root)
        self.assertEqual(resumed["status"], "validated_no_new_agent_work")
        self.assertEqual(resumed["required_roles"], [])
        handoff = updates.build_handoff(root)["fields"]
        self.assertEqual(handoff["Subject"], "Algebra")
        self.assertIn("T01", handoff["Completed tasks"])
        self.assertIn(".exam-prep/planning/study-plan.json", handoff["Lookup references"])
        self.assertNotIn("Remaining time", handoff)
        self.assertNotIn("Exposure state", handoff)
        self.assertFalse((state / "tasks.json").exists())
        mobile.write_text("truncated", encoding="utf-8")
        damaged = updates.rescan_and_plan(root)
        self.assertEqual(damaged["status"], "validation_failed")
        self.assertEqual(mobile.read_text(encoding="utf-8"), "truncated")

    def test_zero_prior_knowledge_mastered_topic_and_inline_missing_foundation_lifecycle(self):
        from tests.publication_fixture import review_for_publication

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Trees"
            sources = {
                "Courses/Course 01 - Trees.pdf": "course",
                "TD/TD 01 - BST.pdf": "td",
                "Exams/final_2025.pdf": "exam",
            }
            for loc in sources:
                p = root / loc
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"%PDF-1.4\n%" + loc.encode() + b"\n%%EOF\n")

            inv = inventory.scan_inventory(root, write=True)
            caps = make_base_capabilities(concurrency_cap=2)
            form = intake.build_intake_form({}, inv, caps, root=root, persist=True)
            self.assertFalse(any(
                term in q["prompt"].lower()
                for q in form["questions"]
                for term in ("prior knowledge", "prior-knowledge", "already know", "mastered")
            ))

            # Student answers intake without mentioning mastered topics first; zero prior knowledge assumed
            parsed = intake.parse_intake_reply(
                form,
                "accept suggestions, execution autonomous, language English, instructor continuity: same teacher",
                {},
                caps,
            )
            validated = intake.validate_model_and_consent(
                {**parsed["answers"], "roles": parsed["role_selections"]},
                caps,
                parsed["grants"],
                consent=parsed["consent"],
                has_courses=form["has_courses"],
                has_td_tp=form["has_td_tp"],
                has_exams=True,
                needs_visual_escalation=form["needs_visual_escalation"],
            )
            self.assertTrue(validated["ok"], validated["blockers"])
            profile = validated["effective_settings"]
            state_dir = root / ".exam-prep"
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
            intake.init_approval_gates(root, execution="autonomous", revision=1)

            course_map = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "topic_id": "tree_terms",
                        "title": "Tree Terminology",
                        "source_id": inv["files"]["Courses/Course 01 - Trees.pdf"]["source_id"],
                        "locator": "Courses/Course 01 - Trees.pdf",
                        "pages": [1, 2],
                        "prerequisites": [],
                        "bridging_exercises": [
                            {
                                "source_id": inv["files"]["TD/TD 01 - BST.pdf"]["source_id"],
                                "locator": "TD/TD 01 - BST.pdf",
                                "pages": [1, 1],
                                "exercise": "Warm-up 1",
                                "title": "Label node, root, and child",
                            }
                        ],
                        "td_links": [],
                    },
                    {
                        "topic_id": "bst_insert",
                        "title": "BST Insertion",
                        "source_id": inv["files"]["Courses/Course 01 - Trees.pdf"]["source_id"],
                        "locator": "Courses/Course 01 - Trees.pdf",
                        "pages": [3, 8],
                        "prerequisites": ["tree_terms"],
                        "missing_foundations": [
                            {
                                "foundation": "pointer basics",
                                "detail": "Supplied materials skip pointer basics; review them before starting BST insertion.",
                                "dependent_task_kind": "td_tp",
                            }
                        ],
                        "td_links": [
                            {
                                "td_id": "td01-ex1",
                                "source_id": inv["files"]["TD/TD 01 - BST.pdf"]["source_id"],
                                "locator": "TD/TD 01 - BST.pdf",
                                "pages": [2, 2],
                                "exercise": "Exercise 1",
                            }
                        ],
                    },
                ],
            }
            subject_state.atomic_write_json(state_dir / "course-map.json", course_map)
            reconciled = {
                "assessments": [
                    {
                        "canonical_assessment_id": "ex-2025",
                        "sitting_id": "ex-2025",
                        "year": 2025,
                        "assessment_type": "final",
                        "instructor": "Prof A",
                        "syllabus_period": "2024-2025",
                        "readability": "readable",
                        "statement_sources": ["Exams/final_2025.pdf"],
                        "source_locator": "Exams/final_2025.pdf",
                    }
                ],
                "question_bank": [
                    {
                        "canonical_id": "q-2025-bst",
                        "canonical_assessment_id": "ex-2025",
                        "sitting_id": "ex-2025",
                        "year": 2025,
                        "family_id": "bst_insertion",
                        "pattern_label": "Trace BST insertion",
                        "topic_ids": ["bst_insert"],
                        "source_locator": "Exams/final_2025.pdf",
                        "pages": [1, 1],
                        "exercise": "Exercise 1",
                        "final_scope": "in_scope",
                    }
                ],
                "exclusions": [],
                "unreadable_sources": [],
            }
            products = synthesis.synthesize_evidence(reconciled, course_map=course_map, profile=profile, root=root, write=True)
            freq_before = json.loads(json.dumps(products["frequency_matrix"]))
            plan1 = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            review_for_publication(root, plan1)
            pub1 = checklist.publish_module_outputs(root, module_name="Trees", study_plan=plan1, synthesis_products=products)
            self.assertTrue(pub1["ok"])

            plan_md = (root / "Trees plan.md").read_text(encoding="utf-8")
            mob_txt = (root / "Trees plan mobile.txt").read_text(encoding="utf-8")
            self.assertLess(plan_md.index("1. Tree Terminology"), plan_md.index("2. BST Insertion"))
            self.assertIn("**Missing foundation:** Supplied materials skip pointer basics", plan_md)
            self.assertIn("Missing foundation: Supplied materials skip pointer basics", " ".join(mob_txt.split()))
            self.assertIn("pointer basics", plan_md.split("## Evidence gaps", 1)[1])

            # Parser ignores generated missing-foundation callout when importing progress
            t_read_id = next(t["id"] for t in plan1["tasks"] if t["topic_id"] == "tree_terms" and t["kind"] == "read")
            t_bridge_id = next(t["id"] for t in plan1["tasks"] if t["topic_id"] == "tree_terms" and t["kind"] == "bridging")
            (root / "Trees plan.md").write_text(
                plan_md.replace(f"- [ ] {t_read_id} ", f"- [x] {t_read_id} ", 1),
                encoding="utf-8",
            )
            imp = progress.apply_import(root)
            self.assertEqual(imp["merged_checked"], [t_read_id])
            self.assertEqual(imp["notes"], {})

            # Student mentions already knowing Tree Terminology in a later update
            upd_reply = intake.parse_intake_reply(form, "I already know Tree Terminology", profile, caps)
            self.assertEqual(upd_reply["answers"]["mastered_topics"], ["Tree Terminology"])
            profile2 = dict(profile, mastered_topics=upd_reply["answers"]["mastered_topics"])
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile2)

            upd = updates.rescan_and_plan(root)
            self.assertEqual(upd["classification"], "material")
            self.assertEqual(upd["sources_to_extract"], [])

            plan2 = synthesis.build_study_plan(
                products, course_map=course_map, profile=profile2, previous_plan=plan1, root=root, write=True
            )
            self.assertEqual(products["frequency_matrix"], freq_before)
            review_for_publication(root, plan2)
            pub2 = checklist.publish_module_outputs(root, module_name="Trees", study_plan=plan2, synthesis_products=products)
            plan_md2 = (root / "Trees plan.md").read_text(encoding="utf-8")
            self.assertIn(t_read_id, pub2["preserved_checked"])
            self.assertIn(f"- [x] {t_read_id} ", plan_md2)
            self.assertNotIn(f" {t_bridge_id} ", plan_md2)
            self.assertIn("2. BST Insertion", plan_md2)
            self.assertIn("**Missing foundation:** Supplied materials skip pointer basics", plan_md2)
            self.assertTrue(checklist.validate_module_parity(plan_md2, (root / "Trees plan mobile.txt").read_text(encoding="utf-8"))["ok"])

    def test_mastered_topic_with_disjoint_readings_preserves_checked_passage_justifications_and_recurrence(self):
        from tests.publication_fixture import review_for_publication

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Architecture"
            course_01 = "Courses/Course 01 [Binary].pdf"
            course_02 = "Courses/Course 02.pdf"
            td_01 = "TD/TD 01 [Bases].pdf"
            exam_2024 = "Exams/2024 exam.pdf"
            exam_2023 = "Exams/2023 exam.pdf"
            for loc in (course_01, course_02, td_01, exam_2024, exam_2023):
                p = root / loc
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"%PDF-1.4\n%" + loc.encode() + b"\n%%EOF\n")

            inv = inventory.scan_inventory(root, write=True)
            caps = make_base_capabilities(concurrency_cap=2)
            form = intake.build_intake_form({}, inv, caps, root=root, persist=True)
            parsed = intake.parse_intake_reply(
                form,
                "accept suggestions, execution autonomous, language English, instructor continuity: same teacher",
                {},
                caps,
            )
            validated = intake.validate_model_and_consent(
                {**parsed["answers"], "roles": parsed["role_selections"]},
                caps,
                parsed["grants"],
                consent=parsed["consent"],
                has_courses=form["has_courses"],
                has_td_tp=form["has_td_tp"],
                has_exams=True,
                needs_visual_escalation=form["needs_visual_escalation"],
            )
            self.assertTrue(validated["ok"], validated["blockers"])
            profile = validated["effective_settings"]
            profile["module_name"] = "Architecture"
            state_dir = root / ".exam-prep"
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
            intake.init_approval_gates(root, execution="autonomous", revision=1)

            c01_id = inv["files"][course_01]["source_id"]
            c02_id = inv["files"][course_02]["source_id"]
            td01_id = inv["files"][td_01]["source_id"]
            course_map = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "topic_id": "intro_bases",
                        "title": "Number bases",
                        "source_id": c01_id,
                        "locator": course_01,
                        "pages": [1, 3],
                        "passages": [
                            {
                                "passage_id": "radix-def",
                                "source_id": c01_id,
                                "locator": course_01,
                                "pages": [1, 3],
                                "section_heading": "Radix notation",
                                "justification": {
                                    "without_it": "SENTINEL_INTRO_BASES_RATIONALE: defines radix notation.",
                                },
                            }
                        ],
                        "prerequisites": [],
                        "td_links": [],
                    },
                    {
                        "topic_id": "binary_rep",
                        "title": "Binary representation",
                        "source_id": c01_id,
                        "locator": course_01,
                        "pages": [9, 20],
                        "prerequisites": ["intro_bases"],
                        "emphasized": True,
                        "passages": [
                            {
                                "passage_id": "bin-conv",
                                "source_id": c01_id,
                                "locator": course_01,
                                "pages": [9, 12],
                                "section_heading": "Binary conversion",
                                "justification": {
                                    "without_it": "SENTINEL_BIN_CONV_RATIONALE: division-remainder steps needed for practice.",
                                },
                            },
                            {
                                "passage_id": "twos-comp",
                                "source_id": c02_id,
                                "locator": course_02,
                                "pages": [3, 5],
                                "worked_example": "Worked Example 2.4: Two's complement",
                                "justification": {
                                    "without_it": "SENTINEL_TWOS_COMP_RATIONALE: signed subtraction steps.",
                                },
                            },
                        ],
                        "bridging_exercises": [
                            {
                                "bridge_id": "br-bin-5",
                                "source_id": td01_id,
                                "locator": td_01,
                                "pages": [1, 1],
                                "exercise": "Warm-up 1",
                                "title": "Convert 5 to binary",
                            }
                        ],
                        "td_links": [
                            {
                                "td_id": "td01-intro",
                                "source_id": td01_id,
                                "locator": td_01,
                                "pages": [1, 1],
                                "exercise": "Exercise 0",
                                "label": "Warm-up bases [intro]",
                                "role": "foundation",
                            },
                            {
                                "td_id": "td01-ex1",
                                "source_id": td01_id,
                                "locator": td_01,
                                "pages": [2, 2],
                                "exercise": "Exercise 1: Base conversions",
                                "subpart": "parts (a)-(c)",
                                "label": "Conversion binaire [ABR]",
                            },
                        ],
                        "missing_foundations": [
                            {
                                "foundation": "positional weights",
                                "detail": "Supplied materials skip positional weights; review before the exam task.",
                                "dependent_task_kind": "exam_practice",
                            }
                        ],
                    },
                ],
            }
            reconciled = {
                "assessments": [
                    {
                        "canonical_assessment_id": "ex-2024",
                        "sitting_id": "ex-2024",
                        "year": 2024,
                        "assessment_type": "final",
                        "instructor": "Prof A",
                        "syllabus_period": "2023-2025",
                        "readability": "readable",
                        "statement_sources": [exam_2024],
                        "source_locator": exam_2024,
                    },
                    {
                        "canonical_assessment_id": "ex-2023",
                        "sitting_id": "ex-2023",
                        "year": 2023,
                        "assessment_type": "final",
                        "instructor": "Prof A",
                        "syllabus_period": "2023-2025",
                        "readability": "readable",
                        "statement_sources": [exam_2023],
                        "source_locator": exam_2023,
                    },
                ],
                "question_bank": [
                    {
                        "canonical_id": "q-2024-1b",
                        "canonical_assessment_id": "ex-2024",
                        "sitting_id": "ex-2024",
                        "year": 2024,
                        "family_id": "signed_arith",
                        "pattern_label": "Signed arithmetic",
                        "topic_ids": ["binary_rep"],
                        "prompt": "Compute 8-bit two's complement sum and flag overflow.",
                        "action": "compute",
                        "technique": "two's complement",
                        "variant_id": "overflow",
                        "constraints": [],
                        "source_locator": exam_2024,
                        "pages": [2, 2],
                        "exercise": "Exercise 1",
                        "subpart": "part (b)",
                        "final_scope": "in_scope",
                    },
                    {
                        "canonical_id": "q-2023-1a",
                        "canonical_assessment_id": "ex-2023",
                        "sitting_id": "ex-2023",
                        "year": 2023,
                        "family_id": "signed_arith",
                        "pattern_label": "Signed arithmetic",
                        "topic_ids": ["binary_rep"],
                        "prompt": "Convert decimal values to 8-bit two's complement.",
                        "action": "convert",
                        "technique": "two's complement",
                        "variant_id": "overflow",
                        "constraints": [],
                        "source_locator": exam_2023,
                        "pages": [1, 1],
                        "exercise": "Exercise 1",
                        "subpart": "part (a)",
                        "final_scope": "in_scope",
                    },
                ],
                "exclusions": [],
                "unreadable_sources": [],
            }

            products = synthesis.synthesize_evidence(reconciled, course_map=course_map, profile=profile, root=root, write=True)
            freq_before = json.loads(json.dumps(products["frequency_matrix"]))
            plan1 = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            rec_before = json.loads(
                json.dumps(next(b["recurrence"] for b in plan1["core_topics"] if b["topic_id"] == "binary_rep"))
            )

            review_for_publication(root, plan1)
            pub1 = checklist.publish_module_outputs(
                root, module_name="Architecture", study_plan=plan1, synthesis_products=products
            )
            self.assertTrue(pub1["ok"])
            plan_md1 = (root / "Architecture plan.md").read_text(encoding="utf-8")
            mob_txt1 = (root / "Architecture plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("#page=9", plan_md1)
            self.assertIn("#page=3", plan_md1)
            self.assertIn("pp. 9–12, Binary conversion", plan_md1)
            self.assertIn("pp. 3–5, Worked Example 2.4: Two's complement", plan_md1)
            self.assertIn("Conversion binaire [ABR]", plan_md1)
            self.assertIn("**Missing foundation:** Supplied materials skip positional weights", plan_md1)
            self.assertIn("2/2 exams", plan_md1)
            self.assertTrue(checklist.validate_module_parity(plan_md1, mob_txt1)["ok"])

            t_intro_read = next(t for t in plan1["tasks"] if t["topic_id"] == "intro_bases" and t["kind"] == "read")
            t_p1 = next(t for t in plan1["tasks"] if t.get("passage_id") == "bin-conv")
            t_p2 = next(t for t in plan1["tasks"] if t.get("passage_id") == "twos-comp")
            t_bridge = next(t for t in plan1["tasks"] if t["kind"] == "bridging")
            t_found_td = next(t for t in plan1["tasks"] if t.get("item_id") == "td01-intro")
            t_core_td = next(t for t in plan1["tasks"] if t.get("item_id") == "td01-ex1")
            t_exam = next(t for t in plan1["tasks"] if t["kind"] == "exam_practice")

            # Simulate planner-authored justification referencing both skipped intro tasks and retained practice.
            course_map["topics"][1]["passages"][0]["justification"]["needed_by_task_ids"] = [
                t_bridge["id"],
                t_found_td["id"],
                t_core_td["id"],
                t_exam["id"],
            ]

            # Check only passage 1 on disk and import progress; callout must not become a note.
            (root / "Architecture plan.md").write_text(
                plan_md1.replace(f"- [ ] {t_p1['id']} ", f"- [x] {t_p1['id']} ", 1),
                encoding="utf-8",
            )
            imp = progress.apply_import(root)
            self.assertEqual(imp["merged_checked"], [t_p1["id"]])
            self.assertEqual(imp["notes"], {})

            # Declare mastery for both topics during a later update.
            upd_reply = intake.parse_intake_reply(
                form,
                "I already know Binary representation, Number bases",
                profile,
                caps,
            )
            self.assertEqual(
                upd_reply["answers"]["mastered_topics"],
                ["Binary representation", "Number bases"],
            )
            profile2 = dict(profile, mastered_topics=upd_reply["answers"]["mastered_topics"])
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile2)

            upd = updates.rescan_and_plan(root)
            self.assertEqual(upd["classification"], "material")
            self.assertEqual(upd["sources_to_extract"], [])

            plan2 = synthesis.build_study_plan(
                products, course_map=course_map, profile=profile2, previous_plan=plan1, root=root, write=True
            )
            on_disk2 = json.loads((state_dir / "planning" / "study-plan.json").read_text(encoding="utf-8"))
            all_ids2 = {t["id"] for t in on_disk2["tasks"] + on_disk2["optional_tasks"]}

            # Checked passage retains its exact ID and checked state; unchecked intro material is skipped.
            self.assertIn(t_p1["id"], all_ids2)
            p1_after = next(t for t in on_disk2["tasks"] if t["id"] == t_p1["id"])
            self.assertTrue(p1_after.get("checked"))
            self.assertEqual(p1_after["passage_id"], "bin-conv")
            for skipped in (t_intro_read, t_p2, t_bridge, t_found_td):
                self.assertNotIn(skipped["id"], all_ids2)
            # Retained non-foundation practice remains intact.
            self.assertIn(t_core_td["id"], all_ids2)
            self.assertIn(t_exam["id"], all_ids2)
            # Skipping all passages of a mastered topic must not fabricate missing_reading_evidence gaps.
            spurious_read_gaps = [
                g for g in on_disk2["gaps"]
                if g.get("kind") == "missing_reading_evidence"
                and g.get("target") in {"intro_bases", "binary_rep"}
            ]
            self.assertEqual(spurious_read_gaps, [])

            # Private justifications accurately track only retained passages and live dependent task IDs.
            just2 = on_disk2["reading_justifications"]
            self.assertEqual(set(just2.keys()), {t_p1["id"]})
            self.assertEqual(just2[t_p1["id"]]["needed_by_task_ids"], [t_core_td["id"], t_exam["id"]])
            self.assertIn("SENTINEL_BIN_CONV_RATIONALE", just2[t_p1["id"]]["without_it"])

            # Reviewer bundle exposes updated justifications and reading_minimality area.
            brief2 = synthesis.build_planner_brief(products, profile=profile2, study_plan=plan2, root=root, write=True)
            dispatch2 = review_flow.prepare_planner_dispatch(root, brief=brief2, capabilities=caps, revision=2, write=True)
            draft2 = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": plan2,
                "omissions": [],
                "tradeoffs": ["Mastered intro passages skipped while retaining checked passage."],
            }
            manifest = subject_state.StateManifest(root)
            st = manifest.load()
            st.setdefault("approvals", {})["draft"] = {"revision": 2, "status": "approved", "note": "ok"}
            manifest.save(st)
            bundle2 = review_flow.prepare_reviewer_bundle(
                root,
                draft=draft2,
                student_requirements=profile2,
                course_map=course_map,
                evidence_products=products,
                raw_subparts=[],
                revision=2,
                planner_context_id=dispatch2["context_id"],
                simplified_planning=True,
                write=True,
            )
            self.assertIn("reading_minimality", bundle2["review_instructions"]["challenge_areas"])
            self.assertNotIn("strategy_fit", bundle2["review_instructions"]["challenge_areas"])
            self.assertEqual(set(bundle2["reading_justifications"].keys()), {t_p1["id"]})
            self.assertEqual(
                bundle2["reading_justifications"][t_p1["id"]]["needed_by_task_ids"],
                [t_core_td["id"], t_exam["id"]],
            )

            # Historical recurrence stays untouched.
            self.assertEqual(products["frequency_matrix"], freq_before)
            rec_after = next(b["recurrence"] for b in on_disk2["core_topics"] if b["topic_id"] == "binary_rep")
            self.assertEqual(rec_after, rec_before)

            # Republish and verify desktop/mobile outputs, parity, inline gap, and zero leakage.
            review_for_publication(root, plan2)
            pub2 = checklist.publish_module_outputs(
                root, module_name="Architecture", study_plan=plan2, synthesis_products=products
            )
            self.assertTrue(pub2["ok"])
            self.assertIn(t_p1["id"], pub2["preserved_checked"])
            plan_md2 = (root / "Architecture plan.md").read_text(encoding="utf-8")
            mob_txt2 = (root / "Architecture plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn(f"- [x] {t_p1['id']} ", plan_md2)
            self.assertIn(f"[x] {t_p1['id']} ", mob_txt2)
            self.assertIn("pp. 9–12, Binary conversion", plan_md2)
            self.assertIn("#page=9", plan_md2)
            self.assertIn("Conversion binaire [ABR]", plan_md2)
            self.assertIn("2/2 exams", plan_md2)
            self.assertIn("**Missing foundation:** Supplied materials skip positional weights", plan_md2)
            self.assertIn("Missing foundation: Supplied materials skip positional weights", " ".join(mob_txt2.split()))
            for skipped in (t_intro_read, t_p2, t_bridge, t_found_td):
                self.assertNotIn(f" {skipped['id']} ", plan_md2)
                self.assertNotIn(f" {skipped['id']} ", mob_txt2)
            self.assertTrue(checklist.validate_module_parity(plan_md2, mob_txt2)["ok"])
            for fname in pub2["published_files"]:
                body = (root / fname).read_text(encoding="utf-8")
                self.assertNotIn("needed_by_task_ids", body)
                self.assertNotIn("without_it", body)
                for sentinel in (
                    "SENTINEL_INTRO_BASES_RATIONALE",
                    "SENTINEL_BIN_CONV_RATIONALE",
                    "SENTINEL_TWOS_COMP_RATIONALE",
                ):
                    self.assertNotIn(sentinel, body)

    def test_mastered_topic_legacy_single_read_upgrade_with_disjoint_passages_retains_checked_match(self):
        from tests.publication_fixture import review_for_publication

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Architecture"
            course_01 = "Courses/Course 01 [Binary].pdf"
            course_02 = "Courses/Course 02.pdf"
            exam_2024 = "Exams/2024 exam.pdf"
            for loc in (course_01, course_02, exam_2024):
                p = root / loc
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"%PDF-1.4\n%" + loc.encode() + b"\n%%EOF\n")

            inv = inventory.scan_inventory(root, write=True)
            c01_id = inv["files"][course_01]["source_id"]
            c02_id = inv["files"][course_02]["source_id"]
            course_map = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "topic_id": "binary_rep",
                        "title": "Binary representation",
                        "source_id": c01_id,
                        "locator": course_01,
                        "pages": [9, 20],
                        "prerequisites": [],
                        "emphasized": True,
                        "passages": [
                            {
                                "passage_id": "bin-conv",
                                "source_id": c01_id,
                                "locator": course_01,
                                "pages": [9, 12],
                                "section_heading": "Binary conversion",
                                "justification": {
                                    "without_it": "SENTINEL_LEGACY_BIN_CONV: radix steps required before exam task.",
                                },
                            },
                            {
                                "passage_id": "twos-comp",
                                "source_id": c02_id,
                                "locator": course_02,
                                "pages": [3, 5],
                                "worked_example": "Worked Example 2.4: Two's complement",
                                "justification": {
                                    "without_it": "SENTINEL_LEGACY_TWOS_COMP: signed subtraction steps.",
                                },
                            },
                        ],
                        "td_links": [],
                    }
                ],
            }
            reconciled = {
                "assessments": [
                    {
                        "canonical_assessment_id": "ex-2024",
                        "sitting_id": "ex-2024",
                        "year": 2024,
                        "assessment_type": "final",
                        "instructor": "Prof A",
                        "syllabus_period": "2023-2025",
                        "readability": "readable",
                        "statement_sources": [exam_2024],
                        "source_locator": exam_2024,
                    }
                ],
                "question_bank": [
                    {
                        "canonical_id": "q-2024-1b",
                        "canonical_assessment_id": "ex-2024",
                        "sitting_id": "ex-2024",
                        "year": 2024,
                        "family_id": "signed_arith",
                        "pattern_label": "Signed arithmetic",
                        "topic_ids": ["binary_rep"],
                        "prompt": "Compute 8-bit two's complement sum.",
                        "action": "compute",
                        "technique": "two's complement",
                        "variant_id": "overflow",
                        "constraints": [],
                        "source_locator": exam_2024,
                        "pages": [2, 2],
                        "exercise": "Exercise 1",
                        "subpart": "part (b)",
                        "final_scope": "in_scope",
                    }
                ],
                "exclusions": [],
                "unreadable_sources": [],
            }
            products = synthesis.synthesize_evidence(reconciled, course_map=course_map, write=False)
            freq_before = json.loads(json.dumps(products["frequency_matrix"]))
            prev_plan = {
                "schema_version": "1.2.0",
                "planning_mode": "simplified",
                "tasks": [
                    {
                        "id": "T07",
                        "task_key": "read:binary_rep",
                        "kind": "read",
                        "section": "core",
                        "topic_id": "binary_rep",
                        "title": "Read Binary representation",
                        "source_id": c01_id,
                        "source_locator": course_01,
                        "pages": [9, 12],
                    }
                ],
                "optional_tasks": [],
                "task_id_map": {"read:binary_rep": "T07"},
            }
            base = subject_state.ensure_state_dir(root)
            progress.save_progress(
                base,
                {
                    "schema_version": subject_state.SCHEMA_VERSION,
                    "exported_revision": 1,
                    "exported_checked": ["T07"],
                    "undo_revisions": {},
                    "undo_history": [],
                    "notes": {},
                    "conflicts": [],
                    "attempt_history": [],
                    "task_id_map": {"read:binary_rep": "T07"},
                },
            )
            profile = {
                "module_name": "Architecture",
                "output_language": "english",
                "mastered_topics": ["Binary representation"],
            }
            rebuilt = synthesis.build_study_plan(
                products,
                course_map=course_map,
                profile=profile,
                previous_plan=prev_plan,
                root=root,
                write=True,
            )
            reads = [t for t in rebuilt["tasks"] if t["kind"] == "read"]
            exam_tasks = [t for t in rebuilt["tasks"] if t["kind"] == "exam_practice"]
            self.assertEqual([t["id"] for t in reads], ["T07"])
            self.assertEqual(reads[0]["passage_id"], "bin-conv")
            self.assertTrue(reads[0].get("checked"))
            self.assertEqual(len(exam_tasks), 1)
            self.assertEqual(rebuilt["reading_justifications"].keys(), {"T07"})
            self.assertEqual(rebuilt["reading_justifications"]["T07"]["needed_by_task_ids"], [exam_tasks[0]["id"]])
            self.assertEqual(products["frequency_matrix"], freq_before)
            self.assertFalse(
                any(g.get("kind") == "missing_reading_evidence" for g in rebuilt["gaps"])
            )

            review_for_publication(root, rebuilt)
            pub = checklist.publish_module_outputs(
                root, module_name="Architecture", study_plan=rebuilt, synthesis_products=products
            )
            self.assertTrue(pub["ok"])
            self.assertIn("T07", pub["preserved_checked"])
            plan_md = (root / "Architecture plan.md").read_text(encoding="utf-8")
            mob_txt = (root / "Architecture plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("- [x] T07 ", plan_md)
            self.assertIn("[x] T07 ", mob_txt)
            self.assertIn("pp. 9–12, Binary conversion", plan_md)
            self.assertNotIn("Worked Example 2.4: Two's complement", plan_md)
            self.assertIn("1/1 exam", plan_md)
            self.assertTrue(checklist.validate_module_parity(plan_md, mob_txt)["ok"])
            for fname in pub["published_files"]:
                body = (root / fname).read_text(encoding="utf-8")
                self.assertNotIn("SENTINEL_LEGACY_BIN_CONV", body)
                self.assertNotIn("SENTINEL_LEGACY_TWOS_COMP", body)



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

        # 1. No-exam material batches route to course_reader / td_tp_reader with zero exam or solution_specialist workers.
        mat_batches = queue_manager.plan_batches(
            [
                {"id": "c1", "locator": "course.md", "pages": 2, "content_class": "text", "role": "course"},
                {"id": "td1", "locator": "td1.md", "pages": 2, "content_class": "text", "role": "td"},
            ],
            has_exams=False,
        )
        self.assertEqual(sorted(b["role"] for b in mat_batches), ["course_reader", "td_tp_reader"])
        self.assertFalse(hasattr(curriculum, "plan_td_tp_solution_batches"))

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
            self.assertNotIn("strategy", validated["effective_settings"])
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
