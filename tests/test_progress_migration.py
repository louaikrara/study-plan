"""Tests for revisioned progress sync, undo, inline notes, verify-only, and v1.1.0 migration (E01, E03, E13, E14)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
EXAMPLE = ROOT / "tests" / "fixtures" / "v1.2.0-synthetic-linear-algebra"
FROZEN_V11 = ROOT / "tests" / "fixtures" / "v1.1.0-synthetic-linear-algebra"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def run_py(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class TestParseAndMergeProgress(unittest.TestCase):
    def test_parse_desktop_and_mobile_revisions_checkmarks_and_inline_notes(self) -> None:
        from scripts import progress

        md = (
            "# Systems Lab Plan\n"
            "Revision: 3\n\n"
            "## D1\n\n"
            "- [x] T01 (25 min) Compile the lab.\n"
            "  - [notes/lab.md](notes/lab.md) Step 1\n"
            "  - Done when — It compiles.\n"
            "  My determinant sign was wrong here.\n"
            "  - Note — Second student note.\n\n"
            "- [ ] T02 (30 min) Practice pointers.\n"
            "  - Done when — Outputs match.\n"
        )
        parsed_md = progress.parse_checklist_progress(md)
        self.assertEqual(parsed_md["revision"], 3)
        self.assertEqual(parsed_md["checked"], ["T01"])
        self.assertEqual(parsed_md["task_ids"], ["T01", "T02"])
        self.assertEqual(
            parsed_md["notes"]["T01"],
            ["My determinant sign was wrong here.", "Second student note."],
        )
        self.assertNotIn("T02", parsed_md["notes"])

        txt = (
            "Systems Lab Plan\n"
            "Revision: 3\n\n"
            "D1\n\n"
            "[X] T01 (25 min) Compile the lab.\n"
            "  notes/lab.md\n"
            "    Step 1\n"
            "  Done when — It compiles.\n"
            "  Note: phone note about pointer three\n"
            "    continued here.\n\n"
            "[ ] T02 (30 min) Practice pointers.\n"
            "  Done when — Outputs match.\n"
        )
        parsed_txt = progress.parse_checklist_progress(txt)
        self.assertEqual(parsed_txt["revision"], 3)
        self.assertEqual(parsed_txt["checked"], ["T01"])
        self.assertEqual(parsed_txt["notes"]["T01"], ["phone note about pointer three continued here."])

    def test_parse_unversioned_legacy_lists(self) -> None:
        from scripts import progress

        legacy_md = "# Old Plan\n\n## D1\n\n- [x] T01 (20 min) Old task.\n  - Done when — Done.\n"
        parsed = progress.parse_checklist_progress(legacy_md)
        self.assertIsNone(parsed["revision"])
        self.assertEqual(parsed["checked"], ["T01"])

        legacy_txt = "Old Plan\n\nD1\n\n[x] T01 (20 min) Old task.\n"
        parsed_txt = progress.parse_checklist_progress(legacy_txt)
        self.assertIsNone(parsed_txt["revision"])
        self.assertEqual(parsed_txt["checked"], ["T01"])

    def test_merge_positive_union_stale_blank_never_cancels(self) -> None:
        from scripts import progress

        desktop = {"revision": 1, "checked": ["T01"], "source": "desktop"}
        # Stale phone shows T01 blank but T02 checked: blank is absence, not a cancellation.
        phone = {"revision": 1, "checked": ["T02"], "source": "phone"}
        res = progress.merge_progress([desktop, phone], base_checked=["T00"], undo_revisions={})
        self.assertEqual(set(res["merged_checked"]), {"T00", "T01", "T02"})
        self.assertEqual(set(res["accepted"]), {"T01", "T02"})
        self.assertEqual(res["conflicts"], [])
        self.assertEqual(res["ignored_stale_undo"], [])

    def test_merge_undo_revision_rules_e14(self) -> None:
        from scripts import progress

        undos = {"T04": 2}
        stale = progress.merge_progress(
            [{"revision": 1, "checked": ["T04"], "source": "phone-rev1"}],
            base_checked=[],
            undo_revisions=undos,
        )
        self.assertNotIn("T04", stale["merged_checked"])
        self.assertEqual(stale["ignored_stale_undo"], ["T04"])
        self.assertEqual(stale["conflicts"], [])

        unversioned = progress.merge_progress(
            [{"revision": None, "checked": ["T04"], "source": "legacy"}],
            base_checked=[],
            undo_revisions=undos,
        )
        self.assertNotIn("T04", unversioned["merged_checked"])
        self.assertEqual(len(unversioned["conflicts"]), 1)
        self.assertEqual(unversioned["conflicts"][0]["task_id"], "T04")
        self.assertEqual(unversioned["conflicts"][0]["undo_revision"], 2)
        self.assertIsNone(unversioned["conflicts"][0]["file_revision"])

        confirmed = progress.merge_progress(
            [{"revision": None, "checked": ["T04"], "source": "legacy"}],
            base_checked=[],
            undo_revisions=undos,
            confirm_conflicts=True,
        )
        self.assertIn("T04", confirmed["merged_checked"])
        self.assertEqual(confirmed["conflicts"], [])

        fresh = progress.merge_progress(
            [{"revision": 2, "checked": ["T04"], "source": "phone-rev2"}],
            base_checked=[],
            undo_revisions=undos,
        )
        self.assertIn("T04", fresh["merged_checked"])
        self.assertEqual(fresh["ignored_stale_undo"], [])

        # A fresh rev=2 completion in the same batch wins over a stale rev=1 copy.
        both = progress.merge_progress(
            [
                {"revision": 2, "checked": ["T04"], "source": "rev2"},
                {"revision": 1, "checked": ["T04"], "source": "rev1"},
            ],
            base_checked=[],
            undo_revisions=undos,
        )
        self.assertIn("T04", both["merged_checked"])
        self.assertEqual(both["ignored_stale_undo"], [])


def _make_v12_subject(
    root: Path,
    *,
    revision: int = 1,
    mock_checked: bool = False,
    exposed: list[str] | None = None,
    phone_layout: str = "detailed",
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    ep = root / ".exam-prep"
    ep.mkdir(parents=True, exist_ok=True)
    (root / "notes").mkdir(exist_ok=True)
    (root / "notes" / "lab.md").write_text("# Lab\n\nVectors and matrices practice.\n", encoding="utf-8")
    (root / "exams").mkdir(exist_ok=True)
    (root / "exams" / "mock-q.md").write_text("# Mock Q\n\nHeld synthetic question.\n", encoding="utf-8")

    profile: dict = {
        "schema_version": "1.2.0",
        "subject": "Systems Lab",
        "strategy": "A",
        "diagnostic": False,
        "topics": ["vectors", "matrices"],
        "excluded": [],
        "held": ["m01-q1"],
        "aliases": {},
        "phone_layout": phone_layout,
        "completed": [],
        "exposed_qids": list(exposed or []),
        "availability": {
            "timezone": "UTC",
            "days": [
                {
                    "day_id": "D1",
                    "timezone": "UTC",
                    "windows": [
                        {"window_id": "W1", "net_min": 120, "start": "09:00", "end": "11:00", "timezone": "UTC"}
                    ],
                }
            ],
        },
    }
    (ep / "student-profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")

    tasks = [
        {
            "id": "T01", "day": "D1", "window": "W1", "start": 0, "end": 25, "min": 25,
            "kind": "learn", "topics": ["vectors"], "needs": [], "prereq_topics": [],
            "action": "Learn span and independence from the lab notes.",
            "refs": [{"file": "notes/lab.md", "part": "Concepts", "qid": "lab-concepts"}],
            "done": "Definitions reproduced without looking.",
            "stuck": "After 5 min, reread Key Definitions and retry Ex 1.",
        },
        {
            "id": "T02", "day": "D1", "window": "W1", "start": 25, "end": 50, "min": 25,
            "kind": "practice", "topics": ["vectors"], "needs": ["T01"], "prereq_topics": ["vectors"],
            "action": "Solve the independence check from the lab sheet.",
            "refs": [{"file": "notes/lab.md", "part": "Ex 1", "qid": "lab-ex1"}],
            "done": "Independence decision verified by substitution.",
            "stuck": "After 5 min, write the homogeneous system first.",
        },
        {
            "id": "T03", "day": "D1", "window": "W1", "start": 50, "end": 75, "min": 25,
            "kind": "learn", "topics": ["matrices"], "needs": [],
            "action": "Learn row reduction for matrices.",
            "refs": [{"file": "notes/lab.md", "part": "Methods", "qid": "lab-methods"}],
            "done": "Row-echelon form produced from memory.",
            "stuck": "After 5 min, redo one row operation slowly.",
        },
        {
            "id": "T04", "day": "D1", "window": "W1", "start": 75, "end": 105, "min": 30,
            "kind": "mock", "topics": ["matrices"], "needs": ["T03"],
            "action": "Complete the closed-book mock question.",
            "refs": [{"file": "exams/mock-q.md", "part": "Q1", "qid": "m01-q1"}],
            "done": "Written solution finished inside the timer.",
            "pacing": "Spend 25 min solving and 5 min checking; skip nothing.",
            "checked": mock_checked,
        },
        {
            "id": "T05", "day": "D1", "window": "W1", "start": 105, "end": 120, "min": 15,
            "kind": "correction", "topics": ["matrices"], "needs": ["T04"],
            "action": "Grade the mock attempt against the question.",
            "refs": [{"file": "exams/mock-q.md", "part": "Q1", "qid": "m01-q1"}],
            "done": "Every error logged with its step.",
        },
    ]
    tasks_doc = {
        "title": "Systems Lab Plan",
        "revision": revision,
        "labels": {"extra": "If time remains", "done": "Done when", "help": "If stuck", "pacing": "Pacing", "answers": "Answers"},
        "tasks": tasks,
    }
    (ep / "tasks.json").write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    plan = (
        "# Systems Lab Study Plan\n\n"
        "## Schedule Index\n\n"
        "- T01 | D1/W1 | 0–25 | 25 min\n"
        "- T02 | D1/W1 | 25–50 | 25 min\n"
        "- T03 | D1/W1 | 50–75 | 25 min\n"
        "- T04 | D1/W1 | 75–105 | 30 min\n"
        "- T05 | D1/W1 | 105–120 | 15 min\n"
        "- D1 | 120/120 min\n"
        "- +0 min\n"
    )
    (root / "STUDY_PLAN.md").write_text(plan, encoding="utf-8")
    inv = run_py(SCRIPTS / "inventory.py", "--root", str(root), cwd=root)
    assert inv.returncode == 0, inv.stdout + inv.stderr


def _build_subject(root: Path) -> None:
    build = run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
    assert build.returncode == 0, build.stdout + build.stderr


class TestProgressImportUndoArchive(unittest.TestCase):
    def test_e01_desktop_phone_union_archive_and_deadline_change(self) -> None:
        from scripts import progress, schedule

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            _make_v12_subject(root)
            _build_subject(root)

            desktop_text = (root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8").replace("[ ] T01 ", "[x] T01 ", 1)
            desktop_copy = root / "desktop-copy.md"
            desktop_copy.write_text(desktop_text, encoding="utf-8")
            mobile_text = (root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8").replace("[ ] T02 ", "[x] T02 ", 1)
            mobile_copy = root / "phone-copy.txt"
            mobile_copy.write_text(mobile_text, encoding="utf-8")

            report = progress.apply_import(root, md_path=desktop_copy, txt_path=mobile_copy)
            self.assertTrue(report["ok"])
            tasks_doc = json.loads((root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
            checked = {t["id"]: bool(t.get("checked")) for t in tasks_doc["tasks"]}
            self.assertTrue(checked["T01"])
            self.assertTrue(checked["T02"])

            # A stale all-blank copy never cancels either completion.
            blank_copy = root / "blank-copy.txt"
            blank_copy.write_text((root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8"), encoding="utf-8")
            progress.apply_import(root, txt_path=blank_copy)
            tasks_doc = json.loads((root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
            checked = {t["id"]: bool(t.get("checked")) for t in tasks_doc["tasks"]}
            self.assertTrue(checked["T01"])
            self.assertTrue(checked["T02"])

            archived = progress.archive_completed_tasks(root)
            self.assertEqual(set(archived["archived"]), {"T01", "T02"})
            profile = json.loads((root / ".exam-prep" / "student-profile.json").read_text(encoding="utf-8"))
            self.assertEqual(set(profile["completed"]), {"T01", "T02"})
            self.assertIn("vectors", profile["completed_topics"])
            records = {r["id"]: r for r in profile["completed_records"]}
            self.assertEqual(records["T01"]["kind"], "learn")
            self.assertEqual(records["T01"]["topics"], ["vectors"])

            tasks_doc = json.loads((root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual([t["id"] for t in tasks_doc["tasks"]], ["T03", "T04", "T05"])
            # Replan under a squeezed deadline: only remaining work counts and the
            # archived learn topic still satisfies a remaining prereq_topics.
            tasks_doc["tasks"][0]["prereq_topics"] = ["vectors"]
            for task, start in zip(tasks_doc["tasks"], (0, 25, 55)):
                task["start"] = start
                task["end"] = start + task["min"]
            profile["availability"]["days"][0]["windows"][0]["net_min"] = 70
            profile["availability"]["days"][0]["windows"][0]["end"] = "10:10"
            avail = schedule.availability_from_profile(profile)
            res = schedule.validate_schedule(avail, tasks_doc, profile=profile)
            self.assertTrue(res["ok"], res["violations"])
            self.assertEqual(res["minutes"], 70)

    def test_e14_undo_revisions_exposure_and_notes_state(self) -> None:
        from scripts import progress

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            _make_v12_subject(root, revision=1, mock_checked=True, exposed=["m01-q1"])
            ep = root / ".exam-prep"
            state_before = {"schema_version": "1.2.0", "attempt_ids": ["att-mock-1"], "output_revision": 1}
            (ep / "state.json").write_text(json.dumps(state_before, ensure_ascii=False, indent=2), encoding="utf-8")
            (ep / "progress.json").write_text(
                json.dumps(
                    {
                        "schema_version": "1.2.0",
                        "exported_revision": 1,
                        "exported_checked": ["T04"],
                        "undo_revisions": {},
                        "notes": {},
                        "attempt_history": [{"task_id": "T04", "action": "completed", "revision": 1}],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            _build_subject(root)

            undo = progress.undo_task(root, "T04")
            self.assertEqual(undo["undo_revision"], 2)
            self.assertEqual(undo["revision"], 2)
            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual(tasks_doc["revision"], 2)
            t04 = [t for t in tasks_doc["tasks"] if t["id"] == "T04"][0]
            self.assertFalse(bool(t04.get("checked")))
            prog = json.loads((ep / "progress.json").read_text(encoding="utf-8"))
            self.assertEqual(prog["undo_revisions"]["T04"], 2)
            profile = json.loads((ep / "student-profile.json").read_text(encoding="utf-8"))
            self.assertIn("m01-q1", profile["exposed_qids"])
            state_after = json.loads((ep / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_after["attempt_ids"], ["att-mock-1"])
            actions = [(h["task_id"], h["action"]) for h in prog["attempt_history"]]
            self.assertIn(("T04", "completed"), actions)
            self.assertIn(("T04", "undone"), actions)

            def _phone(revision_line: str | None, *, note: bool = False) -> Path:
                p = root / f"phone-{revision_line or 'unversioned'}-{note}.txt"
                text = "Systems Lab Plan\n"
                if revision_line:
                    text += f"{revision_line}\n"
                text += (
                    "\nD1\n\n"
                    "[ ] T01 (25 min) Learn span and independence from the lab notes.\n"
                    "  notes/lab.md\n"
                    "    Concepts\n"
                )
                if note:
                    text += "  Note: determinant sign slipped here\n"
                text += (
                    "  Done when — Definitions reproduced without looking.\n\n"
                    "[x] T04 (30 min) Complete the closed-book mock question.\n"
                    "  exams/mock-q.md\n"
                    "    Q1\n"
                    "  Done when — Written solution finished inside the timer.\n"
                )
                p.write_text(text, encoding="utf-8")
                return p

            stale = progress.apply_import(root, txt_path=_phone("Revision: 1"))
            self.assertIn("T04", stale["ignored_stale_undo"])
            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            self.assertFalse(bool([t for t in tasks_doc["tasks"] if t["id"] == "T04"][0].get("checked")))

            conflicted = progress.apply_import(root, txt_path=_phone(None))
            self.assertTrue(any(c["task_id"] == "T04" for c in conflicted["conflicts"]))
            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            self.assertFalse(bool([t for t in tasks_doc["tasks"] if t["id"] == "T04"][0].get("checked")))
            prog = json.loads((ep / "progress.json").read_text(encoding="utf-8"))
            self.assertTrue(any(c.get("task_id") == "T04" for c in prog.get("conflicts") or []))

            fresh = progress.apply_import(root, txt_path=_phone("Revision: 2", note=True))
            self.assertEqual(fresh["conflicts"], [])
            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            self.assertTrue(bool([t for t in tasks_doc["tasks"] if t["id"] == "T04"][0].get("checked")))
            t01 = [t for t in tasks_doc["tasks"] if t["id"] == "T01"][0]
            self.assertIn("determinant sign slipped here", t01.get("notes") or [])
            archive_text = (ep / "student-notes.md").read_text(encoding="utf-8")
            self.assertIn("determinant sign slipped here", archive_text)
            self.assertIn("T01", archive_text)


class TestVerifyOnlyAndBuildNotes(unittest.TestCase):
    def test_e14_verify_only_reports_unimported_without_rebuilding_or_stripping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            _make_v12_subject(root)
            _build_subject(root)
            ep = root / ".exam-prep"

            md_path = root / "STUDY_CHECKLIST.md"
            md_text = md_path.read_text(encoding="utf-8").replace("[ ] T02 ", "[x] T02 ", 1)
            md_text = md_text.replace(
                "  - Done when — Independence decision verified by substitution.\n",
                "  - Done when — Independence decision verified by substitution.\n"
                "  Student note on desktop\n",
                1,
            )
            md_path.write_text(md_text, encoding="utf-8")
            txt_path = root / "STUDY_CHECKLIST_MOBILE.txt"
            txt_path.write_text(
                txt_path.read_text(encoding="utf-8").replace("[ ] T01 ", "[x] T01 ", 1), encoding="utf-8"
            )
            before = {p: p.read_bytes() for p in (md_path, txt_path, ep / "tasks.json")}

            verify = run_py(SCRIPTS / "checklist.py", "verify", "--root", str(root), cwd=root)
            self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
            report = json.loads(verify.stdout)
            self.assertTrue(report["ok"], report)
            self.assertEqual(set(report["unimported_checkmarks"]), {"T01", "T02"})
            self.assertIn("Student note on desktop", report["unimported_notes"]["T02"])
            for path, content in before.items():
                self.assertEqual(path.read_bytes(), content, f"verify modified {path.name}")

            imported = run_py(SCRIPTS / "checklist.py", "import-progress", "--root", str(root), cwd=root)
            self.assertEqual(imported.returncode, 0, imported.stdout + imported.stderr)
            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            checked = {t["id"]: bool(t.get("checked")) for t in tasks_doc["tasks"]}
            self.assertTrue(checked["T01"])
            self.assertTrue(checked["T02"])
            t02 = [t for t in tasks_doc["tasks"] if t["id"] == "T02"][0]
            self.assertIn("Student note on desktop", t02.get("notes") or [])

            rebuild = run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertEqual(rebuild.returncode, 0, rebuild.stdout + rebuild.stderr)
            self.assertIn("Note — Student note on desktop", md_path.read_text(encoding="utf-8"))
            self.assertIn("Note — Student note on desktop", txt_path.read_text(encoding="utf-8"))

    def test_build_archives_unimported_notes_visibly_before_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            _make_v12_subject(root)
            _build_subject(root)
            md_path = root / "STUDY_CHECKLIST.md"
            md_text = md_path.read_text(encoding="utf-8").replace(
                "  - Done when — Definitions reproduced without looking.\n",
                "  - Done when — Definitions reproduced without looking.\n"
                "  Check the span example again on Friday\n",
                1,
            )
            md_path.write_text(md_text, encoding="utf-8")

            build = run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            report = json.loads(build.stdout)
            self.assertIn("Check the span example again", str(report.get("archived_notes")))
            archive_text = (root / ".exam-prep" / "student-notes.md").read_text(encoding="utf-8")
            self.assertIn("Check the span example again on Friday", archive_text)
            self.assertIn("T01", archive_text)

    def test_compact_layout_wrapped_notes_keep_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            _make_v12_subject(root, phone_layout="compact")
            ep = root / ".exam-prep"
            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            tasks_doc["tasks"][0]["notes"] = [
                "determinant sign slipped here and the span example needs a second look on Friday"
            ]
            (ep / "tasks.json").write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            _build_subject(root)
            md_text = (root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8")
            txt_text = (root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8")
            self.assertIn("Note — determinant sign slipped here", md_text)
            self.assertIn("Note — determinant sign slipped here", txt_text)
            verify = run_py(SCRIPTS / "checklist.py", "verify", "--root", str(root), cwd=root)
            self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
            self.assertEqual(json.loads(verify.stdout)["unimported_notes"], {})

    def test_undo_cli_advances_revision_and_keeps_exposure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            _make_v12_subject(root, revision=1, mock_checked=True, exposed=["m01-q1"])
            _build_subject(root)
            undo = run_py(
                SCRIPTS / "checklist.py", "undo", "--task", "T04", "--root", str(root), cwd=root
            )
            self.assertEqual(undo.returncode, 0, undo.stdout + undo.stderr)
            report = json.loads(undo.stdout)
            self.assertEqual(report["undo_revision"], 2)
            profile = json.loads((root / ".exam-prep" / "student-profile.json").read_text(encoding="utf-8"))
            self.assertIn("m01-q1", profile["exposed_qids"])


def _assemble_frozen_v11(root: Path) -> Path:
    shutil.copytree(FROZEN_V11, root)
    ep = root / ".exam-prep"
    ep.mkdir(parents=True, exist_ok=True)
    for name in ("student-profile.json", "tasks.json", "state.json"):
        shutil.copy2(root / "sample-state" / name, ep / name)
    shutil.copy2(root / "expected-outputs" / "STUDY_PLAN.md", root / "STUDY_PLAN.md")
    shutil.copy2(root / "expected-outputs" / "STUDY_CHECKLIST.md", root / "STUDY_CHECKLIST.md")
    shutil.copy2(
        root / "expected-outputs" / "STUDY_CHECKLIST_MOBILE.txt",
        root / "STUDY_CHECKLIST_MOBILE.txt",
    )
    inv = run_py(SCRIPTS / "inventory.py", "--root", str(root), cwd=root)
    assert inv.returncode == 0, inv.stdout + inv.stderr
    return root


class TestMigrationE03E13(unittest.TestCase):
    def test_e03_migrate_v11_preserves_progress_hashes_exposure_and_detaches_generated(self) -> None:
        from scripts import timer

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "legacy subject"
            _assemble_frozen_v11(root)
            ep = root / ".exam-prep"

            # Student checked T01 on desktop and T03 on mobile (legacy unversioned lists).
            md_path = root / "STUDY_CHECKLIST.md"
            md_path.write_text(
                md_path.read_text(encoding="utf-8").replace("[ ] T01 ", "[x] T01 ", 1), encoding="utf-8"
            )
            txt_path = root / "STUDY_CHECKLIST_MOBILE.txt"
            txt_path.write_text(
                txt_path.read_text(encoding="utf-8").replace("[ ] T03 ", "[x] T03 ", 1), encoding="utf-8"
            )

            # Pre-migration exposure and an old-format timer record.
            profile = json.loads((ep / "student-profile.json").read_text(encoding="utf-8"))
            profile["exposed_qids"] = ["pre-seen-q"]
            (ep / "student-profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
            timer.arm_timer(root, "b01a1", model="provider/model", speed="standard", effort="high", units=6, largest=3, now=1000.0)
            timer_path = ep / "timers" / "b01a1.json"
            timer_rec = json.loads(timer_path.read_text(encoding="utf-8"))
            for legacy_missing in ("content_class", "band", "cold_start", "compatible_samples", "startup_seconds"):
                timer_rec.pop(legacy_missing, None)
            timer_path.write_text(json.dumps(timer_rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            timer_before = timer_path.read_bytes()

            # Legacy scan mistakenly inventoried a generated mock as a source.
            mock_path = root / "STUDY_MOCK_M01.md"
            mock_path.write_text("# Mock M01\n\nGenerated synthetic mock.\n", encoding="utf-8")
            inv_doc = json.loads((ep / "inventory.json").read_text(encoding="utf-8"))
            import hashlib as _hashlib

            inv_doc["files"]["STUDY_MOCK_M01.md"] = {
                "locator": "STUDY_MOCK_M01.md",
                "file_type": "markdown",
                "role": "exam",
                "status": "indexed",
                "pages": 1,
                "sha256": _hashlib.sha256(mock_path.read_bytes()).hexdigest(),
                "source_id": "S999",
            }
            (ep / "inventory.json").write_text(json.dumps(inv_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            hashes_before = {
                rel: meta.get("sha256")
                for rel, meta in inv_doc["files"].items()
                if rel != "STUDY_MOCK_M01.md"
            }

            # Differing legacy worker field variant on T06 (duration_min instead of min).
            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            t06 = [t for t in tasks_doc["tasks"] if t["id"] == "T06"][0]
            t06["duration_min"] = t06.pop("min")
            (ep / "tasks.json").write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")

            # Old scratch scripts that migration must never execute.
            sentinel = root / "SCRATCH_EXECUTED"
            scratch = f"open({str(sentinel)!r}, 'w').write('executed')\n"
            (root / "scratch-run.py").write_text(scratch, encoding="utf-8")
            (ep / "scratch-run.py").write_text(scratch, encoding="utf-8")

            pre_profile = (ep / "student-profile.json").read_bytes()
            pre_tasks = (ep / "tasks.json").read_bytes()
            pre_checklist = md_path.read_bytes()

            migrate = run_py(SCRIPTS / "progress.py", "migrate", "--root", str(root), cwd=root)
            self.assertEqual(migrate.returncode, 0, migrate.stdout + migrate.stderr)
            report = json.loads(migrate.stdout)
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["validation_mode"], "v1.1.0")
            self.assertTrue(report["unverified_intervals"])
            self.assertTrue(report["schedule_rebuild_required"])
            self.assertEqual(set(report["checked_preserved"]), {"T01", "T03"})
            self.assertIn("STUDY_MOCK_M01.md", report["detached_generated"])

            self.assertFalse(sentinel.exists())
            self.assertEqual(timer_path.read_bytes(), timer_before)
            self.assertFalse((ep / ".exam-prep").exists())

            backup_rel = report["backup"]
            backup_dir = root / backup_rel
            self.assertTrue(backup_dir.is_dir(), backup_dir)
            self.assertEqual((backup_dir / "state" / "student-profile.json").read_bytes(), pre_profile)
            self.assertEqual((backup_dir / "state" / "tasks.json").read_bytes(), pre_tasks)
            self.assertEqual((backup_dir / "root" / "STUDY_CHECKLIST.md").read_bytes(), pre_checklist)

            profile_after = json.loads((ep / "student-profile.json").read_text(encoding="utf-8"))
            self.assertEqual(profile_after["schema_version"], "1.2.0")
            self.assertEqual(profile_after["validation_mode"], "v1.1.0")
            self.assertEqual(profile_after["aliases"], {"exam-2025-photo-q2": "ex2025-q2"})
            self.assertEqual(profile_after["strategy"], "A")
            self.assertEqual(profile_after["exposed_qids"], ["pre-seen-q"])
            self.assertEqual(profile_after["completed"], [])

            tasks_after = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            checked = {t["id"]: bool(t.get("checked")) for t in tasks_after["tasks"]}
            self.assertTrue(checked["T01"])
            self.assertTrue(checked["T03"])
            t06_after = [t for t in tasks_after["tasks"] if t["id"] == "T06"][0]
            self.assertEqual(t06_after["min"], 15)
            for task in tasks_after["tasks"]:
                self.assertNotIn("prereq_topics", task)
            sequential = {(e["task_id"], tuple(e["needs"])) for e in report["legacy_sequential_needs"]}
            self.assertIn(("T02", ("T01",)), sequential)
            self.assertIn(("T05", ("T04",)), sequential)

            inv_after = json.loads((ep / "inventory.json").read_text(encoding="utf-8"))
            self.assertNotIn("STUDY_MOCK_M01.md", inv_after["files"])
            for rel, sha in hashes_before.items():
                self.assertEqual(inv_after["files"][rel]["sha256"], sha, rel)
            self.assertTrue(mock_path.is_file())
            artifacts = json.loads((ep / "artifacts.json").read_text(encoding="utf-8"))
            registered = [a for a in artifacts["artifacts"].values() if a["locator"] == "STUDY_MOCK_M01.md"]
            self.assertEqual(len(registered), 1)
            self.assertEqual(registered[0]["status"], "active")

            state_after = json.loads((ep / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_after["schema_version"], "1.2.0")
            self.assertEqual(state_after["attempt_ids"], ["b01a1"])
            self.assertEqual(state_after["validation_mode"], "v1.1.0")

    def test_migration_failure_retains_prior_revision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "legacy subject"
            _assemble_frozen_v11(root)
            ep = root / ".exam-prep"
            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            tasks_doc["tasks"][0]["refs"][0]["file"] = "notes/missing-file.md"
            (ep / "tasks.json").write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            pre = {name: (ep / name).read_bytes() for name in ("student-profile.json", "tasks.json")}

            migrate = run_py(SCRIPTS / "progress.py", "migrate", "--root", str(root), cwd=root)
            self.assertNotEqual(migrate.returncode, 0)
            report = json.loads(migrate.stdout)
            self.assertFalse(report["ok"])
            self.assertTrue(report.get("retained_prior_revision"))
            for name, content in pre.items():
                self.assertEqual((ep / name).read_bytes(), content, name)
            self.assertFalse((ep / "progress.json").exists())

    def test_e13_legacy_verify_then_schedule_rebuild_requires_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "legacy subject"
            _assemble_frozen_v11(root)
            ep = root / ".exam-prep"

            migrate = run_py(SCRIPTS / "progress.py", "migrate", "--root", str(root), cwd=root)
            self.assertEqual(migrate.returncode, 0, migrate.stdout + migrate.stderr)

            # Unchanged legacy plan verifies in recorded v1.1.0 mode.
            verify = run_py(SCRIPTS / "checklist.py", "verify", "--root", str(root), cwd=root)
            self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
            vreport = json.loads(verify.stdout)
            self.assertTrue(vreport["ok"], vreport)
            self.assertEqual(vreport["validation_mode"], "v1.1.0")
            self.assertTrue(vreport["unverified_intervals"])

            # First schedule rebuild: add window coordinates (separating held Q2).
            (root / "exams" / "exam-2025-question-2.md").write_text(
                "# Synthetic Past Exam (2025) — Question 2\n\n"
                "Solve a parameterized 3x3 linear system using row reduction.\n",
                encoding="utf-8",
            )
            (root / "exams" / "exam-2025.md").write_text(
                "# Synthetic Past Exam (2025)\n\n"
                "## Question 1 (8 points) — Linear Independence and Basis\n\n"
                "Given three vectors in R^3, determine whether they form a basis.\n",
                encoding="utf-8",
            )
            profile = json.loads((ep / "student-profile.json").read_text(encoding="utf-8"))
            profile["availability"] = {
                "timezone": "UTC",
                "days": [
                    {"day_id": "D1", "timezone": "UTC", "windows": [{"window_id": "W1", "net_min": 60, "start": "09:00", "end": "10:00", "timezone": "UTC"}]},
                    {"day_id": "D2", "timezone": "UTC", "windows": [{"window_id": "W1", "net_min": 60, "start": "09:00", "end": "10:00", "timezone": "UTC"}]},
                ],
            }
            (ep / "student-profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")

            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            coords = {"T01": (0, 25), "T02": (25, 55), "T03": (0, 20), "T04": (20, 45), "T05": (45, 60)}
            stuck_text = "After 5 min, shrink to the smallest example and retry."
            for task in tasks_doc["tasks"]:
                if task["id"] in coords:
                    task["window"] = "W1"
                    task["start"], task["end"] = coords[task["id"]]
                if task["kind"] in {"learn", "practice", "retry"}:
                    task["stuck"] = stuck_text
                if task["id"] in {"T04", "T05"}:
                    task["refs"] = [{"file": "exams/exam-2025-question-2.md", "part": "Question 2", "qid": "ex2025-q2"}]
                if task["kind"] == "mock":
                    task.pop("stuck", None)
                    task["pacing"] = "Spend 20 min solving and 5 min checking."
            (ep / "tasks.json").write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            inv = run_py(SCRIPTS / "inventory.py", "--root", str(root), cwd=root)
            self.assertEqual(inv.returncode == 0, True, inv.stdout + inv.stderr)

            checklist_before = (root / "STUDY_CHECKLIST.md").read_bytes()
            no_index = run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertNotEqual(no_index.returncode, 0, no_index.stdout + no_index.stderr)
            self.assertEqual((root / "STUDY_CHECKLIST.md").read_bytes(), checklist_before)

            plan = (
                "# Linear Algebra Exam Plan\n\n"
                "## Scope and Strategy\n\n"
                "- Strategy A covering `vectors` and `matrices`.\n"
                "- One unseen mock question is reserved for Day 2.\n\n"
                "## Schedule Index\n\n"
                "- T01 | D1/W1 | 0–25 | 25 min\n"
                "- T02 | D1/W1 | 25–55 | 30 min\n"
                "- T03 | D2/W1 | 0–20 | 20 min\n"
                "- T04 | D2/W1 | 20–45 | 25 min\n"
                "- T05 | D2/W1 | 45–60 | 15 min\n"
                "- T06 | extra | 15 min\n"
                "- D1 | 55/60 min\n"
                "- D2 | 60/60 min\n"
                "- +15 min\n\n"
                "## Study Windows\n\n"
                "- D1/W1 | 09:00–10:00 | 60 min | UTC\n"
                "- D2/W1 | 09:00–10:00 | 60 min | UTC\n"
            )
            (root / "STUDY_PLAN.md").write_text(plan, encoding="utf-8")
            tasks_doc = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            tasks_doc["revision"] = 1
            (ep / "tasks.json").write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")

            built = run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            breport = json.loads(built.stdout)
            self.assertEqual(breport["mode"], "1.2.0")
            md_lines = (root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8").splitlines()
            self.assertEqual(md_lines[1], "Revision: 1")


class TestSyntheticExampleUpgradedAndFrozenFixture(unittest.TestCase):
    def test_example_is_v12_with_split_held_question_and_index(self) -> None:
        profile = json.loads((EXAMPLE / "sample-state" / "student-profile.json").read_text(encoding="utf-8"))
        self.assertEqual(profile["schema_version"], "1.2.0")
        self.assertIn("availability", profile)

        tasks_doc = json.loads((EXAMPLE / "sample-state" / "tasks.json").read_text(encoding="utf-8"))
        tasks = {t["id"]: t for t in tasks_doc["tasks"]}
        for tid in ("T01", "T02", "T03", "T04", "T05"):
            task = tasks[tid]
            self.assertEqual(task["window"], "W1")
            self.assertEqual(task["end"] - task["start"], task["min"])
        self.assertEqual(tasks["T02"]["refs"][0]["file"], "exams/exam-2025.md")
        self.assertEqual(tasks["T04"]["refs"][0]["file"], "exams/exam-2025-question-2.md")
        self.assertEqual(tasks["T05"]["refs"][0]["file"], "exams/exam-2025-question-2.md")
        self.assertIn("pacing", tasks["T04"])
        self.assertNotIn("stuck", tasks["T04"])
        for tid in ("T01", "T02", "T03", "T06"):
            self.assertIn("After 5 min", tasks[tid]["stuck"])

        q1_text = (EXAMPLE / "exams" / "exam-2025.md").read_text(encoding="utf-8")
        self.assertIn("Question 1", q1_text)
        self.assertNotIn("Question 2", q1_text)
        q2_text = (EXAMPLE / "exams" / "exam-2025-question-2.md").read_text(encoding="utf-8")
        self.assertIn("Question 2", q2_text)
        self.assertNotIn("Question 1", q2_text)

        plan = (EXAMPLE / "expected-outputs" / "STUDY_PLAN.md").read_text(encoding="utf-8")
        self.assertNotIn("exam-2025-question-2", plan)
        self.assertNotIn("](exams/exam-2025-question-2.md)", plan)
        for line in (
            "- T01 | D1/W1 | 0–25 | 25 min",
            "- T04 | D2/W1 | 20–45 | 25 min",
            "- T06 | extra | 15 min",
            "- D1 | 55/60 min",
            "- D2 | 60/60 min",
            "- +15 min",
            "- D1/W1 | 09:00–10:00 | 60 min | UTC",
        ):
            self.assertIn(line, plan.splitlines())

        checklist = (EXAMPLE / "expected-outputs" / "STUDY_CHECKLIST.md").read_text(encoding="utf-8")
        self.assertEqual(checklist.splitlines()[1], "Revision: 1")
        self.assertIn("Pacing —", checklist)
        self.assertIn("If stuck — After 5 min", checklist)

    def test_frozen_fixture_retains_clean_v11_shapes(self) -> None:
        profile = json.loads(
            (FROZEN_V11 / "sample-state" / "student-profile.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("schema_version", profile)
        self.assertNotIn("windows", profile)
        self.assertNotIn("availability", profile)
        self.assertIn("days", profile)

        tasks_doc = json.loads((FROZEN_V11 / "sample-state" / "tasks.json").read_text(encoding="utf-8"))
        for task in tasks_doc["tasks"]:
            self.assertNotIn("window", task)
            self.assertNotIn("start", task)
        self.assertEqual(tasks_doc["tasks"][1]["refs"][0]["file"], "exams/exam-2025.md")

        exam_text = (FROZEN_V11 / "exams" / "exam-2025.md").read_text(encoding="utf-8")
        self.assertIn("Question 1", exam_text)
        self.assertIn("Question 2", exam_text)

        checklist = (FROZEN_V11 / "expected-outputs" / "STUDY_CHECKLIST.md").read_text(encoding="utf-8")
        self.assertNotIn("Revision:", checklist.splitlines()[:3][1] if len(checklist.splitlines()) > 1 else "")


if __name__ == "__main__":
    unittest.main()
