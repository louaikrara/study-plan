"""Isolated end-to-end tests for install.sh and install.ps1."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_release  # noqa: E402


class TestBashInstaller(unittest.TestCase):
    def _assert_matches_manifest(self, install_dir: Path, source_root: Path = ROOT) -> None:
        expected_rel = set(build_release.load_local_files(source_root))
        actual_files = [
            p for p in install_dir.rglob("*") if p.is_file()
        ]
        actual_rel = {p.relative_to(install_dir).as_posix() for p in actual_files}
        self.assertEqual(
            actual_rel,
            expected_rel | {".study-plan-install.json"},
            f"Installed file list drifted from manifest. Missing={sorted(expected_rel - actual_rel)} Extra={sorted(actual_rel - expected_rel - {'.study-plan-install.json'})}",
        )
        for rel in sorted(expected_rel):
            self.assertEqual(
                (install_dir / rel).read_bytes(),
                (source_root / rel).read_bytes(),
                f"Installed file content mismatch: {rel}",
            )

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Bash installer tests run on POSIX")
    def test_install_update_backup_safety_and_uninstall(self) -> None:
        install_sh = ROOT / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "My Agent Skills" / "study-plan"
            backup_dir = base / "My Backups"

            # 1. Install from local repository into a path with spaces
            r1 = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            self._assert_matches_manifest(target)
            manifest = json.loads((target / ".study-plan-install.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["skill"], "study-plan")
            self.assertEqual(manifest["version"], (ROOT / "VERSION").read_text(encoding="utf-8").strip())

            # 2. Build portable release ZIP and update from it -> creates backup & matches manifest
            dist_dir = base / "dist"
            artifacts = build_release.build_release(dist_dir)
            marker = target / "user-note.txt"
            marker.write_text("preserve in backup", encoding="utf-8")

            r2 = subprocess.run(
                ["bash", str(install_sh), "--source", str(artifacts["zip"]), "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self._assert_matches_manifest(target)
            backups = list(backup_dir.iterdir())
            self.assertEqual(len(backups), 1)
            self.assertTrue((backups[0] / "user-note.txt").is_file())
            self.assertFalse(marker.exists())

            # 3. Safe uninstall -> creates uninstall backup and removes target
            r3 = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            self.assertFalse(target.exists())
            self.assertEqual(len(list(backup_dir.iterdir())), 2)

            # 4. Idempotent uninstall on missing target
            r4 = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(target)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
            self.assertIn("Nothing to uninstall", r4.stdout)

            # 5. Safety guard: refuse to overwrite or uninstall unrelated directory
            unrelated = base / "Unrelated Folder"
            unrelated.mkdir()
            (unrelated / "important.txt").write_text("do not delete", encoding="utf-8")

            r5 = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(unrelated), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertNotEqual(r5.returncode, 0)
            self.assertTrue((unrelated / "important.txt").is_file())

            r6 = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(unrelated)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertNotEqual(r6.returncode, 0)
            self.assertTrue((unrelated / "important.txt").is_file())

            # 6. --force replaces unrelated directory ONLY after backing it up
            r7 = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(unrelated), "--backup-dir", str(backup_dir), "--force"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r7.returncode, 0, r7.stdout + r7.stderr)
            self.assertTrue((unrelated / "SKILL.md").is_file())
            self.assertTrue(any((b / "important.txt").is_file() for b in backup_dir.iterdir()))

            # 7. Refuse unsafe root target
            r8 = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", "/"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertNotEqual(r8.returncode, 0)

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Bash installer tests run on POSIX")
    def test_syntax_check_rejects_broken_helper_without_clobbering_existing_install(self) -> None:
        install_sh = ROOT / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "skills" / "study-plan"
            backup_dir = base / "backups"

            # First install a valid copy
            r1 = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            good_updates_bytes = (target / "scripts" / "updates.py").read_bytes()

            # Build a broken source copy with a syntax error in a non-legacy helper (scripts/updates.py)
            bad_src = base / "bad-source"
            for rel in build_release.load_local_files():
                dst = bad_src / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
            (bad_src / "scripts" / "updates.py").write_text("def broken(:\n    pass\n", encoding="utf-8")

            r2 = subprocess.run(
                ["bash", str(install_sh), "--source", str(bad_src), "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertNotEqual(r2.returncode, 0, "Installer must reject syntax error in scripts/updates.py")
            self.assertEqual((target / "scripts" / "updates.py").read_bytes(), good_updates_bytes)


class TestPowerShellInstaller(unittest.TestCase):
    @staticmethod
    def _ps_exe() -> str | None:
        if os.name == "nt":
            return shutil.which("pwsh") or shutil.which("powershell")
        return shutil.which("pwsh")

    def test_powershell_install_update_safety_and_uninstall(self) -> None:
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")
        install_ps1 = ROOT / "install.ps1"

        def run_ps(*args: str) -> subprocess.CompletedProcess[str]:
            cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(install_ps1), *args]
            return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "My Agent Skills" / "study-plan"
            backup_dir = base / "My Backups"

            # 1. Fresh install from local repo into a path with spaces
            r1 = run_ps("-Source", str(ROOT), "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            expected_rel = set(build_release.load_local_files())
            actual_rel = {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
            self.assertEqual(actual_rel, expected_rel | {".study-plan-install.json"})
            for rel in sorted(expected_rel):
                self.assertEqual((target / rel).read_bytes(), (ROOT / rel).read_bytes())

            # 2. Update from portable release ZIP -> backs up previous install
            dist_dir = base / "dist"
            artifacts = build_release.build_release(dist_dir)
            marker = target / "user-note.txt"
            marker.write_text("preserve in backup", encoding="utf-8")

            r2 = run_ps("-Source", str(artifacts["zip"]), "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            backups = list(backup_dir.iterdir())
            self.assertEqual(len(backups), 1)
            self.assertTrue((backups[0] / "user-note.txt").is_file())

            # 3. Safe uninstall
            r3 = run_ps("-Uninstall", "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            self.assertFalse(target.exists())

            # 4. Safety guard against unrelated folder
            unrelated = base / "Unrelated Folder"
            unrelated.mkdir()
            (unrelated / "important.txt").write_text("keep safe", encoding="utf-8")
            r4 = run_ps("-Source", str(ROOT), "-Target", str(unrelated), "-BackupDir", str(backup_dir))
            self.assertNotEqual(r4.returncode, 0)
            self.assertTrue((unrelated / "important.txt").is_file())

            r5 = run_ps("-Uninstall", "-Target", str(unrelated))
            self.assertNotEqual(r5.returncode, 0)
            self.assertTrue((unrelated / "important.txt").is_file())

    def test_syntax_check_rejects_broken_helper_without_clobbering_existing_install(self) -> None:
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")
        install_ps1 = ROOT / "install.ps1"

        def run_ps(*args: str) -> subprocess.CompletedProcess[str]:
            cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(install_ps1), *args]
            return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "skills" / "study-plan"
            backup_dir = base / "backups"

            # First install a valid copy
            r1 = run_ps("-Source", str(ROOT), "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            good_updates_bytes = (target / "scripts" / "updates.py").read_bytes()

            # Build a broken source copy with a syntax error in a non-legacy helper (scripts/updates.py)
            bad_src = base / "bad-source"
            for rel in build_release.load_local_files():
                dst = bad_src / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
            (bad_src / "scripts" / "updates.py").write_text("def broken(:\n    pass\n", encoding="utf-8")

            r2 = run_ps("-Source", str(bad_src), "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertNotEqual(r2.returncode, 0, "Installer must reject syntax error in scripts/updates.py")
            self.assertEqual((target / "scripts" / "updates.py").read_bytes(), good_updates_bytes)


if __name__ == "__main__":
    unittest.main()
