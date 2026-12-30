"""Isolated end-to-end tests for install.sh and install.ps1."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_release  # noqa: E402


def _unwrap_ps_stderr(text: str) -> str:
    clean = re.sub(r"\x1b\[[0-9;]*m", "", text)
    return re.sub(r"\r?\n[ \t]*\|[ \t]*", " ", clean)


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
            self.assertIn("Error:", r2.stderr)
            self.assertIn("scripts/updates.py", r2.stderr)
            self.assertIn("line 1", r2.stderr)
            self.assertIn("Syntax error", r2.stderr)
            self.assertNotIn("Traceback", r2.stderr)
            self.assertEqual((target / "scripts" / "updates.py").read_bytes(), good_updates_bytes)

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Bash installer tests run on POSIX")
    def test_pipe_progress_header_completion_backup_and_uninstall(self) -> None:
        install_sh = ROOT / "install.sh"
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "skills" / "study-plan"
            backup_dir = base / "backups"

            # 1. Fresh local directory install over non-TTY pipe
            r1 = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            self.assertNotIn("\r", r1.stdout)
            self.assertNotIn("█", r1.stdout)
            self.assertNotIn("░", r1.stdout)
            self.assertNotIn("[#", r1.stdout)
            self.assertNotIn("[-", r1.stdout)

            lines = r1.stdout.splitlines()
            self.assertGreaterEqual(len(lines), 2, r1.stdout)
            self.assertEqual(lines[0], "study-plan installer (local)")
            self.assertEqual(lines[1], "0%  Starting...")

            pcts = [int(m) for m in re.findall(r"^(\d{1,3})%\s{2}", r1.stdout, re.MULTILINE)]
            self.assertEqual(pcts, [0, 20, 60, 80, 90, 100], r1.stdout)
            done_bar_line = next(line for line in lines if "100%" in line)
            self.assertIn(f"v{version}", done_bar_line)
            self.assertEqual(
                lines[-1],
                "Done! Open your subject folder in your agent and run: $study-plan",
            )
            self.assertNotIn("Backup saved", r1.stdout)

            # 2. Update from portable release ZIP -> appends one concise backup line
            artifacts = build_release.build_release(base / "dist")
            r2 = subprocess.run(
                ["bash", str(install_sh), "--source", str(artifacts["zip"]), "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertNotIn("\r", r2.stdout)
            update_lines = r2.stdout.splitlines()
            self.assertEqual(
                update_lines[-2],
                "Done! Open your subject folder in your agent and run: $study-plan",
                r2.stdout,
            )
            backups = list(backup_dir.iterdir())
            self.assertEqual(len(backups), 1)
            self.assertIn(str(backups[0]), update_lines[-1])
            self.assertTrue(update_lines[-1].startswith("Backup saved to:"), update_lines[-1])

            # 3. Uninstall stays concise with no progress bar
            r3 = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            self.assertIsNone(re.search(r"^(?:\[[#\-█░]+\]\s+)?\d+%\s{2}", r3.stdout, re.MULTILINE), r3.stdout)
            self.assertNotIn("study-plan installer", r3.stdout)

    @staticmethod
    def _utf8_tty_env(extra: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env.pop("NO_COLOR", None)
        env["LC_ALL"] = "C.UTF-8"
        env["LANG"] = "C.UTF-8"
        env["TERM"] = "xterm-256color"
        if extra:
            env.update(extra)
        return env

    @staticmethod
    def _run_in_pty(cmd: list[str], env: dict[str, str]) -> tuple[int, str]:
        import errno
        import pty
        import select
        import termios
        import time

        master, slave = pty.openpty()
        slave_open = True
        proc: subprocess.Popen[bytes] | None = None
        chunks: list[bytes] = []
        try:
            attrs = termios.tcgetattr(slave)
            attrs[1] &= ~termios.OPOST
            termios.tcsetattr(slave, termios.TCSANOW, attrs)
            proc = subprocess.Popen(
                cmd,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=env,
                close_fds=True,
            )
            os.close(slave)
            slave_open = False

            deadline = time.monotonic() + 30.0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    raise TimeoutError(f"PTY command timed out: {cmd}")
                ready, _, _ = select.select([master], [], [], min(remaining, 5.0))
                if not ready:
                    if proc.poll() is not None:
                        break
                    continue
                try:
                    data = os.read(master, 4096)
                except OSError as exc:
                    if exc.errno == errno.EIO:
                        break
                    raise
                if not data:
                    break
                chunks.append(data)
            rc = proc.wait(timeout=10)
        finally:
            if slave_open:
                os.close(slave)
            os.close(master)
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        return rc, b"".join(chunks).decode("utf-8", errors="replace")

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Bash installer tests run on POSIX")
    def test_tty_utf8_ascii_and_no_color_fallbacks(self) -> None:
        install_sh = ROOT / "install.sh"
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Interactive UTF-8 TTY -> Unicode 20-char blocks + unpadded % + in-place \r updates
            utf8_env = self._utf8_tty_env()
            rc, out = self._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "utf8" / "study-plan")],
                utf8_env,
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("study-plan installer (local)", out)
            self.assertIn("█", out)
            self.assertIn("░", out)
            self.assertIn("\r", out)
            pcts = [int(m) for m in re.findall(r"\[[█░]{20}\]\s(\d{1,3})%\s{2}", out)]
            self.assertEqual(pcts, [0, 20, 60, 80, 90, 100], repr(out))
            self.assertIn(f"v{version}", out)
            self.assertTrue(
                out.endswith("Done! Open your subject folder in your agent and run: $study-plan\n"),
                repr(out),
            )

            # 2. Interactive non-UTF-8 TTY -> ASCII 10-char [#-] + unpadded % + in-place \r updates
            ascii_env = self._utf8_tty_env({"LC_ALL": "C", "LC_CTYPE": "C", "LANG": "C", "TERM": "xterm"})
            rc, out = self._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "ascii" / "study-plan")],
                ascii_env,
            )
            self.assertEqual(rc, 0, out)
            self.assertNotIn("█", out)
            self.assertNotIn("░", out)
            self.assertIn("[##--------] 20%  ", out)
            self.assertIn("[##########] 100%  ", out)
            self.assertIn("\r", out)
            pcts = [int(m) for m in re.findall(r"\[[#\-]{10}\]\s(\d{1,3})%\s{2}", out)]
            self.assertEqual(pcts, [0, 20, 60, 80, 90, 100], repr(out))

            # 3. NO_COLOR=1 on UTF-8 TTY -> bare milestone lines, zero \r, no bar prefix
            nocolor_env = self._utf8_tty_env({"NO_COLOR": "1"})
            rc, out = self._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "nocolor" / "study-plan")],
                nocolor_env,
            )
            self.assertEqual(rc, 0, out)
            self.assertNotIn("\r", out)
            self.assertNotIn("█", out)
            self.assertNotIn("░", out)
            self.assertNotIn("[#", out)
            self.assertNotIn("[-", out)
            pcts = [int(m) for m in re.findall(r"^(\d{1,3})%\s{2}", out, re.MULTILINE)]
            self.assertEqual(pcts, [0, 20, 60, 80, 90, 100], repr(out))

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Bash installer tests run on POSIX")
    def test_tty_warnings_and_errors_terminate_progress_line_before_stderr(self) -> None:
        install_sh = ROOT / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            env = self._utf8_tty_env()

            # 1. Warning mid-install (no python3/python on PATH)
            no_py_bin = base / "no-py-bin"
            no_py_bin.mkdir()
            for tool in ("bash", "dirname", "basename", "date", "mktemp", "mkdir", "cp", "mv", "rm", "tr", "cat", "grep"):
                tool_path = shutil.which(tool)
                if tool_path:
                    (no_py_bin / tool).symlink_to(tool_path)
            warn_env = self._utf8_tty_env({"PATH": str(no_py_bin)})
            rc, out = self._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "warn-target" / "study-plan")],
                warn_env,
            )
            self.assertEqual(rc, 0, repr(out))
            self.assertIn("\nWarning:", out, repr(out))
            warn_idx = out.index("Warning:")
            self.assertEqual(out[warn_idx - 1], "\n", repr(out[max(0, warn_idx - 40):warn_idx + 20]))

            # 2. Fatal error mid-install via die() (unrecognized target without --force)
            unrelated = base / "unrelated"
            unrelated.mkdir()
            (unrelated / "keep.txt").write_text("safe", encoding="utf-8")
            rc, out = self._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(unrelated)],
                env,
            )
            self.assertNotEqual(rc, 0, repr(out))
            self.assertIn("\nError:", out, repr(out))
            err_idx = out.index("Error:")
            self.assertEqual(out[err_idx - 1], "\n", repr(out[max(0, err_idx - 40):err_idx + 20]))

            # 3. Fatal error mid-install from child Python syntax check
            bad_src = base / "bad-source"
            for rel in build_release.load_local_files():
                dst = bad_src / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
            (bad_src / "scripts" / "updates.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
            rc, out = self._run_in_pty(
                ["bash", str(install_sh), "--source", str(bad_src), "--target", str(base / "bad-target" / "study-plan")],
                env,
            )
            self.assertNotEqual(rc, 0, repr(out))
            self.assertIn("\nError:", out, repr(out))
            self.assertIn("scripts/updates.py", out, repr(out))
            self.assertIn("Syntax error", out, repr(out))
            self.assertNotIn("Traceback", out, repr(out))
            err_idx = out.index("Error:")
            self.assertEqual(out[err_idx - 1], "\n", repr(out[max(0, err_idx - 40):err_idx + 20]))

            # 4. Failed replacement after backup still reports where the backup was saved
            target = base / "fail-replace" / "study-plan"
            backup_dir = base / "fail-replace-backups"
            r_init = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(target), "--backup-dir", str(backup_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r_init.returncode, 0, r_init.stdout + r_init.stderr)

            fail_bin = base / "fail-mv-bin"
            fail_bin.mkdir()
            mv_stub = fail_bin / "mv"
            mv_stub.write_text("#!/usr/bin/env bash\necho 'mv failed' >&2\nexit 1\n", encoding="utf-8")
            mv_stub.chmod(mv_stub.stat().st_mode | stat.S_IXUSR)
            fail_env = self._utf8_tty_env({"PATH": f"{fail_bin}:{os.environ.get('PATH', '')}"})
            rc, out = self._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(target), "--backup-dir", str(backup_dir)],
                fail_env,
            )
            self.assertNotEqual(rc, 0, repr(out))
            self.assertIn("\nmv failed", out, repr(out))
            backups = list(backup_dir.iterdir())
            self.assertEqual(len(backups), 1)
            self.assertIn(f"Backup saved to: {backups[0]}", out, repr(out))

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Bash installer tests run on POSIX")
    def test_remote_six_stages_and_fallback_monotonic_progress(self) -> None:
        import tarfile

        install_sh = ROOT / "install.sh"
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        ref = f"v{version}"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            artifacts = build_release.build_release(base / "dist")
            zip_path = artifacts["zip"]
            sums_path = base / "dist" / "SHA256SUMS.txt"

            # Build a real source tarball mirroring GitHub's archive/refs/tags/<ref>.tar.gz layout
            tar_path = base / f"source-{ref}.tar.gz"
            with tarfile.open(tar_path, "w:gz") as tf:
                for rel in build_release.load_local_files():
                    tf.add(ROOT / rel, arcname=f"study-plan-{version}/{rel}")

            stub_bin = base / "stub-bin"
            stub_bin.mkdir()
            curl_stub = stub_bin / "curl"
            curl_stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                'url=""\n'
                'out=""\n'
                'while [ "$#" -gt 0 ]; do\n'
                '  case "$1" in\n'
                '    -o) out="$2"; shift 2 ;;\n'
                '    http://*|https://*) url="$1"; shift ;;\n'
                '    --retry|--connect-timeout) shift 2 ;;\n'
                '    *) shift ;;\n'
                '  esac\n'
                'done\n'
                'case "$url" in\n'
                '  *.zip)\n'
                '    if [ "${STUB_FAIL_ZIP:-0}" = "1" ]; then exit 22; fi\n'
                f'    cp {shlex.quote(str(zip_path))} "$out"\n'
                '    ;;\n'
                '  *SHA256SUMS.txt)\n'
                f'    cp {shlex.quote(str(sums_path))} "$out"\n'
                '    ;;\n'
                '  *.tar.gz)\n'
                f'    cp {shlex.quote(str(tar_path))} "$out"\n'
                '    ;;\n'
                '  *) exit 22 ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            curl_stub.chmod(curl_stub.stat().st_mode | stat.S_IXUSR)

            base_env = dict(os.environ)
            base_env["PATH"] = f"{stub_bin}:{base_env.get('PATH', '')}"

            # 1. Release ZIP + SHA-256 -> all 6 stages (0/20/40/60/80/90/100)
            r1 = subprocess.run(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "remote" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=base_env,
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            self.assertEqual(r1.stdout.splitlines()[0], f"study-plan installer ({ref})")
            pcts = [int(m) for m in re.findall(r"^(\d{1,3})%\s{2}", r1.stdout, re.MULTILINE)]
            self.assertEqual(pcts, [0, 20, 40, 60, 80, 90, 100], r1.stdout)
            self.assertNotIn("[#", r1.stdout)
            self._assert_matches_manifest(base / "remote" / "study-plan")

            # 2. Missing release ZIP -> fallback to source tarball stays monotonic (>= 20%)
            fb_env = self._utf8_tty_env({"PATH": base_env["PATH"], "STUB_FAIL_ZIP": "1"})
            rc, out = self._run_in_pty(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "fallback" / "study-plan")],
                fb_env,
            )
            self.assertEqual(rc, 0, repr(out))
            self.assertIn(f"study-plan installer ({ref})", out)
            self.assertIn("\nWarning:", out, repr(out))
            fb_pcts = [int(m) for m in re.findall(r"\[[█░]{20}\]\s(\d{1,3})%\s{2}", out)]
            self.assertEqual(fb_pcts, sorted(fb_pcts), repr(fb_pcts))
            self.assertEqual(fb_pcts[0], 0, repr(fb_pcts))
            self.assertEqual(fb_pcts[-1], 100, repr(fb_pcts))
            self.assertIn(60, fb_pcts)
            self.assertIn(80, fb_pcts)
            self.assertIn(90, fb_pcts)
            self.assertNotIn(40, fb_pcts)
            self._assert_matches_manifest(base / "fallback" / "study-plan")

    @staticmethod
    def _make_restricted_bin(dest: Path, tools: tuple[str, ...]) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        for tool in tools:
            tool_path = shutil.which(tool)
            if tool_path:
                (dest / tool).symlink_to(tool_path)
        return dest

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Bash installer tests run on POSIX")
    def test_python_missing_and_outdated_version_diagnostics(self) -> None:
        install_sh = ROOT / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Python missing from PATH
            no_py_bin = self._make_restricted_bin(
                base / "no-py-bin",
                ("bash", "dirname", "basename", "date", "mktemp", "mkdir", "cp", "mv", "rm", "tr", "cat", "grep"),
            )
            r_missing = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "missing" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._utf8_tty_env({"PATH": str(no_py_bin)}),
            )
            self.assertEqual(r_missing.returncode, 0, r_missing.stdout + r_missing.stderr)
            self.assertIn(
                "Warning: Python 3.10+ not found. Install Python 3.10+ to run local helper scripts.",
                r_missing.stderr,
            )

            # 2. Outdated Python (3.8.10) reports exact major.minor.patch version and terminates TTY line
            old_py_bin = self._make_restricted_bin(
                base / "old-py-bin",
                ("bash", "dirname", "basename", "date", "mktemp", "mkdir", "cp", "mv", "rm", "tr", "cat", "grep"),
            )
            py_stub = old_py_bin / "python3"
            py_stub.write_text(
                "#!/usr/bin/env bash\n"
                "echo '3.8.10'\n"
                "exit 1\n",
                encoding="utf-8",
            )
            py_stub.chmod(py_stub.stat().st_mode | stat.S_IXUSR)
            rc_old, out_old = self._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "outdated" / "study-plan")],
                self._utf8_tty_env({"PATH": str(old_py_bin)}),
            )
            self.assertEqual(rc_old, 0, repr(out_old))
            self.assertIn(
                "\nWarning: Found Python 3.8.10, but Python 3.10+ is required for local helper scripts.",
                out_old,
            )

            # 3. Outdated python3 + valid Python 3.10+ on `python` succeeds with no outdated warning
            real_py3 = shutil.which("python3")
            if real_py3:
                mixed_py_bin = self._make_restricted_bin(
                    base / "mixed-py-bin",
                    ("bash", "dirname", "basename", "date", "mktemp", "mkdir", "cp", "mv", "rm", "tr", "cat", "grep"),
                )
                old_py3_stub = mixed_py_bin / "python3"
                old_py3_stub.write_text("#!/usr/bin/env bash\necho '3.8.10'\nexit 1\n", encoding="utf-8")
                old_py3_stub.chmod(old_py3_stub.stat().st_mode | stat.S_IXUSR)
                (mixed_py_bin / "python").symlink_to(real_py3)
                r_mixed = subprocess.run(
                    ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "mixed" / "study-plan")],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=self._utf8_tty_env({"PATH": str(mixed_py_bin)}),
                )
                self.assertEqual(r_mixed.returncode, 0, r_mixed.stdout + r_mixed.stderr)
                self.assertNotIn("Warning:", r_mixed.stderr)

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Bash installer tests run on POSIX")
    def test_missing_curl_and_missing_zip_extractors_report_manual_alternatives(self) -> None:
        install_sh = ROOT / "install.sh"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            minimal_bin = self._make_restricted_bin(
                base / "minimal-bin",
                ("bash", "dirname", "basename", "date", "mktemp", "mkdir", "cp", "mv", "rm", "tr", "cat", "grep", "awk"),
            )
            minimal_env = self._utf8_tty_env({"PATH": str(minimal_bin)})

            # 1. Missing curl on remote install (via PTY to verify clean line termination)
            rc_curl, out_curl = self._run_in_pty(
                ["bash", str(install_sh), "--target", str(base / "no-curl" / "study-plan")],
                minimal_env,
            )
            self.assertNotEqual(rc_curl, 0, repr(out_curl))
            self.assertIn("\nError:", out_curl, repr(out_curl))
            self.assertIn("curl", out_curl)
            self.assertIn("--source", out_curl)
            self.assertIn("manually", out_curl.lower())

            # 2. Missing unzip and python3/python on local ZIP install (via PTY)
            artifacts = build_release.build_release(base / "dist")
            rc_zip, out_zip = self._run_in_pty(
                ["bash", str(install_sh), "--source", str(artifacts["zip"]), "--target", str(base / "no-zip" / "study-plan")],
                minimal_env,
            )
            self.assertNotEqual(rc_zip, 0, repr(out_zip))
            self.assertIn("\nError:", out_zip, repr(out_zip))
            self.assertIn("unzip", out_zip)
            self.assertIn("python3", out_zip)
            self.assertIn("--source", out_zip)
            self.assertIn("extract", out_zip.lower())
            self.assertIn("manually", out_zip.lower())

            # 3. Missing tar on local .tar.gz install reports clear error without raw command not found
            fake_tar = base / "archive.tar.gz"
            fake_tar.write_bytes(b"placeholder")
            r_tar = subprocess.run(
                ["bash", str(install_sh), "--source", str(fake_tar), "--target", str(base / "no-tar" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=minimal_env,
            )
            self.assertNotEqual(r_tar.returncode, 0)
            self.assertIn("Error:", r_tar.stderr)
            self.assertIn("tar", r_tar.stderr)
            self.assertIn("--source", r_tar.stderr)
            self.assertNotIn("command not found", r_tar.stderr)

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Bash installer tests run on POSIX")
    def test_download_checksum_and_unrecognized_target_diagnostics(self) -> None:
        import hashlib

        install_sh = ROOT / "install.sh"
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        ref = f"v{version}"
        zip_name = f"study-plan-{ref}.zip"

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            artifacts = build_release.build_release(base / "dist")
            zip_path = artifacts["zip"]
            actual_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
            wrong_sha = "0" * 64
            bad_sums = base / "bad-SHA256SUMS.txt"
            bad_sums.write_text(f"{wrong_sha}  {zip_name}\n", encoding="utf-8")
            missing_entry_sums = base / "missing-entry-SHA256SUMS.txt"
            missing_entry_sums.write_text(f"{actual_sha}  other-file.zip\n", encoding="utf-8")
            good_sums = base / "dist" / "SHA256SUMS.txt"

            stub_bin = base / "stub-bin"
            stub_bin.mkdir()
            curl_stub = stub_bin / "curl"
            curl_stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                'url=""\n'
                'out=""\n'
                'while [ "$#" -gt 0 ]; do\n'
                '  case "$1" in\n'
                '    -o) out="$2"; shift 2 ;;\n'
                '    http://*|https://*) url="$1"; shift ;;\n'
                '    --retry|--connect-timeout) shift 2 ;;\n'
                '    *) shift ;;\n'
                '  esac\n'
                'done\n'
                'case "$url" in\n'
                '  *.zip)\n'
                '    if [ "${STUB_FAIL_ZIP:-0}" = "1" ]; then\n'
                '      echo "curl: (22) The requested URL returned error: 404" >&2\n'
                '      exit 22\n'
                '    fi\n'
                f'    cp {shlex.quote(str(zip_path))} "$out"\n'
                '    ;;\n'
                '  *SHA256SUMS.txt)\n'
                '    if [ "${STUB_SUMS_MODE:-ok}" = "fail" ]; then\n'
                '      echo "curl: (22) The requested URL returned error: 404" >&2\n'
                '      exit 22\n'
                '    elif [ "${STUB_SUMS_MODE:-ok}" = "missing" ]; then\n'
                f'      cp {shlex.quote(str(missing_entry_sums))} "$out"\n'
                '    elif [ "${STUB_SUMS_MODE:-ok}" = "good" ]; then\n'
                f'      cp {shlex.quote(str(good_sums))} "$out"\n'
                '    else\n'
                f'      cp {shlex.quote(str(bad_sums))} "$out"\n'
                '    fi\n'
                '    ;;\n'
                '  *.tar.gz)\n'
                '    if [ "${STUB_TAR_MODE:-404}" = "retry" ]; then\n'
                '      echo "Warning: Transient problem: timeout Will retry in 1 seconds. 2 retries left." >&2\n'
                '      echo "curl: (6) Could not resolve host: github.com." >&2\n'
                '      exit 6\n'
                '    fi\n'
                '    echo "curl: (22) The requested URL returned error: 404" >&2\n'
                '    exit 22\n'
                '    ;;\n'
                '  *) exit 22 ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            curl_stub.chmod(curl_stub.stat().st_mode | stat.S_IXUSR)
            stub_path = f"{stub_bin}:{os.environ.get('PATH', '')}"

            # 1. SHA256SUMS.txt download failure (via PTY)
            rc, out = self._run_in_pty(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "sums-fail" / "study-plan")],
                self._utf8_tty_env({"PATH": stub_path, "STUB_SUMS_MODE": "fail"}),
            )
            self.assertNotEqual(rc, 0, repr(out))
            self.assertIn("\nError:", out, repr(out))
            self.assertIn("SHA256SUMS.txt", out)
            self.assertIn("404", out)
            self.assertIn("--ref", out)
            self.assertIn("--skip-checksum", out)

            # 2. Missing checksum entry in SHA256SUMS.txt
            r_missing_sum = subprocess.run(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "sums-missing" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._utf8_tty_env({"PATH": stub_path, "STUB_SUMS_MODE": "missing"}),
            )
            self.assertNotEqual(r_missing_sum.returncode, 0)
            self.assertIn(zip_name, r_missing_sum.stderr)
            self.assertIn("SHA256SUMS.txt", r_missing_sum.stderr)
            self.assertIn("--ref", r_missing_sum.stderr)

            # 3. Missing all SHA-256 tools (sha256sum, shasum, python3, python)
            no_sha_bin = self._make_restricted_bin(
                base / "no-sha-bin",
                ("bash", "dirname", "basename", "date", "mktemp", "mkdir", "cp", "mv", "rm", "tr", "cat", "grep", "awk"),
            )
            (no_sha_bin / "curl").symlink_to(curl_stub)
            r_no_sha = subprocess.run(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "no-sha" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._utf8_tty_env({"PATH": str(no_sha_bin), "STUB_SUMS_MODE": "good"}),
            )
            self.assertNotEqual(r_no_sha.returncode, 0)
            self.assertIn("sha256sum", r_no_sha.stderr)
            self.assertIn("shasum", r_no_sha.stderr)
            self.assertIn("python3", r_no_sha.stderr)
            self.assertIn("python", r_no_sha.stderr)
            self.assertIn("--skip-checksum", r_no_sha.stderr)

            # 3b. Uppercase SHA-256 hex digest in SHA256SUMS.txt verifies cleanly
            upper_sums = base / "upper-SHA256SUMS.txt"
            upper_sums.write_text(f"{actual_sha.upper()}  {zip_name}\n", encoding="utf-8")
            upper_bin = base / "upper-stub-bin"
            upper_bin.mkdir()
            upper_curl = upper_bin / "curl"
            upper_curl.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                'url=""; out=""\n'
                'while [ "$#" -gt 0 ]; do\n'
                '  case "$1" in\n'
                '    -o) out="$2"; shift 2 ;;\n'
                '    http://*|https://*) url="$1"; shift ;;\n'
                '    --retry|--connect-timeout) shift 2 ;;\n'
                '    *) shift ;;\n'
                '  esac\n'
                'done\n'
                'case "$url" in\n'
                f'  *.zip) cp {shlex.quote(str(zip_path))} "$out" ;;\n'
                f'  *SHA256SUMS.txt) cp {shlex.quote(str(upper_sums))} "$out" ;;\n'
                '  *) exit 22 ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            upper_curl.chmod(upper_curl.stat().st_mode | stat.S_IXUSR)
            r_upper = subprocess.run(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "sums-upper" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._utf8_tty_env({"PATH": f"{upper_bin}:{os.environ.get('PATH', '')}"}),
            )
            self.assertEqual(r_upper.returncode, 0, r_upper.stdout + r_upper.stderr)

            # 4. SHA-256 mismatch (via PTY, must NOT suggest --skip-checksum)
            rc_mm, out_mm = self._run_in_pty(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "sums-mismatch" / "study-plan")],
                self._utf8_tty_env({"PATH": stub_path, "STUB_SUMS_MODE": "mismatch"}),
            )
            self.assertNotEqual(rc_mm, 0, repr(out_mm))
            self.assertIn("\nError:", out_mm, repr(out_mm))
            self.assertIn("mismatch", out_mm.lower())
            self.assertIn(wrong_sha, out_mm)
            self.assertIn(actual_sha, out_mm)
            self.assertNotIn("--skip-checksum", out_mm)

            # 5. Release ZIP unavailable -> single clean warning -> tarball HTTP 404 failure
            rc_dl, out_dl = self._run_in_pty(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "dl-fail" / "study-plan")],
                self._utf8_tty_env({"PATH": stub_path, "STUB_FAIL_ZIP": "1"}),
            )
            self.assertNotEqual(rc_dl, 0, repr(out_dl))
            self.assertEqual(out_dl.count("curl: (22)"), 1, repr(out_dl))
            self.assertIn("\nWarning:", out_dl, repr(out_dl))
            self.assertIn("\nError:", out_dl, repr(out_dl))
            self.assertIn("archive/refs/tags/", out_dl)
            self.assertIn("404", out_dl)
            self.assertIn("--ref", out_dl)
            self.assertIn("--source", out_dl)

            # 6. Multi-line curl retry stderr reports the final curl cause (not the transient retry warning)
            r_retry = subprocess.run(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "dl-retry" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._utf8_tty_env({"PATH": stub_path, "STUB_FAIL_ZIP": "1", "STUB_TAR_MODE": "retry"}),
            )
            self.assertNotEqual(r_retry.returncode, 0)
            self.assertIn("curl: (6) Could not resolve host: github.com", r_retry.stderr)
            self.assertNotIn("Transient problem", r_retry.stderr)
            self.assertNotIn("..", r_retry.stderr)

            # 7. Unrecognized existing target on install and uninstall
            unrelated = base / "unrelated"
            unrelated.mkdir()
            (unrelated / "keep.txt").write_text("safe", encoding="utf-8")

            r_install_unrec = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(unrelated)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertNotEqual(r_install_unrec.returncode, 0)
            self.assertIn("--force", r_install_unrec.stderr)
            self.assertIn("--target", r_install_unrec.stderr)
            self.assertTrue((unrelated / "keep.txt").is_file())

            r_uninstall_unrec = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(unrelated)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertNotEqual(r_uninstall_unrec.returncode, 0)
            self.assertIn("--target", r_uninstall_unrec.stderr)
            self.assertTrue((unrelated / "keep.txt").is_file())

            # 8. Corrupt ZIP extraction via Python fallback and via unzip
            corrupt_zip = base / "corrupt.zip"
            corrupt_zip.write_bytes(b"not a zip archive")
            no_unzip_bin = self._make_restricted_bin(
                base / "no-unzip-bin",
                ("bash", "dirname", "basename", "date", "mktemp", "mkdir", "cp", "mv", "rm", "tr", "cat", "grep", "python3"),
            )
            r_corrupt_py = subprocess.run(
                ["bash", str(install_sh), "--source", str(corrupt_zip), "--target", str(base / "corrupt-py" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._utf8_tty_env({"PATH": str(no_unzip_bin)}),
            )
            self.assertNotEqual(r_corrupt_py.returncode, 0)
            self.assertIn("Error:", r_corrupt_py.stderr)
            self.assertIn("corrupt.zip", r_corrupt_py.stderr)
            self.assertIn("Python", r_corrupt_py.stderr)
            self.assertIn("--source", r_corrupt_py.stderr)

            if shutil.which("unzip"):
                r_corrupt_unzip = subprocess.run(
                    ["bash", str(install_sh), "--source", str(corrupt_zip), "--target", str(base / "corrupt-unzip" / "study-plan")],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                self.assertNotEqual(r_corrupt_unzip.returncode, 0)
                self.assertIn("Error:", r_corrupt_unzip.stderr)
                self.assertIn("corrupt.zip", r_corrupt_unzip.stderr)
                self.assertIn("unzip", r_corrupt_unzip.stderr)
                self.assertIn("--source", r_corrupt_unzip.stderr)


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
        return [int(m) for m in re.findall(r"(?<!\d)(\d{1,3})%", text)]

    _DONE_LINE = "Done! Open your subject folder in your agent and run: $study-plan"

    def _run_ps_command(
        self,
        ps: str,
        xdg_root: Path,
        command: str,
        env_overrides: dict[str, str | None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self._ps_env(xdg_root, env_overrides),
        )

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
        proc: subprocess.Popen[bytes] | None = None
        chunks: list[bytes] = []
        timed_out = False
        try:
            try:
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
            finally:
                os.close(slave)
            while True:
                ready, _, _ = select.select([master], [], [], 15.0)
                if not ready:
                    timed_out = True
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
        assert proc is not None
        if timed_out:
            proc.kill()
        rc = proc.wait(timeout=15)
        if timed_out:
            self.fail(f"PowerShell PTY command timed out:\n{b''.join(chunks).decode('utf-8', errors='replace')}")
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
            r2_err = _unwrap_ps_stderr(r2.stderr)
            self.assertIn("Error:", r2_err)
            self.assertIn("scripts/updates.py", r2_err)
            self.assertIn("line 1", r2_err)
            self.assertIn("Syntax error", r2_err)
            self.assertIn("No existing installation was modified", r2_err)
            self.assertNotIn("Traceback", r2_err)
            self.assertEqual((target / "scripts" / "updates.py").read_bytes(), good_updates_bytes)

    def test_piped_progress_header_completion_backup_and_uninstall(self) -> None:
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        expected_version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        done_line = self._DONE_LINE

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
        done_line = self._DONE_LINE

        def invoke_cmd(source: Path, target: Path, prefix: str = "") -> str:
            return (
                f"{prefix}& {self._ps_quote(str(install_ps1))} "
                f"-Source {self._ps_quote(str(source))} "
                f"-Target {self._ps_quote(str(target))} "
                f"-BackupDir {self._ps_quote(str(backup_dir))}"
            )

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"
            backup_dir = base / "backups"

            # 1. Interactive UTF-8 PTY -> Unicode blocks + in-place \r updates
            rc1, out1 = self._run_ps_in_pty(ps, xdg, invoke_cmd(ROOT, base / "utf8" / "study-plan"))
            self.assertEqual(rc1, 0, out1)
            self.assertIn("study-plan installer (local)", out1)
            self.assertIn("\u2588", out1)
            self.assertIn("\u2591", out1)
            self.assertIn("\r", out1)
            self.assertEqual(self._extract_percentages(out1), [0, 20, 60, 80, 90, 100])
            self.assertIn(done_line, out1)

            # 2. Legacy non-UTF-8 interactive console without WT_SESSION -> ASCII [####------] style + \r
            ascii_prefix = "[Console]::OutputEncoding = [System.Text.Encoding]::ASCII; "
            rc2, out2 = self._run_ps_in_pty(ps, xdg, invoke_cmd(ROOT, base / "ascii" / "study-plan", ascii_prefix))
            self.assertEqual(rc2, 0, out2)
            self.assertNotIn("\u2588", out2)
            self.assertNotIn("\u2591", out2)
            self.assertIn("[##--------]", out2)
            self.assertIn("[##########]", out2)
            self.assertIn("\r", out2)
            self.assertIn(done_line, out2)

            # 3. Non-UTF-8 interactive console WITH WT_SESSION -> Unicode blocks enabled
            rc3, out3 = self._run_ps_in_pty(
                ps,
                xdg,
                invoke_cmd(ROOT, base / "wt" / "study-plan", ascii_prefix),
                env_overrides={"WT_SESSION": "test-session"},
            )
            self.assertEqual(rc3, 0, out3)
            self.assertIn("\u2588", out3)
            self.assertIn("\u2591", out3)
            self.assertIn("\r", out3)

            # 4. Interactive PTY with NO_COLOR=1 -> plain milestone lines with zero \r
            rc4, out4 = self._run_ps_in_pty(
                ps,
                xdg,
                invoke_cmd(ROOT, base / "nocolor" / "study-plan"),
                env_overrides={"NO_COLOR": "1"},
            )
            self.assertEqual(rc4, 0, out4)
            self.assertNotIn("\u2588", out4)
            self.assertNotIn("\u2591", out4)
            self.assertNotIn("\r", out4)
            self.assertEqual(self._extract_percentages(out4), [0, 20, 60, 80, 90, 100])
            self.assertIn(done_line, out4)

            # 5. Interactive PTY with empty NO_COLOR="" is treated as unset -> Unicode enabled
            rc5, out5 = self._run_ps_in_pty(
                ps,
                xdg,
                invoke_cmd(ROOT, base / "empty-nocolor" / "study-plan"),
                env_overrides={"NO_COLOR": ""},
            )
            self.assertEqual(rc5, 0, out5)
            self.assertIn("\u2588", out5)
            self.assertIn("\r", out5)

            # 6. Local ZIP install in interactive PTY -> Expand-Archive overlay suppressed (no DSR \x1b[6n)
            dist_dir = base / "dist"
            zip_path = build_release.build_release(dist_dir)["zip"]
            rc6, out6 = self._run_ps_in_pty(ps, xdg, invoke_cmd(zip_path, base / "zip-pty" / "study-plan"))
            self.assertEqual(rc6, 0, out6)
            self.assertNotIn("\x1b[6n", out6, f"Expand-Archive overlay leaked into PTY: {out6!r}")
            self.assertEqual(self._extract_percentages(out6), [0, 20, 60, 80, 90, 100])
            self.assertIn(done_line, out6)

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
            clean_out = re.sub(r"\x1b\[[0-9;]*m", "", out)
            self.assertIn(
                "Locating local source...\n",
                clean_out,
                f"Active progress line was not terminated with newline before error: {out!r}",
            )
            self.assertIn("Source path does not exist", clean_out)

            # Python syntax-check failure at 80% terminates progress bar cleanly before actionable error
            bad_src = base / "bad-source"
            for rel in build_release.load_local_files():
                dst = bad_src / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
            (bad_src / "scripts" / "updates.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
            cmd_py = (
                f"& {self._ps_quote(str(install_ps1))} "
                f"-Source {self._ps_quote(str(bad_src))} "
                f"-Target {self._ps_quote(str(target))}"
            )
            rc_py, out_py = self._run_ps_in_pty(ps, xdg, cmd_py)
            self.assertNotEqual(rc_py, 0, out_py)
            clean_py = re.sub(r"\x1b\[[0-9;]*m", "", out_py)
            self.assertIn(
                "Checking Python 3.10+...\n",
                clean_py,
                f"Active 80% progress line was not terminated before syntax error: {out_py!r}",
            )
            self.assertIn("Error: Helper syntax check failed:", clean_py)
            self.assertIn("scripts/updates.py", clean_py)
            self.assertIn("line 1", clean_py)
            self.assertIn("Syntax error", clean_py)
            self.assertIn("No existing installation was modified", clean_py)
            self.assertNotIn("Traceback", clean_py)

    def test_python_missing_and_outdated_version_diagnostics(self) -> None:
        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        install_ps1 = ROOT / "install.ps1"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"

            # 1. Python missing from PATH (piped)
            empty_bin = base / "empty-bin"
            empty_bin.mkdir()
            r_missing = self._run_ps(
                ps,
                xdg,
                "-Source",
                str(ROOT),
                "-Target",
                str(base / "missing" / "study-plan"),
                env_overrides={"PATH": str(empty_bin)},
            )
            self.assertEqual(r_missing.returncode, 0, r_missing.stdout + r_missing.stderr)
            self.assertIn(
                "Warning: Python 3.10+ not found. Install Python 3.10+ to run local helper scripts.",
                r_missing.stderr,
            )

            # 2. Outdated Python (3.8.10) reports exact major.minor.patch version
            if os.name == "nt":
                old_py_bin = base / "old-py-bin"
                old_py_bin.mkdir()
                py_stub = old_py_bin / "python.cmd"
                py_stub.write_text("@echo off\r\necho 3.8.10\r\nexit /b 1\r\n", encoding="utf-8")
                r_old = self._run_ps(
                    ps,
                    xdg,
                    "-Source",
                    str(ROOT),
                    "-Target",
                    str(base / "outdated" / "study-plan"),
                    env_overrides={"PATH": str(old_py_bin)},
                )
                self.assertEqual(r_old.returncode, 0, r_old.stdout + r_old.stderr)
                self.assertIn(
                    "Warning: Found Python 3.8.10, but Python 3.10+ is required for local helper scripts.",
                    r_old.stderr,
                )
            else:
                old_py_bin = base / "old-py-bin"
                old_py_bin.mkdir()
                py_stub = old_py_bin / "python3"
                py_stub.write_text("#!/bin/sh\necho '3.8.10'\nexit 1\n", encoding="utf-8")
                py_stub.chmod(py_stub.stat().st_mode | stat.S_IXUSR)
                cmd_old = (
                    f"& {self._ps_quote(str(install_ps1))} "
                    f"-Source {self._ps_quote(str(ROOT))} "
                    f"-Target {self._ps_quote(str(base / 'outdated' / 'study-plan'))}"
                )
                rc_old, out_old = self._run_ps_in_pty(
                    ps,
                    xdg,
                    cmd_old,
                    env_overrides={"PATH": str(old_py_bin)},
                )
                self.assertEqual(rc_old, 0, repr(out_old))
                clean_old = re.sub(r"\x1b\[[0-9;]*m", "", out_old)
                self.assertIn(
                    "Checking Python 3.10+...\nWarning: Found Python 3.8.10, but Python 3.10+ is required for local helper scripts.",
                    clean_old,
                )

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

            def web_stub(body: str) -> str:
                return (
                    "$ErrorActionPreference = 'Stop'\n"
                    "$ProgressPreference = 'Continue'\n"
                    "$global:ProgressPreference = 'Continue'\n"
                    "function Invoke-WebRequest {\n"
                    "    param($Uri, $OutFile, [switch]$UseBasicParsing, $ErrorAction)\n"
                    f"    Add-Content -LiteralPath {self._ps_quote(str(pref_log))} -Value \"$ProgressPreference|$global:ProgressPreference\"\n"
                    f"{body}\n"
                    "}\n"
                )

            # 1. Verified remote release ZIP (dot-sourced to verify finally restores caller/global preference):
            #    checks $ProgressPreference and $global:ProgressPreference are 'SilentlyContinue',
            #    header (<ref>), and all 7 checkpoints [0, 20, 40, 60, 80, 90, 100].
            target_remote = base / "remote" / "study-plan"
            script_remote = (
                web_stub(
                    "    if ($Uri -like '*SHA256SUMS.txt') {\n"
                    f"        Copy-Item -LiteralPath {self._ps_quote(str(sums_path))} -Destination $OutFile -Force\n"
                    "    } else {\n"
                    f"        Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force\n"
                    "    }"
                )
                + f". {self._ps_quote(str(install_ps1))} -Ref {self._ps_quote(ref)} "
                f"-Target {self._ps_quote(str(target_remote))} -BackupDir {self._ps_quote(str(backup_dir))}\n"
                'Write-Output "AFTER_PREF=$ProgressPreference|$global:ProgressPreference"\n'
            )
            r1 = self._run_ps_command(ps, xdg, script_remote)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            prefs = [ln.strip() for ln in pref_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertTrue(prefs, "Expected Invoke-WebRequest to be called")
            self.assertTrue(
                all(p == "SilentlyContinue|SilentlyContinue" for p in prefs),
                f"Expected SilentlyContinue in local and global scope, got {prefs}",
            )
            self.assertIn("AFTER_PREF=Continue|Continue", r1.stdout)
            lines1 = [ln for ln in r1.stdout.splitlines() if ln.strip()]
            self.assertEqual(lines1[0], f"study-plan installer ({ref})")
            self.assertEqual(self._extract_percentages(r1.stdout), [0, 20, 40, 60, 80, 90, 100])
            self.assertIn("Verifying SHA-256", r1.stdout)

            # 2. Release ZIP missing -> warning on stderr + fallback to source archive, strictly monotonic
            target_fb = base / "fallback" / "study-plan"
            script_fb = (
                web_stub(
                    "    if ($Uri -like '*releases/download/*') { throw '404 Not Found' }\n"
                    f"    Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force"
                )
                + f". {self._ps_quote(str(install_ps1))} -Ref {self._ps_quote(ref)} "
                f"-Target {self._ps_quote(str(target_fb))} -BackupDir {self._ps_quote(str(backup_dir))}\n"
                'Write-Output "AFTER_PREF=$ProgressPreference|$global:ProgressPreference"\n'
            )
            r2 = self._run_ps_command(ps, xdg, script_fb)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertIn("Release ZIP unavailable", r2.stderr)
            self.assertEqual(self._extract_percentages(r2.stdout), [0, 20, 60, 80, 90, 100])
            self.assertNotIn("Verifying SHA-256", r2.stdout)
            self.assertIn("AFTER_PREF=Continue|Continue", r2.stdout)

            # 3. Checksum mismatch terminates cleanly, restores preference, and leaves target untouched
            bad_sums = base / "BAD_SHA256SUMS.txt"
            bad_sums.write_text(("0" * 64) + f"  study-plan-{ref}.zip\n", encoding="utf-8")
            target_bad = base / "badsum" / "study-plan"
            script_bad = (
                web_stub(
                    "    if ($Uri -like '*SHA256SUMS.txt') {\n"
                    f"        Copy-Item -LiteralPath {self._ps_quote(str(bad_sums))} -Destination $OutFile -Force\n"
                    "    } else {\n"
                    f"        Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force\n"
                    "    }"
                )
                + "try {\n"
                f"    . {self._ps_quote(str(install_ps1))} -Ref {self._ps_quote(ref)} "
                f"-Target {self._ps_quote(str(target_bad))} -BackupDir {self._ps_quote(str(backup_dir))}\n"
                "} catch {\n"
                "    [Console]::Error.WriteLine($_.Exception.Message)\n"
                "}\n"
                'Write-Output "AFTER_PREF=$ProgressPreference|$global:ProgressPreference"\n'
            )
            r3 = self._run_ps_command(ps, xdg, script_bad)
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            self.assertIn("SHA-256 checksum mismatch", r3.stderr)
            self.assertNotIn("-SkipChecksum", r3.stderr)
            self.assertEqual(self._extract_percentages(r3.stdout), [0, 20, 40])
            self.assertIn("AFTER_PREF=Continue|Continue", r3.stdout)
            self.assertFalse(target_bad.exists())

    def test_download_checksum_extract_and_unrecognized_target_diagnostics(self) -> None:
        import hashlib

        ps = self._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        install_ps1 = ROOT / "install.ps1"
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        ref = f"v{version}"
        zip_name = f"study-plan-{ref}.zip"

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"
            backup_dir = base / "backups"
            artifacts = build_release.build_release(base / "dist")
            zip_path = artifacts["zip"]
            actual_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
            wrong_sha = "0" * 64
            bad_sums = base / "bad-SHA256SUMS.txt"
            bad_sums.write_text(f"{wrong_sha}  {zip_name}\n", encoding="utf-8")
            missing_entry_sums = base / "missing-entry-SHA256SUMS.txt"
            missing_entry_sums.write_text(f"{actual_sha}  other-file.zip\n", encoding="utf-8")

            def web_stub(body: str) -> str:
                return (
                    "$ErrorActionPreference = 'Stop'\n"
                    "function Invoke-WebRequest {\n"
                    "    param($Uri, $OutFile, [switch]$UseBasicParsing, $ErrorAction)\n"
                    f"{body}\n"
                    "}\n"
                )

            def run_stub(body: str, target: Path) -> subprocess.CompletedProcess[str]:
                script = (
                    web_stub(body)
                    + f"& {self._ps_quote(str(install_ps1))} -Ref {self._ps_quote(ref)} "
                    f"-Target {self._ps_quote(str(target))} -BackupDir {self._ps_quote(str(backup_dir))}\n"
                )
                return self._run_ps_command(ps, xdg, script)

            # 1. SHA256SUMS.txt download failure -> cause + SHA256SUMS.txt + -Ref + -SkipChecksum
            r_sums_fail = run_stub(
                "    if ($Uri -like '*SHA256SUMS.txt') {\n"
                "        throw 'Response status code does not indicate success: 404 (Not Found).'\n"
                "    }\n"
                f"    Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force",
                base / "sums-fail" / "study-plan",
            )
            self.assertNotEqual(r_sums_fail.returncode, 0)
            sums_fail_err = _unwrap_ps_stderr(r_sums_fail.stderr)
            self.assertIn("Failed to download SHA256SUMS.txt from", sums_fail_err)
            self.assertIn("404", sums_fail_err)
            self.assertIn("-Ref", sums_fail_err)
            self.assertIn("-SkipChecksum", sums_fail_err)
            self.assertNotRegex(sums_fail_err, r"\.\.(?!/)")

            # 2. Missing checksum entry in SHA256SUMS.txt
            r_sums_missing = run_stub(
                "    if ($Uri -like '*SHA256SUMS.txt') {\n"
                f"        Copy-Item -LiteralPath {self._ps_quote(str(missing_entry_sums))} -Destination $OutFile -Force\n"
                "    } else {\n"
                f"        Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force\n"
                "    }",
                base / "sums-missing" / "study-plan",
            )
            self.assertNotEqual(r_sums_missing.returncode, 0)
            sums_missing_err = _unwrap_ps_stderr(r_sums_missing.stderr)
            self.assertIn(f"Checksum entry for {zip_name} is missing from SHA256SUMS.txt", sums_missing_err)
            self.assertIn("-Ref", sums_missing_err)
            self.assertIn("-SkipChecksum", sums_missing_err)

            # 3. Release ZIP unavailable -> single clean warning -> source archive multi-line network error
            r_dl_fail = run_stub(
                "    if ($Uri -like '*releases/download/*') {\n"
                "        throw 'Response status code does not indicate success: 404 (Not Found).'\n"
                "    }\n"
                "    throw \"No such host is known.`n(github.com:443).\"",
                base / "dl-fail" / "study-plan",
            )
            self.assertNotEqual(r_dl_fail.returncode, 0)
            dl_fail_err = _unwrap_ps_stderr(r_dl_fail.stderr)
            self.assertIn("Release ZIP unavailable at", dl_fail_err)
            self.assertIn("falling back to source tag archive.", dl_fail_err)
            self.assertIn("Failed to download archive from", dl_fail_err)
            self.assertIn("archive/refs/tags/", dl_fail_err)
            self.assertIn("No such host is known. (github.com:443)", dl_fail_err)
            self.assertIn("-Ref", dl_fail_err)
            self.assertIn("-Source", dl_fail_err)
            self.assertNotRegex(dl_fail_err, r"\.\.(?!/)")

            # 4. Partial file written before release ZIP failure still falls back cleanly
            r_partial_fb = run_stub(
                "    if ($Uri -like '*releases/download/*') {\n"
                "        Set-Content -LiteralPath $OutFile -Value 'partial'\n"
                "        throw 'Connection reset'\n"
                "    }\n"
                f"    Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force",
                base / "partial-fb" / "study-plan",
            )
            self.assertEqual(r_partial_fb.returncode, 0, r_partial_fb.stdout + r_partial_fb.stderr)
            self.assertIn("Release ZIP unavailable at", r_partial_fb.stderr)

            # 5. SHA-256 mismatch (via PTY on POSIX, piped on Windows) -> expected & actual, no -SkipChecksum
            mm_body = (
                "    if ($Uri -like '*SHA256SUMS.txt') {\n"
                f"        Copy-Item -LiteralPath {self._ps_quote(str(bad_sums))} -Destination $OutFile -Force\n"
                "    } else {\n"
                f"        Copy-Item -LiteralPath {self._ps_quote(str(zip_path))} -Destination $OutFile -Force\n"
                "    }"
            )
            mm_script = (
                web_stub(mm_body)
                + f"& {self._ps_quote(str(install_ps1))} -Ref {self._ps_quote(ref)} "
                f"-Target {self._ps_quote(str(base / 'sums-mismatch' / 'study-plan'))} -BackupDir {self._ps_quote(str(backup_dir))}\n"
            )
            if os.name == "nt":
                r_mm = self._run_ps_command(ps, xdg, mm_script)
                self.assertNotEqual(r_mm.returncode, 0)
                mm_text = _unwrap_ps_stderr(r_mm.stderr)
            else:
                rc_mm, out_mm = self._run_ps_in_pty(ps, xdg, mm_script)
                self.assertNotEqual(rc_mm, 0, repr(out_mm))
                clean_mm = re.sub(r"\x1b\[[0-9;]*m", "", out_mm)
                self.assertRegex(clean_mm, r"Verifying SHA-256\.\.\.[ ]*\n")
                mm_text = _unwrap_ps_stderr(clean_mm)
            self.assertIn("SHA-256 checksum mismatch", mm_text)
            self.assertIn(wrong_sha, mm_text)
            self.assertIn(actual_sha, mm_text)
            self.assertNotIn("-SkipChecksum", mm_text)

            # 6. Corrupt local .zip extraction failure -> names archive + -Source manual hint
            corrupt_zip = base / "corrupt.zip"
            corrupt_zip.write_bytes(b"not a zip archive")
            r_corrupt = self._run_ps(ps, xdg, "-Source", str(corrupt_zip), "-Target", str(base / "corrupt" / "study-plan"))
            self.assertNotEqual(r_corrupt.returncode, 0)
            corrupt_err = _unwrap_ps_stderr(r_corrupt.stderr)
            self.assertIn("Error: Failed to extract", corrupt_err)
            self.assertIn("corrupt.zip", corrupt_err)
            self.assertIn("-Source", corrupt_err)
            self.assertIn("manually", corrupt_err.lower())

            # 7. Unrecognized existing target on install and uninstall
            unrelated = base / "unrelated"
            unrelated.mkdir()
            (unrelated / "keep.txt").write_text("safe", encoding="utf-8")

            r_install_unrec = self._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(unrelated))
            self.assertNotEqual(r_install_unrec.returncode, 0)
            install_unrec_err = _unwrap_ps_stderr(r_install_unrec.stderr)
            self.assertIn("-Force", install_unrec_err)
            self.assertIn("-Target", install_unrec_err)
            self.assertTrue((unrelated / "keep.txt").is_file())

            r_uninstall_unrec = self._run_ps(ps, xdg, "-Uninstall", "-Target", str(unrelated))
            self.assertNotEqual(r_uninstall_unrec.returncode, 0)
            uninstall_unrec_err = _unwrap_ps_stderr(r_uninstall_unrec.stderr)
            self.assertIn("-Target", uninstall_unrec_err)
            self.assertIn("manually", uninstall_unrec_err.lower())
            self.assertTrue((unrelated / "keep.txt").is_file())

            # 8. Failed replacement after backup still reports where the backup was saved
            fail_target = base / "fail-replace" / "study-plan"
            fail_backups = base / "fail-replace-backups"
            r_init = self._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(fail_target), "-BackupDir", str(fail_backups))
            self.assertEqual(r_init.returncode, 0, r_init.stdout + r_init.stderr)
            fail_copy_script = (
                "$ErrorActionPreference = 'Stop'\n"
                "function Copy-Item {\n"
                "    param([string]$LiteralPath, [string]$Destination, [switch]$Recurse, [switch]$Force)\n"
                "    if ($Recurse -and $Destination -and (Split-Path -Leaf $Destination) -eq 'study-plan') {\n"
                "        throw 'simulated copy failure'\n"
                "    }\n"
                "    Microsoft.PowerShell.Management\\Copy-Item @PSBoundParameters\n"
                "}\n"
                f"& {self._ps_quote(str(install_ps1))} -Source {self._ps_quote(str(ROOT))} "
                f"-Target {self._ps_quote(str(fail_target))} -BackupDir {self._ps_quote(str(fail_backups))}\n"
            )
            fail_wrapper = base / "fail_copy_wrapper.ps1"
            fail_wrapper.write_text(fail_copy_script, encoding="utf-8")
            r_fail_rep = subprocess.run(
                [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(fail_wrapper)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._ps_env(xdg),
            )
            self.assertNotEqual(r_fail_rep.returncode, 0, r_fail_rep.stdout + r_fail_rep.stderr)
            saved_backups = list(fail_backups.iterdir())
            self.assertEqual(len(saved_backups), 1)
            fail_err = _unwrap_ps_stderr(r_fail_rep.stderr)
            backup_lines = [ln for ln in fail_err.splitlines() if ln.startswith("Backup saved to: ")]
            self.assertEqual(len(backup_lines), 1, fail_err)
            reported_backup = Path(backup_lines[0].removeprefix("Backup saved to: ").strip())
            self.assertEqual(reported_backup.resolve(), saved_backups[0].resolve())


class TestCrossPlatformInstallerParity(unittest.TestCase):
    @staticmethod
    def _extract_milestones(text: str) -> list[tuple[int, str]]:
        milestones: list[tuple[int, str]] = []
        for line in text.splitlines():
            m = re.match(r"^(\d{1,3})%\s{2}(.+?)\s*$", line)
            if m:
                milestones.append((int(m.group(1)), m.group(2)))
        return milestones

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Cross-platform parity tests run on POSIX")
    def test_stage_milestones_console_modes_backup_and_uninstall_parity(self) -> None:
        ps = TestPowerShellInstaller._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        ps_helper = TestPowerShellInstaller()
        install_sh = ROOT / "install.sh"
        install_ps1 = ROOT / "install.ps1"
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        ref = f"v{version}"
        expected_manifest_files = set(build_release.load_local_files()) | {".study-plan-install.json"}
        expected_local_milestones = [
            (0, "Starting..."),
            (20, "Locating local source..."),
            (60, "Extracting & staging..."),
            (80, "Checking Python 3.10+..."),
            (90, "Installing..."),
            (100, f"Installed v{version}"),
        ]
        expected_remote_milestones = [
            (0, "Starting..."),
            (20, "Downloading release archive..."),
            (40, "Verifying SHA-256..."),
            (60, "Extracting & staging..."),
            (80, "Checking Python 3.10+..."),
            (90, "Installing..."),
            (100, f"Installed v{version}"),
        ]
        done_line = TestPowerShellInstaller._DONE_LINE

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"

            # 1. Fresh piped local install -> identical header, milestones, Done!, and installed file list
            sh_target = base / "sh" / "study-plan"
            ps_target = base / "ps" / "study-plan"
            sh_backups = base / "sh-backups"
            ps_backups = base / "ps-backups"

            r_sh = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(sh_target), "--backup-dir", str(sh_backups)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            r_ps = ps_helper._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(ps_target), "-BackupDir", str(ps_backups))

            self.assertEqual(r_sh.returncode, r_ps.returncode)
            self.assertEqual(r_sh.returncode, 0, r_sh.stderr + r_ps.stderr)
            self.assertEqual(r_sh.stdout.splitlines()[0], "study-plan installer (local)")
            self.assertEqual(r_ps.stdout.splitlines()[0], "study-plan installer (local)")
            self.assertEqual(self._extract_milestones(r_sh.stdout), expected_local_milestones)
            self.assertEqual(self._extract_milestones(r_ps.stdout), expected_local_milestones)
            self.assertEqual(r_sh.stdout.splitlines()[-1], done_line)
            self.assertEqual(r_ps.stdout.splitlines()[-1], done_line)
            self.assertNotIn("\r", r_sh.stdout)
            self.assertNotIn("\r", r_ps.stdout)
            self.assertNotIn("Backup saved to:", r_sh.stdout)
            self.assertNotIn("Backup saved to:", r_ps.stdout)

            sh_files = {p.relative_to(sh_target).as_posix() for p in sh_target.rglob("*") if p.is_file()}
            ps_files = {p.relative_to(ps_target).as_posix() for p in ps_target.rglob("*") if p.is_file()}
            self.assertEqual(sh_files, expected_manifest_files)
            self.assertEqual(ps_files, expected_manifest_files)

            # 2. Update install -> identical Done! + Backup saved to: trailer
            r_sh_up = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(sh_target), "--backup-dir", str(sh_backups)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            r_ps_up = ps_helper._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(ps_target), "-BackupDir", str(ps_backups))
            self.assertEqual(r_sh_up.returncode, 0, r_sh_up.stderr)
            self.assertEqual(r_ps_up.returncode, 0, r_ps_up.stderr)
            self.assertEqual(r_sh_up.stdout.splitlines()[-2], done_line)
            self.assertEqual(r_ps_up.stdout.splitlines()[-2], done_line)
            self.assertTrue(r_sh_up.stdout.splitlines()[-1].startswith("Backup saved to: "))
            self.assertTrue(r_ps_up.stdout.splitlines()[-1].startswith("Backup saved to: "))

            # 3. Uninstall & idempotent uninstall -> concise identical wording, zero milestones
            r_sh_un = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(sh_target), "--backup-dir", str(sh_backups)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            r_ps_un = ps_helper._run_ps(ps, xdg, "-Uninstall", "-Target", str(ps_target), "-BackupDir", str(ps_backups))
            self.assertEqual(r_sh_un.returncode, 0, r_sh_un.stderr)
            self.assertEqual(r_ps_un.returncode, 0, r_ps_un.stderr)
            self.assertEqual(self._extract_milestones(r_sh_un.stdout), [])
            self.assertEqual(self._extract_milestones(r_ps_un.stdout), [])
            self.assertIn("Backup saved to: ", r_sh_un.stdout)
            self.assertIn("Backup saved to: ", r_ps_un.stdout)
            self.assertIn(f"Uninstalled study-plan from: {sh_target}", r_sh_un.stdout)
            self.assertIn(f"Uninstalled study-plan from: {ps_target}", r_ps_un.stdout)

            r_sh_noop = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(sh_target)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            r_ps_noop = ps_helper._run_ps(ps, xdg, "-Uninstall", "-Target", str(ps_target))
            self.assertEqual(r_sh_noop.returncode, 0)
            self.assertEqual(r_ps_noop.returncode, 0)
            self.assertIn(f"Nothing to uninstall: '{sh_target}' does not exist.", r_sh_noop.stdout)
            self.assertIn(f"Nothing to uninstall: '{ps_target}' does not exist.", r_ps_noop.stdout)

            # 4. Remote release ZIP -> identical 6-stage milestones across both installers
            artifacts = build_release.build_release(base / "dist")
            zip_path = artifacts["zip"]
            sums_path = artifacts["checksums"]
            stub_bin = base / "stub-bin"
            stub_bin.mkdir()
            curl_stub = stub_bin / "curl"
            curl_stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                'url=""; out=""\n'
                'while [ "$#" -gt 0 ]; do\n'
                '  case "$1" in\n'
                '    -o) out="$2"; shift 2 ;;\n'
                '    http://*|https://*) url="$1"; shift ;;\n'
                '    --retry|--connect-timeout) shift 2 ;;\n'
                '    *) shift ;;\n'
                '  esac\n'
                'done\n'
                'case "$url" in\n'
                f'  *.zip) cp {shlex.quote(str(zip_path))} "$out" ;;\n'
                f'  *SHA256SUMS.txt) cp {shlex.quote(str(sums_path))} "$out" ;;\n'
                '  *) exit 22 ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            curl_stub.chmod(curl_stub.stat().st_mode | stat.S_IXUSR)
            sh_remote_env = dict(os.environ)
            sh_remote_env["PATH"] = f"{stub_bin}:{sh_remote_env.get('PATH', '')}"
            r_sh_rem = subprocess.run(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "sh-rem" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=sh_remote_env,
            )
            ps_rem_script = (
                "$ErrorActionPreference = 'Stop'\n"
                "function Invoke-WebRequest {\n"
                "    param($Uri, $OutFile, [switch]$UseBasicParsing, $ErrorAction)\n"
                "    if ($Uri -like '*SHA256SUMS.txt') {\n"
                f"        Copy-Item -LiteralPath {ps_helper._ps_quote(str(sums_path))} -Destination $OutFile -Force\n"
                "    } else {\n"
                f"        Copy-Item -LiteralPath {ps_helper._ps_quote(str(zip_path))} -Destination $OutFile -Force\n"
                "    }\n"
                "}\n"
                f"& {ps_helper._ps_quote(str(install_ps1))} -Ref {ps_helper._ps_quote(ref)} "
                f"-Target {ps_helper._ps_quote(str(base / 'ps-rem' / 'study-plan'))}\n"
            )
            r_ps_rem = ps_helper._run_ps_command(ps, xdg, ps_rem_script)
            self.assertEqual(r_sh_rem.returncode, 0, r_sh_rem.stderr)
            self.assertEqual(r_ps_rem.returncode, 0, r_ps_rem.stderr)
            self.assertEqual(r_sh_rem.stdout.splitlines()[0], f"study-plan installer ({ref})")
            self.assertEqual(r_ps_rem.stdout.splitlines()[0], f"study-plan installer ({ref})")
            self.assertEqual(self._extract_milestones(r_sh_rem.stdout), expected_remote_milestones)
            self.assertEqual(self._extract_milestones(r_ps_rem.stdout), expected_remote_milestones)

            # 5. Console-mode parity: UTF-8 TTY, ASCII TTY, and NO_COLOR=1
            sh_utf8_rc, sh_utf8 = TestBashInstaller._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "sh-utf8" / "study-plan")],
                TestBashInstaller._utf8_tty_env(),
            )
            ps_utf8_rc, ps_utf8 = ps_helper._run_ps_in_pty(
                ps,
                xdg,
                f"& {ps_helper._ps_quote(str(install_ps1))} -Source {ps_helper._ps_quote(str(ROOT))} -Target {ps_helper._ps_quote(str(base / 'ps-utf8' / 'study-plan'))}",
                env_overrides={"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "TERM": "xterm-256color"},
            )
            self.assertEqual((sh_utf8_rc, ps_utf8_rc), (0, 0))
            for out in (sh_utf8, ps_utf8):
                self.assertIn("\u2588", out)
                self.assertIn("\u2591", out)
                self.assertIn("\r", out)

            sh_ascii_rc, sh_ascii = TestBashInstaller._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "sh-ascii" / "study-plan")],
                TestBashInstaller._utf8_tty_env({"LC_ALL": "C", "LC_CTYPE": "C", "LANG": "C", "TERM": "xterm"}),
            )
            ps_ascii_rc, ps_ascii = ps_helper._run_ps_in_pty(
                ps,
                xdg,
                f"[Console]::OutputEncoding = [System.Text.Encoding]::ASCII; & {ps_helper._ps_quote(str(install_ps1))} -Source {ps_helper._ps_quote(str(ROOT))} -Target {ps_helper._ps_quote(str(base / 'ps-ascii' / 'study-plan'))}",
            )
            self.assertEqual((sh_ascii_rc, ps_ascii_rc), (0, 0))
            for out in (sh_ascii, ps_ascii):
                self.assertNotIn("\u2588", out)
                self.assertNotIn("\u2591", out)
                self.assertIn("[##--------] 20%  ", out)
                self.assertIn("[##########] 100%  ", out)
                self.assertIn("\r", out)

            sh_nc_rc, sh_nc = TestBashInstaller._run_in_pty(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "sh-nc" / "study-plan")],
                TestBashInstaller._utf8_tty_env({"NO_COLOR": "1"}),
            )
            ps_nc_rc, ps_nc = ps_helper._run_ps_in_pty(
                ps,
                xdg,
                f"& {ps_helper._ps_quote(str(install_ps1))} -Source {ps_helper._ps_quote(str(ROOT))} -Target {ps_helper._ps_quote(str(base / 'ps-nc' / 'study-plan'))}",
                env_overrides={"NO_COLOR": "1", "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "TERM": "xterm-256color"},
            )
            self.assertEqual((sh_nc_rc, ps_nc_rc), (0, 0))
            for out in (sh_nc, ps_nc):
                self.assertNotIn("\u2588", out)
                self.assertNotIn("\u2591", out)
                self.assertNotIn("\r", out)

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Cross-platform parity tests run on POSIX")
    def test_fallback_parity_plain_and_tty(self) -> None:
        import tarfile

        ps = TestPowerShellInstaller._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        ps_helper = TestPowerShellInstaller()
        install_sh = ROOT / "install.sh"
        install_ps1 = ROOT / "install.ps1"
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        ref = f"v{version}"
        zip_url = f"https://github.com/louaikrara/study-plan/releases/download/{ref}/study-plan-{ref}.zip"
        expected_warning = f"Warning: Release ZIP unavailable at {zip_url}; falling back to source tag archive."
        expected_plain_milestones = [
            (0, "Starting..."),
            (20, "Downloading release archive..."),
            (60, "Extracting & staging..."),
            (80, "Checking Python 3.10+..."),
            (90, "Installing..."),
            (100, f"Installed v{version}"),
        ]
        expected_tty_milestones = [
            (0, "Starting..."),
            (20, "Downloading release archive..."),
            (20, "Downloading source archive..."),
            (60, "Extracting & staging..."),
            (80, "Checking Python 3.10+..."),
            (90, "Installing..."),
            (100, f"Installed v{version}"),
        ]
        done_line = TestPowerShellInstaller._DONE_LINE

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"
            artifacts = build_release.build_release(base / "dist")
            zip_path = artifacts["zip"]

            tar_path = base / f"source-{ref}.tar.gz"
            with tarfile.open(tar_path, "w:gz") as tf:
                for rel in build_release.load_local_files():
                    tf.add(ROOT / rel, arcname=f"study-plan-{version}/{rel}")

            stub_bin = base / "stub-bin"
            stub_bin.mkdir()
            curl_stub = stub_bin / "curl"
            curl_stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                'url=""; out=""\n'
                'while [ "$#" -gt 0 ]; do\n'
                '  case "$1" in\n'
                '    -o) out="$2"; shift 2 ;;\n'
                '    http://*|https://*) url="$1"; shift ;;\n'
                '    --retry|--connect-timeout) shift 2 ;;\n'
                '    *) shift ;;\n'
                '  esac\n'
                'done\n'
                'case "$url" in\n'
                '  *.zip) exit 22 ;;\n'
                f'  *.tar.gz) cp {shlex.quote(str(tar_path))} "$out" ;;\n'
                '  *) exit 22 ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            curl_stub.chmod(curl_stub.stat().st_mode | stat.S_IXUSR)
            sh_env = dict(os.environ)
            sh_env["PATH"] = f"{stub_bin}:{sh_env.get('PATH', '')}"

            ps_stub_prefix = (
                "$ErrorActionPreference = 'Stop'\n"
                "function Invoke-WebRequest {\n"
                "    param($Uri, $OutFile, [switch]$UseBasicParsing, $ErrorAction)\n"
                "    if ($Uri -like '*releases/download/*') { throw '404 Not Found' }\n"
                f"    Copy-Item -LiteralPath {ps_helper._ps_quote(str(zip_path))} -Destination $OutFile -Force\n"
                "}\n"
            )

            # 1. Plain mode (non-TTY pipe): strictly increasing [0, 20, 60, 80, 90, 100], no duplicate 20%
            r_sh_plain = subprocess.run(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "sh-fb-plain" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=sh_env,
            )
            r_ps_plain = ps_helper._run_ps_command(
                ps,
                xdg,
                ps_stub_prefix
                + f"& {ps_helper._ps_quote(str(install_ps1))} -Ref {ps_helper._ps_quote(ref)} "
                f"-Target {ps_helper._ps_quote(str(base / 'ps-fb-plain' / 'study-plan'))}\n",
            )
            self.assertEqual((r_sh_plain.returncode, r_ps_plain.returncode), (0, 0), r_sh_plain.stderr + r_ps_plain.stderr)
            self.assertEqual(self._extract_milestones(r_sh_plain.stdout), expected_plain_milestones)
            self.assertEqual(self._extract_milestones(r_ps_plain.stdout), expected_plain_milestones)
            self.assertEqual(r_sh_plain.stderr.count(expected_warning), 1, r_sh_plain.stderr)
            self.assertEqual(r_ps_plain.stderr.count(expected_warning), 1, r_ps_plain.stderr)
            self.assertNotIn("\r", r_sh_plain.stdout)
            self.assertNotIn("\r", r_ps_plain.stdout)
            self.assertEqual(r_sh_plain.stdout.splitlines()[-1], done_line)
            self.assertEqual(r_ps_plain.stdout.splitlines()[-1], done_line)

            # 2. UTF-8 PTY: single warning line + bar re-opened at 20% below warning, exact matching sequence
            sh_tty_rc, sh_tty_out = TestBashInstaller._run_in_pty(
                ["bash", str(install_sh), "--ref", ref, "--target", str(base / "sh-fb-tty" / "study-plan")],
                TestBashInstaller._utf8_tty_env({"PATH": sh_env["PATH"]}),
            )
            ps_tty_rc, ps_tty_out = ps_helper._run_ps_in_pty(
                ps,
                xdg,
                ps_stub_prefix
                + f"& {ps_helper._ps_quote(str(install_ps1))} -Ref {ps_helper._ps_quote(ref)} "
                f"-Target {ps_helper._ps_quote(str(base / 'ps-fb-tty' / 'study-plan'))}\n",
                env_overrides={"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "TERM": "xterm-256color"},
            )
            self.assertEqual((sh_tty_rc, ps_tty_rc), (0, 0), sh_tty_out + ps_tty_out)
            ansi_re = re.compile(r"\x1b\][^\x07]*\x07|\x1b\[[0-9;?]*[A-Za-z]|\x1b=")
            milestone_re = re.compile(r"\[[█░]{20}\]\s(\d{1,3})%\s{2}(.+?)(?=\s*(?:\r|\n|$))")
            sh_tty_clean = ansi_re.sub("", sh_tty_out)
            ps_tty_clean = ansi_re.sub("", ps_tty_out)
            sh_tty_ms = [(int(m.group(1)), m.group(2)) for m in milestone_re.finditer(sh_tty_clean)]
            ps_tty_ms = [(int(m.group(1)), m.group(2)) for m in milestone_re.finditer(ps_tty_clean)]
            self.assertEqual(sh_tty_ms, expected_tty_milestones, repr(sh_tty_out))
            self.assertEqual(ps_tty_ms, expected_tty_milestones, repr(ps_tty_out))
            self.assertEqual(sh_tty_clean.count(f"\n{expected_warning}"), 1, repr(sh_tty_out))
            self.assertEqual(ps_tty_clean.count(f"\n{expected_warning}"), 1, repr(ps_tty_out))

    @unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "Cross-platform parity tests run on POSIX")
    def test_diagnostic_phrasing_and_exit_code_parity(self) -> None:
        ps = TestPowerShellInstaller._ps_exe()
        if not ps:
            self.skipTest("PowerShell not available in this environment")

        ps_helper = TestPowerShellInstaller()
        install_sh = ROOT / "install.sh"

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            xdg = base / "xdg"

            # 1. Missing Python exact warning wording
            no_py_bin = TestBashInstaller._make_restricted_bin(
                base / "no-py-bin",
                ("bash", "dirname", "basename", "date", "mktemp", "mkdir", "cp", "mv", "rm", "tr", "cat", "grep"),
            )
            r_sh_no_py = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "sh-no-py" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=TestBashInstaller._utf8_tty_env({"PATH": str(no_py_bin)}),
            )
            r_ps_no_py = ps_helper._run_ps(
                ps,
                xdg,
                "-Source",
                str(ROOT),
                "-Target",
                str(base / "ps-no-py" / "study-plan"),
                env_overrides={"PATH": str(no_py_bin)},
            )
            expected_missing_warn = "Warning: Python 3.10+ not found. Install Python 3.10+ to run local helper scripts."
            self.assertEqual((r_sh_no_py.returncode, r_ps_no_py.returncode), (0, 0))
            self.assertIn(expected_missing_warn, r_sh_no_py.stderr)
            self.assertIn(expected_missing_warn, r_ps_no_py.stderr)

            # 2. Outdated Python exact version warning wording
            old_py_bin = TestBashInstaller._make_restricted_bin(
                base / "old-py-bin",
                ("bash", "dirname", "basename", "date", "mktemp", "mkdir", "cp", "mv", "rm", "tr", "cat", "grep"),
            )
            py_stub = old_py_bin / "python3"
            py_stub.write_text("#!/bin/sh\necho '3.8.10'\nexit 1\n", encoding="utf-8")
            py_stub.chmod(py_stub.stat().st_mode | stat.S_IXUSR)
            r_sh_old = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(base / "sh-old-py" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=TestBashInstaller._utf8_tty_env({"PATH": str(old_py_bin)}),
            )
            r_ps_old = ps_helper._run_ps(
                ps,
                xdg,
                "-Source",
                str(ROOT),
                "-Target",
                str(base / "ps-old-py" / "study-plan"),
                env_overrides={"PATH": str(old_py_bin)},
            )
            expected_old_warn = "Warning: Found Python 3.8.10, but Python 3.10+ is required for local helper scripts."
            self.assertEqual((r_sh_old.returncode, r_ps_old.returncode), (0, 0))
            self.assertIn(expected_old_warn, r_sh_old.stderr)
            self.assertIn(expected_old_warn, r_ps_old.stderr)

            # 3. Broken helper syntax check parity
            bad_src = base / "bad-src"
            for rel in build_release.load_local_files():
                dst = bad_src / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, dst)
            (bad_src / "scripts" / "updates.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
            r_sh_syn = subprocess.run(
                ["bash", str(install_sh), "--source", str(bad_src), "--target", str(base / "sh-syn" / "study-plan")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            r_ps_syn = ps_helper._run_ps(ps, xdg, "-Source", str(bad_src), "-Target", str(base / "ps-syn" / "study-plan"))
            self.assertNotEqual(r_sh_syn.returncode, 0)
            self.assertEqual(r_sh_syn.returncode, r_ps_syn.returncode)
            sh_syn_err = r_sh_syn.stderr
            ps_syn_err = _unwrap_ps_stderr(r_ps_syn.stderr)
            for phrase in (
                "Error: Helper syntax check failed:",
                "Syntax error in scripts/updates.py (line 1):",
                "No existing installation was modified",
            ):
                self.assertIn(phrase, sh_syn_err)
                self.assertIn(phrase, ps_syn_err)
            self.assertNotIn("Traceback", sh_syn_err)
            self.assertNotIn("Traceback", ps_syn_err)

            # 4. Unrecognized target on install & uninstall, missing source, and unsafe root
            unrelated = base / "unrelated"
            unrelated.mkdir()
            (unrelated / "keep.txt").write_text("safe", encoding="utf-8")

            r_sh_unrec_in = subprocess.run(
                ["bash", str(install_sh), "--source", str(ROOT), "--target", str(unrelated)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            r_ps_unrec_in = ps_helper._run_ps(ps, xdg, "-Source", str(ROOT), "-Target", str(unrelated))
            self.assertEqual(r_sh_unrec_in.returncode, r_ps_unrec_in.returncode)
            self.assertIn("--force", r_sh_unrec_in.stderr)
            self.assertIn("--target", r_sh_unrec_in.stderr)
            ps_unrec_in = _unwrap_ps_stderr(r_ps_unrec_in.stderr)
            self.assertIn("-Force", ps_unrec_in)
            self.assertIn("-Target", ps_unrec_in)

            r_sh_unrec_un = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", str(unrelated)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            r_ps_unrec_un = ps_helper._run_ps(ps, xdg, "-Uninstall", "-Target", str(unrelated))
            self.assertEqual(r_sh_unrec_un.returncode, r_ps_unrec_un.returncode)
            self.assertIn("Check --target or remove the directory manually if intended.", r_sh_unrec_un.stderr)
            self.assertIn("Check -Target or remove the directory manually if intended.", _unwrap_ps_stderr(r_ps_unrec_un.stderr))

            missing_src = base / "no-such-source"
            r_sh_miss = subprocess.run(
                ["bash", str(install_sh), "--source", str(missing_src), "--target", str(base / "miss-sh")],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            r_ps_miss = ps_helper._run_ps(ps, xdg, "-Source", str(missing_src), "-Target", str(base / "miss-ps"))
            self.assertEqual(r_sh_miss.returncode, r_ps_miss.returncode)
            self.assertIn("Source path does not exist:", r_sh_miss.stderr)
            self.assertIn("Source path does not exist:", _unwrap_ps_stderr(r_ps_miss.stderr))

            r_sh_root = subprocess.run(
                ["bash", str(install_sh), "--uninstall", "--target", "/"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            r_ps_root = ps_helper._run_ps(ps, xdg, "-Uninstall", "-Target", "/")
            self.assertEqual(r_sh_root.returncode, r_ps_root.returncode)
            self.assertIn("Refusing unsafe target path:", r_sh_root.stderr)
            self.assertIn("Refusing unsafe target path:", _unwrap_ps_stderr(r_ps_root.stderr))


if __name__ == "__main__":
    unittest.main()
