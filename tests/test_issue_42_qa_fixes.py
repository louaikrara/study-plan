"""TDD acceptance tests for #42 QA fixes: evidence quality, portable PDF refs, Variant B mobile, and progress round-trips."""
from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import checklist, markdown_lint, progress, synthesis  # noqa: E402


FORMULA_SUM = "Sₙ = ∑ᵢ₌₁ⁿ i² = n(n + 1)(2n + 1)⁄6"
FORMULA_MAT = "A = [[2, 1], [1, 2]]"
FORMULA_EIG = "λ₁ = 3, λ₂ = 1"
FORMULA_NORM = "‖αAx‖₂ ≤ 3√(x₁² + x₂²)"
FORMULA_ALPHA = "½ ≤ α ≤ 1"

BOOK_NAME = "Lecture Notes [Series A].pdf"
EXAM_NAME = "Final Exam [Set B].pdf"


def _write_minimal_pdf(path: Path, page_count: int) -> None:
    """Create a valid minimal multi-page PDF without external libraries."""
    objects: list[bytes] = []
    # 1: Catalog, 2: Pages, 3..3+N-1: Page objects
    kids = " ".join(f"{3 + i} 0 R" for i in range(page_count))
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {page_count} >>\nendobj\n".encode("ascii"))
    for i in range(page_count):
        obj_num = 3 + i
        objects.append(
            f"{obj_num} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] >>\nendobj\n".encode("ascii")
        )
    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(buf))


def _build_applied_math_fixture(root: Path, *, with_distinct_gap: bool = False) -> tuple[dict, dict]:
    _write_minimal_pdf(root / BOOK_NAME, 8)
    _write_minimal_pdf(root / EXAM_NAME, 5)
    topic = {
        "topic_id": "energy",
        "title": "Spectral bounds and sums",
        "source_id": "L",
        "locator": BOOK_NAME,
        "pages": [2, 7],
        "prerequisites": [],
        "emphasized": True,
        "passages": [
            {
                "passage_id": "1",
                "source_id": "L",
                "locator": BOOK_NAME,
                "pages": [2, 3],
                "section_heading": "Sum of squares",
                "justification": {
                    "needed_by_task_ids": ["T03"],
                    "without_it": "The energy estimate needs the exact sum of squared indices.",
                },
            },
            {
                "passage_id": "2",
                "source_id": "L",
                "locator": BOOK_NAME,
                "pages": [6, 7],
                "section_heading": "Symmetric matrices",
                "justification": {
                    "needed_by_task_ids": ["T03"],
                    "without_it": "The bound needs the largest eigenvalue of the symmetric matrix.",
                },
            },
        ],
    }
    topics = [topic]
    if with_distinct_gap:
        topics.append({
            "topic_id": "quad_forms",
            "title": "Quadratic forms",
            "source_id": "L",
            "locator": BOOK_NAME,
            "pages": [8, 8],
            "prerequisites": ["inner_products"],
            "missing_foundations": ["Inner product axioms"],
        })
    course = {"schema_version": "1.2.0", "topics": topics}
    ass = {
        "canonical_assessment_id": "final24",
        "sitting_id": "final24",
        "year": 2024,
        "assessment_type": "final",
        "instructor": "Prof A",
        "syllabus_period": "2024",
        "readability": "readable",
        "statement_sources": [EXAM_NAME],
        "source_locator": EXAM_NAME,
    }
    prompt = (
        f"For `{FORMULA_MAT}` and `{FORMULA_ALPHA}`, prove `{FORMULA_NORM}`. "
        f"Use `{FORMULA_SUM}` to bound the total energy."
    )
    q = {
        "canonical_id": "q1",
        "canonical_assessment_id": "final24",
        "sitting_id": "final24",
        "year": 2024,
        "family_id": "energy_bound",
        "pattern_label": "Energy bound",
        "topic_ids": ["energy"],
        "prompt": prompt,
        "action": "prove",
        "technique": "spectral theorem",
        "variant_id": "bound",
        "constraints": [],
        "source_locator": EXAM_NAME,
        "pages": [4, 4],
        "exercise": "Question 1",
        "subpart": "Energy bound",
        "final_scope": "in_scope",
    }
    products = synthesis.synthesize_evidence(
        {"assessments": [ass], "question_bank": [q], "exclusions": [], "unreadable_sources": []},
        course_map=course,
        write=False,
    )
    plan = synthesis.build_study_plan(
        products,
        course_map=course,
        profile={"module_name": "Applied Mathematics", "output_language": "english"},
    )
    for task, note_txt in zip(
        plan["tasks"],
        [
            f"Use `{FORMULA_SUM}`.",
            f"Find the eigenvalues of `{FORMULA_MAT}`. Check `{FORMULA_EIG}`.",
            f"Prove `{FORMULA_NORM}` for `{FORMULA_ALPHA}`.",
        ],
    ):
        task["notes"] = [note_txt]
    return products, plan


class TestEvidenceQualityAndHumanLabels(unittest.TestCase):
    def test_duplicate_td_tp_gap_consolidated_in_outputs_while_private_records_remain_separate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            products, plan = _build_applied_math_fixture(root)

            # Private study_plan retains both bridge and practice gap records separately.
            private_kinds = [g.get("kind") for g in plan.get("gaps") or ()]
            self.assertIn("missing_td_tp_practice", private_kinds)
            self.assertIn("missing_td_tp_bridge", private_kinds)

            out, _ = checklist.render_module_outputs(
                module_name="Applied Mathematics",
                study_plan=plan,
                synthesis_products=products,
                root=root,
            )
            plan_md = out["Applied Mathematics plan.md"]
            mobile_txt = out["Applied Mathematics plan mobile.txt"]

            # Student-facing outputs show exactly ONE gap summary for the same missing TD/TP practice.
            plan_gaps = plan_md.split("## Evidence gaps", 1)[1].strip().splitlines()
            plan_gap_bullets = [ln for ln in plan_gaps if ln.startswith("- ")]
            self.assertEqual(
                plan_gap_bullets,
                ["- No matching TD/TP exercise found for Spectral bounds and sums."],
            )
            mob_gaps = mobile_txt.split("Evidence gaps", 1)[1]
            self.assertEqual(mob_gaps.count("TD/TP"), 1)
            self.assertNotIn("course map", plan_md.lower())
            self.assertNotIn("course map", mobile_txt.lower())
            self.assertNotRegex(plan_gaps[0], r"\benergy\b")
            self.assertNotRegex(mob_gaps, r"\benergy\b")

    def test_genuinely_distinct_gaps_and_inline_foundations_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            products, plan = _build_applied_math_fixture(root, with_distinct_gap=True)
            # Add a distinct unbridged family gap for a topic that does NOT have missing_td_tp_practice.
            plan["gaps"].append({
                "kind": "missing_td_tp_bridge",
                "target": "distinct_fam",
                "topic_id": "other_topic",
                "title": "Orthogonal projections",
                "detail": "no matching TD/TP link in course map",
            })

            out, _ = checklist.render_module_outputs(
                module_name="Applied Mathematics",
                study_plan=plan,
                synthesis_products=products,
                root=root,
            )
            plan_md = out["Applied Mathematics plan.md"]
            mobile_txt = out["Applied Mathematics plan mobile.txt"]

            # Inline foundation warning is preserved.
            self.assertIn("**Missing foundation:**", plan_md)
            self.assertIn("Inner product axioms", plan_md)
            self.assertIn("Missing foundation:", mobile_txt)
            self.assertIn("Inner product axioms", mobile_txt)

            # Distinct gaps remain visible while duplicate bridge for Spectral bounds and sums is collapsed.
            gaps_section = plan_md.split("## Evidence gaps", 1)[1]
            self.assertEqual(gaps_section.count("Spectral bounds and sums"), 1)
            self.assertIn("Orthogonal projections", gaps_section)
            self.assertIn("Inner product axioms", gaps_section)
            self.assertNotIn("course map", gaps_section.lower())
            self.assertNotIn("distinct_fam", gaps_section)

    def test_exam_report_uses_supported_human_labels_without_leaking_internal_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            products, plan = _build_applied_math_fixture(root)
            out, _ = checklist.render_module_outputs(
                module_name="Applied Mathematics",
                study_plan=plan,
                synthesis_products=products,
                root=root,
            )
            report = out["Applied Mathematics exam patterns.md"]
            self.assertIn("- Topic: Spectral bounds and sums", report)
            self.assertNotIn("- Topic: energy", report)
            self.assertNotIn("final24", report)
            self.assertIn("2024 final", report)
            self.assertIn("- Meaningful variants: single observed formulation", report)
            self.assertNotRegex(report, r"- Meaningful variants:\s*bound\b")

    def test_exam_report_keeps_placeholder_variant_ids_out_and_preserves_meaningful_labels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            _write_minimal_pdf(root / EXAM_NAME, 5)
            course = {
                "schema_version": "1.2.0",
                "topics": [{"topic_id": "t_eig", "title": "Eigenvalues", "locator": EXAM_NAME, "pages": [1, 2]}],
            }
            ass1 = {
                "canonical_assessment_id": "s_2023",
                "sitting_id": "s_2023",
                "year": 2023,
                "assessment_type": "midterm",
                "readability": "readable",
                "statement_sources": [EXAM_NAME],
                "source_locator": EXAM_NAME,
            }
            ass2 = {
                "canonical_assessment_id": "s_2024",
                "sitting_id": "s_2024",
                "year": 2024,
                "assessment_type": "final",
                "readability": "readable",
                "statement_sources": [EXAM_NAME],
                "source_locator": EXAM_NAME,
            }
            qs = [
                {
                    "canonical_id": "q1",
                    "canonical_assessment_id": "s_2023",
                    "sitting_id": "s_2023",
                    "year": 2023,
                    "family_id": "fam_eig",
                    "pattern_label": "Compute eigenvalues",
                    "topic_ids": ["t_eig"],
                    "prompt": "Find eigenvalues of a 2x2 matrix.",
                    "variant_id": "v1",
                    "constraints": [],
                    "source_locator": EXAM_NAME,
                    "pages": [2, 2],
                    "exercise": "Ex 1",
                    "final_scope": "in_scope",
                },
                {
                    "canonical_id": "q2",
                    "canonical_assessment_id": "s_2024",
                    "sitting_id": "s_2024",
                    "year": 2024,
                    "family_id": "fam_eig",
                    "pattern_label": "Compute eigenvalues",
                    "topic_ids": ["t_eig"],
                    "prompt": "Find eigenvalues with a real parameter.",
                    "variant_id": "v2",
                    "constraints": ["parametric matrix"],
                    "source_locator": EXAM_NAME,
                    "pages": [4, 4],
                    "exercise": "Ex 2",
                    "final_scope": "in_scope",
                },
            ]
            products = synthesis.synthesize_evidence(
                {"assessments": [ass1, ass2], "question_bank": qs, "exclusions": [], "unreadable_sources": []},
                course_map=course,
                write=False,
            )
            report = synthesis.render_module_exam_patterns_md(
                products,
                module_name="Linear Algebra",
                root=root,
                output_language="english",
            )
            self.assertIn("- Topic: Eigenvalues", report)
            self.assertNotIn("t_eig", report)
            self.assertNotIn("s_2023", report)
            self.assertNotIn("s_2024", report)
            self.assertIn("2023 midterm", report)
            self.assertIn("2024 final", report)
            self.assertIn("parametric matrix", report)
            self.assertNotRegex(report, r"\bv1\b")
            self.assertNotRegex(report, r"\bv2\b")


class TestPortablePdfReferencesAndRelocation(unittest.TestCase):
    def test_all_four_pdf_references_show_literal_filenames_ranges_locators_and_survive_folder_move(self) -> None:
        import shutil
        from urllib.parse import unquote

        with tempfile.TemporaryDirectory() as tmp:
            orig_root = Path(tmp) / "subject-original"
            orig_root.mkdir()
            products, plan = _build_applied_math_fixture(orig_root)
            out, _ = checklist.render_module_outputs(
                module_name="Applied Mathematics",
                study_plan=plan,
                synthesis_products=products,
                root=orig_root,
            )
            for fname, body in out.items():
                (orig_root / fname).write_text(body, encoding="utf-8")

            plan_md = out["Applied Mathematics plan.md"]
            report_md = out["Applied Mathematics exam patterns.md"]
            mobile_txt = out["Applied Mathematics plan mobile.txt"]

            # All 4 cases from #42 table: literal filename + extension, exact range, locator, fragment.
            t01_line = next(ln for ln in plan_md.splitlines() if "- [ ] T01 " in ln)
            t02_line = next(ln for ln in plan_md.splitlines() if "- [ ] T02 " in ln)
            t03_line = next(ln for ln in plan_md.splitlines() if "- [ ] T03 " in ln)
            rep_ev_line = next(ln for ln in report_md.splitlines() if "Final%20Exam%20%5BSet%20B%5D.pdf#page=4" in ln)

            for line, literal_file, visible_loc, encoded_frag in (
                (t01_line, BOOK_NAME, "pp. 2–3, Sum of squares", "Lecture%20Notes%20%5BSeries%20A%5D.pdf#page=2"),
                (t02_line, BOOK_NAME, "pp. 6–7, Symmetric matrices", "Lecture%20Notes%20%5BSeries%20A%5D.pdf#page=6"),
                (t03_line, EXAM_NAME, "p. 4, Question 1, Energy bound", "Final%20Exam%20%5BSet%20B%5D.pdf#page=4"),
                (rep_ev_line, EXAM_NAME, "p. 4, Question 1, Energy bound", "Final%20Exam%20%5BSet%20B%5D.pdf#page=4"),
            ):
                self.assertIn(literal_file, line, f"Missing visible literal filename in: {line}")
                self.assertIn(visible_loc, line, f"Missing visible locator in: {line}")
                self.assertIn(f"({encoded_frag})", line, f"Missing percent-encoded target in: {line}")
                # No custom URL scheme or absolute path required.
                self.assertNotIn("okular://", line)
                self.assertNotIn("file://", line)

            # T03 omits redundant enclosing topic repetition ("Spectral bounds and sums").
            self.assertNotIn("Spectral bounds and sums", t03_line)

            # Lint & parity pass before move.
            plan_lint_before = markdown_lint.lint_markdown(plan_md, root=orig_root, doc_name="Applied Mathematics plan.md")
            rep_lint_before = markdown_lint.lint_markdown(report_md, root=orig_root, doc_name="Applied Mathematics exam patterns.md")
            self.assertTrue(plan_lint_before["ok"], plan_lint_before["violations"])
            self.assertTrue(rep_lint_before["ok"], rep_lint_before["violations"])
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

            # Move the entire subject folder to a new path with spaces and brackets; links must still resolve untouched.
            moved_root = Path(tmp) / "relocated folder [Copy 2]"
            shutil.move(str(orig_root), str(moved_root))
            moved_plan = (moved_root / "Applied Mathematics plan.md").read_text(encoding="utf-8")
            moved_report = (moved_root / "Applied Mathematics exam patterns.md").read_text(encoding="utf-8")

            plan_lint_after = markdown_lint.lint_markdown(moved_plan, root=moved_root, doc_name="Applied Mathematics plan.md")
            rep_lint_after = markdown_lint.lint_markdown(moved_report, root=moved_root, doc_name="Applied Mathematics exam patterns.md")
            self.assertTrue(plan_lint_after["ok"], plan_lint_after["violations"])
            self.assertTrue(rep_lint_after["ok"], rep_lint_after["violations"])

            plan_targets = [
                (unquote(u.split("#", 1)[0]), int(u.split("#page=", 1)[1]))
                for u in plan_lint_after["links"]
            ]
            rep_targets = [
                (unquote(u.split("#", 1)[0]), int(u.split("#page=", 1)[1]))
                for u in rep_lint_after["links"]
            ]
            self.assertEqual(plan_targets, [(BOOK_NAME, 2), (BOOK_NAME, 6), (EXAM_NAME, 4)])
            self.assertEqual(rep_targets, [(EXAM_NAME, 4)])
            for rel_pdf, _ in plan_targets + rep_targets:
                self.assertTrue((moved_root / rel_pdf).is_file())


EXPECTED_VARIANT_B = """\
Applied Mathematics Study Plan
Revision: 1

============================
Essential — 80/20
============================

1. Spectral bounds and sums
1/1 exams · Energy bound 1×

[ ] T01 Read — Sum of squares
  Lecture Notes [Series A].pdf · pp. 2–3
  Note — Use
    Sₙ = ∑ᵢ₌₁ⁿ i² = n(n + 1)(2n + 1)⁄6

[ ] T02 Read — Symmetric matrices
  Lecture Notes [Series A].pdf · pp. 6–7
  Note — Find the eigenvalues of
    A = [[2, 1], [1, 2]]
  Check λ₁ = 3, λ₂ = 1.

[ ] T03 Solve — Energy bound
  Final Exam [Set B].pdf · p. 4
  Question 1, Energy bound
  Note — Prove
    ‖αAx‖₂ ≤ 3√(x₁² + x₂²)
  for ½ ≤ α ≤ 1.

----------------------------
[ ] Essential — 80/20 complete
    Stop here or continue below.
----------------------------

============================
Beyond 80/20 — Road to Excellence
============================

All in-scope syllabus topics and variations
are already covered in Essential (80/20); no
extra in-scope work remains.

Evidence gaps
----------------------------
- No matching TD/TP exercise found for
  Spectral bounds and sums.
"""


class TestVariantBMobileLayoutAndFormulas(unittest.TestCase):
    def test_production_renderer_matches_accepted_45_line_variant_b_fixture_verbatim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            products, plan = _build_applied_math_fixture(root)
            out, _ = checklist.render_module_outputs(
                module_name="Applied Mathematics",
                study_plan=plan,
                synthesis_products=products,
                root=root,
            )
            plan_md = out["Applied Mathematics plan.md"]
            mobile_txt = out["Applied Mathematics plan mobile.txt"]
            report_md = out["Applied Mathematics exam patterns.md"]

            self.assertEqual(mobile_txt, EXPECTED_VARIANT_B)
            lines = mobile_txt.splitlines()
            self.assertEqual(len(lines), 45)
            self.assertLessEqual(max(len(ln) for ln in lines), 44)
            for ln in lines:
                if set(ln) in ({"="}, {"-"}):
                    self.assertLessEqual(len(ln), 28)

            # Desktop plan and report preserve inline code Unicode formulas with zero $, \, or HTML.
            for expr in (FORMULA_SUM, FORMULA_MAT, FORMULA_NORM, FORMULA_ALPHA):
                self.assertIn(f"`{expr}`", plan_md)
                self.assertIn(f"`{expr}`", report_md)
            self.assertIn(f"`{FORMULA_EIG}`", plan_md)
            for body in (plan_md, mobile_txt, report_md):
                self.assertNotRegex(body, r"[$\\<>]")
            self.assertNotIn("`", mobile_txt)

            # Empty second section and desktop layout preserved.
            self.assertIn("## Beyond 80/20 — Road to Excellence", plan_md)
            self.assertIn("no extra in-scope work remains.", plan_md)
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

    def test_filename_and_pages_combine_at_44_chars_and_split_at_45_chars_and_preserve_long_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            # "  " (2) + name + " · " (3) + "pp. 2–3" (7) = 12 + len(name)
            # For 44 chars total: len(name) == 32
            # For 45 chars total: len(name) == 33
            name_44 = "Lecture Notes [Series A 123].pdf"
            name_45 = "Lecture Notes [Series A 1234].pdf"
            self.assertEqual(len(f"  {name_44} · pp. 2–3"), 44)
            self.assertEqual(len(f"  {name_45} · pp. 2–3"), 45)
            long_rel = "Course Materials/Module 2026/Advanced Spectral Analysis [Set C].pdf"
            for rel in (name_44, name_45, long_rel):
                _write_minimal_pdf(root / rel, 8)

            course = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "topic_id": "t1",
                        "title": "Boundary test",
                        "locator": name_44,
                        "pages": [2, 3],
                        "passages": [
                            {
                                "passage_id": "p44",
                                "locator": name_44,
                                "pages": [2, 3],
                                "section_heading": "Exact 44 boundary",
                                "justification": {"needed_by_task_ids": ["T02"], "without_it": "Needed for boundary check."},
                            },
                            {
                                "passage_id": "p45",
                                "locator": name_45,
                                "pages": [2, 3],
                                "section_heading": "Exact 45 boundary",
                                "justification": {"needed_by_task_ids": ["T03"], "without_it": "Needed for split check."},
                            },
                            {
                                "passage_id": "plong",
                                "locator": long_rel,
                                "pages": [5, 7],
                                "section_heading": "Long nested path",
                                "justification": {"needed_by_task_ids": ["T01"], "without_it": "Needed for long path check."},
                            },
                        ],
                    }
                ],
            }
            products = synthesis.synthesize_evidence(
                {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []},
                course_map=course,
                write=False,
            )
            plan = synthesis.build_study_plan(
                products,
                course_map=course,
                profile={"module_name": "Boundary", "output_language": "english"},
            )
            out, _ = checklist.render_module_outputs(
                module_name="Boundary",
                study_plan=plan,
                synthesis_products=products,
                root=root,
            )
            mobile_txt = out["Boundary plan mobile.txt"]
            plan_md = out["Boundary plan.md"]

            # 44 chars -> combined on one line.
            self.assertIn(f"  {name_44} · pp. 2–3\n", mobile_txt)
            # 45 chars -> split onto separate indented lines.
            self.assertNotIn(f"{name_45} · pp. 2–3", mobile_txt)
            self.assertIn(f"  {name_45}\n  pp. 2–3\n", mobile_txt)
            # Long nested path -> directory-boundary wrapped, filename intact with brackets, never truncated.
            self.assertIn("Advanced Spectral Analysis [Set C].pdf", mobile_txt)
            self.assertIn("  pp. 5–7", mobile_txt)
            self.assertIn(long_rel, progress.join_mobile_paths(mobile_txt))
            for ln in mobile_txt.splitlines():
                self.assertLessEqual(len(ln), 44, f"Line exceeded 44 chars: {ln!r}")
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

            # Overwidth indivisible basename (>42 chars) stays intact without truncation or lost brackets,
            # while all surrounding generated lines stay <=44 chars.
            overwidth_name = "Department of Mathematics — Complete Lecture Notes [Series A 2026].pdf"
            _write_minimal_pdf(root / overwidth_name, 4)
            over_course = {
                "schema_version": "1.2.0",
                "topics": [{
                    "topic_id": "t_over",
                    "title": "Long filename check",
                    "locator": overwidth_name,
                    "pages": [2, 3],
                    "passages": [{
                        "passage_id": "p1",
                        "locator": overwidth_name,
                        "pages": [2, 3],
                        "section_heading": "Spectral intro",
                        "justification": {"needed_by_task_ids": ["T01"], "without_it": "Needed for check."},
                    }],
                }],
            }
            over_prod = synthesis.synthesize_evidence(
                {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []},
                course_map=over_course,
                write=False,
            )
            over_plan = synthesis.build_study_plan(
                over_prod, course_map=over_course, profile={"module_name": "LongName", "output_language": "english"}
            )
            over_out, _ = checklist.render_module_outputs(
                module_name="LongName", study_plan=over_plan, synthesis_products=over_prod, root=root
            )
            over_mob = over_out["LongName plan mobile.txt"]
            self.assertIn(f"  {overwidth_name}\n  pp. 2–3\n", over_mob)
            for ln in over_mob.splitlines():
                if overwidth_name not in ln:
                    self.assertLessEqual(len(ln), 44, f"Non-filename line exceeded 44 chars: {ln!r}")
            self.assertTrue(checklist.validate_module_parity(over_out["LongName plan.md"], over_mob)["ok"])

    def test_overlong_generated_formula_breaks_at_mathematical_boundaries_within_44_chars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            products, plan = _build_applied_math_fixture(root)
            long_formula = "f(x) = a₀ + a₁x + a₂x² + a₃x³ = ∑ₖ₌₀³ aₖxᵏ ≤ M"
            plan["tasks"][0]["notes"] = [f"Check `{long_formula}`."]
            out, _ = checklist.render_module_outputs(
                module_name="Applied Mathematics",
                study_plan=plan,
                synthesis_products=products,
                root=root,
            )
            mobile_txt = out["Applied Mathematics plan mobile.txt"]
            t01_block = mobile_txt.split("\n\n")[3]
            formula_lines = [ln for ln in t01_block.splitlines() if ln.startswith("    ")]
            self.assertGreaterEqual(len(formula_lines), 2, t01_block)
            for fln in formula_lines:
                self.assertLessEqual(len(fln), 44, f"Formula line exceeds 44 chars: {fln!r}")
            rejoined = " ".join(ln.strip() for ln in formula_lines)
            self.assertEqual(rejoined, long_formula)
            self.assertNotIn("`", t01_block)


class TestMobileProgressNotesAndRepeatedRepublish(unittest.TestCase):
    def test_literal_notes_and_alphabetic_exercise_survive_import(self) -> None:
        from scripts import subject_state
        from tests import publication_fixture

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            products, plan = _build_applied_math_fixture(root)
            plan["tasks"][2]["exercise"] = "Part B"
            base = subject_state.ensure_state_dir(root)
            name = "Applied Mathematics"
            subject_state.atomic_write_json(base / "student-profile.json", {"module_name": name})
            subject_state.atomic_write_json(base / "planning/study-plan.json", plan)
            publication_fixture.review_for_publication(root, plan)

            def publish():
                checklist.publish_module_outputs(root, module_name=name, study_plan=plan, synthesis_products=products)

            publish()
            mobile = root / f"{name} plan mobile.txt"
            body = mobile.read_text(encoding="utf-8")
            self.assertIn("  Part B, Energy bound", body)
            notes = ["Check `A`", "Check `a`", "Keep `$HOME`", "Use `vector<int>`"]
            notes.extend(["Costs $5", "Keep vector<int>", r"Read C:\temp"])
            added = "".join(f"  Note — {n}\n" for n in notes)
            mobile.write_text(body.replace("\n[ ] T02", added + "\n[ ] T02"), encoding="utf-8")
            for _ in range(2):
                progress.apply_import(root)
                publish()
                self.assertIn("  Note — Costs $5\n", mobile.read_text(encoding="utf-8"))
                for path in (mobile, root / f"{name} plan.md"):
                    result = path.read_text(encoding="utf-8")
                    self.assertNotIn("Note — Part B", result)
                    for note in notes:
                        self.assertEqual(result.count(note), 1, note)


    def test_checked_unchecked_milestone_edited_notes_literal_backticks_and_ambiguous_text_through_repeated_republish(
        self,
    ) -> None:
        from scripts import subject_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            products, plan = _build_applied_math_fixture(root)
            base = subject_state.ensure_state_dir(root)
            subject_state.atomic_write_json(
                base / "student-profile.json",
                {"schema_version": subject_state.SCHEMA_VERSION, "module_name": "Applied Mathematics", "output_language": "english"},
            )
            subject_state.atomic_write_json(
                base / "state.json",
                {"schema_version": subject_state.SCHEMA_VERSION, "subject_name": "Applied Mathematics", "execution": "autonomous"},
            )
            # Mark verified publication prerequisites so publish_module_outputs runs end-to-end.
            from tests import publication_fixture
            publication_fixture.review_for_publication(root, plan)

            # Publish rev 1.
            pub1 = checklist.publish_module_outputs(
                root,
                module_name="Applied Mathematics",
                study_plan=plan,
                synthesis_products=products,
            )
            self.assertEqual(pub1["revision"], 1)
            plan_path = root / "Applied Mathematics plan.md"
            mob_path = root / "Applied Mathematics plan mobile.txt"

            # Parsing untouched rev 1 mobile must yield ONLY the 3 real notes — zero generated continuations or locators!
            parsed_mob_1 = progress.parse_checklist_progress(
                mob_path.read_text(encoding="utf-8"),
                expected_sources=progress.source_locators(plan),
            )
            self.assertEqual(len(parsed_mob_1["notes"].get("T01", [])), 1, parsed_mob_1["notes"])
            self.assertEqual(len(parsed_mob_1["notes"].get("T02", [])), 1, parsed_mob_1["notes"])
            self.assertEqual(len(parsed_mob_1["notes"].get("T03", [])), 1, parsed_mob_1["notes"])
            self.assertIn("Check λ₁ = 3, λ₂ = 1.", parsed_mob_1["notes"]["T02"][0])
            self.assertIn("for ½ ≤ α ≤ 1.", parsed_mob_1["notes"]["T03"][0])

            # Simulate Android edits on mobile.txt + stale progress.json with old checked/undo state:
            # - Check T01, T02, T03 on mobile, leave milestone UNCHECKED (proves milestone is NOT computed!).
            # - Add literal backticks & ambiguous text notes on T01 and T02; add unprefixed note after T01 formula.
            mob_text = mob_path.read_text(encoding="utf-8")
            mob_text = mob_text.replace("[ ] T01 ", "[x] T01 ", 1)
            mob_text = mob_text.replace("[ ] T02 ", "[x] T02 ", 1)
            mob_text = mob_text.replace("[ ] T03 ", "[x] T03 ", 1)
            mob_text = mob_text.replace(
                "    Sₙ = ∑ᵢ₌₁ⁿ i² = n(n + 1)(2n + 1)⁄6\n",
                "    Sₙ = ∑ᵢ₌₁ⁿ i² = n(n + 1)(2n + 1)⁄6\n"
                "  Note — Remember `git status` and `foo_bar()` before exam\n"
                "  Review induction proof\n",
                1,
            )
            mob_text = mob_text.replace(
                "  Check λ₁ = 3, λ₂ = 1.\n",
                "  Check λ₁ = 3, λ₂ = 1.\n"
                "  Note — Ambiguous `unpaired backtick and ``double`` literal\n",
                1,
            )
            mob_path.write_text(mob_text, encoding="utf-8")

            # Seed stale undo_revisions & exported_checked that should NOT override on-disk state.
            prog_doc = progress.load_progress(base)
            prog_doc["exported_checked"] = ["T01", "T02", "T03"]
            prog_doc["undo_revisions"] = {"T01": 99}
            progress.save_progress(base, prog_doc)

            # Republish rev 2.
            pub2 = checklist.publish_module_outputs(
                root,
                module_name="Applied Mathematics",
                study_plan=plan,
                synthesis_products=products,
            )
            self.assertEqual(pub2["revision"], 2)
            self.assertEqual(pub2["preserved_checked"], ["T01", "T02", "T03"])
            plan2 = plan_path.read_text(encoding="utf-8")
            mob2 = mob_path.read_text(encoding="utf-8")

            # Manual milestone MUST remain unchecked even though all Essential tasks are checked!
            self.assertIs(progress.parse_essential_milestone_checked(plan2), False)
            self.assertIs(progress.parse_essential_milestone_checked(mob2), False)

            # Student notes with literal backticks and ambiguous text survived verbatim on BOTH desktop and mobile!
            for body in (plan2, mob2):
                self.assertIn("Remember `git status` and `foo_bar()` before exam", " ".join(body.split()))
                self.assertIn("Review induction proof", " ".join(body.split()))
                self.assertIn("Ambiguous `unpaired backtick and ``double`` literal", " ".join(body.split()))

            # No duplicate generated notes on T01/T02/T03!
            self.assertEqual(plan2.count("Use `Sₙ"), 1)
            self.assertEqual(plan2.count("Find the eigenvalues of"), 1)
            self.assertEqual(plan2.count("Prove `‖αAx‖₂"), 1)
            self.assertEqual(mob2.count("Sₙ = ∑ᵢ₌₁ⁿ i²"), 1)
            self.assertEqual(mob2.count("Check λ₁ = 3, λ₂ = 1."), 1)
            self.assertEqual(mob2.count("for ½ ≤ α ≤ 1."), 1)

            # Now uncheck T02 on BOTH files, check the manual milestone on mobile (with T02 unchecked!),
            # and republish a THIRD time (rev 3) to verify idempotence, no stale recheck, and manual milestone persistence.
            plan_path.write_text(plan2.replace("- [x] T02 ", "- [ ] T02 ", 1), encoding="utf-8")
            mob_path.write_text(
                mob2.replace("[x] T02 ", "[ ] T02 ", 1).replace(
                    "[ ] Essential — 80/20 complete", "[x] Essential — 80/20 complete", 1
                ),
                encoding="utf-8",
            )
            pub3 = checklist.publish_module_outputs(
                root,
                module_name="Applied Mathematics",
                study_plan=plan,
                synthesis_products=products,
            )
            self.assertEqual(pub3["revision"], 3)
            self.assertEqual(pub3["preserved_checked"], ["T01", "T03"])
            plan3 = plan_path.read_text(encoding="utf-8")
            mob3 = mob_path.read_text(encoding="utf-8")
            self.assertIs(progress.parse_essential_milestone_checked(plan3), True)
            self.assertIs(progress.parse_essential_milestone_checked(mob3), True)
            self.assertIn("- [ ] T02 ", plan3)
            self.assertIn("[ ] T02 ", mob3)
            # Zero duplication across repeated republishes.
            self.assertEqual(plan3.count("Remember `git status`"), 1)
            self.assertEqual(mob3.count("Remember `git status`"), 1)
            self.assertEqual(plan3.count("Use `Sₙ"), 1)
            self.assertEqual(mob3.count("Check λ₁ = 3, λ₂ = 1."), 1)
            self.assertEqual(mob3.count("for ½ ≤ α ≤ 1."), 1)
            self.assertTrue(checklist.validate_module_parity(plan3, mob3)["ok"])

    def test_legacy_v11_v12_and_v20_formats_upgrade_to_variant_b_preserving_checks_notes_and_backticks(
        self,
    ) -> None:
        from scripts import subject_state
        from tests import publication_fixture

        # v1.1.0 / v1.2.0 / v2.0.0 legacy mobile & desktop inputs upgrade cleanly into Variant B.
        for label, legacy_files in (
            (
                "v1.1.0",
                {
                    "STUDY_CHECKLIST.md": (
                        "# Applied Mathematics Study Checklist\n\n"
                        "- [x] T01 (15 min) Read Sum of squares\n"
                        "  - Note — Keep `legacy_v11()` literal\n"
                        "- [ ] T02 (15 min) Read Symmetric matrices\n"
                    ),
                    "STUDY_CHECKLIST_MOBILE.txt": (
                        "Applied Mathematics Study Checklist\n\n"
                        "[x] T01 (15 min) Read Sum of squares\n"
                        "  Lecture Notes [Series A].pdf\n"
                        "[ ] T02 (15 min) Read Symmetric matrices\n"
                    ),
                },
            ),
            (
                "v1.2.0",
                {
                    "STUDY_CHECKLIST.md": (
                        "# Applied Mathematics Study Checklist\n"
                        "Revision: 2\n\n"
                        "- [x] T01 (15 min) Read Sum of squares\n"
                        "  - Note — Check `v12_flag` after move\n"
                        "- [ ] T02 (15 min) Read Symmetric matrices\n"
                    ),
                    "STUDY_CHECKLIST_MOBILE.txt": (
                        "Applied Mathematics Study Checklist\n"
                        "Revision: 2\n\n"
                        "[x] T01 (15 min) Read Sum of squares\n"
                        "  Lecture Notes [Series A].pdf\n"
                        "[ ] T02 (15 min) Read Symmetric matrices\n"
                    ),
                },
            ),
            (
                "v2.0.0",
                {
                    "Applied Mathematics plan.md": (
                        "# Applied Mathematics Study Plan\n"
                        "Revision: 1\n\n"
                        "## Essential — 80/20\n\n"
                        "### 1. Spectral bounds and sums\n\n"
                        "**1/1 exams** · Energy bound 1×\n\n"
                        "- [x] T01 Read **[Lecture Notes (Series A)](Lecture%20Notes%20%5BSeries%20A%5D.pdf#page=2)** — pp. 2–3, Sum of squares\n"
                        "  - Note — Keep `v20_note` intact\n"
                        "- [ ] T02 Read **[Lecture Notes (Series A)](Lecture%20Notes%20%5BSeries%20A%5D.pdf#page=6)** — pp. 6–7, Symmetric matrices\n"
                        "- [ ] T03 Solve **[2024 exam](Final%20Exam%20%5BSet%20B%5D.pdf#page=4)** — p. 4, Question 1, Energy bound\n\n"
                        "---\n\n"
                        "- [x] Essential — 80/20 complete (stop here or continue with Beyond 80/20 — Road to Excellence below)\n\n"
                        "---\n"
                    ),
                    "Applied Mathematics plan mobile.txt": (
                        "Applied Mathematics Study Plan\n"
                        "Revision: 1\n\n"
                        "Essential — 80/20\n\n"
                        "1. Spectral bounds and sums\n\n"
                        "1/1 exams · Energy bound 1×\n\n"
                        "[x] T01 Read — Sum of squares\n"
                        "  Lecture Notes [Series A].pdf\n"
                        "  pp. 2–3\n\n"
                        "[ ] T02 Read — Symmetric matrices\n"
                        "  Lecture Notes [Series A].pdf\n"
                        "  pp. 6–7\n\n"
                        "[ ] T03 Solve — Energy bound\n"
                        "  Final Exam [Set B].pdf\n"
                        "  p. 4, Question 1, Energy bound\n\n"
                        "---\n\n"
                        "[x] Essential — 80/20 complete (stop here or\n"
                        "    continue with Beyond 80/20 — Road to\n"
                        "    Excellence below)\n\n"
                        "---\n"
                    ),
                },
            ),
        ):
            with self.subTest(legacy_version=label):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp) / "subject"
                    root.mkdir()
                    products, plan = _build_applied_math_fixture(root)
                    base = subject_state.ensure_state_dir(root)
                    subject_state.atomic_write_json(
                        base / "student-profile.json",
                        {
                            "schema_version": subject_state.SCHEMA_VERSION,
                            "module_name": "Applied Mathematics",
                            "output_language": "english",
                        },
                    )
                    subject_state.atomic_write_json(
                        base / "state.json",
                        {
                            "schema_version": subject_state.SCHEMA_VERSION,
                            "subject_name": "Applied Mathematics",
                            "execution": "autonomous",
                        },
                    )
                    reg = subject_state.ArtifactRegistry(root)
                    for fname, body in legacy_files.items():
                        fp = root / fname
                        fp.write_text(body, encoding="utf-8")
                        aid = f"MODULE:Applied Mathematics:{fname}" if label == "v2.0.0" else f"LEGACY:{fname}"
                        reg.register(
                            artifact_id=aid,
                            kind=fname,
                            revision=1,
                            locator=fname,
                            sha256=subject_state.sha256_file(fp),
                            exposure_rule="public",
                            status="active",
                        )
                    # Seed task_id_map so T01/T02/T03 map cleanly onto the upgraded plan.
                    prog_doc = progress.load_progress(base)
                    prog_doc["task_id_map"] = {t["task_key"]: t["id"] for t in plan["tasks"] if t.get("task_key")}
                    prog_doc["exported_checked"] = ["T01", "T02"]  # stale T02 must NOT re-check T02!
                    progress.save_progress(base, prog_doc)
                    publication_fixture.review_for_publication(root, plan)

                    res = checklist.publish_module_outputs(
                        root,
                        module_name="Applied Mathematics",
                        study_plan=plan,
                        synthesis_products=products,
                    )
                    self.assertIn("T01", res["preserved_checked"])
                    self.assertNotIn("T02", res["preserved_checked"])
                    mob = (root / "Applied Mathematics plan mobile.txt").read_text(encoding="utf-8")
                    md = (root / "Applied Mathematics plan.md").read_text(encoding="utf-8")
                    self.assertIn("============================", mob)
                    self.assertIn("----------------------------\n", mob)
                    self.assertIn("  Lecture Notes [Series A].pdf · pp. 2–3", mob)
                    self.assertIn("    Stop here or continue below.", mob)
                    expected_marker = {"v1.1.0": "`legacy_v11()`", "v1.2.0": "`v12_flag`", "v2.0.0": "`v20_note`"}[label]
                    self.assertIn(expected_marker, md)
                    self.assertIn(expected_marker, mob)
                    if label == "v2.0.0":
                        self.assertIs(progress.parse_essential_milestone_checked(mob), True)
                        self.assertIs(progress.parse_essential_milestone_checked(md), True)
                    self.assertTrue(checklist.validate_module_parity(md, mob)["ok"])

    def test_in_place_edited_note_does_not_resurrect_old_note_on_republish(self) -> None:
        from scripts import subject_state
        from tests import publication_fixture

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            products, plan = _build_applied_math_fixture(root)
            base = subject_state.ensure_state_dir(root)
            subject_state.atomic_write_json(
                base / "student-profile.json",
                {"schema_version": subject_state.SCHEMA_VERSION, "module_name": "Applied Mathematics", "output_language": "english"},
            )
            subject_state.atomic_write_json(
                base / "state.json",
                {"schema_version": subject_state.SCHEMA_VERSION, "subject_name": "Applied Mathematics", "execution": "autonomous"},
            )
            publication_fixture.review_for_publication(root, plan)

            checklist.publish_module_outputs(root, module_name="Applied Mathematics", study_plan=plan, synthesis_products=products)
            mob_path = root / "Applied Mathematics plan mobile.txt"
            plan_path = root / "Applied Mathematics plan.md"

            # Add a student note on mobile, publish rev 2.
            mob1 = mob_path.read_text(encoding="utf-8")
            mob_path.write_text(
                mob1.replace(
                    "    Sₙ = ∑ᵢ₌₁ⁿ i² = n(n + 1)(2n + 1)⁄6\n",
                    "    Sₙ = ∑ᵢ₌₁ⁿ i² = n(n + 1)(2n + 1)⁄6\n  Note — Draft note v1 with `cmd_a`\n",
                    1,
                ),
                encoding="utf-8",
            )
            checklist.publish_module_outputs(root, module_name="Applied Mathematics", study_plan=plan, synthesis_products=products)
            self.assertIn("Draft note v1 with `cmd_a`", plan_path.read_text(encoding="utf-8"))

            # Edit that student note IN PLACE on mobile ONLY (desktop still has v1) and republish rev 3.
            mob2 = mob_path.read_text(encoding="utf-8")
            mob_path.write_text(mob2.replace("Draft note v1 with `cmd_a`", "Edited note v2 with `cmd_b`", 1), encoding="utf-8")
            checklist.publish_module_outputs(root, module_name="Applied Mathematics", study_plan=plan, synthesis_products=products)
            plan3 = plan_path.read_text(encoding="utf-8")
            mob3 = mob_path.read_text(encoding="utf-8")
            for body in (plan3, mob3):
                self.assertIn("Edited note v2 with `cmd_b`", " ".join(body.split()))
                self.assertNotIn("Draft note v1 with `cmd_a`", " ".join(body.split()))

            # Edit IN PLACE on BOTH files and republish rev 4 — still zero resurrection from progress.json!
            plan_path.write_text(plan3.replace("Edited note v2 with `cmd_b`", "Final note v3", 1), encoding="utf-8")
            mob_path.write_text(mob3.replace("Edited note v2 with `cmd_b`", "Final note v3", 1), encoding="utf-8")
            checklist.publish_module_outputs(root, module_name="Applied Mathematics", study_plan=plan, synthesis_products=products)
            for body in (plan_path.read_text(encoding="utf-8"), mob_path.read_text(encoding="utf-8")):
                self.assertIn("Final note v3", " ".join(body.split()))
                self.assertNotIn("Edited note v2", " ".join(body.split()))

    def test_formula_note_edge_cases_and_cohort_parity_round_trip_without_duplication(self) -> None:
        from scripts import subject_state
        from tests import publication_fixture

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            products, plan = _build_applied_math_fixture(root)
            edge_notes = [
                # Long wrapped lead-in + Unicode formula
                f"Use the standard Cauchy-Schwarz inequality to verify `{FORMULA_SUM}`.",
                # ASCII formula + trailing period + French accented sentence
                f"Vérifier `{FORMULA_MAT}`. Étudier `λ₁ = 3`.",
                # Formula-first note + lowercase continuation without math Unicode
                f"`{FORMULA_NORM}` using Cauchy-Schwarz.",
            ]
            for task, note_txt in zip(plan["tasks"], edge_notes):
                task["notes"] = [note_txt]
            mixed_note = "Check `⟨u, v⟩ = 0` and keep literal `v2.0` tag intact."
            plan["tasks"][0]["notes"].append(mixed_note)
            # Also add a short-formula-before-comma note and comma-split overlong formula on T03.
            plan["tasks"][2]["notes"].append(f"For `{FORMULA_ALPHA}`, prove `{FORMULA_NORM}`.")
            plan["tasks"][2]["notes"].append("Verify `A = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]`.")

            base = subject_state.ensure_state_dir(root)
            subject_state.atomic_write_json(
                base / "student-profile.json",
                {"schema_version": subject_state.SCHEMA_VERSION, "module_name": "Applied Mathematics", "output_language": "english"},
            )
            subject_state.atomic_write_json(
                base / "state.json",
                {"schema_version": subject_state.SCHEMA_VERSION, "subject_name": "Applied Mathematics", "execution": "autonomous"},
            )
            publication_fixture.review_for_publication(root, plan)

            checklist.publish_module_outputs(root, module_name="Applied Mathematics", study_plan=plan, synthesis_products=products)
            mob1 = (root / "Applied Mathematics plan mobile.txt").read_text(encoding="utf-8")
            self.assertNotIn("\n  , prove", mob1)
            self.assertNotIn("\n    , 13]", mob1)

            self.assertIn("  Note — Check ⟨u, v⟩ = 0\n  and keep literal `v2.0` tag intact.", mob1)
            subject_state.atomic_write_json(base / "planning/study-plan.json", plan)
            progress.apply_import(root)
            imported = progress.load_progress(base)["notes"]["T01"]
            self.assertEqual(imported, [edge_notes[0], mixed_note])

            # Republish twice: zero note duplication or "Note — Note —" corruption.
            checklist.publish_module_outputs(root, module_name="Applied Mathematics", study_plan=plan, synthesis_products=products)
            checklist.publish_module_outputs(root, module_name="Applied Mathematics", study_plan=plan, synthesis_products=products)
            plan3 = (root / "Applied Mathematics plan.md").read_text(encoding="utf-8")
            mob3 = (root / "Applied Mathematics plan mobile.txt").read_text(encoding="utf-8")
            self.assertNotIn("Note — Note —", plan3)
            self.assertNotIn("Note — Note —", mob3)
            for body in (plan3, mob3):
                self.assertEqual(body.count("⟨u, v⟩"), 1)
                self.assertEqual(body.count("`v2.0`"), 1)
            self.assertEqual(plan3.count("Cauchy-Schwarz inequality"), 1)
            self.assertEqual(plan3.count("Vérifier `A = [[2, 1], [1, 2]]`"), 1)
            self.assertEqual(plan3.count("using Cauchy-Schwarz."), 1)
            self.assertEqual(plan3.count("10, 11, 12, 13]"), 1)
            self.assertTrue(checklist.validate_module_parity(plan3, mob3)["ok"])

    def test_undated_sitting_and_prefixed_placeholder_variant_ids_never_leak_and_wrapped_cohorts_pass_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            _write_minimal_pdf(root / EXAM_NAME, 5)
            course = {
                "schema_version": "1.2.0",
                "topics": [{"topic_id": "t1", "title": "Spectral decomposition", "locator": EXAM_NAME, "pages": [1, 2]}],
            }
            assessments = [
                {
                    "canonical_assessment_id": "final24",
                    "sitting_id": "final24",
                    "assessment_type": "final",
                    "instructor": "Prof Alexander Montgomery-Smith",
                    "syllabus_period": "Spring 2024 Revised Curriculum",
                    "readability": "readable",
                    "statement_sources": [EXAM_NAME],
                    "source_locator": EXAM_NAME,
                },
                {
                    "canonical_assessment_id": "mid_bad",
                    "sitting_id": "mid_bad",
                    "assessment_type": "midterm",
                    "instructor": "Prof A",
                    "syllabus_period": "2023",
                    "readability": "indeterminate",
                    "statement_sources": [EXAM_NAME],
                    "source_locator": EXAM_NAME,
                },
            ]
            qs = [{
                "canonical_id": "q1",
                "canonical_assessment_id": "final24",
                "sitting_id": "final24",
                "family_id": "spec_fam",
                "pattern_label": "Diagonalize matrix",
                "topic_ids": ["t1"],
                "prompt": "Diagonalize a symmetric matrix.",
                "variant_id": "VAR-base",
                "constraints": ["real symmetric"],
                "source_locator": EXAM_NAME,
                "pages": [4, 4],
                "exercise": "Question 1",
                "final_scope": "in_scope",
            }]
            products = synthesis.synthesize_evidence(
                {"assessments": assessments, "question_bank": qs, "exclusions": [], "unreadable_sources": []},
                course_map=course,
                write=False,
            )
            plan = synthesis.build_study_plan(
                products, course_map=course, profile={"module_name": "Spectral", "output_language": "english"}
            )
            out, _ = checklist.render_module_outputs(
                module_name="Spectral", study_plan=plan, synthesis_products=products, root=root
            )
            report = out["Spectral exam patterns.md"]
            self.assertNotIn("final24", report)
            self.assertNotIn("VAR-base", report)
            self.assertIn("real symmetric", report)
            self.assertIn(EXAM_NAME, report)
            self.assertTrue(checklist.validate_module_parity(out["Spectral plan.md"], out["Spectral plan mobile.txt"])["ok"])


if __name__ == "__main__":
    unittest.main()
