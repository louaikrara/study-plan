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
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            self.assertTrue((target / "SKILL.md").is_file())
            self.assertTrue((target / "LICENSE").is_file())
            self.assertTrue((target / "NOTICE").is_file())
            self.assertTrue((target / "scripts" / "checklist.py").is_file())
            manifest = json.loads((target / ".study-plan-install.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["skill"], "study-plan")
            self.assertEqual(manifest["version"], (ROOT / "VERSION").read_text(encoding="utf-8").strip())

            # 2. Build portable release ZIP and update from it -> creates backup
            dist_dir = base / "dist"
            artifacts = build_release.build_release(dist_dir)
            marker = target / "user-note.txt"
            marker.write_text("preserve in backup", encoding="utf-8")

            r2 = subprocess.run(
                ["bash", str(install_sh), "--source", str(artifacts["zip"]), "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            backups = list(backup_dir.iterdir())
            self.assertEqual(len(backups), 1)
            self.assertTrue((backups[0] / "user-note.txt").is_file())
            self.assertFalse(marker.exists())

            # 3. Safe uninstall -> creates uninstall backup and removes target
            r3 = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            self.assertFalse(target.exists())
            self.assertEqual(len(list(backup_dir.iterdir())), 2)

            # 4. Idempotent uninstall on missing target
            r4 = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(target)],
                capture_output=True,
                text=True,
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
            )
            self.assertNotEqual(r5.returncode, 0)
            self.assertTrue((unrelated / "important.txt").is_file())

            r6 = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(unrelated)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r6.returncode, 0)
            self.assertTrue((unrelated / "important.txt").is_file())

            # 6. --force replaces unrelated directory ONLY after backing it up
            r7 = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(unrelated), "--backup-dir", str(backup_dir), "--force"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r7.returncode, 0, r7.stdout + r7.stderr)
            self.assertTrue((unrelated / "SKILL.md").is_file())
            self.assertTrue(any((b / "important.txt").is_file() for b in backup_dir.iterdir()))

            # 7. Refuse unsafe root target
            r8 = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", "/"],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r8.returncode, 0)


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
            self.assertTrue((target / "SKILL.md").is_file())
            self.assertTrue((target / "LICENSE").is_file())
            self.assertTrue((target / "NOTICE").is_file())
            self.assertTrue((target / ".study-plan-install.json").is_file())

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


if __name__ == "__main__":
    unittest.main()
