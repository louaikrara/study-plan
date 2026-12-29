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

    @staticmethod
    def _ps_env(xdg_root: Path, overrides: dict[str, str | None] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        if os.name != "nt":
            for key, sub in (
                ("XDG_CONFIG_HOME", "config"),
                ("XDG_CACHE_HOME", "cache"),
                ("XDG_DATA_HOME", "data"),
            ):
                path = xdg_root / sub
                path.mkdir(parents=True, exist_ok=True)
                env[key] = str(path)
        env.pop("NO_COLOR", None)
        env.pop("WT_SESSION", None)
        if overrides:
            for key, value in overrides.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
        return env

    def _run_ps(
        self,
        ps: str,
        xdg_root: Path,
        *args: str,
        env_overrides: dict[str, str | None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        install_ps1 = ROOT / "install.ps1"
        cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(install_ps1), *args]
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self._ps_env(xdg_root, env_overrides),
        )

    @staticmethod
    def _extract_percentages(text: str) -> list[int]:
        import re
        return [int(m) for m in re.findall(r"(?<!\d)(\d{1,3})%", text)]

    def _run_ps_in_pty(
        self,
        ps: str,
        xdg_root: Path,
        command: str,
        env_overrides: dict[str, str | None] | None = None,
    ) -> tuple[int, str]:
        import pty
        import select
        import termios

        master, slave = pty.openpty()
        attrs = termios.tcgetattr(slave)
        attrs[1] &= ~termios.ONLCR  # Keep raw \n vs \r distinct in captured output
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        proc = subprocess.Popen(
            [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            close_fds=True,
            env=self._ps_env(xdg_root, env_overrides),
        )
        os.close(slave)
        chunks: list[bytes] = []
        try:
            while True:
                ready, _, _ = select.select([master], [], [], 15.0)
                if not ready:
                    break
                try:
                    data = os.read(master, 4096)
                except OSError:
                    break
                if not data:
                    break
                chunks.append(data)
        finally:
            os.close(master)
        rc = proc.wait(timeout=15)
        return rc, b"".join(chunks).decode("utf-8", errors="replace")

    @staticmethod
    def _ps_quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def test_powershell_install_update_safety_and_uninstall(self) -> None:
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"
            target = base / "My Agent Skills" / "study-plan"
            backup_dir = base / "My Backups"

            # 1. Fresh install from local repo into a path with spaces
            r1 = self._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(target), "-BackupDir", str(backup_dir))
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

            r2 = self._run_ps(ps, xdg, "-Source", str(artifacts["zip"]), "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            backups = list(backup_dir.iterdir())
            self.assertEqual(len(backups), 1)
            self.assertTrue((backups[0] / "user-note.txt").is_file())

            # 3. Safe uninstall
            r3 = self._run_ps(ps, xdg, "-Uninstall", "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            self.assertFalse(target.exists())

            # 4. Safety guard against unrelated folder
            unrelated = base / "Unrelated Folder"
            unrelated.mkdir()
            (unrelated / "important.txt").write_text("keep safe", encoding="utf-8")
            r4 = self._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(unrelated), "-BackupDir", str(backup_dir))
            self.assertNotEqual(r4.returncode, 0)
            self.assertTrue((unrelated / "important.txt").is_file())

            r5 = self._run_ps(ps, xdg, "-Uninstall", "-Target", str(unrelated))
            self.assertNotEqual(r5.returncode, 0)
            self.assertTrue((unrelated / "important.txt").is_file())

    def test_syntax_check_rejects_broken_helper_without_clobbering_existing_install(self) -> None:
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"
            target = base / "skills" / "study-plan"
            backup_dir = base / "backups"

            # First install a valid copy
            r1 = self._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            good_updates_bytes = (target / "scripts" / "updates.py").read_bytes()

            # Build a broken source copy with a syntax error in a non-legacy helper (scripts/updates.py)
            bad_src = base / "bad-source"
            for rel in build_release.load_local_files():
                dst = bad_src / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
            (bad_src / "scripts" / "updates.py").write_text("def broken(:\n    pass\n", encoding="utf-8")

            r2 = self._run_ps(ps, xdg, "-Source", str(bad_src), "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertNotEqual(r2.returncode, 0, "Installer must reject syntax error in scripts/updates.py")
            self.assertEqual((target / "scripts" / "updates.py").read_bytes(), good_updates_bytes)

    def test_piped_progress_header_completion_backup_and_uninstall(self) -> None:
        import re
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        expected_version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        done_line = "Done! Open your subject folder in your agent and run: $study-plan"

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"
            target = base / "skills" / "study-plan"
            backup_dir = base / "backups"

            # Fresh local install (piped -> zero raw \r, header + monotonic checkpoints + clean Done!)
            r1 = self._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            self.assertIsNone(re.search(r"\r(?!\n)", r1.stdout), f"Unexpected raw CR in piped stdout: {r1.stdout!r}")
            self.assertNotIn("\u2588", r1.stdout)
            self.assertNotIn("\u2591", r1.stdout)
            lines1 = [ln for ln in r1.stdout.splitlines() if ln.strip()]
            self.assertEqual(lines1[0], "study-plan installer (local)")
            pcts1 = self._extract_percentages(r1.stdout)
            self.assertEqual(pcts1, [0, 20, 60, 80, 90, 100], f"Unexpected milestones: {r1.stdout!r}")
            self.assertTrue(any("100%" in ln and f"v{expected_version}" in ln for ln in lines1), f"Missing version at 100%: {r1.stdout!r}")
            self.assertEqual(lines1[-1], done_line)
            self.assertNotIn("Backup saved to:", r1.stdout)
            self.assertNotIn("Installed study-plan", r1.stdout)
            self.assertNotIn("Verified ", r1.stdout)

            # Update install with backup -> appends exactly one backup-path line after Done!
            r2 = self._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            lines2 = [ln for ln in r2.stdout.splitlines() if ln.strip()]
            self.assertEqual(lines2[-2], done_line, f"Expected Done! line before backup line: {r2.stdout!r}")
            self.assertTrue(lines2[-1].startswith("Backup saved to: "), f"Expected concise backup line: {r2.stdout!r}")
            self.assertEqual(sum("Backup saved to:" in ln for ln in lines2), 1)
            backup_path = Path(lines2[-1].removeprefix("Backup saved to: ").strip())
            self.assertTrue(backup_path.is_dir())

            # Update with -NoBackup -> omits backup line
            r3 = self._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(target), "-BackupDir", str(backup_dir), "-NoBackup")
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            lines3 = [ln for ln in r3.stdout.splitlines() if ln.strip()]
            self.assertEqual(lines3[-1], done_line)
            self.assertNotIn("Backup saved to:", r3.stdout)

            # -Uninstall stays concise with no progress bar
            r4 = self._run_ps(ps, xdg, "-Uninstall", "-Target", str(target), "-BackupDir", str(backup_dir))
            self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
            self.assertNotIn("study-plan installer", r4.stdout)
            self.assertEqual(self._extract_percentages(r4.stdout), [])
            self.assertIn("Uninstalled study-plan from:", r4.stdout)

    @unittest.skipIf(os.name == "nt", "PTY console emulation tests run on POSIX")
    def test_interactive_pty_unicode_ascii_wt_session_and_no_color(self) -> None:
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        install_ps1 = ROOT / "install.ps1"
        done_line = "Done! Open your subject folder in your agent and run: $study-plan"

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"
            backup_dir = base / "backups"

            # 1. Interactive UTF-8 PTY -> Unicode blocks + in-place \r updates
            t_utf8 = base / "utf8" / "study-plan"
            cmd_utf8 = (
                f"& {self._ps_quote(str(install_ps1))} "
                f"-Source {self._ps_quote(str(ROOT))} "
                f"-Target {self._ps_quote(str(t_utf8))} "
                f"-BackupDir {self._ps_quote(str(backup_dir))}"
            )
            rc1, out1 = self._run_ps_in_pty(ps, xdg, cmd_utf8)
            self.assertEqual(rc1, 0, out1)
            self.assertIn("study-plan installer (local)", out1)
            self.assertIn("\u2588", out1)
            self.assertIn("\u2591", out1)
            self.assertIn("\r", out1)
            self.assertEqual(self._extract_percentages(out1), [0, 20, 60, 80, 90, 100])
            self.assertIn(done_line, out1)

            # 2. Legacy non-UTF-8 interactive console without WT_SESSION -> ASCII [####------] style + \r
            t_ascii = base / "ascii" / "study-plan"
            cmd_ascii = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::ASCII; "
                f"& {self._ps_quote(str(install_ps1))} "
                f"-Source {self._ps_quote(str(ROOT))} "
                f"-Target {self._ps_quote(str(t_ascii))} "
                f"-BackupDir {self._ps_quote(str(backup_dir))}"
            )
            rc2, out2 = self._run_ps_in_pty(ps, xdg, cmd_ascii)
            self.assertEqual(rc2, 0, out2)
            self.assertNotIn("\u2588", out2)
            self.assertNotIn("\u2591", out2)
            self.assertIn("[##--------]", out2)
            self.assertIn("[##########]", out2)
            self.assertIn("\r", out2)
            self.assertIn(done_line, out2)

            # 3. Non-UTF-8 interactive console WITH WT_SESSION -> Unicode blocks enabled
            t_wt = base / "wt" / "study-plan"
            cmd_wt = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::ASCII; "
                f"& {self._ps_quote(str(install_ps1))} "
                f"-Source {self._ps_quote(str(ROOT))} "
                f"-Target {self._ps_quote(str(t_wt))} "
                f"-BackupDir {self._ps_quote(str(backup_dir))}"
            )
            rc3, out3 = self._run_ps_in_pty(ps, xdg, cmd_wt, env_overrides={"WT_SESSION": "test-session"})
            self.assertEqual(rc3, 0, out3)
            self.assertIn("\u2588", out3)
            self.assertIn("\u2591", out3)
            self.assertIn("\r", out3)

            # 4. Interactive PTY with NO_COLOR=1 -> plain milestone lines with zero \r
            t_nocolor = base / "nocolor" / "study-plan"
            cmd_nocolor = (
                f"& {self._ps_quote(str(install_ps1))} "
                f"-Source {self._ps_quote(str(ROOT))} "
                f"-Target {self._ps_quote(str(t_nocolor))} "
                f"-BackupDir {self._ps_quote(str(backup_dir))}"
            )
            rc4, out4 = self._run_ps_in_pty(ps, xdg, cmd_nocolor, env_overrides={"NO_COLOR": "1"})
            self.assertEqual(rc4, 0, out4)
            self.assertNotIn("\u2588", out4)
            self.assertNotIn("\u2591", out4)
            self.assertNotIn("\r", out4)
            self.assertEqual(self._extract_percentages(out4), [0, 20, 60, 80, 90, 100])
            self.assertIn(done_line, out4)

            # 5. Interactive PTY with empty NO_COLOR="" is treated as unset -> Unicode enabled
            t_empty_nc = base / "empty-nocolor" / "study-plan"
            cmd_empty_nc = (
                f"& {self._ps_quote(str(install_ps1))} "
                f"-Source {self._ps_quote(str(ROOT))} "
                f"-Target {self._ps_quote(str(t_empty_nc))} "
                f"-BackupDir {self._ps_quote(str(backup_dir))}"
            )
            rc5, out5 = self._run_ps_in_pty(ps, xdg, cmd_empty_nc, env_overrides={"NO_COLOR": ""})
            self.assertEqual(rc5, 0, out5)
            self.assertIn("\u2588", out5)
            self.assertIn("\r", out5)

    @unittest.skipIf(os.name == "nt", "PTY console emulation tests run on POSIX")
    def test_interactive_pty_terminates_progress_before_error(self) -> None:
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        install_ps1 = ROOT / "install.ps1"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"
            target = base / "skills" / "study-plan"
            missing = base / "does-not-exist"
            cmd = (
                f"& {self._ps_quote(str(install_ps1))} "
                f"-Source {self._ps_quote(str(missing))} "
                f"-Target {self._ps_quote(str(target))}"
            )
            rc, out = self._run_ps_in_pty(ps, xdg, cmd)
            self.assertNotEqual(rc, 0, out)
            import re
            clean_out = re.sub(r"\x1b\[[0-9;]*m", "", out)
            self.assertIn(
                "Locating source...\n",
                clean_out,
                f"Active progress line was not terminated with newline before error: {out!r}",
            )
            self.assertIn("Source path does not exist", clean_out)

    def test_overlay_suppression_and_remote_and_fallback_checkpoints(self) -> None:
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        install_ps1 = ROOT / "install.ps1"
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        ref = f"v{version}"

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"
            dist_dir = base / "dist"
            artifacts = build_release.build_release(dist_dir)
            zip_path = artifacts["zip"]
            sums_path = artifacts["checksums"]
            pref_log = base / "progress-pref.log"
            backup_dir = base / "backups"

            # 1. Verified remote release ZIP: checks $ProgressPreference = 'SilentlyContinue',
            #    header (<ref>), all 6 checkpoints [0, 20, 40, 60, 80, 90, 100], and preference restored.
            target_remote = base / "remote" / "study-plan"
            script_remote = (
                "$ErrorActionPreference = 'Stop'\n"
                "$ProgressPreference = 'Continue'\n"
                "function Invoke-WebRequest {\n"
                "    param($Uri, $OutFile, [switch]$UseBasicParsing, $ErrorAction)\n"
                f"    Add-Content -LiteralPath {self._ps_quote(str(pref_log))} -Value $ProgressPreference\n"
                "    if ($Uri -like '*SHA256SUMS.txt') {\n"
                f"        Copy-Item -LiteralPath {self._ps_quote(str(sums_path))} -Destination $OutFile -Force\n"
                "    } else {\n"
                f"        Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force\n"
                "    }\n"
                "}\n"
                f"& {self._ps_quote(str(install_ps1))} -Ref {self._ps_quote(ref)} "
                f"-Target {self._ps_quote(str(target_remote))} -BackupDir {self._ps_quote(str(backup_dir))}\n"
                "Write-Output \"AFTER_PREF=$ProgressPreference\"\n"
            )
            r1 = subprocess.run(
                [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script_remote],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._ps_env(xdg),
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            prefs = [ln.strip() for ln in pref_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertTrue(prefs, "Expected Invoke-WebRequest to be called")
            self.assertTrue(all(p == "SilentlyContinue" for p in prefs), f"Expected SilentlyContinue, got {prefs}")
            self.assertIn("AFTER_PREF=Continue", r1.stdout)
            lines1 = [ln for ln in r1.stdout.splitlines() if ln.strip()]
            self.assertEqual(lines1[0], f"study-plan installer ({ref})")
            self.assertEqual(self._extract_percentages(r1.stdout), [0, 20, 40, 60, 80, 90, 100])
            self.assertIn("Verifying SHA-256", r1.stdout)

            # 2. Release ZIP missing -> warning on stderr + fallback to source archive, strictly monotonic
            target_fb = base / "fallback" / "study-plan"
            script_fb = (
                "$ErrorActionPreference = 'Stop'\n"
                "$ProgressPreference = 'Continue'\n"
                "function Invoke-WebRequest {\n"
                "    param($Uri, $OutFile, [switch]$UseBasicParsing, $ErrorAction)\n"
                "    if ($Uri -like '*releases/download/*') {\n"
                "        throw '404 Not Found'\n"
                "    }\n"
                f"    Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force\n"
                "}\n"
                f"& {self._ps_quote(str(install_ps1))} -Ref {self._ps_quote(ref)} "
                f"-Target {self._ps_quote(str(target_fb))} -BackupDir {self._ps_quote(str(backup_dir))}\n"
            )
            r2 = subprocess.run(
                [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script_fb],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._ps_env(xdg),
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertIn("Release ZIP not available", r2.stderr)
            self.assertEqual(self._extract_percentages(r2.stdout), [0, 20, 60, 80, 90, 100])
            self.assertNotIn("Verifying SHA-256", r2.stdout)

            # 3. Checksum mismatch terminates cleanly with non-zero exit and error on stderr
            bad_sums = base / "BAD_SHA256SUMS.txt"
            bad_sums.write_text(("0" * 64) + f"  study-plan-{ref}.zip\n", encoding="utf-8")
            target_bad = base / "badsum" / "study-plan"
            script_bad = (
                "$ErrorActionPreference = 'Stop'\n"
                "function Invoke-WebRequest {\n"
                "    param($Uri, $OutFile, [switch]$UseBasicParsing, $ErrorAction)\n"
                "    if ($Uri -like '*SHA256SUMS.txt') {\n"
                f"        Copy-Item -LiteralPath {self._ps_quote(str(bad_sums))} -Destination $OutFile -Force\n"
                "    } else {\n"
                f"        Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force\n"
                "    }\n"
                "}\n"
                f"& {self._ps_quote(str(install_ps1))} -Ref {self._ps_quote(ref)} "
                f"-Target {self._ps_quote(str(target_bad))} -BackupDir {self._ps_quote(str(backup_dir))}\n"
            )
            r3 = subprocess.run(
                [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script_bad],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._ps_env(xdg),
            )
            self.assertNotEqual(r3.returncode, 0)
            self.assertIn("SHA-256 mismatch", r3.stderr)
            self.assertEqual(self._extract_percentages(r3.stdout), [0, 20, 40])
            self.assertFalse(target_bad.exists())


if __name__ == "__main__":
    unittest.main()
