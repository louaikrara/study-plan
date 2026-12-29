"""Tests for issue #38: phone-width (~44 char) wrapped mobile checklist layout, parity, and parser."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts import checklist, markdown_lint, progress, synthesis


_BIDI_CONTROLS = ("\u200f", "\u200e", "\u2066", "\u2067", "\u2068", "\u2069")
_WRAP_LIMIT = 44


def _assert_zero_bidi(tc: unittest.TestCase, text: str, label: str = "mobile") -> None:
    for ch in _BIDI_CONTROLS:
        tc.assertNotIn(ch, text, f"{label}: unexpected bidi control U+{ord(ch):04X}")


def _make_course_fixture(root: Path) -> tuple[dict, dict, dict]:
    course_01 = "Courses/Course 01 [ABR] — محاضرة.pdf"
    course_long = "Courses/Semester 2/Algorithms and Data Structures/Course 02 [Trees].pdf"
    td_01 = "TD/TD 01 [Bases].pdf"
    exam_2024 = "Exams/2024 exam.pdf"
    for rel in (course_01, course_long, td_01, exam_2024):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.4\n%%EOF\n")

    course_map = {
        "schema_version": "1.2.0",
        "topics": [
            {
                "topic_id": "binary_rep",
                "title": "Binary representation",
                "source_id": "C01",
                "locator": course_01,
                "pages": [9, 20],
                "prerequisites": [],
                "emphasized": True,
                "passages": [
                    {
                        "passage_id": "bin-conv",
                        "source_id": "C01",
                        "locator": course_01,
                        "pages": [9, 12],
                        "passage_label": "Binary conversion",
                    },
                    {
                        "passage_id": "twos-comp",
                        "source_id": "C01",
                        "locator": course_01,
                        "pages": [18, 20],
                        "worked_example": "Worked Example 2.4: Two's complement",
                    },
                    {
                        "passage_id": "long-path",
                        "source_id": "C02",
                        "locator": course_long,
                        "pages": [3, 4],
                        "passage_label": "Signed overflow check",
                    },
                ],
                "td_links": [
                    {
                        "td_id": "td01-ex1",
                        "source_id": "TD01",
                        "locator": td_01,
                        "pages": [2, 3],
                        "exercise": "Exercise 1: Base conversions",
                        "subpart": "parts (a)–(c)",
                        "label": "Conversion binaire [ABR]",
                    }
                ],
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
                "syllabus_period": "2024-2025",
                "readability": "readable",
                "statement_sources": [exam_2024],
                "source_locator": exam_2024,
            }
        ],
        "question_bank": [
            {
                "canonical_id": "q-2024-1",
                "canonical_assessment_id": "ex-2024",
                "sitting_id": "ex-2024",
                "year": 2024,
                "family_id": "signed_arith",
                "pattern_label": "Compute signed arithmetic",
                "topic_ids": ["binary_rep"],
                "prompt": "Compute two's complement sum and overflow flag.",
                "source_locator": exam_2024,
                "pages": [1, 1],
                "exercise": "Exercise 1",
                "subpart": "part (b)",
                "final_scope": "in_scope",
            }
        ],
        "exclusions": [],
        "unreadable_sources": [],
    }
    profile = {"module_name": "Architecture", "output_language": "english"}
    products = synthesis.synthesize_evidence(reconciled, course_map=course_map, profile=profile, write=False)
    return course_map, products, profile


class TestMobileWrappedTaskLayout(unittest.TestCase):
    def test_mobile_tasks_split_into_indented_path_and_locator_lines_within_44_chars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_course_fixture(root)
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            outputs, _ = checklist.render_module_outputs(
                module_name="Architecture",
                study_plan=plan,
                synthesis_products=products,
                root=root,
                output_language="english",
            )
            mobile_txt = outputs["Architecture plan mobile.txt"]
            _assert_zero_bidi(self, mobile_txt)
            self.assertNotIn("](", mobile_txt)

            # Exact #38 prototype snippet for the first reading task.
            expected_t01 = (
                "[ ] T01 Read — Binary conversion\n"
                "  Courses/Course 01 [ABR] — محاضرة.pdf\n"
                "  pp. 9–12"
            )
            self.assertIn(expected_t01, mobile_txt)

            self.assertIn("  Courses/Semester 2/\n    Algorithms and Data Structures/\n"
                          "    Course 02 [Trees].pdf\n  pp. 3–4", mobile_txt)
            self.assertFalse(progress.parse_checklist_progress(mobile_txt)["notes"])
            self.assertTrue(checklist.validate_module_parity(outputs["Architecture plan.md"], mobile_txt)["ok"])
            self.assertIn(
                "[ ] T02 Read — Worked Example 2.4: Two's\n"
                "    complement\n"
                "  Courses/Course 01 [ABR] — محاضرة.pdf\n"
                "  pp. 18–20",
                mobile_txt,
            )

            # TD/TP task splits verbatim title, intact path, and wrapped locator line.
            self.assertIn(
                "[ ] T04 Solve — Conversion binaire [ABR],\n"
                "    Binary representation\n"
                "  TD/TD 01 [Bases].pdf\n"
                "  pp. 2–3, Exercise 1: Base conversions,\n"
                "    parts (a)–(c)",
                mobile_txt,
            )

            # Exam practice task splits verbatim labels, intact path, and locator line.
            self.assertIn(
                "[ ] T05 Solve — Compute signed arithmetic,\n"
                "    Binary representation\n"
                "  Exams/2024 exam.pdf\n"
                "  p. 1, Exercise 1, part (b)",
                mobile_txt,
            )

            # All task header and locator lines stay within 44 characters (only an indivisible filename may exceed).
            for line in mobile_txt.splitlines():
                if line.startswith(("[ ] T", "[x] T", "    ", "  pp.", "  p.", "  ص.")):
                    self.assertLessEqual(len(line), _WRAP_LIMIT, f"Line exceeds {_WRAP_LIMIT} chars ({len(line)}): {line!r}")

    def test_overwidth_basename_is_literal_and_path_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_course_fixture(root)
            name = "Course [01] " + "A" * 46 + ".pdf"
            (root / "Courses" / name).write_bytes(b"%PDF-1.4")
            course_map["topics"][0]["passages"][0]["locator"] = "Courses/" + name
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile)
            outputs, _ = checklist.render_module_outputs(module_name="Architecture", study_plan=plan,
                                                         synthesis_products=products, root=root)
            mobile = outputs["Architecture plan mobile.txt"]
            self.assertIn("  Courses/\n    " + name + "\n", mobile)
            self.assertFalse(progress.parse_checklist_progress(mobile)["notes"])
            self.assertTrue(checklist.validate_module_parity(outputs["Architecture plan.md"], mobile)["ok"])
            self.assertFalse(checklist.validate_module_parity(outputs["Architecture plan.md"],
                                                             mobile.replace(name, "Other.pdf"))["ok"])

    def test_mobile_wraps_prose_headings_recurrence_callouts_milestone_and_gaps_in_en_fr_ar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_01 = "Courses/Course 01 [ABR] — محاضرة.pdf"
            td_01 = "TD/TD 01 [Bases].pdf"
            exam_2024 = "Exams/2024 exam.pdf"
            for rel in (course_01, td_01, exam_2024):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"%PDF-1.4\n%%EOF\n")

            long_topic_title = "Binary trees and balanced search tree traversal methods"
            course_map = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "topic_id": "bst",
                        "title": long_topic_title,
                        "source_id": "C01",
                        "locator": course_01,
                        "pages": [9, 12],
                        "prerequisites": [],
                        "emphasized": True,
                        "missing_foundations": [
                            {
                                "foundation": "pointer basics",
                                "detail": (
                                    "Supplied materials skip basic tree terminology "
                                    "(node, root, left/right child); review this foundation "
                                    "before starting the first insertion task."
                                ),
                                "dependent_task_kind": "td_tp",
                            }
                        ],
                        "td_links": [
                            {
                                "td_id": "td01-ex1",
                                "source_id": "TD01",
                                "locator": td_01,
                                "pages": [2, 3],
                                "exercise": "Exercise 1: Base conversions",
                                "subpart": "parts (a)–(c)",
                            }
                        ],
                    },
                    {
                        "topic_id": "excluded_topic",
                        "title": "Advanced Red-Black Tree Balancing",
                        "source_id": "C01",
                        "locator": "",
                        "prerequisites": [],
                        "excluded": True,
                        "exclusion_reason": "excluded by exam guidance",
                        "td_links": [],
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
                        "syllabus_period": "2024-2025",
                        "readability": "readable",
                        "statement_sources": [exam_2024],
                        "source_locator": exam_2024,
                    },
                    {
                        "canonical_assessment_id": "ex-2025",
                        "sitting_id": "ex-2025",
                        "year": 2025,
                        "assessment_type": "resit",
                        "instructor": "Prof A",
                        "syllabus_period": "2024-2025",
                        "readability": "readable",
                        "statement_sources": [exam_2024],
                        "source_locator": exam_2024,
                    },
                ],
                "question_bank": [
                    {
                        "canonical_id": "q-2024-1",
                        "canonical_assessment_id": "ex-2024",
                        "sitting_id": "ex-2024",
                        "year": 2024,
                        "family_id": "insert_bst",
                        "pattern_label": "Construct a BST by inserting keys",
                        "topic_ids": ["bst"],
                        "prompt": "Insert keys into an empty BST.",
                        "source_locator": exam_2024,
                        "pages": [1, 1],
                        "exercise": "Exercise 1",
                        "final_scope": "in_scope",
                    },
                    {
                        "canonical_id": "q-2025-1",
                        "canonical_assessment_id": "ex-2025",
                        "sitting_id": "ex-2025",
                        "year": 2025,
                        "family_id": "traverse_bst",
                        "pattern_label": "Trace inorder traversal of BST",
                        "topic_ids": ["bst"],
                        "prompt": "Trace inorder traversal.",
                        "source_locator": exam_2024,
                        "pages": [2, 2],
                        "exercise": "Exercise 2",
                        "final_scope": "in_scope",
                    },
                ],
                "exclusions": [],
                "unreadable_sources": [],
            }
            long_note = (
                "Remember to verify left and right pointer invariants before rebalancing "
                "any node during the exam."
            )
            cases = (
                ("english", "Essential — 80/20 complete", "Missing foundation:", "Note — "),
                ("french", "Essentiel — 80/20 terminé", "Base manquante :", "Remarque — "),
                ("arabic", "اكتمل الأساسي — 80/20", "أساس مفقود:", "ملاحظة — "),
            )
            for lang, ms_head, mf_prefix, note_prefix in cases:
                with self.subTest(lang=lang):
                    profile = {"module_name": "Algorithms and Data Structures [S3]", "output_language": lang}
                    products = synthesis.synthesize_evidence(reconciled, course_map=course_map, profile=profile, write=False)
                    plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
                    # Add a missing-locator task to exercise wrapped Missing reference line too.
                    plan["tasks"].append({
                        "id": "T90",
                        "kind": "read",
                        "section": "core",
                        "topic_id": "bst",
                        "title": "Read missing notes",
                        "source_locator": "Courses/DoesNotExist.pdf",
                        "pages": [3, 5],
                        "passage_label": "Missing chapter summary",
                    })
                    plan["core_topics"][0]["tasks"].append(plan["tasks"][-1])
                    first_tid = plan["tasks"][0]["id"]
                    outputs, _ = checklist.render_module_outputs(
                        module_name="Algorithms and Data Structures [S3]",
                        study_plan=plan,
                        synthesis_products=products,
                        root=root,
                        notes_by_id={first_tid: [long_note]},
                        output_language=lang,
                    )
                    mobile_txt = outputs["Algorithms and Data Structures [S3] plan mobile.txt"]
                    _assert_zero_bidi(self, mobile_txt, label=lang)
                    self.assertNotIn("](", mobile_txt)

                    # Every line except intact literal source file paths must fit within 44 chars.
                    intact_paths = {course_01, td_01, exam_2024}
                    for line in mobile_txt.splitlines():
                        if line.strip() in intact_paths:
                            continue
                        self.assertLessEqual(
                            len(line),
                            _WRAP_LIMIT,
                            f"{lang}: line exceeds {_WRAP_LIMIT} chars ({len(line)}): {line!r}",
                        )

                    # Normalized text retains localized headings, milestone, callout, and note.
                    norm = " ".join(mobile_txt.split())
                    self.assertIn(ms_head, norm)
                    self.assertIn(mf_prefix, norm)
                    self.assertIn(note_prefix, norm)
                    self.assertIn(long_topic_title, norm)
                    self.assertIn(long_note, norm)
                    # Arabic keeps parenthesized (N×) counts and Arabic-first recurrence label.
                    if lang == "arabic":
                        self.assertIn("التكرار: 1/1 امتحانات", norm)
                        self.assertIn("(1×)", norm)
                    # Task blocks are separated by a blank line (after note or locator).
                    self.assertIn("any node during the exam.\n\n" + mf_prefix, mobile_txt)
                    self.assertIn("parts (a)–(c)\n\n[ ] T03 ", mobile_txt)
                    # Topic heading is separated from recurrence line by a blank line.
                    self.assertIn("traversal methods\n\n", mobile_txt)
                    # Revision line sits directly after wrapped title before blank line.
                    self.assertEqual(progress.parse_checklist_progress(mobile_txt)["revision"], 1)

    def test_parity_validator_tracks_wrapped_titles_headings_callouts_milestones_and_rejects_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_course_fixture(root)
            course_map["topics"][0]["title"] = "Binary trees and balanced search tree traversal methods"
            course_map["topics"][0]["missing_foundations"] = [
                {
                    "foundation": "pointer basics",
                    "detail": (
                        "Supplied materials skip basic tree terminology "
                        "(node, root, left/right child); review this foundation "
                        "before starting the first insertion task."
                    ),
                    "dependent_task_kind": "td_tp",
                }
            ]
            products = synthesis.synthesize_evidence(
                {
                    "assessments": [],
                    "question_bank": [],
                    "exclusions": [],
                    "unreadable_sources": [],
                },
                course_map=course_map,
                profile=profile,
                write=False,
            )
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            outputs, _ = checklist.render_module_outputs(
                module_name="Algorithms and Data Structures [S3]",
                study_plan=plan,
                synthesis_products=products,
                root=root,
                essential_milestone_checked=True,
                output_language="english",
            )
            plan_md = outputs["Algorithms and Data Structures [S3] plan.md"]
            mobile_txt = outputs["Algorithms and Data Structures [S3] plan mobile.txt"]

            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

            # Dropping a continuation line of wrapped title, heading, callout, or milestone breaks parity.
            mutations = (
                ("dropped_title_cont", mobile_txt.replace("Plan\nRevision: 1", "Revision: 1", 1)),
                ("dropped_heading_cont", mobile_txt.replace("traversal methods\n\n", "\n", 1)),
                ("dropped_callout_cont", mobile_txt.replace("before starting the first insertion task.\n", "", 1)),
                ("dropped_milestone_cont", mobile_txt.replace("    Excellence below)\n", "", 1)),
                ("unframed_milestone", mobile_txt.replace("---\n\n[x] ", "[x] ", 1)),
                ("status_flip", mobile_txt.replace("[ ] T01 ", "[x] T01 ", 1)),
                ("markdown_link", mobile_txt + "\n[file](Courses/a.pdf)\n"),
                ("bidi_control", mobile_txt.replace("T01", "\u200fT01", 1)),
                ("dropped_task_label", mobile_txt.replace(" — Binary conversion", "", 1)),
                ("dropped_task_path", mobile_txt.replace("  Courses/Course 01 [ABR] — محاضرة.pdf\n", "", 1)),
                ("dropped_task_locator", mobile_txt.replace("  pp. 9–12\n", "", 1)),
            )
            for name, mutated in mutations:
                with self.subTest(mutation=name):
                    res = checklist.validate_module_parity(plan_md, mutated)
                    self.assertFalse(res["ok"], f"Expected parity failure for {name}")

    def test_progress_and_milestone_parsers_handle_wrapped_mobile_en_fr_ar_and_legacy_single_line(self) -> None:
        cases = (
            (
                "english",
                "Note — ",
                "Missing foundation: Supplied materials skip\n"
                "basic tree terminology before insertion.\n",
                "[x] Essential — 80/20 complete (stop here or\n"
                "    continue with Beyond 80/20 — Road to\n"
                "    Excellence below)\n",
                "Missing reference: Very long lecture\n"
                "    notes [ABR]\n",
                "  pp. 2–3, Exercise 1: Base conversions,\n"
                "    parts (a)–(c)\n",
            ),
            (
                "french",
                "Remarque — ",
                "Base manquante : Les supports omettent les\n"
                "notions de base avant l'insertion.\n",
                "[x] Essentiel — 80/20 terminé (arrêtez-vous\n"
                "    ici ou continuez avec Au-delà du 80/20 —\n"
                "    Vers l'excellence ci-dessous)\n",
                "Référence manquante: Support de cours\n"
                "    introuvable [ABR]\n",
                "  pp. 2–3, Exercice 2 [Override],\n"
                "    parties (a)–(b)\n",
            ),
            (
                "arabic",
                "ملاحظة — ",
                "أساس مفقود: المواد لا تغطي مفاهيم الأشجار\n"
                "الأساسية قبل الإدراج.\n",
                "[x] اكتمل الأساسي — 80/20 (توقف هنا أو تابع\n"
                "    مع ما بعد 80/20 — نحو التميز أدناه)\n",
                "مرجع مفقود: محاضرة طويلة\n"
                "    غير موجودة [ABR]\n",
                "  ص. 2–3، التمرين 1،\n"
                "    الجزء (أ)\n",
            ),
        )
        for lang, note_prefix, callout_block, milestone_block, missing_ref_block, locator_block in cases:
            with self.subTest(lang=lang):
                wrapped_mobile = (
                    "Algorithms and Data Structures [S3] Study\n"
                    "Plan\n"
                    "Revision: 4\n\n"
                    "Essential — 80/20\n\n"
                    "1. Binary trees and balanced search tree\n"
                    "traversal methods\n\n"
                    "1/1 exams · Construct a BST 1×\n\n"
                    "[x] T01 Read — Worked Example 2.4: Two's\n"
                    "    complement\n"
                    "  Course 01 [ABR] — محاضرة.pdf\n"
                    f"{locator_block}"
                    f"  {note_prefix}Check sign extension when\n"
                    "    converting negative values.\n"
                    f"{callout_block}\n"
                    "[ ] T02 Solve — Exercise 1\n"
                    "  TD/TD 01 [Bases].pdf\n"
                    "  Warm-up 1\n"
                    "  Redo on paper\n\n"
                    "[X] T03 Read — Missing chapter summary\n"
                    f"  {missing_ref_block}"
                    "  pp. 3–5\n\n"
                    "[ ] T04 Solve — Earlier note placement\n"
                    "  Note: Revisit edge case\n"
                    "  Course 02 [Root].pdf\n"
                    "  pp. 7–8\n\n"
                    "---\n\n"
                    f"{milestone_block}\n"
                    "---\n"
                )
                parsed = progress.parse_checklist_progress(wrapped_mobile)
                self.assertEqual(parsed["format"], "txt")
                self.assertEqual(parsed["revision"], 4)
                self.assertEqual(parsed["task_ids"], ["T01", "T02", "T03", "T04"])
                self.assertEqual(parsed["checked"], ["T01", "T03"])
                self.assertEqual(
                    parsed["notes"],
                    {
                        "T01": ["Check sign extension when converting negative values."],
                        "T02": ["Redo on paper"],
                        "T04": ["Revisit edge case"],
                    },
                )
                self.assertIs(progress.parse_essential_milestone_checked(wrapped_mobile), True)
                unchecked_milestone = wrapped_mobile.replace("[x] E", "[ ] E").replace("[x] ا", "[ ] ا")
                self.assertIs(progress.parse_essential_milestone_checked(unchecked_milestone), False)
                unframed_milestone = wrapped_mobile.replace("---\n\n", "", 1)
                self.assertIsNone(progress.parse_essential_milestone_checked(unframed_milestone))

        # Legacy single-line module mobile checklist (with RTL bidi controls) & desktop still parse cleanly.
        legacy_single_line_mobile = (
            "\u200fخطة دراسة \u2066POO\u2069\n"
            "\u200f\u2066Revision: 2\u2069\n\n"
            "[x] \u2066T01\u2069 اقرأ Courses/Course 03 [OOP] — محاضرة.pdf — ص. 12–18\n"
            "  ملاحظة — مراجعة سريعة\n"
            "[ ] \u2066T02\u2069 حلّ TD/TD 04.pdf — التمرين 2\n"
        )
        parsed_legacy = progress.parse_checklist_progress(legacy_single_line_mobile)
        self.assertEqual(parsed_legacy["revision"], 2)
        self.assertEqual(parsed_legacy["checked"], ["T01"])
        self.assertEqual(parsed_legacy["notes"], {"T01": ["مراجعة سريعة"]})

        legacy_desktop = (
            "# Old Plan\n"
            "Revision: 3\n\n"
            "- [x] T01 Read **[Course 01](Courses/Course%2001.pdf#page=9)** — pp. 9–12, Binary conversion\n"
            "  - Note — Keep this note\n"
            "- [ ] T02 Solve **[TD 01](TD/TD%2001.pdf#page=2)** — pp. 2–3, Exercise 1\n"
        )
        parsed_desktop = progress.parse_checklist_progress(legacy_desktop)
        self.assertEqual(parsed_desktop["revision"], 3)
        self.assertEqual(parsed_desktop["checked"], ["T01"])
        self.assertEqual(parsed_desktop["notes"], {"T01": ["Keep this note"]})

    def test_publish_mobile_manual_check_and_wrapped_note_round_trip_without_spurious_notes(self) -> None:
        from tests.publication_fixture import review_for_publication

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_course_fixture(root)
            course_map["topics"][0]["missing_foundations"] = [
                {
                    "foundation": "pointer basics",
                    "detail": (
                        "Supplied materials skip basic tree terminology "
                        "(node, root, left/right child); review before insertion."
                    ),
                    "dependent_task_kind": "td_tp",
                }
            ]
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root,
                module_name="Architecture",
                study_plan=plan,
                synthesis_products=products,
            )
            self.assertTrue(pub["ok"])
            mob_path = root / "Architecture plan mobile.txt"
            mob_text = mob_path.read_text(encoding="utf-8")
            # Student checks T01, T04, and the wrapped Essential milestone, and adds a wrapped note under T01.
            mob_edited = mob_text.replace("[ ] T01 ", "[x] T01 ", 1).replace("[ ] T04 ", "[x] T04 ", 1)
            mob_edited = mob_edited.replace("[ ] Essential — 80/20", "[x] Essential — 80/20", 1)
            mob_edited = mob_edited.replace(
                "  pp. 9–12\n",
                "  pp. 9–12\n  Note — Redo binary conversion table\n    without peeking\n",
                1,
            )
            mob_edited = mob_edited.replace("  Courses/Course 01", "  Review/Other.pdf\n  Courses/Course 01", 1)
            mob_path.write_text(mob_edited, encoding="utf-8")

            imp = progress.apply_import(root)
            self.assertEqual(set(imp["merged_checked"]), {"T01", "T04"})
            self.assertEqual(imp["notes"], {"T01": ["Review/Other.pdf", "Redo binary conversion table without peeking"]})

            review_for_publication(root, plan)
            pub2 = checklist.publish_module_outputs(
                root,
                module_name="Architecture",
                study_plan=plan,
                synthesis_products=products,
            )
            self.assertEqual(set(pub2["preserved_checked"]), {"T01", "T04"})
            plan_md2 = (root / "Architecture plan.md").read_text(encoding="utf-8")
            mob_txt2 = mob_path.read_text(encoding="utf-8")
            self.assertIn("- [x] T01 ", plan_md2)
            self.assertIn("- [x] T04 ", plan_md2)
            self.assertIn("Redo binary conversion table without peeking", plan_md2)
            self.assertIn("Review/Other.pdf", plan_md2)
            self.assertIs(progress.parse_essential_milestone_checked(plan_md2), True)
            self.assertIs(progress.parse_essential_milestone_checked(mob_txt2), True)
            self.assertTrue(checklist.validate_module_parity(plan_md2, mob_txt2)["ok"])
            for ln in mob_txt2.splitlines():
                self.assertLessEqual(len(ln), _WRAP_LIMIT, f"Line exceeds {_WRAP_LIMIT}: {ln!r}")

    def test_filename_note_on_either_side_of_generated_reference(self) -> None:
        for lines in (["Check Course 01.pdf", "Courses/Actual.pdf"],
                      ["Courses/Actual.pdf", "Check Course 01.pdf"]):
            text = "[x] T01 Read — Examples\n  " + "\n  ".join(lines) + "\n  p. 2"
            self.assertEqual(progress.parse_checklist_progress(text)["notes"],
                             {"T01": ["Check Course 01.pdf"]})

    def test_unprefixed_student_notes_mentioning_filenames_or_exercises_are_preserved_without_importing_generated_lines(self) -> None:
        wrapped_mobile = (
            "Architecture Study Plan\n"
            "Revision: 2\n\n"
            "Essential — 80/20\n\n"
            "1. Binary representation\n\n"
            "1/1 exams\n\n"
            "[x] T01 Read — Binary conversion\n"
            "  Courses/Course 01 [ABR] — محاضرة.pdf\n"
            "  pp. 9–12\n"
            "  Check Course 01.pdf\n"
            "  Exercise 2 needs review\n"
            "  Open foo/bar.pdf tomorrow\n"
            "  Part 2 was tricky\n\n"
            "[ ] T02 Solve — Base conversions\n"
            "  My Courses/Course 02 [Root].pdf\n"
            "  Exercise 2 needs review\n\n"
            "[ ] T03 Read — Summary\n"
            "  STUDY_MOCK_M01.md\n"
            "  pp. 1–2, Exercise 1: Base conversions,\n"
            "    parts (a)–(c)\n"
            "  Check Course 01.pdf\n\n"
            "[ ] T04 Read — Missing notes\n"
            "  Missing reference: Very long lecture\n"
            "    notes [ABR]\n"
            "  pp. 3–5\n"
            "  Question 3 took 20 minutes\n\n"
            "[ ] T05 Solve — Legacy single-line\n"
            "  Note: Revisit edge case\n"
            "  Course 02 [Root].pdf\n"
            "  pp. 7–8\n"
            "  Check Course 01.pdf\n"
        )
        parsed = progress.parse_checklist_progress(wrapped_mobile)
        self.assertEqual(parsed["task_ids"], ["T01", "T02", "T03", "T04", "T05"])
        self.assertEqual(parsed["checked"], ["T01"])
        self.assertEqual(
            parsed["notes"],
            {
                "T01": [
                    "Check Course 01.pdf",
                    "Exercise 2 needs review",
                    "Open foo/bar.pdf tomorrow",
                    "Part 2 was tricky",
                ],
                "T02": ["Exercise 2 needs review"],
                "T03": ["Check Course 01.pdf"],
                "T04": ["Question 3 took 20 minutes"],
                "T05": ["Revisit edge case", "Check Course 01.pdf"],
            },
        )

        # Legacy single-line module task with path already on the header line.
        legacy_single_line = (
            "Architecture Study Plan\n"
            "Revision: 1\n\n"
            "[x] T01 Read Courses/Course 01.pdf — pp. 1–2\n"
            "  Check Course 01.pdf\n"
            "  Exercise 2 needs review\n"
        )
        parsed_legacy = progress.parse_checklist_progress(legacy_single_line)
        self.assertEqual(
            parsed_legacy["notes"],
            {"T01": ["Check Course 01.pdf", "Exercise 2 needs review"]},
        )

        # Legacy v1.2.0 checklist with multiple refs keeps real refs ignored and note preserved.
        legacy_v12 = (
            "Systems Lab Plan\n"
            "Revision: 2\n\n"
            "D1\n\n"
            "[x] T01 (25 min) Learn span.\n"
            "  notes/lab.md\n"
            "  R1 extra reference\n"
            "  Check Course 01.pdf\n"
            "  Exercise 2 needs review\n"
        )
        parsed_v12 = progress.parse_checklist_progress(legacy_v12)
        self.assertEqual(
            parsed_v12["notes"],
            {"T01": ["Check Course 01.pdf", "Exercise 2 needs review"]},
        )


if __name__ == "__main__":
    unittest.main()
