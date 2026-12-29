"""End-to-end tests for issue #23: module-named plan, mobile checklist, and exam patterns report."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.publication_fixture import review_for_publication
from scripts import checklist, inventory, markdown_lint, review_flow, subject_state, synthesis


class TestModuleOutputNames(unittest.TestCase):
    def test_exact_module_output_names_and_deliverable_classification(self) -> None:
        self.assertEqual(
            subject_state.module_output_names("POO", include_report=True),
            {
                "plan": "POO plan.md",
                "mobile": "POO plan mobile.txt",
                "report": "POO exam patterns.md",
            },
        )
        self.assertEqual(
            subject_state.module_output_names("POO", include_report=False),
            {
                "plan": "POO plan.md",
                "mobile": "POO plan mobile.txt",
            },
        )
        self.assertEqual(
            subject_state.module_output_names("Algèbre [S3]", include_report=True)["plan"],
            "Algèbre [S3] plan.md",
        )
        self.assertEqual(
            subject_state.module_output_names("البرمجة", include_report=True)["mobile"],
            "البرمجة plan mobile.txt",
        )

        self.assertTrue(subject_state.is_valid_deliverable_kind("POO plan.md"))
        self.assertTrue(subject_state.is_valid_deliverable_kind("POO plan mobile.txt"))
        self.assertTrue(subject_state.is_valid_deliverable_kind("POO exam patterns.md"))
        self.assertTrue(subject_state.is_known_deliverable_path("POO plan.md"))
        self.assertTrue(subject_state.is_known_deliverable_path("POO plan mobile.txt"))
        self.assertTrue(subject_state.is_known_deliverable_path("POO exam patterns.md"))
        self.assertFalse(subject_state.is_known_deliverable_path("notes/POO plan.md"))
        self.assertFalse(subject_state.is_valid_deliverable_kind(" plan.md"))

        for bad in ("", "   ", "POO/sub", "POO\\sub", "..", ".exam-prep"):
            with self.assertRaises(ValueError):
                subject_state.module_output_names(bad)


class TestMarkdownPdfPageTargets(unittest.TestCase):
    def test_pdf_page_targets_spaces_brackets_parens_and_non_latin_filenames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_rel = "Courses/Course 03 [S2] (v2) — محاضرة.pdf"
            md_rel = "TD/TD 04 [Héritage].md"
            (root / pdf_rel).parent.mkdir(parents=True, exist_ok=True)
            (root / pdf_rel).write_bytes(b"%PDF-1.4\n%%EOF\n")
            (root / md_rel).parent.mkdir(parents=True, exist_ok=True)
            (root / md_rel).write_text("# TD 04\n", encoding="utf-8")

            target = markdown_lint.encode_md_link_target(pdf_rel, page=12)
            self.assertIn("%20", target)
            self.assertIn("%5B", target)
            self.assertIn("%5D", target)
            self.assertIn("%28", target)
            self.assertIn("%29", target)
            self.assertTrue(target.endswith("#page=12"))

            link_md = markdown_lint.format_md_link(pdf_rel, label="Course 03 [S2]", page=12)
            self.assertEqual(link_md, f"[Course 03 (S2)]({target})")

            md_link = markdown_lint.format_md_link(md_rel, label="TD 04")
            body = (
                "# POO\n\n"
                f"- [ ] Read {link_md} — pp. 12–18\n"
                f"- [ ] Solve {md_link} — exercises 2 and 3\n"
            )
            res = markdown_lint.lint_markdown(body, doc_name="POO plan.md", root=root)
            self.assertTrue(res["ok"], res["violations"])
            self.assertEqual(len(res["links"]), 2)

            # Invalid fragments & non-PDF page fragment & missing file
            for bad_link, label in [
                (f"[bad]({markdown_lint.encode_md_link_target(pdf_rel)}#page=0)", "zero page"),
                (f"[bad]({markdown_lint.encode_md_link_target(pdf_rel)}#page=abc)", "non-numeric page"),
                (f"[bad]({markdown_lint.encode_md_link_target(pdf_rel)}#section=1)", "unsupported fragment"),
                (f"[bad]({markdown_lint.encode_md_link_target(md_rel)}#page=2)", "page on non-pdf"),
                ("[bad](Missing%20File.pdf#page=1)", "missing file"),
            ]:
                bad_res = markdown_lint.lint_markdown(f"# POO\n\n- [ ] {bad_link}\n", doc_name="POO plan.md", root=root)
                self.assertFalse(bad_res["ok"], f"Expected failure for {label}")

            # Fenced code allowed in module exam patterns report, disallowed in module plan
            fenced = "# POO\n\n```text\nhello\n```\n"
            self.assertTrue(markdown_lint.lint_markdown(fenced, doc_name="POO exam patterns.md", root=root)["ok"])
            self.assertFalse(markdown_lint.lint_markdown(fenced, doc_name="POO plan.md", root=root)["ok"])


def _build_poo_fixture(root: Path, *, with_exams: bool = True, unusable_only: bool = False) -> tuple[dict, dict, dict]:
    """Create real local source files (with spaces, brackets, non-Latin text) and reconciled synthesis products."""
    course_file = "Courses/Course 03 [OOP] — محاضرة.pdf"
    td_file = "TD/TD 04 [Héritage].pdf"
    exam_2023 = "Exams/2023 exam [Final].pdf"
    exam_2025 = "Exams/2025 exam (S1).pdf"
    exam_scan = "Exams/2024 scan unreadable.pdf"

    for rel in [course_file, td_file] + ([exam_2023, exam_2025, exam_scan] if with_exams else []):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.4\n%%EOF\n")

    course_map = {
        "schema_version": "1.2.0",
        "topics": [
            {
                "topic_id": "inheritance",
                "title": "Inheritance",
                "source_id": "S1",
                "locator": course_file,
                "pages": [12, 18],
                "prerequisites": [],
                "emphasized": True,
                "td_links": [
                    {
                        "td_id": "td04-ex2-3",
                        "source_id": "S2",
                        "locator": td_file,
                        "pages": [2, 3],
                        "exercise": "exercises 2 and 3",
                    }
                ],
            },
            {
                "topic_id": "exceptions",
                "title": "Exceptions",
                "source_id": "S1",
                "locator": "",  # intentionally missing reading reference
                "prerequisites": ["inheritance"],
                "excluded": True,
                "exclusion_reason": "excluded by professor message",
                "td_links": [],
            },
        ],
    }

    if not with_exams:
        reconciled = {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []}
        products = synthesis.synthesize_evidence(reconciled, course_map=course_map, write=False)
        return course_map, products, {"module_name": "POO", "strategy": "80/20"}

    if unusable_only:
        reconciled = {
            "assessments": [
                {
                    "canonical_assessment_id": "scan-2024",
                    "sitting_id": "scan-2024",
                    "year": 2024,
                    "assessment_type": "final",
                    "instructor": "Prof A",
                    "syllabus_period": "2024-2025",
                    "readability": "unreadable",
                    "statement_sources": [exam_scan],
                    "source_locator": exam_scan,
                    "source_ids": ["S5"],
                }
            ],
            "question_bank": [],
            "exclusions": [],
            "unreadable_sources": [exam_scan],
        }
        products = synthesis.synthesize_evidence(reconciled, course_map=course_map, write=False)
        return course_map, products, {"module_name": "POO", "strategy": "80/20"}

    assessments = []
    questions = []
    for idx, yr in enumerate([2020, 2021, 2022, 2023, 2024, 2025], start=1):
        loc = exam_2023 if yr <= 2023 else exam_2025
        assessments.append({
            "canonical_assessment_id": f"ex-{yr}",
            "sitting_id": f"ex-{yr}",
            "year": yr,
            "assessment_type": "final",
            "instructor": "Prof A",
            "syllabus_period": "2020-2025",
            "readability": "readable",
            "statement_sources": [loc],
            "source_locator": loc,
        })
        if yr in {2020, 2021, 2022, 2023, 2025}:
            questions.append({
                "canonical_id": f"q-{yr}-ovr",
                "canonical_assessment_id": f"ex-{yr}",
                "sitting_id": f"ex-{yr}",
                "year": yr,
                "family_id": "method_overriding",
                "pattern_label": "Method overriding",
                "topic_ids": ["inheritance"],
                "prompt": "Trace dynamic dispatch of an overridden method across subclasses.",
                "action": "trace",
                "technique": "dynamic dispatch",
                "variant_id": "base" if yr != 2025 else "polymorphic_array",
                "constraints": ["no instanceof"] if yr == 2025 else [],
                "source_locator": loc,
                "pages": [4, 4] if yr == 2023 else [2, 3],
                "exercise": "exercise 2" if yr == 2023 else "exercise 1",
                "subpart": "parts 2–3" if yr == 2025 else "",
                "final_scope": "in_scope",
            })
        if yr in {2021, 2022, 2023, 2025}:
            questions.append({
                "canonical_id": f"q-{yr}-ctor",
                "canonical_assessment_id": f"ex-{yr}",
                "sitting_id": f"ex-{yr}",
                "year": yr,
                "family_id": "constructor_order",
                "topic_ids": ["inheritance"],
                "prompt": "Determine constructor invocation order in a multi-level hierarchy.",
                "action": "determine",
                "technique": "constructor chaining",
                "variant_id": "super_chain",
                "constraints": [],
                "source_locator": loc if yr != 2021 else "",  # intentionally missing locator
                "pages": [5, 5],
                "exercise": "exercise 3",
                "final_scope": "in_scope",
            })
        if yr in {2022, 2024}:
            questions.append({
                "canonical_id": f"q-{yr}-exc",
                "canonical_assessment_id": f"ex-{yr}",
                "sitting_id": f"ex-{yr}",
                "year": yr,
                "family_id": "checked_exceptions",
                "topic_ids": ["exceptions"],
                "prompt": "Explain propagation of checked exceptions across try/catch/finally.",
                "action": "explain",
                "technique": "exception propagation",
                "variant_id": "finally_return",
                "constraints": [],
                "source_locator": exam_2023,
                "pages": [6, 6],
                "exercise": "exercise 4",
                "final_scope": "excluded",
                "exclusion_reason": "excluded by professor message",
                "excluded_by_guidance": True,
            })

    reconciled = {
        "assessments": assessments,
        "question_bank": questions,
        "exclusions": [],
        "unreadable_sources": [exam_scan],
    }
    products = synthesis.synthesize_evidence(
        reconciled,
        course_map=course_map,
        family_overrides={
            "method_overriding": {"label": "Method overriding", "topic_ids": ["inheritance"]},
            "constructor_order": {"label": "Constructor order", "topic_ids": ["inheritance"]},
            "checked_exceptions": {
                "label": "Checked exceptions",
                "topic_ids": ["exceptions"],
                "excluded": True,
                "excluded_by_guidance": True,
                "exclusion_reason": "excluded by professor message",
            },
        },
        profile={
            "module_name": "POO",
            "strategy": "80/20",
            "exam_guidance": {
                "emphasized_topics": ["inheritance"],
                "excluded_topics": ["exceptions"],
                "exam_format": "Written 2-hour coding & trace",
                "instructor_notes": "Focus on inheritance tracing; exceptions excluded this sitting.",
            },
        },
        write=False,
    )
    return course_map, products, {
        "module_name": "POO",
        "strategy": "80/20",
        "exam_guidance": {
            "emphasized_topics": ["inheritance"],
            "excluded_topics": ["exceptions"],
            "exam_format": "Written 2-hour coding & trace",
            "instructor_notes": "Focus on inheritance tracing; exceptions excluded this sitting.",
        },
    }


class TestModuleExamPatternsReport(unittest.TestCase):
    def test_report_includes_required_fields_links_variants_and_distinguishes_guidance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, products, profile = _build_poo_fixture(root, with_exams=True)
            report = synthesis.render_module_exam_patterns_md(
                products,
                module_name="POO",
                exam_guidance=profile["exam_guidance"],
                root=root,
                write=False,
            )
            lint = markdown_lint.lint_markdown(report, doc_name="POO exam patterns.md", root=root)
            self.assertTrue(lint["ok"], lint["violations"])
            self.assertIn("Method overriding", report)
            self.assertIn("5/6", report)
            self.assertIn("4/6", report)
            self.assertIn("2020", report)
            self.assertIn("2025", report)
            self.assertIn("polymorphic_array", report)
            self.assertIn("Trace dynamic dispatch", report)
            self.assertIn("Priority:", report)
            self.assertIn("#page=4", report)
            self.assertIn("parts 2–3", report)
            self.assertIn("2023%20exam%20%5BFinal%5D.pdf", report)
            self.assertIn("Missing reference", report)
            # Guidance strictly separated from historical frequency
            self.assertIn("Historical evidence", report)
            self.assertIn("Upcoming exam guidance", report)
            self.assertIn("excluded by professor message", report)
            self.assertIn("2/6", report)  # historical frequency of exceptions preserved!
            self.assertNotIn(".exam-prep/", report)

    def test_report_omitted_for_no_exam_and_explains_gap_for_unusable_papers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, no_exam_products, _ = _build_poo_fixture(root, with_exams=False)
            with self.assertRaises(ValueError):
                synthesis.render_module_exam_patterns_md(
                    no_exam_products,
                    module_name="POO",
                    root=root,
                    write=False,
                )

            _, unusable_products, _ = _build_poo_fixture(root, with_exams=True, unusable_only=True)
            gap_report = synthesis.render_module_exam_patterns_md(
                unusable_products,
                module_name="POO",
                root=root,
                write=False,
            )
            self.assertIn("unreadable", gap_report.lower())
            self.assertIn("denominator", gap_report.lower())
            self.assertNotIn("0/0", gap_report)
            self.assertNotIn(".exam-prep/", gap_report)


class TestModulePublication(unittest.TestCase):
    def test_review_and_effective_policy_are_required_even_after_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course, products, _ = _build_poo_fixture(root, with_exams=False)
            plan = synthesis.build_study_plan(products, course_map=course)
            base = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO")
            review_for_publication(root, plan)

            def publish():
                return checklist.publish_module_outputs(root, module_name="POO", study_plan=plan,
                                                        synthesis_products=products)

            published = publish()
            before = {name: (root / name).read_bytes() for name in published["published_files"]}
            for policy in ("always", "automatic", "scripts_only"):
                profile = {"final_check_policy": policy, "risk_signals": {"uncertain_coverage": True}}
                subject_state.atomic_write_json(base / "student-profile.json", profile)
                with self.assertRaises(ValueError):
                    publish()
                self.assertEqual(before, {name: (root / name).read_bytes() for name in before})
            for policy in ("always", "automatic", "scripts_only"):
                subject_state.atomic_write_json(base / "student-profile.json", dict(profile, final_check_policy=policy))
                route = review_flow.decide_final_check_route(policy, risk_signals=profile["risk_signals"])
                review_flow.record_final_check_outcome(root, route_decision=route, outcome="passed")
                self.assertTrue(publish()["ok"])
            record = json.loads((base / "planning/decisions.json").read_text(encoding="utf-8"))
            del record["reading_minimality_audit"]["shorten_passage"]
            subject_state.atomic_write_json(base / "planning/decisions.json", record)
            with self.assertRaisesRegex(ValueError, "shorten_passage"):
                publish()
            (base / "planning/decisions.json").unlink()
            with self.assertRaisesRegex(ValueError, "draft review"):
                publish()
            review_for_publication(root, plan)
            subject_state.StateManifest(root).update(gate_revision=2)
            with self.assertRaisesRegex(ValueError, "revision"):
                publish()

    def test_plan_built_before_legacy_import_does_not_inherit_unrelated_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course, products, _ = _build_poo_fixture(root, with_exams=False)
            plan = synthesis.build_study_plan(products, course_map=course)
            base = subject_state.ensure_state_dir(root)
            subject_state.atomic_write_json(base / "tasks.json", {"tasks": [
                {"id": "T01", "checked": True, "title": "Vectors", "notes": ["old note"]}]})
            review_for_publication(root, plan)
            for _ in range(2):
                checklist.publish_module_outputs(root, module_name="POO", study_plan=plan,
                                                 synthesis_products=products)
                text = (root / "POO plan.md").read_text(encoding="utf-8")
                self.assertNotIn("[x] T01", text)
                self.assertNotIn("old note", text)
                self.assertIn("old note", (base / "student-notes.md").read_text(encoding="utf-8"))

    def test_unowned_late_destination_blocks_entire_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course, products, _ = _build_poo_fixture(root, with_exams=True)
            plan = synthesis.build_study_plan(products, course_map=course)
            inventory.scan_inventory(root, write=True)
            target = root / "POO exam patterns.md"
            target.write_text("student work", encoding="utf-8")
            review_for_publication(root, plan)
            with self.assertRaises(subject_state.LocatorCollisionError):
                checklist.publish_module_outputs(root, module_name="POO", study_plan=plan,
                                                 synthesis_products=products)
            self.assertEqual(target.read_text(encoding="utf-8"), "student work")
            self.assertFalse((root / "POO plan.md").exists())
            self.assertFalse((root / ".exam-prep/history").exists())
            self.assertNotIn(target.name, inventory.scan_inventory(root, write=True)["files"])
            with self.assertRaises(subject_state.LocatorCollisionError):
                checklist.publish_module_outputs(root, module_name="POO", study_plan=plan,
                                                 synthesis_products=products)
            self.assertEqual(target.read_text(encoding="utf-8"), "student work")

    def test_publish_three_outputs_recurrence_line_links_and_mobile_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_poo_fixture(root, with_exams=True)
            plan_data = synthesis.build_study_plan(
                products,
                strategy="80/20",
                course_map=course_map,
                exam_guidance=profile["exam_guidance"],
                profile=profile,
            )
            # Keep an unrelated file to verify protection
            unrelated = root / "personal notes.txt"
            unrelated.write_text("do not touch\n", encoding="utf-8")
            # Snapshot original source bytes
            course_path = root / "Courses/Course 03 [OOP] — محاضرة.pdf"
            orig_bytes = course_path.read_bytes()

            review_for_publication(root, plan_data)
            result = checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=plan_data,
                synthesis_products=products,
                exam_guidance=profile["exam_guidance"],
            )
            self.assertTrue(result["ok"])
            self.assertEqual(
                set(result["published_files"]),
                {"POO plan.md", "POO plan mobile.txt", "POO exam patterns.md"},
            )
            # Verify exact root student-facing files (ignoring source dirs & unrelated file)
            root_files = {p.name for p in root.iterdir() if p.is_file()}
            self.assertEqual(
                root_files,
                {"POO plan.md", "POO plan mobile.txt", "POO exam patterns.md", "personal notes.txt"},
            )
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "do not touch\n")
            self.assertEqual(course_path.read_bytes(), orig_bytes)

            plan_md = (root / "POO plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
            report_md = (root / "POO exam patterns.md").read_text(encoding="utf-8")

            # Progressive two-section layout, continuous numbering, no strategy in title, framed manual milestone
            self.assertEqual(plan_md.splitlines()[0], "# POO Study Plan")
            self.assertEqual(mobile_txt.splitlines()[0], "POO Study Plan")
            self.assertIn("## Essential — 80/20", plan_md)
            self.assertIn("## Beyond 80/20 — Road to Excellence", plan_md)
            self.assertIn("Essential — 80/20", mobile_txt)
            self.assertIn("Beyond 80/20 — Road to Excellence", mobile_txt)
            self.assertNotIn("Optional work", plan_md)
            self.assertNotIn("Optional work", mobile_txt)
            milestone_md_block = (
                "---\n\n"
                "- [ ] Essential — 80/20 complete (stop here or continue with Beyond 80/20 — Road to Excellence below)\n\n"
                "---"
            )
            milestone_txt_block = (
                "----------------------------\n"
                "[ ] Essential — 80/20 complete\n"
                "    Stop here or continue below.\n"
                "----------------------------"
            )
            self.assertIn(milestone_md_block, plan_md)
            self.assertIn(milestone_txt_block, mobile_txt)
            self.assertLess(plan_md.index("## Essential — 80/20"), plan_md.index(milestone_md_block))
            self.assertLess(plan_md.index(milestone_md_block), plan_md.index("## Beyond 80/20 — Road to Excellence"))
            self.assertLess(mobile_txt.index("Essential — 80/20"), mobile_txt.index(milestone_txt_block))
            self.assertLess(mobile_txt.index(milestone_txt_block), mobile_txt.index("Beyond 80/20 — Road to Excellence"))

            # Short recurrence line sits immediately between topic heading and first checkbox
            plan_lines = plan_md.splitlines()
            inh_idx = next(i for i, ln in enumerate(plan_lines) if ln.startswith("### ") and "Inheritance" in ln)
            non_empty_after = [ln for ln in plan_lines[inh_idx + 1 :] if ln.strip()]
            self.assertIn("**5/6 exams**", non_empty_after[0])
            self.assertIn("Method overriding 5×", non_empty_after[0])
            self.assertIn("Constructor order 4×", non_empty_after[0])
            self.assertTrue(non_empty_after[1].startswith("- [ ] T"), f"Expected checkbox right after recurrence line, got: {non_empty_after[1]!r}")

            # Validated local Markdown links with PDF page jumps and encoded spaces/brackets/non-Latin
            self.assertIn("#page=12", plan_md)
            self.assertIn("pp. 12–18", plan_md)
            self.assertIn("exercises 2 and 3", plan_md)
            self.assertIn("Course%2003%20%5BOOP%5D", plan_md)
            self.assertTrue(markdown_lint.lint_markdown(plan_md, doc_name="POO plan.md", root=root)["ok"])
            self.assertTrue(markdown_lint.lint_markdown(report_md, doc_name="POO exam patterns.md", root=root)["ok"])

            # Mobile plain-text parity: no Markdown links, intact literal brackets & Arabic, same task order/status
            self.assertNotIn("](", mobile_txt)
            self.assertIn("Courses/Course 03 [OOP] — محاضرة.pdf", mobile_txt)
            self.assertIn("pp. 12–18", mobile_txt)
            self.assertIn("exercises 2 and 3", mobile_txt)
            parity = checklist.validate_module_parity(plan_md, mobile_txt, raise_on_error=True)
            self.assertTrue(parity["ok"])
            self.assertGreater(parity["count"], 0)

            # Internal artifacts remain private
            for content in (plan_md, mobile_txt, report_md):
                self.assertNotIn(".exam-prep/", content)

    def test_no_papers_omits_report_and_unusable_papers_explain_gap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_poo_fixture(root, with_exams=False)
            plan_data = synthesis.build_study_plan(
                products, strategy="80/20", course_map=course_map, profile=profile
            )
            review_for_publication(root, plan_data)
            res = checklist.publish_module_outputs(
                root,
                module_name="Algèbre",
                study_plan=plan_data,
                synthesis_products=products,
            )
            self.assertEqual(
                set(res["published_files"]),
                {"Algèbre plan.md", "Algèbre plan mobile.txt"},
            )
            self.assertFalse((root / "Algèbre exam patterns.md").exists())
            plan_md = (root / "Algèbre plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "Algèbre plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("unavailable", plan_md.lower())
            self.assertIn("unavailable", mobile_txt.lower())
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_poo_fixture(root, with_exams=True, unusable_only=True)
            plan_data = synthesis.build_study_plan(
                products, strategy="80/20", course_map=course_map, profile=profile
            )
            review_for_publication(root, plan_data)
            res = checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=plan_data,
                synthesis_products=products,
            )
            self.assertEqual(
                set(res["published_files"]),
                {"POO plan.md", "POO plan mobile.txt", "POO exam patterns.md"},
            )
            plan_md = (root / "POO plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
            report_md = (root / "POO exam patterns.md").read_text(encoding="utf-8")
            for text in (plan_md, mobile_txt, report_md):
                self.assertIn("unreadable", text.lower())
                self.assertNotIn("0/0", text)
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

    def test_preserves_legacy_progress_suppresses_owned_obsolete_and_protects_unowned_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_poo_fixture(root, with_exams=True)
            plan_data = synthesis.build_study_plan(
                products,
                strategy="80/20",
                course_map=course_map,
                exam_guidance=profile["exam_guidance"],
                profile=profile,
            )
            first_tid = plan_data["tasks"][0]["id"]

            # Seed legacy progress in STUDY_CHECKLIST.md (owned) and an obsolete STUDY_SOLUTIONS.md (owned)
            # plus an UNOWNED STUDY_PLAN.md that must NOT be deleted!
            reg = subject_state.ArtifactRegistry(root)
            for fname, aid in [
                ("STUDY_CHECKLIST.md", "leg-chk"),
                ("STUDY_CHECKLIST_MOBILE.txt", "leg-mob"),
                ("STUDY_SOLUTIONS.md", "leg-sol"),
                ("EXAM_PATTERNS.md", "leg-pat"),
                ("STUDY_MOCK_m1.md", "leg-mock"),
                ("STUDY_MARKING_m1.md", "leg-mark"),
            ]:
                p = root / fname
                content = f"# Legacy\n\n- [x] {first_tid} (10 min) {plan_data['tasks'][0]['title']}\n" if fname == "STUDY_CHECKLIST.md" else "# Legacy\n"
                p.write_text(content, encoding="utf-8")
                reg.register(
                    artifact_id=aid,
                    kind=fname,
                    revision=1,
                    locator=fname,
                    sha256=subject_state.sha256_file(p),
                    status="active",
                )
            unowned_plan = root / "STUDY_PLAN.md"
            unowned_plan.write_text("# My own unrelated notes\n", encoding="utf-8")

            review_for_publication(root, plan_data)
            res = checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=plan_data,
                synthesis_products=products,
                exam_guidance=profile["exam_guidance"],
            )
            self.assertTrue(res["ok"])
            # Legacy checked task ID preserved in BOTH new plan and mobile checklist!
            plan_md = (root / "POO plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn(f"- [x] {first_tid} ", plan_md)
            self.assertIn(f"[x] {first_tid} ", mobile_txt)
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

            # Owned obsolete outputs removed from root and archived privately under .exam-prep/archive/
            for obs in (
                "STUDY_CHECKLIST.md",
                "STUDY_CHECKLIST_MOBILE.txt",
                "STUDY_SOLUTIONS.md",
                "EXAM_PATTERNS.md",
                "STUDY_MOCK_m1.md",
                "STUDY_MARKING_m1.md",
            ):
                self.assertFalse((root / obs).exists(), f"Expected obsolete owned file {obs} to be removed")
            self.assertEqual(len(res["retired_outputs"]), 6)
            archive_files = list((root / ".exam-prep" / "archive").rglob("*"))
            self.assertTrue(any(f.name == "STUDY_SOLUTIONS.md" for f in archive_files))
            self.assertTrue(any(f.name == "STUDY_CHECKLIST.md" for f in archive_files))

            # Unowned file MUST remain untouched and reported
            self.assertTrue(unowned_plan.is_file())
            self.assertEqual(unowned_plan.read_text(encoding="utf-8"), "# My own unrelated notes\n")
            self.assertIn("STUDY_PLAN.md", res["protected_unowned_files"])

    def test_missing_reference_flagged_and_cli_publish_module_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_poo_fixture(root, with_exams=True)
            # Add an in-scope topic with a missing/non-existent source file
            course_map["topics"].append({
                "topic_id": "streams",
                "title": "Streams",
                "source_id": "S9",
                "locator": "Courses/DoesNotExist.pdf",
                "pages": [3, 5],
                "prerequisites": [],
                "td_links": [{"td_id": "practice", "locator": "Courses/DoesNotExist.pdf", "exercise": "Trace a stream"}],
            })
            plan_data = synthesis.build_study_plan(
                products,
                strategy="Excellence",
                course_map=course_map,
                exam_guidance=profile["exam_guidance"],
                profile=profile,
            )
            state_dir = root / ".exam-prep"
            (state_dir / "planning").mkdir(parents=True, exist_ok=True)
            (state_dir / "synthesis").mkdir(parents=True, exist_ok=True)
            (state_dir / "student-profile.json").write_text(json.dumps(profile), encoding="utf-8")
            (state_dir / "planning" / "study-plan.json").write_text(json.dumps(plan_data), encoding="utf-8")
            for key, fname in synthesis.SYNTHESIS_FILENAMES.items():
                (state_dir / "synthesis" / fname).write_text(json.dumps(products[key]), encoding="utf-8")

            review_for_publication(root, plan_data)
            proc = subprocess.run(
                [sys.executable, "scripts/checklist.py", "publish-module", "--root", str(root)],
                cwd=Path(__file__).resolve().parent.parent,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(
                set(payload["published_files"]),
                {"POO plan.md", "POO plan mobile.txt", "POO exam patterns.md"},
            )
            plan_md = (root / "POO plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("Missing reference", plan_md)
            self.assertIn("Missing reference", mobile_txt)
            self.assertNotIn("DoesNotExist.pdf)", plan_md)

    def test_edge_cases_parity_violations_collision_inventory_and_transition_to_no_exam(self) -> None:
        from scripts import inventory

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_poo_fixture(root, with_exams=True)
            plan_data = synthesis.build_study_plan(
                products,
                strategy="80/20",
                course_map=course_map,
                exam_guidance=profile["exam_guidance"],
                profile=profile,
            )
            # First publish with exams -> 3 files
            review_for_publication(root, plan_data)
            res1 = checklist.publish_module_outputs(
                root,
                module_name="البرمجة [S2]",
                study_plan=plan_data,
                synthesis_products=products,
                exam_guidance=profile["exam_guidance"],
            )
            self.assertEqual(
                set(res1["published_files"]),
                {"البرمجة [S2] plan.md", "البرمجة [S2] plan mobile.txt", "البرمجة [S2] exam patterns.md"},
            )
            # Inventory scan ignores generated module deliverables
            inv = inventory.scan_inventory(root, write=True)
            for out_name in res1["published_files"]:
                self.assertNotIn(out_name, inv["files"])

            # Parity detects flipped status, reordered tasks, Markdown link in mobile, and .exam-prep/ leak
            plan_md = (root / "البرمجة [S2] plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "البرمجة [S2] plan mobile.txt").read_text(encoding="utf-8")
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])
            self.assertFalse(checklist.validate_module_parity(plan_md, mobile_txt.replace("[ ] T01", "[x] T01", 1))["ok"])
            self.assertFalse(checklist.validate_module_parity(plan_md, mobile_txt + "\n[x](foo.pdf)\n")["ok"])
            self.assertFalse(checklist.validate_module_parity(plan_md + "\n.exam-prep/secret.json\n", mobile_txt)["ok"])
            self.assertFalse(checklist.validate_module_parity(plan_md, mobile_txt.replace("----------------------------\n[ ] ", "[ ] ", 1))["ok"])
            self.assertFalse(checklist.validate_module_parity(plan_md.replace("- [ ] Essential", "- [ ] T99 Essential", 1), mobile_txt)["ok"])

            # Source collision rejected before overwriting
            inv_path = root / ".exam-prep" / "inventory.json"
            inv_data = json.loads(inv_path.read_text(encoding="utf-8"))
            inv_data["files"]["البرمجة [S2] plan.md"] = {"source_id": "S99", "status": "indexed"}
            inv_path.write_text(json.dumps(inv_data), encoding="utf-8")
            with self.assertRaises(subject_state.LocatorCollisionError):
                checklist.publish_module_outputs(
                    root,
                    module_name="البرمجة [S2]",
                    study_plan=plan_data,
                    synthesis_products=products,
                )
            # Restore clean inventory and republish without exams -> old owned report is retired/archived
            del inv_data["files"]["البرمجة [S2] plan.md"]
            inv_path.write_text(json.dumps(inv_data), encoding="utf-8")
            _, no_exam_products, _ = _build_poo_fixture(root, with_exams=False)
            no_exam_plan = synthesis.build_study_plan(
                no_exam_products, strategy="80/20", course_map=course_map, profile=profile
            )
            from tests.publication_fixture import seed_minimal_planning_artifacts

            seed_minimal_planning_artifacts(root, no_exam_plan)
            review_for_publication(root, no_exam_plan)
            res2 = checklist.publish_module_outputs(
                root,
                module_name="البرمجة [S2]",
                study_plan=no_exam_plan,
                synthesis_products=no_exam_products,
            )
            self.assertEqual(
                set(res2["published_files"]),
                {"البرمجة [S2] plan.md", "البرمجة [S2] plan mobile.txt"},
            )
            self.assertFalse((root / "البرمجة [S2] exam patterns.md").exists())
            self.assertIn("البرمجة [S2] exam patterns.md", res2["retired_outputs"])

    def test_progressive_followups_empty_section_2_localization_and_manual_milestone(self) -> None:
        from scripts import progress

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_poo_fixture(root, with_exams=True)
            # Add a second distinct topic in Section 2 and a legacy ungrouped orphan task for Inheritance
            plan_data = synthesis.build_study_plan(
                products, course_map=course_map, exam_guidance=profile["exam_guidance"], profile=profile
            )
            # Confirm continuous numbering 1..N when follow-ups exist
            orphan_task = {
                "id": "T90",
                "task_key": "exam:orphan-var",
                "kind": "exam_practice",
                "section": "optional",
                "topic_id": "inheritance",
                "title": "Harder inheritance variation",
                "source_locator": "Exams/2025 exam (S1).pdf",
                "pages": [2, 3],
                "year": 2025,
                "exercise": "exercise 1",
                "subpart": "parts 2–3",
            }
            plan_with_orphan = json.loads(json.dumps(plan_data))
            plan_with_orphan["optional_tasks"] = list(plan_with_orphan["optional_tasks"]) + [orphan_task]
            # Remove any existing follow-up block to specifically exercise legacy ungrouped optional_tasks grouping
            plan_with_orphan["optional_topics"] = [
                b for b in plan_with_orphan["optional_topics"] if b.get("topic_id") != "inheritance"
            ]
            outputs, _ = checklist.render_module_outputs(
                module_name="POO",
                study_plan=plan_with_orphan,
                synthesis_products=products,
                root=root,
                output_language="english",
            )
            plan_md = outputs["POO plan.md"]
            mobile_txt = outputs["POO plan mobile.txt"]
            sec2_md = plan_md.split("## Beyond 80/20 — Road to Excellence", 1)[1]
            # Follow-up task must sit under a continuously numbered ### N. Inheritance heading (no orphan task!)
            self.assertRegex(sec2_md, r"### 2\. Inheritance\n")
            self.assertIn("- [ ] T90 ", sec2_md)
            self.assertNotIn("Courses/Course 03", sec2_md)  # no repeated Section 1 reading!
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

            # Empty Section 2 (all in-scope tasks fit inside Essential 80/20) in EN, FR, AR
            _, no_exam_products, _ = _build_poo_fixture(root, with_exams=False)
            small_course = {"schema_version": "1.2.0", "topics": [course_map["topics"][0]]}
            small_syn = synthesis.synthesize_evidence(
                {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []},
                course_map=small_course,
                write=False,
            )
            small_plan = synthesis.build_study_plan(small_syn, course_map=small_course)
            self.assertEqual(small_plan["optional_topics"], [])
            for lang, h1_sub, s1, s2, ms_sub, empty_sub in (
                ("english", "POO Study Plan", "Essential — 80/20", "Beyond 80/20 — Road to Excellence", "Essential — 80/20 complete", "no extra in-scope work remains"),
                ("french", "Plan d'étude POO", "Essentiel — 80/20", "Au-delà du 80/20 — Vers l'excellence", "Essentiel — 80/20 terminé", "aucun travail supplémentaire"),
                ("arabic", "خطة دراسة POO", "الأساسي — 80/20", "ما بعد 80/20 — نحو التميز", "اكتمل الأساسي — 80/20", "لا يوجد عمل إضافي"),
            ):
                with self.subTest(lang=lang):
                    out, _ = checklist.render_module_outputs(
                        module_name="POO",
                        study_plan=small_plan,
                        synthesis_products=small_syn,
                        root=root,
                        output_language=lang,
                    )
                    md_text = out["POO plan.md"]
                    txt_text = out["POO plan mobile.txt"]
                    self.assertIn(h1_sub, md_text.replace("\u2066", "").replace("\u2069", ""))
                    self.assertNotIn("(80/20)", md_text.splitlines()[0])
                    self.assertIn(s1, md_text.replace("\u2066", "").replace("\u2069", ""))
                    self.assertIn(s2, md_text.replace("\u2066", "").replace("\u2069", ""))
                    self.assertIn(ms_sub, md_text.replace("\u2066", "").replace("\u2069", ""))
                    self.assertIn(empty_sub, md_text.lower())
                    self.assertIn(s1, txt_text.replace("\u2066", "").replace("\u2069", ""))
                    self.assertIn(s2, txt_text.replace("\u2066", "").replace("\u2069", ""))
                    self.assertIn(empty_sub, " ".join(txt_text.lower().split()))
                    parsed_md = progress.parse_checklist_progress(md_text)
                    parsed_txt = progress.parse_checklist_progress(txt_text)
                    self.assertEqual(parsed_md["task_ids"], [t["id"] for t in small_plan["tasks"]])
                    self.assertEqual(parsed_txt["task_ids"], [t["id"] for t in small_plan["tasks"]])
                    self.assertEqual(parsed_md["notes"], {})
                    self.assertEqual(parsed_txt["notes"], {})
                    self.assertIs(progress.parse_essential_milestone_checked(md_text), False)
                    self.assertIs(progress.parse_essential_milestone_checked(txt_text), False)
                    self.assertTrue(checklist.validate_module_parity(md_text, txt_text)["ok"])

            # Manual Essential milestone: never auto-checked when all Section 1 tasks are [x],
            # never auto-cleared when manually checked on disk, and cleared when manually unchecked.
            state_dir = subject_state.ensure_state_dir(root)
            (state_dir / "planning").mkdir(parents=True, exist_ok=True)
            (state_dir / "synthesis").mkdir(parents=True, exist_ok=True)
            subject_state.atomic_write_json(state_dir / "student-profile.json", {"module_name": "POO"})
            subject_state.atomic_write_json(state_dir / "planning" / "study-plan.json", small_plan)
            for key, fname in synthesis.SYNTHESIS_FILENAMES.items():
                subject_state.atomic_write_json(state_dir / "synthesis" / fname, small_syn[key])
            review_for_publication(root, small_plan)
            all_s1_ids = [t["id"] for t in small_plan["tasks"]]
            checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=small_plan,
                synthesis_products=small_syn,
                completed_ids=all_s1_ids,
            )
            plan_path = root / "POO plan.md"
            mob_path = root / "POO plan mobile.txt"
            self.assertIn("- [ ] Essential — 80/20 complete", plan_path.read_text(encoding="utf-8"))
            self.assertIn("[ ] Essential — 80/20 complete", mob_path.read_text(encoding="utf-8"))
            self.assertTrue(checklist.verify_module_outputs(root, module_name="POO")["ok"])

            # Student manually checks the milestone on desktop; republish preserves [x] without creating a task ID
            plan_path.write_text(
                plan_path.read_text(encoding="utf-8").replace(
                    "- [ ] Essential — 80/20 complete", "- [x] Essential — 80/20 complete", 1
                ),
                encoding="utf-8",
            )
            review_for_publication(root, small_plan)
            pub_checked = checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=small_plan,
                synthesis_products=small_syn,
            )
            self.assertEqual(set(pub_checked["preserved_checked"]), set(all_s1_ids))
            self.assertIn("- [x] Essential — 80/20 complete", plan_path.read_text(encoding="utf-8"))
            self.assertIn("[x] Essential — 80/20 complete", mob_path.read_text(encoding="utf-8"))
            self.assertTrue(checklist.verify_module_outputs(root, module_name="POO")["ok"])

            # Student manually unchecks both copies on disk; republish stays [ ] (no stale override)
            plan_path.write_text(
                plan_path.read_text(encoding="utf-8").replace(
                    "- [x] Essential — 80/20 complete", "- [ ] Essential — 80/20 complete", 1
                ),
                encoding="utf-8",
            )
            mob_path.write_text(
                mob_path.read_text(encoding="utf-8").replace(
                    "[x] Essential — 80/20 complete", "[ ] Essential — 80/20 complete", 1
                ),
                encoding="utf-8",
            )
            review_for_publication(root, small_plan)
            checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=small_plan,
                synthesis_products=small_syn,
            )
            self.assertIn("- [ ] Essential — 80/20 complete", plan_path.read_text(encoding="utf-8"))
            self.assertIn("[ ] Essential — 80/20 complete", mob_path.read_text(encoding="utf-8"))
            self.assertTrue(checklist.verify_module_outputs(root, module_name="POO")["ok"])

    def test_inline_missing_foundation_callouts_render_above_dependent_task_and_in_evidence_gaps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_poo_fixture(root, with_exams=True)
            # Explicit missing foundation targeting the td_tp task (between T01 read and T02 td_tp)
            course_map["topics"][0]["missing_foundations"] = [
                {
                    "foundation": "basic tree terminology (node, root, left/right child)",
                    "detail": "Supplied materials skip basic tree terminology (node, root, left/right child); review this foundation before starting the first insertion task.",
                    "dependent_task_kind": "td_tp",
                }
            ]
            # Auto-detected missing prerequisite absent from course_map
            course_map["topics"][0]["prerequisites"] = ["missing_basics"]

            plan_data = synthesis.build_study_plan(
                products,
                course_map=course_map,
                exam_guidance=profile["exam_guidance"],
                profile=profile,
            )
            mf_gaps = [g for g in plan_data["gaps"] if g["kind"] == "missing_foundation"]
            self.assertGreaterEqual(len(mf_gaps), 2)

            outputs, _ = checklist.render_module_outputs(
                module_name="POO",
                study_plan=plan_data,
                synthesis_products=products,
                exam_guidance=profile["exam_guidance"],
                root=root,
                output_language="english",
            )
            plan_md = outputs["POO plan.md"]
            mobile_txt = outputs["POO plan mobile.txt"]
            self.assertTrue(markdown_lint.lint_markdown(plan_md, doc_name="POO plan.md", root=root)["ok"])
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

            expected_callout = (
                "**Missing foundation:** Supplied materials skip basic tree terminology "
                "(node, root, left/right child); review this foundation before starting the first insertion task."
            )
            # Immediately above the dependent td_tp task (not a blockquote)
            md_lines = plan_md.splitlines()
            td_task_id = next(t["id"] for t in plan_data["tasks"] if t["kind"] == "td_tp")
            td_idx = next(i for i, ln in enumerate(md_lines) if ln.startswith(f"- [ ] {td_task_id} "))
            non_empty_before_td = [ln for ln in md_lines[:td_idx] if ln.strip()]
            self.assertEqual(non_empty_before_td[-1], expected_callout)
            self.assertFalse(non_empty_before_td[-1].startswith(">"))

            # Mobile plain-text wrapped callout sits immediately above the same dependent task
            txt_lines = mobile_txt.splitlines()
            mob_td_idx = next(i for i, ln in enumerate(txt_lines) if ln.startswith(f"[ ] {td_task_id} "))
            mob_callout_lines: list[str] = []
            for ln in reversed(txt_lines[:mob_td_idx]):
                if not ln.strip():
                    if mob_callout_lines:
                        break
                    continue
                mob_callout_lines.append(ln.strip())
            mob_callout_lines.reverse()
            mob_callout_joined = " ".join(mob_callout_lines)
            self.assertEqual(
                mob_callout_joined,
                "Missing foundation: Supplied materials skip basic tree terminology "
                "(node, root, left/right child); review this foundation before starting the first insertion task.",
            )

            # Also listed under Evidence gaps
            gaps_section = plan_md.split("## Evidence gaps", 1)[1]
            self.assertIn("basic tree terminology", gaps_section)
            self.assertIn("missing_basics", gaps_section)

            # Dropping the callout on mobile breaks parity
            dropped_mobile = mobile_txt.replace("\n".join(mob_callout_lines), "", 1)
            self.assertFalse(checklist.validate_module_parity(plan_md, dropped_mobile)["ok"])

            # French and Arabic localized generated prefixes (for auto-detected missing prerequisite)
            for lang, md_prefix, txt_prefix, gaps_heading in (
                ("french", "**Base manquante :** ", "Base manquante : ", "## Lacunes de preuves"),
                ("arabic", "**أساس مفقود:** ", "أساس مفقود: ", "## فجوات في الأدلة"),
            ):
                with self.subTest(lang=lang):
                    cm_auto = json.loads(json.dumps(course_map))
                    cm_auto["topics"][0].pop("missing_foundations", None)
                    lang_profile = dict(profile, output_language=lang)
                    lang_plan = synthesis.build_study_plan(
                        products, course_map=cm_auto, exam_guidance=profile["exam_guidance"], profile=lang_profile
                    )
                    lang_out, _ = checklist.render_module_outputs(
                        module_name="POO",
                        study_plan=lang_plan,
                        synthesis_products=products,
                        exam_guidance=profile["exam_guidance"],
                        root=root,
                        output_language=lang,
                    )
                    l_md = lang_out["POO plan.md"].replace("\u200f", "").replace("\u2066", "").replace("\u2069", "")
                    l_txt = lang_out["POO plan mobile.txt"].replace("\u200f", "").replace("\u2066", "").replace("\u2069", "")
                    self.assertIn(md_prefix, l_md)
                    self.assertIn(txt_prefix, l_txt)
                    self.assertIn(gaps_heading, l_md)
                    self.assertTrue(markdown_lint.lint_markdown(lang_out["POO plan.md"], doc_name="POO plan.md", root=root)["ok"])
                    self.assertTrue(checklist.validate_module_parity(lang_out["POO plan.md"], lang_out["POO plan mobile.txt"])["ok"])

            # Mastered prerequisite suppresses auto-detected missing_foundation callout
            cm_mastered = json.loads(json.dumps(course_map))
            cm_mastered["topics"][0].pop("missing_foundations", None)
            m_plan = synthesis.build_study_plan(
                products,
                course_map=cm_mastered,
                exam_guidance=profile["exam_guidance"],
                profile=dict(profile, mastered_topics=["missing_basics"]),
            )
            self.assertFalse(any(g["kind"] == "missing_foundation" for g in m_plan["gaps"]))


if __name__ == "__main__":
    unittest.main()
