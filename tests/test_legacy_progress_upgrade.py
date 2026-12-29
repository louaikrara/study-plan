"""Lifecycle tests for issue #39: manual on-disk progress preservation and v1.1.0-v2.0.0 upgrades."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts import checklist, intake, inventory, markdown_lint, progress, subject_state, synthesis
from tests.publication_fixture import review_for_publication

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_V11 = ROOT / "tests" / "fixtures" / "v1.1.0-synthetic-linear-algebra"
FIXTURE_V12 = ROOT / "tests" / "fixtures" / "v1.2.0-synthetic-linear-algebra"
_BIDI_CONTROLS = ("\u200f", "\u200e", "\u2066", "\u2067", "\u2068", "\u2069")


def _assert_zero_bidi(tc: unittest.TestCase, text: str, label: str = "output") -> None:
    for ch in _BIDI_CONTROLS:
        tc.assertNotIn(ch, text, f"{label}: unexpected Unicode bidi control U+{ord(ch):04X}")


def _write_pdf(root: Path, rel: str, marker: bytes = b"") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n" + marker + b"\n%%EOF\n")


class TestLegacyBidiStrippingOnUpgrade(unittest.TestCase):
    def test_legacy_rtl_checklists_strip_bidi_controls_from_notes_and_republish_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_rel = "Courses/Course 01 [ABR] — محاضرة.pdf"
            td_rel = "TD/TD 01 [ABR].pdf"
            _write_pdf(root, course_rel, b"%course")
            _write_pdf(root, td_rel, b"%td")

            cm = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "topic_id": "bst",
                        "title": "Binary search trees",
                        "source_id": "C01",
                        "locator": course_rel,
                        "pages": [9, 12],
                        "prerequisites": [],
                        "emphasized": True,
                        "td_links": [
                            {
                                "td_id": "td01-ex1",
                                "source_id": "TD01",
                                "locator": td_rel,
                                "pages": [2, 3],
                                "exercise": "Exercise 1",
                            }
                        ],
                    }
                ],
            }
            syn = synthesis.synthesize_evidence(
                {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []},
                course_map=cm,
                write=False,
            )
            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="Algos", phase="published")
            profile = {
                "schema_version": "1.2.0",
                "module_name": "Algos",
                "subject": "Algos",
                "output_language": "arabic",
            }
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
            plan = synthesis.build_study_plan(syn, course_map=cm, profile=profile, root=root, write=True)
            t01_id = plan["tasks"][0]["id"]
            t02_id = plan["tasks"][1]["id"]

            # Legacy v2.0.0 RTL desktop and mobile checklists with RLM/LRM/LRI/RLI/FSI/PDI inside notes & tasks.
            (root / "Algos plan.md").write_text(
                "\u200f# خطة دراسة \u2066Algos\u2069\n"
                "\u200f\u2066Revision: 1\u2069\n\n"
                "\u200f## الأساسي — 80/20\n\n"
                f"\u200f- [x] \u2066{t01_id}\u2069 اقرأ \u2067Course 01\u2069\n"
                "  - \u200f\u2066Unprefixed note\u2069 مع \u2068RTL\u2069\n"
                "  - \u200fملاحظة — \u200eراجع التعريف\u200f\n",
                encoding="utf-8",
            )
            (root / "Algos plan mobile.txt").write_text(
                "\u200fخطة دراسة \u2066Algos\u2069\n"
                "\u200f\u2066Revision: 1\u2069\n\n"
                f"[x] \u2066{t02_id}\u2069 حلّ TD/TD 01 [ABR].pdf\n"
                "  \u200eNote: \u2066Redo Ex 1\u2069\n"
                "    \u200fعلى الورق\u2069\n",
                encoding="utf-8",
            )
            reg = subject_state.ArtifactRegistry(root)
            for fname in ("Algos plan.md", "Algos plan mobile.txt"):
                reg.register(
                    artifact_id=f"MODULE:Algos:{fname}",
                    kind=fname,
                    revision=1,
                    locator=fname,
                    sha256=subject_state.sha256_file(root / fname),
                    exposure_rule="public",
                    status="active",
                )
            # Also verify stale bidi controls stored in progress.json notes are stripped on republish.
            subject_state.atomic_write_json(
                state_dir / "progress.json",
                {
                    "schema_version": "1.2.0",
                    "exported_revision": 1,
                    "exported_checked": [],
                    "undo_revisions": {},
                    "task_id_map": plan["task_id_map"],
                    "notes": {t01_id: ["\u200f\u2066Legacy saved note\u2069"]},
                },
            )

            parsed_md = progress.parse_checklist_progress((root / "Algos plan.md").read_text(encoding="utf-8"))
            _assert_zero_bidi(self, json.dumps(parsed_md["notes"], ensure_ascii=False), "parsed_md")
            parsed_txt = progress.parse_checklist_progress((root / "Algos plan mobile.txt").read_text(encoding="utf-8"))
            _assert_zero_bidi(self, json.dumps(parsed_txt["notes"], ensure_ascii=False), "parsed_txt")

            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root, module_name="Algos", study_plan=plan, synthesis_products=syn
            )
            self.assertEqual(set(pub["preserved_checked"]), {t01_id, t02_id})
            plan_md = (root / "Algos plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "Algos plan mobile.txt").read_text(encoding="utf-8")
            _assert_zero_bidi(self, plan_md, "Algos plan.md")
            _assert_zero_bidi(self, mobile_txt, "Algos plan mobile.txt")
            self.assertIn("Unprefixed note مع RTL", plan_md)
            self.assertIn("راجع التعريف", plan_md)
            self.assertIn("Legacy saved note", plan_md)
            self.assertIn("Redo Ex 1 على الورق", plan_md)
            self.assertTrue(markdown_lint.lint_markdown(plan_md, doc_name="Algos plan.md", root=root)["ok"])
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])


class TestOnDiskProgressAuthority(unittest.TestCase):
    def _build_poo_subject(self, root: Path) -> tuple[dict, dict, dict, dict]:
        course_rel = "Courses/Course 01.pdf"
        td_rel = "TD/TD 01.pdf"
        _write_pdf(root, course_rel, b"%course1")
        _write_pdf(root, td_rel, b"%td1")
        cm = {
            "schema_version": "1.2.0",
            "topics": [
                {
                    "topic_id": "inheritance",
                    "title": "Inheritance",
                    "source_id": "C01",
                    "locator": course_rel,
                    "pages": [1, 4],
                    "prerequisites": [],
                    "emphasized": True,
                    "bridging_exercises": [
                        {
                            "source_id": "TD01",
                            "locator": td_rel,
                            "pages": [1, 1],
                            "exercise": "Warm-up 1",
                            "title": "Basic inheritance warm-up",
                        }
                    ],
                    "td_links": [
                        {
                            "td_id": "td01-ex2",
                            "source_id": "TD01",
                            "locator": td_rel,
                            "pages": [2, 3],
                            "exercise": "Exercise 2",
                        }
                    ],
                }
            ],
        }
        syn = synthesis.synthesize_evidence(
            {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []},
            course_map=cm,
            write=False,
        )
        state_dir = subject_state.ensure_state_dir(root)
        subject_state.StateManifest(root).init(subject_name="POO", phase="published")
        profile = {
            "schema_version": "1.2.0",
            "module_name": "POO",
            "subject": "POO",
            "output_language": "english",
        }
        subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
        plan = synthesis.build_study_plan(syn, course_map=cm, profile=profile, root=root, write=True)
        return cm, syn, profile, plan

    def test_on_disk_manual_uncheck_overrides_stale_progress_profile_plan_and_undo_on_republish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / subject_state.STATE_DIR_NAME
            _cm, syn, profile, plan = self._build_poo_subject(root)
            t1, t2, t3 = [t["id"] for t in plan["tasks"]]

            review_for_publication(root, plan)
            pub1 = checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=plan,
                synthesis_products=syn,
                completed_ids=[t1, t2, t3],
            )
            self.assertEqual(set(pub1["preserved_checked"]), {t1, t2, t3})

            # Inject stale checked flags into study_plan, profile, and progress.json, plus stale undo on t2.
            for task in plan["tasks"]:
                task["checked"] = True
            subject_state.atomic_write_json(state_dir / "planning" / "study-plan.json", plan)
            subject_state.atomic_write_json(
                state_dir / "student-profile.json",
                {**profile, "completed": [t1, t2, t3]},
            )
            prog = progress.load_progress(state_dir)
            prog["exported_checked"] = [t1, t2, t3]
            prog["undo_revisions"] = {t2: 9}
            progress.save_progress(state_dir, prog)

            # Student manually unchecks t1 everywhere, checks t2 only on desktop, checks t3 only on mobile.
            md_path = root / "POO plan.md"
            mob_path = root / "POO plan mobile.txt"
            md_path.write_text(
                md_path.read_text(encoding="utf-8")
                .replace(f"- [x] {t1} ", f"- [ ] {t1} ", 1)
                .replace(f"- [x] {t3} ", f"- [ ] {t3} ", 1),
                encoding="utf-8",
            )
            mob_path.write_text(
                mob_path.read_text(encoding="utf-8")
                .replace(f"[x] {t1} ", f"[ ] {t1} ", 1)
                .replace(f"[x] {t2} ", f"[ ] {t2} ", 1),
                encoding="utf-8",
            )

            review_for_publication(root, plan)
            pub2 = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan, synthesis_products=syn
            )
            self.assertEqual(set(pub2["preserved_checked"]), {t2, t3})
            self.assertEqual(pub2["conflicts"], [])
            self.assertEqual(pub2["ignored_stale_undo"], [])

            md_after = md_path.read_text(encoding="utf-8")
            mob_after = mob_path.read_text(encoding="utf-8")
            self.assertIn(f"- [ ] {t1} ", md_after)
            self.assertIn(f"- [x] {t2} ", md_after)
            self.assertIn(f"- [x] {t3} ", md_after)
            self.assertIn(f"[ ] {t1} ", mob_after)
            self.assertIn(f"[x] {t2} ", mob_after)
            self.assertIn(f"[x] {t3} ", mob_after)

            prog_after = progress.load_progress(state_dir)
            self.assertEqual(prog_after["exported_checked"], sorted([t2, t3]))
            self.assertEqual(prog_after["undo_revisions"], {})

    def test_on_disk_manual_uncheck_overrides_stale_state_in_synthesis_and_mastery_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / subject_state.STATE_DIR_NAME
            cm, syn, profile, plan1 = self._build_poo_subject(root)
            read_id = next(t["id"] for t in plan1["tasks"] if t["kind"] == "read")
            bridge_id = next(t["id"] for t in plan1["tasks"] if t["kind"] == "bridging")
            td_id = next(t["id"] for t in plan1["tasks"] if t["kind"] == "td_tp")

            review_for_publication(root, plan1)
            checklist.publish_module_outputs(
                root,
                module_name="POO",
                study_plan=plan1,
                synthesis_products=syn,
                completed_ids=[read_id, bridge_id, td_id],
            )

            # Stale state claims read_id, bridge_id, and td_id are all checked.
            for task in plan1["tasks"]:
                task["checked"] = True
            subject_state.atomic_write_json(state_dir / "planning" / "study-plan.json", plan1)
            prog = progress.load_progress(state_dir)
            prog["exported_checked"] = [read_id, bridge_id, td_id]
            progress.save_progress(state_dir, prog)
            stale_profile = {**profile, "completed": [read_id, bridge_id, td_id]}
            subject_state.atomic_write_json(state_dir / "student-profile.json", stale_profile)

            # Student manually unchecks read_id & td_id on BOTH files, leaves bridge_id checked on mobile only.
            md_path = root / "POO plan.md"
            mob_path = root / "POO plan mobile.txt"
            md_path.write_text(
                md_path.read_text(encoding="utf-8")
                .replace(f"- [x] {read_id} ", f"- [ ] {read_id} ", 1)
                .replace(f"- [x] {bridge_id} ", f"- [ ] {bridge_id} ", 1)
                .replace(f"- [x] {td_id} ", f"- [ ] {td_id} ", 1),
                encoding="utf-8",
            )
            mob_path.write_text(
                mob_path.read_text(encoding="utf-8")
                .replace(f"[x] {read_id} ", f"[ ] {read_id} ", 1)
                .replace(f"[x] {td_id} ", f"[ ] {td_id} ", 1),
                encoding="utf-8",
            )

            # Non-mastered rebuild: read_id and td_id stay unchecked, bridge_id stays checked.
            rebuilt = synthesis.build_study_plan(
                syn, course_map=cm, profile=stale_profile, previous_plan=plan1, root=root, write=False
            )
            by_id = {t["id"]: t for t in rebuilt["tasks"]}
            self.assertFalse(bool(by_id[read_id].get("checked")))
            self.assertTrue(bool(by_id[bridge_id].get("checked")))
            self.assertFalse(bool(by_id[td_id].get("checked")))

            # Mastered-topic rebuild: unchecked read_id MUST be skipped; checked bridge_id & dependent td_id stay!
            mastered_profile = {**stale_profile, "mastered_topics": ["inheritance"]}
            mastered_plan = synthesis.build_study_plan(
                syn, course_map=cm, profile=mastered_profile, previous_plan=plan1, root=root, write=True
            )
            mastered_ids = [t["id"] for t in mastered_plan["tasks"]]
            self.assertNotIn(read_id, mastered_ids)
            self.assertIn(bridge_id, mastered_ids)
            self.assertIn(td_id, mastered_ids)
            m_by_id = {t["id"]: t for t in mastered_plan["tasks"]}
            self.assertTrue(bool(m_by_id[bridge_id].get("checked")))
            self.assertFalse(bool(m_by_id[td_id].get("checked")))


class TestLegacyCustomLanguageMigration(unittest.TestCase):
    def _caps(self) -> dict:
        return {
            "main_agent": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
            "session_inheritance": "guaranteed_with_effort",
            "providers": [
                {
                    "provider": "alpha",
                    "model_id": "alpha-core",
                    "supported_efforts": ["low", "medium", "high"],
                    "available": True,
                }
            ],
        }

    def test_resolve_legacy_language_cases(self) -> None:
        cases = (
            ("custom", "Arabic prose with French technical terms and English code", True, "arabic"),
            ("custom", "Keep English technical terms, write prose in French", True, "french"),
            ("custom", "Explanations in English; keep Arabic source titles verbatim", True, "english"),
            ("custom", "French, English technical terms", True, "french"),
            ("custom", "Arabic with French technical terms", True, "arabic"),
            ("custom", "Arabic and French equally", False, None),
            ("custom", "Arabic and French", False, None),
            ("custom", "German prose with English terms", False, None),
            ("custom", "Keep source titles verbatim", False, None),
            ("custom", "", False, None),
            ("custom", None, False, None),
            ("french", "stale mix note", True, "french"),
        )
        for raw_lang, mix, exp_resolved, exp_lang in cases:
            with self.subTest(raw_lang=raw_lang, mix=mix):
                res = markdown_lint.resolve_legacy_language(raw_lang, mix)
                self.assertIs(res["resolved"], exp_resolved)
                self.assertEqual(res["language"], exp_lang)
                if raw_lang == "custom":
                    self.assertTrue(res["disclosure"])
                if mix:
                    self.assertIs(res["dropped_mix_instructions"], exp_resolved)

    def test_intake_silently_resolves_legacy_custom_language_and_prompts_only_when_unresolvable(self) -> None:
        inv = {"files": {}}
        caps = self._caps()

        resolvable_profile = {
            "module_name": "POO",
            "strategy": "excellence",
            "execution": "autonomous",
            "output_language": "custom",
            "language_mix_instructions": "Arabic prose with French technical terms and English code",
        }
        form = intake.build_intake_form(resolvable_profile, inv, caps)
        asked_keys = {q["key"] for q in form["questions"]}
        self.assertNotIn("output_language", asked_keys)
        self.assertNotIn("strategy", asked_keys)
        self.assertIn("output_language", form["reused_keys"])
        self.assertTrue(any("arabic" in d.casefold() and "language_mix_instructions" in d for d in form["disclosures"]))

        parsed = intake.parse_intake_reply(form, "rest are defaults", profile=resolvable_profile, capabilities=caps)
        self.assertEqual(parsed["answers"]["output_language"], "arabic")
        self.assertNotIn("language_mix_instructions", parsed["answers"])
        self.assertNotIn("strategy", parsed["answers"])
        self.assertNotIn("output_language", parsed["follow_ups_needed"])
        self.assertTrue(any("arabic" in d.casefold() for d in parsed["disclosures"]))

        unresolvable_profile = {
            "module_name": "POO",
            "execution": "autonomous",
            "output_language": "custom",
            "language_mix_instructions": "Mix Arabic and French equally",
        }
        uform = intake.build_intake_form(unresolvable_profile, inv, caps)
        u_lang_q = next(q for q in uform["questions"] if q["key"] == "output_language")
        self.assertEqual([opt["value"] for opt in u_lang_q["options"]], ["arabic", "english", "french"])
        self.assertTrue(any("could not be resolved" in d.casefold() for d in uform["disclosures"]))

        uparsed = intake.parse_intake_reply(uform, "", profile=unresolvable_profile, capabilities=caps)
        self.assertIn("output_language", uparsed["follow_ups_needed"])
        self.assertNotIn("output_language", uparsed["answers"])
        self.assertNotIn("language_mix_instructions", uparsed["answers"])

    def test_synthesis_and_publish_resolve_legacy_custom_language_before_english_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_rel = "Courses/Course 01.pdf"
            _write_pdf(root, course_rel, b"%c1")
            cm = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "topic_id": "recursion",
                        "title": "Récursivité",
                        "source_id": "C01",
                        "locator": course_rel,
                        "pages": [1, 3],
                        "prerequisites": [],
                        "emphasized": True,
                        "td_links": [{"td_id": "practice", "locator": course_rel, "exercise": "Trace a recursive call"}],
                    }
                ],
            }
            syn = synthesis.synthesize_evidence(
                {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []},
                course_map=cm,
                write=False,
            )
            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="Algos", phase="published")
            legacy_profile = {
                "schema_version": "1.2.0",
                "module_name": "Algos",
                "subject": "Algos",
                "strategy": "excellence",
                "output_language": "custom",
                "language_mix_instructions": "Arabic prose with French technical terms and English code",
            }
            subject_state.atomic_write_json(state_dir / "student-profile.json", legacy_profile)

            plan = synthesis.build_study_plan(syn, course_map=cm, profile=legacy_profile, root=root, write=True)
            self.assertEqual(plan["output_language"], "arabic")
            self.assertNotIn("language_mix_instructions", plan)
            self.assertIn("arabic", plan.get("language_migration_disclosure", "").casefold())

            # Simulate an older study-plan.json that fell back to "english" without a migration disclosure.
            stale_plan = {**plan, "output_language": "english"}
            stale_plan.pop("language_migration_disclosure", None)
            subject_state.atomic_write_json(state_dir / "planning" / "study-plan.json", stale_plan)

            loaded_inputs = checklist.load_module_inputs(state_dir, "Algos")
            self.assertEqual(loaded_inputs["output_language"], "arabic")

            review_for_publication(root, stale_plan)
            unresolved = {**legacy_profile, "language_mix_instructions": "as discussed in class"}
            subject_state.atomic_write_json(state_dir / "student-profile.json", unresolved)
            with self.assertRaisesRegex(ValueError, "choose a standalone"):
                synthesis.build_study_plan(syn, course_map=cm, profile=unresolved, root=root, write=True)
            with self.assertRaisesRegex(ValueError, "choose a standalone"):
                synthesis.build_study_plan(syn, course_map=cm, root=root, write=True)
            with self.assertRaisesRegex(ValueError, "choose a standalone"):
                checklist.publish_module_outputs(root, module_name="Algos", study_plan=stale_plan, synthesis_products=syn)
            self.assertFalse((root / "Algos plan.md").exists())
            self.assertEqual(json.loads((state_dir / "student-profile.json").read_text(encoding="utf-8")), unresolved)
            self.assertEqual(json.loads((state_dir / "planning/study-plan.json").read_text(encoding="utf-8")), stale_plan)
            subject_state.atomic_write_json(state_dir / "student-profile.json", legacy_profile)
            pub = checklist.publish_module_outputs(
                root, module_name="Algos", study_plan=stale_plan, synthesis_products=syn
            )
            self.assertEqual(pub["output_language"], "arabic")
            self.assertIn("arabic", pub.get("language_migration_disclosure", "").casefold())
            plan_md = (root / "Algos plan.md").read_text(encoding="utf-8")
            self.assertIn("## الأساسي — 80/20", plan_md)
            _assert_zero_bidi(self, plan_md, "Algos plan.md")

            prof_after = json.loads((state_dir / "student-profile.json").read_text(encoding="utf-8"))
            self.assertEqual(prof_after["output_language"], "arabic")
            self.assertNotIn("language_mix_instructions", prof_after)


def _assemble_linear_algebra_fixture(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    state_dir = dst / subject_state.STATE_DIR_NAME
    state_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("student-profile.json", "tasks.json", "state.json"):
        cand = dst / "sample-state" / fname
        if cand.is_file():
            shutil.copy2(cand, state_dir / fname)
    for fname in ("STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"):
        shutil.copy2(dst / "expected-outputs" / fname, dst / fname)
    inventory.scan_inventory(dst, write=True)
    return state_dir


def _linear_algebra_course_and_evidence(root: Path) -> tuple[dict, dict]:
    course_map = {
        "schema_version": "1.2.0",
        "topics": [
            {
                "topic_id": "vectors",
                "title": "Vectors",
                "source_id": "N01",
                "locator": "notes/ch 1 (vectors).md",
                "pages": None,
                "prerequisites": [],
                "emphasized": True,
                "td_links": [],
            },
            {
                "topic_id": "matrices",
                "title": "Matrices",
                "source_id": "N02",
                "locator": "notes/ch 2 — matrices.md",
                "pages": None,
                "prerequisites": ["vectors"],
                "emphasized": False,
                "td_links": [{"td_id": "practice", "locator": "notes/ch 2 — matrices.md", "exercise": "Multiply two matrices"}],
            },
        ],
    }
    reconciled = {
        "assessments": [
            {
                "canonical_assessment_id": "ex-2025",
                "sitting_id": "ex-2025",
                "year": 2025,
                "assessment_type": "final",
                "readability": "readable",
                "statement_sources": ["exams/exam-2025.md"],
                "source_locator": "exams/exam-2025.md",
            }
        ],
        "question_bank": [
            {
                "canonical_id": "ex2025-q1",
                "canonical_assessment_id": "ex-2025",
                "sitting_id": "ex-2025",
                "year": 2025,
                "family_id": "basis_check",
                "pattern_label": "Verify basis and compute coordinate vector",
                "topic_ids": ["vectors"],
                "prompt": "Determine whether three vectors form a basis.",
                "source_locator": "exams/exam-2025.md",
                "pages": None,
                "exercise": "Question 1",
                "final_scope": "in_scope",
            }
        ],
        "exclusions": [],
        "unreadable_sources": [],
    }
    syn = synthesis.synthesize_evidence(reconciled, course_map=course_map, root=root, write=False)
    return course_map, syn


class TestLegacyFixtureUpgrades(unittest.TestCase):
    def test_v11_fixture_upgrades_to_progressive_plan_and_wrapped_mobile_preserving_checks_and_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "linear-algebra"
            state_dir = _assemble_linear_algebra_fixture(FIXTURE_V11, root)

            # Student checked T01 on desktop with note, T03 on mobile with note, and unchecked T02 on disk.
            md_path = root / "STUDY_CHECKLIST.md"
            md_path.write_text(
                md_path.read_text(encoding="utf-8")
                .replace("- [ ] T01 ", "- [x] T01 ", 1)
                .replace(
                    "  - If stuck — Translate c1*v1 + c2*v2 + c3*v3 = 0 into three scalar equations first.\n",
                    "  - If stuck — Translate c1*v1 + c2*v2 + c3*v3 = 0 into three scalar equations first.\n"
                    "  - Note — Verify homogeneous system sign\n",
                    1,
                ),
                encoding="utf-8",
            )
            txt_path = root / "STUDY_CHECKLIST_MOBILE.txt"
            txt_path.write_text(
                txt_path.read_text(encoding="utf-8")
                .replace("[ ] T03 ", "[x] T03 ", 1)
                .replace(
                    "    both match an independent check.\n",
                    "    both match an independent check.\n"
                    "  Note: Double-check 3x3 determinant\n",
                    1,
                ),
                encoding="utf-8",
            )
            # Stale tasks.json flag claims T02 is checked even though both disk checklists have [ ] T02.
            tasks_doc = json.loads((state_dir / "tasks.json").read_text(encoding="utf-8"))
            tasks_doc["tasks"][1]["checked"] = True
            subject_state.atomic_write_json(state_dir / "tasks.json", tasks_doc)

            mig = progress.migrate_v11_subject(root)
            self.assertTrue(mig["ok"], mig)
            self.assertEqual(set(mig["checked_preserved"]), {"T01", "T03"})

            # Re-register migrated deliverables so publish retires them cleanly.
            reg = subject_state.ArtifactRegistry(root)
            for fname in ("STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"):
                fp = root / fname
                reg.register(
                    artifact_id=f"legacy-{fname}",
                    kind=fname,
                    revision=1,
                    locator=fname,
                    sha256=subject_state.sha256_file(fp),
                    exposure_rule="public",
                    status="active",
                )

            cm, syn = _linear_algebra_course_and_evidence(root)
            profile = json.loads((state_dir / "student-profile.json").read_text(encoding="utf-8"))
            plan = synthesis.build_study_plan(syn, course_map=cm, profile=profile, root=root, write=True)
            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root, module_name="Linear algebra", study_plan=plan, synthesis_products=syn
            )
            self.assertTrue(pub["ok"])
            self.assertIn("T01", pub["preserved_checked"])
            self.assertIn("T03", pub["preserved_checked"])
            self.assertNotIn("T02", pub["preserved_checked"])
            self.assertNotIn("legacy-T02", pub["preserved_checked"])
            notes_archive = (state_dir / "student-notes.md").read_text(encoding="utf-8")
            self.assertIn("Verify homogeneous system sign", notes_archive)
            self.assertIn("Double-check 3x3 determinant", notes_archive)

            plan_md = (root / "Linear algebra plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "Linear algebra plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("## Essential — 80/20", plan_md)
            self.assertIn("## Beyond 80/20 — Road to Excellence", plan_md)
            self.assertIs(progress.parse_essential_milestone_checked(plan_md), False)
            self.assertIs(progress.parse_essential_milestone_checked(mobile_txt), False)
            _assert_zero_bidi(self, plan_md, "v1.1 plan.md")
            _assert_zero_bidi(self, mobile_txt, "v1.1 mobile.txt")
            self.assertTrue(markdown_lint.lint_markdown(plan_md, doc_name="Linear algebra plan.md", root=root)["ok"])
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])
            for ln in mobile_txt.splitlines():
                if ln.strip() in {"notes/ch 1 (vectors).md", "notes/ch 2 — matrices.md", "exams/exam-2025.md"}:
                    continue
                self.assertLessEqual(len(ln), 44, f"v1.1 mobile line exceeds 44 chars: {ln!r}")

    def test_v12_fixture_upgrades_to_progressive_plan_and_wrapped_mobile_preserving_union_and_overriding_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "linear-algebra"
            state_dir = _assemble_linear_algebra_fixture(FIXTURE_V12, root)

            # Student checks T01 on desktop and T03 on mobile, leaves T02 unchecked on both.
            md_path = root / "STUDY_CHECKLIST.md"
            md_path.write_text(
                md_path.read_text(encoding="utf-8")
                .replace("- [ ] T01 ", "- [x] T01 ", 1)
                .replace(
                    "  - If stuck — After 5 min, translate c1*v1 + c2*v2 + c3*v3 = 0 into three scalar equations first.\n",
                    "  - If stuck — After 5 min, translate c1*v1 + c2*v2 + c3*v3 = 0 into three scalar equations first.\n"
                    "  - Note — Re-read span proof\n",
                    1,
                ),
                encoding="utf-8",
            )
            txt_path = root / "STUDY_CHECKLIST_MOBILE.txt"
            txt_path.write_text(
                txt_path.read_text(encoding="utf-8")
                .replace("[ ] T03 ", "[x] T03 ", 1)
                .replace(
                    "    slowly and recheck the determinant sign.\n",
                    "    slowly and recheck the determinant sign.\n"
                    "  Note: Check row operation order\n",
                    1,
                ),
                encoding="utf-8",
            )
            # Stale tasks.json, profile, and progress.json claim T02 is checked.
            tasks_doc = json.loads((state_dir / "tasks.json").read_text(encoding="utf-8"))
            tasks_doc["tasks"][1]["checked"] = True
            subject_state.atomic_write_json(state_dir / "tasks.json", tasks_doc)
            profile = json.loads((state_dir / "student-profile.json").read_text(encoding="utf-8"))
            profile["completed"] = ["T02"]
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
            subject_state.atomic_write_json(
                state_dir / "progress.json",
                {
                    "schema_version": "1.2.0",
                    "exported_revision": 1,
                    "exported_checked": ["T02"],
                    "undo_revisions": {},
                    "notes": {},
                },
            )
            reg = subject_state.ArtifactRegistry(root)
            for fname in ("STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"):
                fp = root / fname
                reg.register(
                    artifact_id=f"legacy-{fname}",
                    kind=fname,
                    revision=1,
                    locator=fname,
                    sha256=subject_state.sha256_file(fp),
                    exposure_rule="public",
                    status="active",
                )

            caps = {
                "main_agent": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                "session_inheritance": "guaranteed_with_effort",
                "providers": [
                    {"provider": "alpha", "model_id": "alpha-core", "supported_efforts": ["medium"], "available": True}
                ],
            }
            form = intake.build_intake_form(profile, {"files": {}}, caps)
            self.assertNotIn("strategy", {q["key"] for q in form["questions"]})

            cm, syn = _linear_algebra_course_and_evidence(root)
            plan = synthesis.build_study_plan(syn, course_map=cm, profile=profile, root=root, write=True)
            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root, module_name="Linear algebra", study_plan=plan, synthesis_products=syn
            )
            self.assertTrue(pub["ok"])
            self.assertIn("T01", pub["preserved_checked"])
            self.assertIn("T03", pub["preserved_checked"])
            self.assertNotIn("T02", pub["preserved_checked"])
            self.assertNotIn("legacy-T02", pub["preserved_checked"])
            notes_archive = (state_dir / "student-notes.md").read_text(encoding="utf-8")
            self.assertIn("Re-read span proof", notes_archive)
            self.assertIn("Check row operation order", notes_archive)
            self.assertFalse((root / "STUDY_CHECKLIST.md").exists())
            self.assertFalse((root / "STUDY_CHECKLIST_MOBILE.txt").exists())

            plan_md = (root / "Linear algebra plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "Linear algebra plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("## Essential — 80/20", plan_md)
            self.assertIn("## Beyond 80/20 — Road to Excellence", plan_md)
            _assert_zero_bidi(self, plan_md, "v1.2 plan.md")
            _assert_zero_bidi(self, mobile_txt, "v1.2 mobile.txt")
            self.assertTrue(markdown_lint.lint_markdown(plan_md, doc_name="Linear algebra plan.md", root=root)["ok"])
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])
            for ln in mobile_txt.splitlines():
                if ln.strip() in {"notes/ch 1 (vectors).md", "notes/ch 2 — matrices.md", "exams/exam-2025.md"}:
                    continue
                self.assertLessEqual(len(ln), 44, f"v1.2 mobile line exceeds 44 chars: {ln!r}")

    def test_v20_excellence_custom_rtl_upgrade_resplits_sections_and_preserves_ids_via_task_id_map(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_rel = "Courses/Course 01.pdf"
            td_rel = "TD/TD 01.pdf"
            ex24_rel = "Exams/2024 exam.pdf"
            ex25_rel = "Exams/2025 exam.pdf"
            for rel in (course_rel, td_rel, ex24_rel, ex25_rel):
                _write_pdf(root, rel, rel.encode("utf-8"))

            cm = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "topic_id": "inheritance",
                        "title": "Inheritance",
                        "source_id": "C01",
                        "locator": course_rel,
                        "pages": [1, 6],
                        "prerequisites": [],
                        "emphasized": True,
                        "td_links": [
                            {"td_id": "td01-ex1", "source_id": "TD01", "locator": td_rel, "pages": [1, 1], "exercise": "Exercise 1"},
                            {"td_id": "td01-ex2", "source_id": "TD01", "locator": td_rel, "pages": [2, 2], "exercise": "Exercise 2"},
                            {"td_id": "td01-ex3", "source_id": "TD01", "locator": td_rel, "pages": [3, 3], "exercise": "Exercise 3"},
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
                        "statement_sources": [ex24_rel],
                        "source_locator": ex24_rel,
                    },
                    {
                        "canonical_assessment_id": "ex-2025",
                        "sitting_id": "ex-2025",
                        "year": 2025,
                        "assessment_type": "final",
                        "instructor": "Prof A",
                        "syllabus_period": "2024-2025",
                        "readability": "readable",
                        "statement_sources": [ex25_rel],
                        "source_locator": ex25_rel,
                    },
                ],
                "question_bank": [
                    {
                        "canonical_id": "q-2024-inh",
                        "canonical_assessment_id": "ex-2024",
                        "sitting_id": "ex-2024",
                        "year": 2024,
                        "family_id": "override",
                        "pattern_label": "Trace method overriding",
                        "topic_ids": ["inheritance"],
                        "prompt": "Basic override trace.",
                        "source_locator": ex24_rel,
                        "pages": [1, 1],
                        "exercise": "Exercise 1",
                        "variant_id": "v1",
                        "final_scope": "in_scope",
                    },
                    {
                        "canonical_id": "q-2025-inh",
                        "canonical_assessment_id": "ex-2025",
                        "sitting_id": "ex-2025",
                        "year": 2025,
                        "family_id": "override",
                        "pattern_label": "Trace method overriding",
                        "topic_ids": ["inheritance"],
                        "prompt": "Harder diamond inheritance trace.",
                        "source_locator": ex25_rel,
                        "pages": [2, 2],
                        "exercise": "Exercise 2",
                        "variant_id": "v2",
                        "final_scope": "in_scope",
                    },
                ],
                "exclusions": [],
                "unreadable_sources": [],
            }
            syn = synthesis.synthesize_evidence(reconciled, course_map=cm, root=root, write=False)

            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO", phase="published")
            legacy_profile = {
                "schema_version": "1.2.0",
                "module_name": "POO",
                "subject": "POO",
                "strategy": "excellence",
                "execution": "autonomous",
                "output_language": "custom",
                "language_mix_instructions": "Arabic prose with French technical terms and English code",
            }
            subject_state.atomic_write_json(state_dir / "student-profile.json", legacy_profile)

            # Build a legacy v2.0.0 Excellence plan shape (all 6 tasks inside Section 1) with legacy read:inheritance key.
            fresh_probe = synthesis.build_study_plan(syn, course_map=cm, profile=legacy_profile, write=False)
            probe_tasks = fresh_probe["tasks"] + fresh_probe["optional_tasks"]
            legacy_id_map: dict[str, str] = {}
            legacy_tasks: list[dict] = []
            for idx, t in enumerate(probe_tasks, start=1):
                lt = dict(t)
                lt["id"] = f"T{idx:02d}"
                lt["section"] = "core"
                lt["checked"] = True
                if lt["kind"] == "read":
                    legacy_id_map["read:inheritance"] = lt["id"]
                else:
                    legacy_id_map[lt["task_key"]] = lt["id"]
                legacy_tasks.append(lt)

            read_tid = legacy_id_map["read:inheritance"]
            td1_tid = next(t["id"] for t in legacy_tasks if t.get("item_id") == "td01-ex1")
            td3_tid = next(t["id"] for t in legacy_tasks if t.get("item_id") == "td01-ex3")
            q24_tid = next(t["id"] for t in legacy_tasks if t.get("question_id") == "q-2024-inh")
            q25_tid = next(t["id"] for t in legacy_tasks if t.get("question_id") == "q-2025-inh")

            legacy_plan = {
                "schema_version": "1.2.0",
                "strategy": "excellence",
                "output_language": "custom",
                "language_mix_instructions": legacy_profile["language_mix_instructions"],
                "core_topics": [{"topic_id": "inheritance", "title": "Inheritance", "tasks": legacy_tasks}],
                "optional_topics": [],
                "tasks": legacy_tasks,
                "optional_tasks": [],
                "task_id_map": legacy_id_map,
                "excluded": [],
                "gaps": [],
            }
            subject_state.atomic_write_json(state_dir / "planning" / "study-plan.json", legacy_plan)
            subject_state.atomic_write_json(
                state_dir / "progress.json",
                {
                    "schema_version": "1.2.0",
                    "exported_revision": 2,
                    "exported_checked": [t["id"] for t in legacy_tasks],
                    "undo_revisions": {read_tid: 4},
                    "task_id_map": legacy_id_map,
                    "notes": {},
                },
            )

            # Old v2.0.0 RTL checklists: read_tid & td3_tid checked on desktop, q25_tid checked on mobile;
            # td1_tid & q24_tid manually unchecked on BOTH files despite stale progress.json & study-plan.json.
            md_lines = [
                "\u200f# خطة دراسة \u2066POO\u2069",
                "\u200f\u2066Revision: 2\u2069",
                "",
                "\u200f## الأساسي — 80/20",
                "",
            ]
            mob_lines = ["\u200fخطة دراسة \u2066POO\u2069", "\u200f\u2066Revision: 2\u2069", ""]
            for t in legacy_tasks:
                tid = t["id"]
                d_mark = "x" if tid in {read_tid, td3_tid} else " "
                m_mark = "x" if tid == q25_tid else " "
                md_lines.append(f"\u200f- [{d_mark}] \u2066{tid}\u2069 {t['title']}")
                if tid == read_tid:
                    md_lines.append("  - \u200fملاحظة — \u2066راجع التوريث\u2069")
                mob_lines.append(f"[{m_mark}] \u2066{tid}\u2069 {t['title']}")
                if tid == q25_tid:
                    mob_lines.append("  \u200eNote: \u2066راجع الحالة الخاصة\u2069")
            (root / "POO plan.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
            (root / "POO plan mobile.txt").write_text("\n".join(mob_lines) + "\n", encoding="utf-8")
            reg = subject_state.ArtifactRegistry(root)
            for fname in ("POO plan.md", "POO plan mobile.txt"):
                reg.register(
                    artifact_id=f"MODULE:POO:{fname}",
                    kind=fname,
                    revision=2,
                    locator=fname,
                    sha256=subject_state.sha256_file(root / fname),
                    exposure_rule="public",
                    status="active",
                )

            caps = {
                "main_agent": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                "session_inheritance": "guaranteed_with_effort",
                "providers": [
                    {"provider": "alpha", "model_id": "alpha-core", "supported_efforts": ["medium"], "available": True}
                ],
            }
            form = intake.build_intake_form(legacy_profile, {"files": {}}, caps)
            self.assertNotIn("strategy", {q["key"] for q in form["questions"]})
            self.assertNotIn("output_language", {q["key"] for q in form["questions"]})
            self.assertTrue(any("arabic" in d.casefold() for d in form["disclosures"]))

            rebuilt = synthesis.build_study_plan(
                syn,
                strategy="excellence",
                course_map=cm,
                profile=legacy_profile,
                previous_plan=legacy_plan,
                root=root,
                write=True,
            )
            self.assertEqual(rebuilt["output_language"], "arabic")
            self.assertNotIn("language_mix_instructions", rebuilt)
            self.assertEqual(rebuilt["plan_model"], "progressive")
            core_ids = [t["id"] for t in rebuilt["tasks"]]
            opt_ids = [t["id"] for t in rebuilt["optional_tasks"]]
            # Legacy read:inheritance ID preserved in Section 1; TD3 and harder 2025 variation re-split into Section 2.
            self.assertIn(read_tid, core_ids)
            self.assertIn(td1_tid, core_ids)
            self.assertIn(q24_tid, core_ids)
            self.assertIn(td3_tid, opt_ids)
            self.assertIn(q25_tid, opt_ids)
            self.assertEqual(rebuilt["optional_topics"][0]["order"], 2)
            self.assertEqual(rebuilt["optional_topics"][0]["prerequisites"], [])

            review_for_publication(root, rebuilt)
            pub = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=rebuilt, synthesis_products=syn
            )
            self.assertTrue(pub["ok"])
            self.assertEqual(pub["output_language"], "arabic")
            self.assertIn("arabic", pub.get("language_migration_disclosure", "").casefold())
            self.assertEqual(set(pub["preserved_checked"]), {read_tid, td3_tid, q25_tid})
            self.assertNotIn(td1_tid, pub["preserved_checked"])
            self.assertNotIn(q24_tid, pub["preserved_checked"])

            plan_md = (root / "POO plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("## الأساسي — 80/20", plan_md)
            self.assertIn("## ما بعد 80/20 — نحو التميز", plan_md)
            self.assertIn(f"- [x] {read_tid} ", plan_md)
            self.assertIn(f"- [ ] {td1_tid} ", plan_md)
            self.assertIn(f"- [x] {td3_tid} ", plan_md)
            self.assertIn(f"- [ ] {q24_tid} ", plan_md)
            self.assertIn(f"- [x] {q25_tid} ", plan_md)
            self.assertIn("راجع التوريث", plan_md)
            self.assertIn("راجع الحالة الخاصة", plan_md)
            _assert_zero_bidi(self, plan_md, "v2.0 plan.md")
            _assert_zero_bidi(self, mobile_txt, "v2.0 mobile.txt")
            self.assertTrue(markdown_lint.lint_markdown(plan_md, doc_name="POO plan.md", root=root)["ok"])
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])
            for ln in mobile_txt.splitlines():
                if ln.strip() in {course_rel, td_rel, ex24_rel, ex25_rel}:
                    continue
                self.assertLessEqual(len(ln), 44, f"v2.0 mobile line exceeds 44 chars: {ln!r}")

            prof_after = json.loads((state_dir / "student-profile.json").read_text(encoding="utf-8"))
            self.assertEqual(prof_after["output_language"], "arabic")
            self.assertNotIn("language_mix_instructions", prof_after)


if __name__ == "__main__":
    unittest.main()
