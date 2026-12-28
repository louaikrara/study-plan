"""Tests for issue #24: Arabic, English, French, and custom mixed-language module outputs with RTL order."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.publication_fixture import review_for_publication
from scripts import checklist, markdown_lint, progress, synthesis


def _assert_balanced_bidi_isolates(testcase: unittest.TestCase, text: str, *, label: str = "text") -> None:
    for lineno, line in enumerate(text.splitlines(), start=1):
        depth = 0
        for ch in line:
            if ch in {"\u2066", "\u2067", "\u2068"}:
                depth += 1
            elif ch == "\u2069":
                depth -= 1
                testcase.assertGreaterEqual(depth, 0, f"{label} line {lineno}: unexpected PDI U+2069")
        testcase.assertEqual(depth, 0, f"{label} line {lineno}: unclosed bidi isolate in {line!r}")


class TestLanguageConfigAndBidiHelpers(unittest.TestCase):
    def test_resolve_language_config_presets_aliases_and_custom_mix(self) -> None:
        self.assertEqual(markdown_lint.resolve_language_config(None)["base"], "english")
        self.assertEqual(markdown_lint.resolve_language_config("ar")["base"], "arabic")
        self.assertTrue(markdown_lint.resolve_language_config("العربية")["rtl"])
        self.assertEqual(markdown_lint.resolve_language_config("français")["base"], "french")
        self.assertFalse(markdown_lint.resolve_language_config("french")["rtl"])
        self.assertEqual(markdown_lint.resolve_language_config("English")["mode"], "english")

        ar_mix = markdown_lint.resolve_language_config(
            "custom",
            "Arabic prose with French technical terms and English code",
        )
        self.assertEqual(ar_mix["mode"], "custom")
        self.assertEqual(ar_mix["base"], "arabic")
        self.assertEqual(ar_mix["headings"], "arabic")
        self.assertEqual(ar_mix["summaries"], "arabic")
        self.assertTrue(ar_mix["rtl"])
        self.assertIn("French technical terms", ar_mix["mix_instructions"])

        en_ar_headings = markdown_lint.resolve_language_config(
            "custom",
            "English explanations with Arabic headings and French technical terms",
        )
        self.assertEqual(en_ar_headings["base"], "english")
        self.assertEqual(en_ar_headings["headings"], "arabic")
        self.assertEqual(en_ar_headings["summaries"], "english")
        self.assertFalse(en_ar_headings["rtl"])

        fr_ar_summaries = markdown_lint.resolve_language_config(
            "custom",
            "French prose with Arabic summaries and English filenames",
        )
        self.assertEqual(fr_ar_summaries["base"], "french")
        self.assertEqual(fr_ar_summaries["headings"], "french")
        self.assertEqual(fr_ar_summaries["summaries"], "arabic")
        self.assertFalse(fr_ar_summaries["rtl"])

        ar_short = markdown_lint.resolve_language_config("custom", "ملاحظات بالعربية مع مصطلحات فرنسية")
        self.assertEqual(ar_short["base"], "arabic")
        self.assertTrue(ar_short["rtl"])

    def test_localized_source_refs_and_bidi_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_rel = "Courses/Course 03 [OOP] — محاضرة.pdf"
            (root / pdf_rel).parent.mkdir(parents=True, exist_ok=True)
            (root / pdf_rel).write_bytes(b"%PDF-1.4\n%%EOF\n")

            ar_md = markdown_lint.format_source_ref_md(
                pdf_rel,
                label="Course 03 [OOP]",
                pages=[12, 18],
                exercise="exercise 2",
                subpart="parts 2–3",
                root=root,
                bold=True,
                lang="arabic",
            )
            # Link target stays percent-encoded with zero bidi control characters inside (...)
            target_m = re.search(r"\]\(([^)]+)\)", ar_md)
            self.assertIsNotNone(target_m)
            target = target_m.group(1)
            self.assertTrue(target.endswith("#page=12"))
            self.assertIn("Course%2003%20%5BOOP%5D", target)
            self.assertEqual(target, markdown_lint.strip_bidi_controls(target))
            # Arabic page marker & isolated LTR numeric range / exercise identifiers
            self.assertIn("ص.", ar_md)
            self.assertIn("\u206612–18\u2069", ar_md)
            self.assertIn("\u2066exercise 2\u2069", ar_md)
            self.assertIn("\u2066parts 2–3\u2069", ar_md)
            _assert_balanced_bidi_isolates(self, ar_md, label="ar_md")

            ar_txt = markdown_lint.format_source_ref_plain(
                pdf_rel,
                label="Course 03 [OOP]",
                pages=[12, 18],
                exercise="exercise 2",
                subpart="parts 2–3",
                root=root,
                lang="arabic",
            )
            self.assertNotIn("](", ar_txt)
            self.assertIn(f"\u2066{pdf_rel}\u2069", ar_txt)
            self.assertIn("ص.", ar_txt)
            self.assertIn("\u206612–18\u2069", ar_txt)
            _assert_balanced_bidi_isolates(self, ar_txt, label="ar_txt")

            # Missing reference localized
            self.assertIn("مرجع مفقود", markdown_lint.format_source_ref_md("", label="Streams", pages=[3, 5], root=root, lang="arabic"))
            self.assertIn("Référence manquante", markdown_lint.format_source_ref_md("", label="Streams", pages=[3, 5], root=root, lang="french"))
            self.assertIn("Missing reference", markdown_lint.format_source_ref_md("", label="Streams", pages=[3, 5], root=root, lang="english"))

            # Lint accepts balanced bidi RTL Markdown link line and rejects unbalanced isolates
            ok_doc = f"# \u200fخطة\n\n- [ ] \u200f\u2066T01\u2069 اقرأ {ar_md}\n"
            lint_ok = markdown_lint.lint_markdown(ok_doc, doc_name="POO plan.md", root=root)
            self.assertTrue(lint_ok["ok"], lint_ok["violations"])

            # Arabic-only link labels stay in RTL order (not wrapped in LRI), while Latin labels get LRI
            ar_lbl_md = markdown_lint.format_source_ref_md(
                pdf_rel,
                label="امتحان \u20662023\u2069",
                pages=[4, 4],
                exercise="exercise 2",
                root=root,
                lang="arabic",
            )
            self.assertTrue(ar_lbl_md.startswith("[امتحان \u20662023\u2069]("))
            self.assertTrue(ar_md.startswith("**\u2066[Course 03 (OOP)]("))
            _assert_balanced_bidi_isolates(self, ar_lbl_md, label="ar_lbl_md")

            bad_doc = "# \u200fخطة\n\n- [ ] \u200f\u2066T01 اقرأ النص\n"
            lint_bad = markdown_lint.lint_markdown(bad_doc, doc_name="POO plan.md", root=root)
            self.assertFalse(lint_bad["ok"])
            self.assertTrue(any(v["code"] == "unbalanced_bidi_isolate" for v in lint_bad["violations"]))


def _build_multilingual_fixture(
    root: Path,
    *,
    module_name: str = "POO",
    output_language: str = "arabic",
    language_mix_instructions: str | None = None,
    with_exams: bool = True,
    unusable_only: bool = False,
    with_resit: bool = False,
    missing_context: bool = False,
) -> tuple[dict, dict, dict]:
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
                "locator": "",
                "prerequisites": ["inheritance"],
                "excluded": True,
                "exclusion_reason": "excluded by professor message",
                "td_links": [],
            },
        ],
    }

    profile: dict = {
        "module_name": module_name,
        "strategy": "80/20",
        "output_language": output_language,
    }
    if language_mix_instructions is not None:
        profile["language_mix_instructions"] = language_mix_instructions

    if not with_exams:
        reconciled = {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []}
        products = synthesis.synthesize_evidence(
            reconciled, course_map=course_map, regime={"regime": "course_td_tp", "is_no_exam": True})
        return course_map, products, profile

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
        return course_map, products, profile

    assessments = []
    questions = []
    for yr in (2020, 2021, 2022, 2023, 2024, 2025):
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
        if missing_context:
            del assessments[-1]["instructor"], assessments[-1]["syllabus_period"]
        if with_resit and yr == 2025:
            assessments[-1]["assessment_type"] = "resit"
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
                "source_locator": loc if yr != 2021 else "",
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

    guidance = {
        "emphasized_topics": ["inheritance"],
        "excluded_topics": ["exceptions"],
        "exam_format": "Written 2-hour coding & trace",
        "instructor_notes": "Focus on inheritance tracing; exceptions excluded this sitting.",
    }
    profile["exam_guidance"] = guidance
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
        profile=profile,
        write=False,
    )
    return course_map, products, profile


class TestMultilingualExamPatternsReport(unittest.TestCase):
    def test_sole_guidance_precedes_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, products, _ = _build_multilingual_fixture(root)
            for key, value, label in (
                ("professor_messages", "Trace dispatch", "Consigne de l'enseignant"),
                ("scope_topics", ["Polymorphism"], "Au programme"),
                ("hints", ["Read TD4"], "Indications"),
            ):
                with self.subTest(key=key):
                    report = synthesis.render_module_exam_patterns_md(
                        products, module_name="POO", root=root, output_language="french",
                        exam_guidance={key: value}, write=False)
                    guidance, history = report.split("\n## ", 2)[1:]
                    self.assertIn(label, guidance)
                    self.assertNotIn("Aucune consigne", guidance)
                    content = value if isinstance(value, str) else value[0]
                    self.assertIn(content, guidance)
                    self.assertNotIn(content, history)

    def test_gap_links_original_statements_without_page_guesses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for only_gap in (True, False):
                with self.subTest(only_gap=only_gap):
                    _, products, _ = _build_multilingual_fixture(root, unusable_only=only_gap)
                    products["question_bank"]["assessments"].append({
                        "sitting_id": "scan-B", "readability": "indeterminate",
                        "statement_sources": ["Exams/2025 exam (S1).pdf", "Exams/2023 exam [Final].pdf",
                                              "Exams/missing.pdf"],
                    })
                    report = synthesis.render_module_exam_patterns_md(
                        products, module_name="POO", root=root, output_language="arabic", write=False)
                    gap = report.rsplit("\n## ", 1)[1]
                    self.assertIn("](Exams/2025%20exam%20%28S1%29.pdf)", gap)
                    self.assertIn("](Exams/2023%20exam%20%5BFinal%5D.pdf)", gap)
                    self.assertIn("مرجع مفقود", gap)
                    self.assertNotIn("#page=", gap)
                    self.assertNotIn("](Exams/missing.pdf)", gap)

    def test_localized_notes_round_trip_and_default_exclusions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course, products, profile = _build_multilingual_fixture(root)
            plan = synthesis.build_study_plan(products, strategy="80/20", course_map=course, profile=profile)
            plan["excluded"].append({"title": "Streams", "reason": "excluded by exam guidance"})
            task_id = plan["tasks"][0]["id"]
            for language, prefix, exclusion in (
                ("french", "Remarque", "exclu selon les consignes"),
                ("arabic", "ملاحظة", "مستبعد وفق توجيهات"),
                ("custom", "ملاحظة", "مستبعد وفق توجيهات"),
            ):
                with self.subTest(language=language):
                    outputs, _ = checklist.render_module_outputs(
                        root=root, module_name="POO", study_plan=plan, synthesis_products=products,
                        notes_by_id={task_id: ["Keep TD4"]}, output_language=language,
                        language_mix_instructions="Arabic prose with French technical terms" if language == "custom" else None)
                    for name in ("POO plan.md", "POO plan mobile.txt"):
                        body = outputs[name]
                        self.assertIn(prefix + " — ", body)
                        self.assertIn(exclusion, body)
                        self.assertNotIn("excluded by exam guidance", body)
                        self.assertIn("excluded by professor message", body)
                        self.assertEqual(progress.parse_checklist_progress(body)["notes"][task_id], ["Keep TD4"])

    def test_generated_priorities_localize_without_translating_custom_reasons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, products, _ = _build_multilingual_fixture(root)
            priorities = products["topic_priorities"]["priorities"]
            priorities[1]["tier_reason"] = "observed once (single observation; not claimed as recurring)"
            priorities[2]["tier_reason"] = "Focus on IOException"
            priorities[2]["omission"]["reason"] = "excluded by exam guidance"
            for language, tier, once, recurring in (
                ("french", "essentielle", "une seule fois", "récurrent"),
                ("arabic", "أساسية", "مرة واحدة", "متكرر"),
                ("custom", "essentielle", "une seule fois", "récurrent"),
            ):
                with self.subTest(language=language):
                    report = synthesis.render_module_exam_patterns_md(
                        products, module_name="POO", root=root, output_language=language,
                        language_mix_instructions="French prose with Arabic headings" if language == "custom" else None,
                        write=False)
                    for expected in (tier, once, recurring, "Focus on IOException", "Method overriding"):
                        self.assertIn(expected, report)
                    for generated in ("core", "omitted", "observed once", "single observation", "recurring across",
                                      "latest observed year", "upcoming exam guidance", "excluded by exam guidance"):
                        self.assertNotIn(generated, report)
                    _assert_balanced_bidi_isolates(self, report)

    def test_build_study_plan_carries_language_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_multilingual_fixture(
                root,
                output_language="custom",
                language_mix_instructions="Arabic prose with French technical terms and English code",
            )
            plan = synthesis.build_study_plan(
                products,
                strategy="80/20",
                course_map=course_map,
                exam_guidance=profile["exam_guidance"],
                profile=profile,
            )
            self.assertEqual(plan["output_language"], "custom")
            self.assertEqual(
                plan["language_mix_instructions"],
                "Arabic prose with French technical terms and English code",
            )

    def test_report_renders_arabic_french_and_custom_mix_with_intact_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, products, profile = _build_multilingual_fixture(root, output_language="arabic")
            ar_report = synthesis.render_module_exam_patterns_md(
                products,
                module_name="POO",
                exam_guidance=profile["exam_guidance"],
                root=root,
                output_language="arabic",
                write=False,
            )
            self.assertTrue(markdown_lint.lint_markdown(ar_report, doc_name="POO exam patterns.md", root=root)["ok"])
            _assert_balanced_bidi_isolates(self, ar_report, label="ar_report")
            self.assertIn("# \u200fأنماط امتحانات \u2066POO\u2069", ar_report)
            self.assertIn("### \u200f\u20661. Method overriding\u2069", ar_report)
            self.assertIn("توجيهات الامتحان القادم", ar_report)
            self.assertIn("الأدلة التاريخية حسب الموضوع", ar_report)
            self.assertIn("أنواع الأسئلة", ar_report)
            self.assertIn("الصياغة النموذجية", ar_report)
            self.assertIn("التنويعات المهمة", ar_report)
            self.assertIn("الأدلة المرتبطة", ar_report)
            self.assertIn("مرجع مفقود", ar_report)
            # Technical vocabulary & source identity preserved intact
            self.assertIn("Method overriding", ar_report)
            self.assertIn("Constructor order", ar_report)
            self.assertIn("polymorphic_array", ar_report)
            self.assertIn("no instanceof", ar_report)
            self.assertIn("\u20665/6\u2069", ar_report)
            self.assertIn("\u20662/6\u2069", ar_report)
            # Zero bidi control characters inside any Markdown link target
            for target in re.findall(r"\]\(([^)]+)\)", ar_report):
                self.assertEqual(target, markdown_lint.strip_bidi_controls(target))
            self.assertIn("#page=4", ar_report)
            self.assertIn("2023%20exam%20%5BFinal%5D.pdf", ar_report)
            self.assertNotIn(".exam-prep/", ar_report)

            # Unreadable papers in Arabic disclose gap without 0/0
            _, unusable_products, _ = _build_multilingual_fixture(root, output_language="arabic", unusable_only=True)
            ar_gap = synthesis.render_module_exam_patterns_md(
                unusable_products,
                module_name="POO",
                root=root,
                output_language="arabic",
                write=False,
            )
            self.assertIn("فجوة في الأدلة", ar_gap)
            self.assertIn("غير مقروءة", ar_gap)
            self.assertNotIn("0/0", ar_gap)
            _assert_balanced_bidi_isolates(self, ar_gap, label="ar_gap")

            # French report
            fr_report = synthesis.render_module_exam_patterns_md(
                products,
                module_name="POO",
                exam_guidance=profile["exam_guidance"],
                root=root,
                output_language="french",
                write=False,
            )
            self.assertTrue(markdown_lint.lint_markdown(fr_report, doc_name="POO exam patterns.md", root=root)["ok"])
            self.assertIn("# Motifs d'examen POO", fr_report)
            self.assertIn("Consignes pour le prochain examen", fr_report)
            self.assertIn("Preuves historiques par thème", fr_report)
            self.assertIn("Types de questions", fr_report)
            self.assertIn("Formulation typique :", fr_report)
            self.assertIn("Variantes significatives :", fr_report)
            self.assertIn("Preuves liées :", fr_report)
            self.assertIn("Référence manquante", fr_report)
            self.assertIn("Method overriding", fr_report)
            self.assertIn("5/6", fr_report)
            self.assertIn("2/6", fr_report)

            # Custom mixed language report preserves instruction & technical terms + RTL
            mix_instr = "Arabic prose with French technical terms and English code"
            mix_report = synthesis.render_module_exam_patterns_md(
                products,
                module_name="POO",
                exam_guidance=profile["exam_guidance"],
                root=root,
                output_language="custom",
                language_mix_instructions=mix_instr,
                write=False,
            )
            self.assertTrue(markdown_lint.lint_markdown(mix_report, doc_name="POO exam patterns.md", root=root)["ok"])
            _assert_balanced_bidi_isolates(self, mix_report, label="mix_report")
            self.assertIn("أنماط امتحانات", mix_report)
            self.assertIn(mix_instr, mix_report)
            self.assertIn("Method overriding", mix_report)
            self.assertIn("polymorphic_array", mix_report)


class TestMultilingualModulePublication(unittest.TestCase):
    def test_equivalent_tasks_and_progress_across_all_language_choices(self) -> None:
        cases = [
            ("english", None),
            ("french", None),
            ("arabic", None),
            ("custom", "Arabic prose with French technical terms and English code"),
            ("custom", "English explanations with Arabic headings and French technical terms"),
            ("custom", "French prose with Arabic summaries and English filenames"),
        ]
        snapshots: list[tuple[list[tuple[bool, str]], list[str]]] = []

        for lang, mix_instr in cases:
            with self.subTest(lang=lang, mix=mix_instr):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    course_map, products, profile = _build_multilingual_fixture(
                        root,
                        output_language=lang,
                        language_mix_instructions=mix_instr,
                    )
                    plan_data = synthesis.build_study_plan(
                        products,
                        strategy="80/20",
                        course_map=course_map,
                        exam_guidance=profile["exam_guidance"],
                        profile=profile,
                    )
                    done_id = plan_data["tasks"][0]["id"]
                    review_for_publication(root)
                    res = checklist.publish_module_outputs(
                        root,
                        module_name="POO",
                        study_plan=plan_data,
                        synthesis_products=products,
                        exam_guidance=profile["exam_guidance"],
                        completed_ids=[done_id],
                        output_language=lang,
                        language_mix_instructions=mix_instr,
                    )
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["output_language"], lang)
                    plan_md = (root / "POO plan.md").read_text(encoding="utf-8")
                    mobile_txt = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
                    report_md = (root / "POO exam patterns.md").read_text(encoding="utf-8")

                    # Lint, bidi balance, and parity hold for every language choice
                    self.assertTrue(markdown_lint.lint_markdown(plan_md, doc_name="POO plan.md", root=root)["ok"])
                    self.assertTrue(markdown_lint.lint_markdown(report_md, doc_name="POO exam patterns.md", root=root)["ok"])
                    _assert_balanced_bidi_isolates(self, plan_md, label=f"plan:{lang}")
                    _assert_balanced_bidi_isolates(self, mobile_txt, label=f"mobile:{lang}")
                    _assert_balanced_bidi_isolates(self, report_md, label=f"report:{lang}")
                    parity = checklist.validate_module_parity(plan_md, mobile_txt, raise_on_error=True)
                    self.assertTrue(parity["ok"])
                    self.assertNotIn("](", mobile_txt)

                    # Revision line directly below title remains machine-readable
                    self.assertEqual(markdown_lint.strip_bidi_controls(plan_md.splitlines()[1]), "Revision: 1")
                    self.assertEqual(markdown_lint.strip_bidi_controls(mobile_txt.splitlines()[1]), "Revision: 1")

                    # Link targets remain strictly intact and free of bidi controls
                    for content in (plan_md, report_md):
                        targets = re.findall(r"\]\(([^)]+)\)", content)
                        self.assertGreater(len(targets), 0)
                        for tgt in targets:
                            self.assertEqual(tgt, markdown_lint.strip_bidi_controls(tgt))
                        self.assertNotIn(".exam-prep/", content)

                    # Exact literal filename preserved in mobile plain text
                    self.assertIn("Courses/Course 03 [OOP] — محاضرة.pdf", mobile_txt)
                    # Technical vocabulary preserved verbatim
                    self.assertIn("Method overriding", plan_md)
                    self.assertIn("Constructor order", plan_md)
                    self.assertIn("Method overriding", report_md)

                    # Check language-specific expectations
                    if lang == "arabic" or (lang == "custom" and mix_instr and mix_instr.startswith("Arabic prose")):
                        self.assertIn("خطة دراسة", plan_md)
                        self.assertIn("خطة دراسة", mobile_txt)
                        self.assertIn("أنماط امتحانات", report_md)
                        self.assertIn("اقرأ", plan_md)
                        self.assertIn("حلّ", plan_md)
                        self.assertIn("ص.", plan_md)
                        self.assertIn("\u20665/6\u2069", plan_md)
                        self.assertIn("\u206612–18\u2069", plan_md)
                        self.assertIn("\u2066T01\u2069", plan_md)
                        self.assertIn("\u2066Courses/Course 03 [OOP] — محاضرة.pdf\u2069", mobile_txt)
                        self.assertIn("مستبعد وفق توجيهات الامتحان", plan_md)
                        self.assertIn("فجوات في الأدلة", plan_md)
                        if lang == "custom":
                            self.assertIn(mix_instr, plan_md)
                            self.assertIn(mix_instr, mobile_txt)
                            self.assertIn(mix_instr, report_md)
                    elif lang == "french":
                        self.assertIn("Plan d'étude POO", plan_md)
                        self.assertIn("Plan d'étude POO", mobile_txt)
                        self.assertIn("Motifs d'examen POO", report_md)
                        self.assertIn("Lire", plan_md)
                        self.assertIn("Résoudre", plan_md)
                        self.assertIn("5/6 examens", plan_md)
                        self.assertIn("Exclu selon les consignes d'examen", plan_md)
                    elif lang == "custom" and mix_instr and "Arabic headings" in mix_instr:
                        self.assertIn("Study Plan", plan_md)
                        self.assertIn("Read", plan_md)
                        self.assertIn("أنماط امتحانات", report_md)
                        self.assertIn("مستبعد وفق توجيهات الامتحان", plan_md)
                        self.assertIn(mix_instr, plan_md)
                    elif lang == "custom" and mix_instr and "Arabic summaries" in mix_instr:
                        self.assertIn("Plan d'étude POO", plan_md)
                        self.assertIn("Lire", plan_md)
                        self.assertIn("\u20665/6\u2069 امتحانات", plan_md)
                        self.assertIn("\u20665/6\u2069 امتحانات", mobile_txt)
                        self.assertIn(mix_instr, plan_md)

                    # Extract task (checked, id) list via parity-independent strip check
                    md_tasks = [
                        (m.group(1).strip() != "", m.group(2))
                        for ln in plan_md.splitlines()
                        if (m := re.match(r"^- \[([xX ])\] [\u200e\u200f\u2066-\u2069]*(T\d+)[\u200e\u200f\u2066-\u2069]* ", ln))
                    ]
                    txt_tasks = [
                        (m.group(1).strip() != "", m.group(2))
                        for ln in mobile_txt.splitlines()
                        if (m := re.match(r"^\[([xX ])\] [\u200e\u200f\u2066-\u2069]*(T\d+)[\u200e\u200f\u2066-\u2069]* ", ln))
                    ]
                    self.assertEqual(md_tasks, txt_tasks)
                    self.assertEqual(md_tasks[0], (True, done_id))
                    snapshots.append((md_tasks, [t for _, t in md_tasks]))

        # All 6 language configurations produce the exact same task sequence and completion state!
        ref_tasks, ref_ids = snapshots[0]
        for idx, (tasks_state, ids) in enumerate(snapshots[1:], start=1):
            self.assertEqual(ids, ref_ids, f"Task IDs differ for case {idx}")
            self.assertEqual(tasks_state, ref_tasks, f"Task progress differs for case {idx}")

    def test_no_exam_unusable_and_cli_respect_profile_language(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_multilingual_fixture(
                root,
                output_language="arabic",
                with_exams=False,
            )
            plan_data = synthesis.build_study_plan(products, strategy="80/20", course_map=course_map, profile=profile)
            review_for_publication(root)
            res = checklist.publish_module_outputs(
                root,
                module_name="البرمجة",
                study_plan=plan_data,
                synthesis_products=products,
                output_language="arabic",
            )
            self.assertEqual(set(res["published_files"]), {"البرمجة plan.md", "البرمجة plan mobile.txt"})
            ar_plan = (root / "البرمجة plan.md").read_text(encoding="utf-8")
            ar_mob = (root / "البرمجة plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("لا توجد امتحانات سابقة متاحة", ar_plan)
            self.assertIn("التكرار غير متاح", ar_mob)
            self.assertIn("no_past_exams", {gap["kind"] for gap in plan_data["gaps"]})
            for language in ("arabic", "french", "custom"):
                outputs, _ = checklist.render_module_outputs(
                    root=root, module_name="POO", study_plan=plan_data, synthesis_products=products,
                    output_language=language, language_mix_instructions="Arabic prose with French technical terms"
                    if language == "custom" else None)
                for body in outputs.values():
                    self.assertNotIn("No past exams available", body)
                    self.assertNotIn("No matching TD/TP", body)
                    self.assertNotIn("No course reading", body)
            self.assertTrue(checklist.validate_module_parity(ar_plan, ar_mob)["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_multilingual_fixture(
                root,
                output_language="french",
                with_exams=True,
                unusable_only=True,
            )
            plan_data = synthesis.build_study_plan(products, strategy="80/20", course_map=course_map, profile=profile)
            review_for_publication(root)
            res = checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=plan_data,
                synthesis_products=products,
            )
            self.assertEqual(len(res["published_files"]), 3)
            fr_plan = (root / "POO plan.md").read_text(encoding="utf-8")
            fr_mob = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
            fr_rep = (root / "POO exam patterns.md").read_text(encoding="utf-8")
            for body in (fr_plan, fr_mob, fr_rep):
                self.assertIn("illisible", body.lower())
                self.assertNotIn("Indeterminate or unreadable", body)
                self.assertNotIn("Past papers exist", body)
                self.assertNotIn("0/0", body)

        # CLI reads output_language & language_mix_instructions from student-profile.json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mix_instr = "Arabic prose with French technical terms"
            course_map, products, profile = _build_multilingual_fixture(
                root,
                output_language="custom",
                language_mix_instructions=mix_instr,
            )
            plan_data = synthesis.build_study_plan(
                products, strategy="80/20", course_map=course_map, exam_guidance=profile["exam_guidance"], profile=profile
            )
            state_dir = root / ".exam-prep"
            (state_dir / "planning").mkdir(parents=True, exist_ok=True)
            (state_dir / "synthesis").mkdir(parents=True, exist_ok=True)
            (state_dir / "student-profile.json").write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
            (state_dir / "planning" / "study-plan.json").write_text(json.dumps(plan_data, ensure_ascii=False), encoding="utf-8")
            for key, fname in synthesis.SYNTHESIS_FILENAMES.items():
                (state_dir / "synthesis" / fname).write_text(json.dumps(products[key], ensure_ascii=False), encoding="utf-8")

            review_for_publication(root)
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
            self.assertEqual(payload["output_language"], "custom")
            plan_md = (root / "POO plan.md").read_text(encoding="utf-8")
            self.assertIn("خطة دراسة", plan_md)
            self.assertIn(mix_instr, plan_md)

    def test_parity_rejects_unbalanced_bidi_isolates(self) -> None:
        bad_md = "# \u200fخطة\nRevision: 1\n\n### \u200f\u20661.\u2069 Inheritance\n\n- [ ] \u200f\u2066T01 اقرأ\n"
        ok_txt = "\u200fخطة\nRevision: 1\n\n\u200f\u20661.\u2069 Inheritance\n\n[ ] \u200f\u2066T01\u2069 اقرأ\n"
        res = checklist.validate_module_parity(bad_md, ok_txt)
        self.assertFalse(res["ok"])
        self.assertTrue(any("bidi" in v.lower() for v in res["violations"]))

    def test_cohorts_start_separate_paragraphs_in_markdown_and_lines_on_mobile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course, products, profile = _build_multilingual_fixture(root, with_resit=True)
            plan = synthesis.build_study_plan(products, course_map=course, profile=profile)
            outputs, _ = checklist.render_module_outputs(
                module_name="POO", study_plan=plan, synthesis_products=products,
                root=root, output_language="arabic")
            for name, body in outputs.items():
                with self.subTest(name=name):
                    self.assertIn("\u2066final / Prof A / 2020-2025:\u2069", body)
                    resit = "\u2066resit / Prof A / 2020-2025:\u2069"
                    self.assertIn(resit, body)
                    if "plan" in name:
                        separator = "\n\n" if name.endswith(".md") else "\n"
                        self.assertRegex(body, rf"4/5[^\n]*{separator}\u200f{resit}[^\n]*1/1")

    def test_missing_cohort_context_limits_comparability_once_per_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for multiple in (False, True):
                course, products, profile = _build_multilingual_fixture(
                    root, missing_context=True, with_resit=multiple)
                plan = synthesis.build_study_plan(products, course_map=course, profile=profile)
                for language, phrase in (("english", "instructor or syllabus"),
                                         ("french", "enseignant ou le programme"),
                                         ("arabic", "الأستاذ أو المنهج")):
                    outputs, _ = checklist.render_module_outputs(
                        module_name="POO", study_plan=plan, synthesis_products=products,
                        root=root, output_language=language)
                    for name, body in outputs.items():
                        with self.subTest(name=name, language=language, multiple=multiple):
                            self.assertEqual(body.count(phrase), 1)
                            self.assertNotIn("unknown", body)
                            if multiple:
                                self.assertIn("final:", body)
                                self.assertIn("resit:", body)

    def test_mixed_arabic_runs_and_nonbreaking_counts_preserve_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course, products, profile = _build_multilingual_fixture(root)
            expressions = ("L'ordre des mots", "(Code: A × 20h + B)", "(List: AB, CD, ...)", "3^k × p")
            course["topics"][0]["title"] = "شرح Java OOP بالعربية " + " ثم ".join(expressions) + " هنا"
            products["frequency_matrix"]["by_topic"]["inheritance"]["title"] = course["topics"][0]["title"]
            products["topic_priorities"]["priorities"][0]["label"] = "تتبّع Java أثناء التنفيذ " + " ثم ".join(expressions)
            plan = synthesis.build_study_plan(products, course_map=course, profile=profile)
            outputs, _ = checklist.render_module_outputs(
                module_name="POO", study_plan=plan, synthesis_products=products,
                root=root, output_language="arabic", revision=12)
            for name, body in outputs.items():
                with self.subTest(name=name):
                    self.assertIn("شرح \u2066Java OOP\u2069 بالعربية", body)
                    self.assertIn("تتبّع \u2066Java\u2069 أثناء التنفيذ", body)
                    for expression in expressions:
                        self.assertGreaterEqual(body.count(f"\u2066{expression}\u2069"), 2)
                    if "plan" in name:
                        self.assertEqual(body.splitlines()[1], "\u200f\u2066Revision: 12\u2069")
                        self.assertEqual(progress.parse_checklist_progress(body)["revision"], 12)
                        self.assertIn("\u20665\u2060×\u2069", body)
                    _assert_balanced_bidi_isolates(self, body)

    def test_rtl_progress_sync_round_trip_and_language_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _build_multilingual_fixture(root, output_language="arabic")
            plan_data = synthesis.build_study_plan(
                products,
                strategy="80/20",
                course_map=course_map,
                exam_guidance=profile["exam_guidance"],
                profile=profile,
            )
            self.assertGreaterEqual(len(plan_data["tasks"]), 2)
            t1, t2 = plan_data["tasks"][0]["id"], plan_data["tasks"][1]["id"]

            review_for_publication(root)
            checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=plan_data,
                synthesis_products=products,
                exam_guidance=profile["exam_guidance"],
                output_language="arabic",
            )
            plan_path = root / "POO plan.md"
            mob_path = root / "POO plan mobile.txt"

            # Mark t1 done on Markdown desktop copy and t2 done on Arabic RTL mobile copy
            plan_edited = plan_path.read_text(encoding="utf-8").replace(
                f"- [ ] \u200f\u2066{t1}\u2069",
                f"- [x] \u200f\u2066{t1}\u2069",
                1,
            )
            mob_edited = mob_path.read_text(encoding="utf-8").replace(
                f"[ ] \u200f\u2066{t2}\u2069",
                f"[x] \u200f\u2066{t2}\u2069",
                1,
            )
            plan_path.write_text(plan_edited, encoding="utf-8")
            mob_path.write_text(mob_edited, encoding="utf-8")

            parsed_md = progress.parse_checklist_progress(plan_edited)
            parsed_txt = progress.parse_checklist_progress(mob_edited)
            self.assertEqual(parsed_md["checked"], [t1])
            self.assertEqual(parsed_txt["checked"], [t2])

            # Republish in French -> BOTH checked tasks from Arabic Markdown & mobile survive intact!
            review_for_publication(root)
            res_fr = checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=plan_data,
                synthesis_products=products,
                exam_guidance=profile["exam_guidance"],
                output_language="french",
            )
            self.assertEqual(sorted(res_fr["preserved_checked"]), sorted([t1, t2]))
            fr_md = plan_path.read_text(encoding="utf-8")
            fr_txt = mob_path.read_text(encoding="utf-8")
            self.assertIn(f"- [x] {t1} ", fr_md)
            self.assertIn(f"- [x] {t2} ", fr_md)
            self.assertIn(f"[x] {t1} ", fr_txt)
            self.assertIn(f"[x] {t2} ", fr_txt)
            self.assertTrue(checklist.validate_module_parity(fr_md, fr_txt)["ok"])

            # Non-task checkbox sentence in plain text does NOT falsely match as a task ID
            non_task = "# Notes\nRevision: 1\n\n[x] remember to review chapter notes\n"
            self.assertEqual(progress.parse_checklist_progress(non_task)["checked"], [])


if __name__ == "__main__":
    unittest.main()
