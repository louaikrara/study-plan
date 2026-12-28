"""Cross-platform unit tests for scripts/inventory.py, scripts/timer.py, and scripts/checklist.py."""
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


def run_py(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class TestInventory(unittest.TestCase):
    def test_inventory_utf8_posix_paths_duplicates_and_deltas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "subject with spaces"
            (work / "notes").mkdir(parents=True)
            (work / ".hidden_dir").mkdir()
            (work / ".hidden_dir" / "secret.txt").write_text("ignore", encoding="utf-8")
            (work / ".dotfile").write_text("ignore", encoding="utf-8")
            (work / "STUDY_PLAN.md").write_text("# generated", encoding="utf-8")

            f1 = work / "notes" / "ch 1 (intro).md"
            f2 = work / "notes" / "TD 2 — algèbre.txt"
            f3 = work / "notes" / "copy of ch 1.md"
            img = work / "notes" / "diagram.png"

            f1.write_text("Linear independence notes\n", encoding="utf-8")
            f2.write_text("Résumé d'algèbre linéaire\n", encoding="utf-8")
            f3.write_text("Linear independence notes\n", encoding="utf-8")
            img.write_bytes(b"\x89PNG\r\n\x1a\n")

            res = run_py(SCRIPTS / "inventory.py", cwd=work)
            self.assertEqual(res.returncode, 0, res.stderr)

            inv = json.loads((work / ".exam-prep" / "inventory.json").read_text(encoding="utf-8"))
            files = inv["files"]
            expected_keys = {
                "notes/TD 2 — algèbre.txt",
                "notes/ch 1 (intro).md",
                "notes/copy of ch 1.md",
                "notes/diagram.png",
            }
            self.assertEqual(set(files.keys()), expected_keys)
            # Ensure POSIX forward slashes even on Windows
            for k in files:
                self.assertNotIn("\\", k)
            self.assertEqual(files["notes/diagram.png"]["pages"], 1)
            self.assertEqual(files["notes/copy of ch 1.md"]["duplicate_of"], "notes/ch 1 (intro).md")

            # Second scan without changes
            res2 = run_py(SCRIPTS / "inventory.py", cwd=work)
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertIn("No changes since last scan", res2.stdout)

            # Modify one file and remove another -> verify delta & backup
            f2.write_text("Updated content\n", encoding="utf-8")
            f3.unlink()
            res3 = run_py(SCRIPTS / "inventory.py", cwd=work)
            self.assertEqual(res3.returncode, 0, res3.stderr)
            inv3 = json.loads((work / ".exam-prep" / "inventory.json").read_text(encoding="utf-8"))
            self.assertEqual(inv3["delta"]["changed"], ["notes/TD 2 — algèbre.txt"])
            self.assertEqual(inv3["delta"]["removed"], ["notes/copy of ch 1.md"])
            self.assertTrue((work / ".exam-prep" / "inventory.previous.json").is_file())


class TestTimer(unittest.TestCase):
    def test_timer_lifecycle_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            arm = run_py(
                SCRIPTS / "timer.py",
                "arm", "b01a1",
                "--model", "provider/model@high",
                "--speed", "standard",
                "--effort", "high",
                "--units", "6",
                "--largest", "3",
                cwd=work,
            )
            self.assertEqual(arm.returncode, 0, arm.stderr)
            data = json.loads(arm.stdout)
            self.assertEqual(data["action"], "continue")
            self.assertGreater(data["hard_seconds"], data["idle_seconds"])

            # Duplicate attempt rejected
            dup = run_py(
                SCRIPTS / "timer.py",
                "arm", "b01a1",
                "--model", "provider/model@high",
                "--units", "6",
                "--largest", "3",
                cwd=work,
            )
            self.assertNotEqual(dup.returncode, 0)

            # Progress must strictly increase
            prog = run_py(SCRIPTS / "timer.py", "progress", "b01a1", "--completed", "1", cwd=work)
            self.assertEqual(prog.returncode, 0, prog.stderr)
            bad_prog = run_py(SCRIPTS / "timer.py", "progress", "b01a1", "--completed", "1", cwd=work)
            self.assertNotEqual(bad_prog.returncode, 0)

            # Check and close
            chk = run_py(SCRIPTS / "timer.py", "check", "b01a1", cwd=work)
            self.assertEqual(chk.returncode, 0, chk.stderr)
            done = run_py(SCRIPTS / "timer.py", "done", "b01a1", cwd=work)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)["action"], "done")

            # Cannot close twice
            again = run_py(SCRIPTS / "timer.py", "stop", "b01a1", cwd=work)
            self.assertNotEqual(again.returncode, 0)

            # Second attempt uses history without crashing
            arm2 = run_py(
                SCRIPTS / "timer.py",
                "arm", "b01a2",
                "--model", "provider/model@high",
                "--speed", "standard",
                "--effort", "high",
                "--units", "6",
                "--largest", "3",
                cwd=work,
            )
            self.assertEqual(arm2.returncode, 0, arm2.stderr)


class TestChecklist(unittest.TestCase):
    def _prepare_example(self, dest: Path) -> Path:
        work = dest / "linear algebra prep"
        shutil.copytree(EXAMPLE, work)
        ep = work / ".exam-prep"
        ep.mkdir()
        shutil.copy2(work / "sample-state" / "student-profile.json", ep / "student-profile.json")
        shutil.copy2(work / "sample-state" / "tasks.json", ep / "tasks.json")
        shutil.copy2(work / "expected-outputs" / "STUDY_PLAN.md", work / "STUDY_PLAN.md")
        inv = run_py(SCRIPTS / "inventory.py", cwd=work)
        self.assertEqual(inv.returncode, 0, inv.stderr)
        return work

    def test_synthetic_example_build_verify_and_progress_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = self._prepare_example(Path(tmp))

            build = run_py(SCRIPTS / "checklist.py", "build", cwd=work)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            report = json.loads(build.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["count"], 6)
            self.assertEqual(report["minutes"], 115)
            self.assertEqual(report["optional"], 15)

            verify = run_py(SCRIPTS / "checklist.py", "verify", cwd=work)
            self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

            # Outputs must match committed expected-outputs byte-for-byte
            self.assertEqual(
                (work / "STUDY_CHECKLIST.md").read_text(encoding="utf-8"),
                (EXAMPLE / "expected-outputs" / "STUDY_CHECKLIST.md").read_text(encoding="utf-8"),
            )
            self.assertEqual(
                (work / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8"),
                (EXAMPLE / "expected-outputs" / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8"),
            )

            # Simulate student checking T01 on Windows with CRLF line endings
            mobile_path = work / "STUDY_CHECKLIST_MOBILE.txt"
            mobile_checked = mobile_path.read_text(encoding="utf-8").replace("[ ] T01 ", "[X] T01 ", 1)
            with mobile_path.open("w", encoding="utf-8", newline="\r\n") as f:
                f.write(mobile_checked)

            prog = run_py(SCRIPTS / "checklist.py", "progress", cwd=work)
            self.assertEqual(prog.returncode, 0, prog.stderr)
            self.assertEqual(json.loads(prog.stdout), ["T01"])

            # Rebuilding without importing T01 must fail to prevent data loss
            fail_build = run_py(SCRIPTS / "checklist.py", "build", cwd=work)
            self.assertNotEqual(fail_build.returncode, 0)
            self.assertIn("import progress first", fail_build.stdout)

            # Mark T01 checked in tasks.json and rebuild -> succeeds + creates backup
            tasks_path = work / ".exam-prep" / "tasks.json"
            tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
            tasks["tasks"][0]["checked"] = True
            tasks_path.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")

            ok_build = run_py(SCRIPTS / "checklist.py", "build", cwd=work)
            self.assertEqual(ok_build.returncode, 0, ok_build.stdout + ok_build.stderr)
            history_dirs = list((work / ".exam-prep" / "history").iterdir())
            self.assertEqual(len(history_dirs), 1)
            self.assertTrue((history_dirs[0] / "STUDY_CHECKLIST.md").is_file())

    def test_held_question_alias_leak_and_backslash_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = self._prepare_example(Path(tmp))

            # Leak held question through its alias inside a practice task
            tasks_path = work / ".exam-prep" / "tasks.json"
            tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
            tasks["tasks"][1]["refs"][0]["qid"] = "exam-2025-photo-q2"
            tasks_path.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")

            res = run_py(SCRIPTS / "checklist.py", "build", cwd=work)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("exposes held question ex2025-q2", res.stdout)

            # Restore tasks.json, inject unencoded link into STUDY_PLAN.md -> must fail
            shutil.copy2(work / "sample-state" / "tasks.json", tasks_path)
            plan_path = work / "STUDY_PLAN.md"
            bad_plan = plan_path.read_text(encoding="utf-8").replace(
                "notes/ch%201%20%28vectors%29.md",
                "notes/ch 1 (vectors).md",
            )
            plan_path.write_text(bad_plan, encoding="utf-8")

            res2 = run_py(SCRIPTS / "checklist.py", "build", cwd=work)
            self.assertNotEqual(res2.returncode, 0)
            self.assertIn("invalid local link", res2.stdout)

            # Inject Windows backslash path into STUDY_PLAN.md -> must fail
            bad_win = (EXAMPLE / "expected-outputs" / "STUDY_PLAN.md").read_text(encoding="utf-8").replace(
                "exams/exam-2025.md",
                r"exams\exam-2025.md",
            )
            plan_path.write_text(bad_win, encoding="utf-8")
            res3 = run_py(SCRIPTS / "checklist.py", "build", cwd=work)
            self.assertNotEqual(res3.returncode, 0)


if __name__ == "__main__":
    unittest.main()
