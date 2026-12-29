"""Tests for opt-in Linux/Zed/Okular native PDF navigation (#43)."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import checklist, markdown_lint, native_pdf, synthesis  # noqa: E402
from tests.publication_fixture import review_for_publication  # noqa: E402


class TestNativePdfUri(unittest.TestCase):
    """Seam 1: URI construction, strict parsing, and localized Markdown action labels."""

    def test_build_and_parse_valid_uri_with_spaces_brackets_and_nested_path(self) -> None:
        uri = native_pdf.build_native_pdf_uri(
            "subj-abc123def456",
            "Notes/Lecture Notes [Series A].pdf",
            2,
        )
        self.assertEqual(
            uri,
            "study-plan-pdf://open?subject=subj-abc123def456&file=Notes/Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=2",
        )
        parsed = native_pdf.parse_native_pdf_uri(uri, strict_encoding=True)
        self.assertEqual(parsed.subject_id, "subj-abc123def456")
        self.assertEqual(parsed.rel_file, "Notes/Lecture Notes [Series A].pdf")
        self.assertEqual(parsed.page, 2)

    def test_format_native_pdf_action_md_localized_labels(self) -> None:
        en = native_pdf.format_native_pdf_action_md(
            "subj-abc123", "Lecture Notes [Series A].pdf", 2, lang="english"
        )
        fr = native_pdf.format_native_pdf_action_md(
            "subj-abc123", "Lecture Notes [Series A].pdf", 6, lang="french"
        )
        ar = native_pdf.format_native_pdf_action_md(
            "subj-abc123", "Final Exam [Set B].pdf", 4, lang="arabic"
        )
        self.assertEqual(
            en,
            "[Open p. 2 in Okular](study-plan-pdf://open?subject=subj-abc123&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=2)",
        )
        self.assertEqual(
            fr,
            "[Ouvrir p. 6 dans Okular](study-plan-pdf://open?subject=subj-abc123&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=6)",
        )
        self.assertEqual(
            ar,
            "[فتح ص. 4 في Okular](study-plan-pdf://open?subject=subj-abc123&file=Final%20Exam%20%5BSet%20B%5D.pdf&page=4)",
        )

    def test_parse_rejects_malformed_or_unsafe_uris(self) -> None:
        bad_uris = [
            "",
            "okular://open?subject=subj-1&file=a.pdf&page=1",
            "file:///tmp/a.pdf",
            "http://open?subject=subj-1&file=a.pdf&page=1",
            "STUDY-PLAN-PDF://open?subject=subj-1&file=a.pdf&page=1",
            "study-plan-pdf://other?subject=subj-1&file=a.pdf&page=1",
            "study-plan-pdf://user@open?subject=subj-1&file=a.pdf&page=1",
            "study-plan-pdf://open:8080?subject=subj-1&file=a.pdf&page=1",
            "study-plan-pdf://open/extra?subject=subj-1&file=a.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a.pdf&page=1#frag",
            "study-plan-pdf://open?subject=subj-1&file=a.pdf&page=1#",
            "study-plan-pdf://open?subject=subj-1&file=a.pdf&page=1&extra=1",
            "study-plan-pdf://open?subject=subj-1&subject=subj-2&file=a.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a.pdf",
            "study-plan-pdf://open?subject=../bad&file=a.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a.md&page=1",
            "study-plan-pdf://open?subject=subj-1&file=.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=../escape.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=%2E%2E/escape.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=.exam-prep/secret.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=/etc/passwd.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a%5Cb.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a%20b.pdf&page=0",
            "study-plan-pdf://open?subject=subj-1&file=a.pdf&page=-1",
            "study-plan-pdf://open?subject=subj-1&file=a.pdf&page=+1",
            "study-plan-pdf://open?subject=subj-1&file=a.pdf&page=01",
            "study-plan-pdf://open?subject=subj-1&file=a.pdf&page=abc",
            "study-plan-pdf://open?subject=subj-1&file=a.pdf&page=٢",
            "study-plan-pdf://open?subject=subj-1&file=a%ZZ.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a b.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a%3Bid.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=%24%28id%29.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=%60id%60.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a%7Cb.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a%26b.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a%3Eb.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a%00.pdf&page=1",
            "study-plan-pdf://open?subject=subj-1&file=a//b.pdf&page=1",
        ]
        for uri in bad_uris:
            with self.subTest(uri=uri):
                with self.assertRaises(native_pdf.NativePdfError):
                    native_pdf.parse_native_pdf_uri(uri)


def _write_exec_script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8", newline="\n")
    os.chmod(path, 0o700)
    return path


class _IsolatedNativeEnv:
    """Isolated XDG/HOME/PATH test sandbox that never touches real host settings."""

    def __init__(
        self,
        tmp_root: Path,
        *,
        include_okular: bool = True,
        include_pdfinfo: bool = True,
        include_xdg_mime: bool = True,
        include_update_db: bool = True,
        include_notify: bool = True,
    ) -> None:
        self.root = tmp_root
        self.home = tmp_root / "home"
        self.config_home = tmp_root / "config"
        self.data_home = tmp_root / "data"
        self.bin_dir = tmp_root / "fake-bin"
        self.logs_dir = tmp_root / "logs"
        for d in (self.home, self.config_home, self.data_home, self.bin_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.okular_log = self.logs_dir / "okular.jsonl"
        self.notify_log = self.logs_dir / "notify.jsonl"
        self.update_db_log = self.logs_dir / "update-desktop-database.jsonl"
        self.pages_map_path = self.logs_dir / "pdfinfo-pages.json"
        self.pages_map_path.write_text("{}\n", encoding="utf-8")

        self.mimeapps_path = self.config_home / "mimeapps.list"
        self.mimeapps_path.write_text(
            "[Default Applications]\n"
            "application/pdf=org.kde.okular.desktop\n"
            "x-scheme-handler/okular=study-qa-okular.desktop\n",
            encoding="utf-8",
            newline="\n",
        )

        if include_okular:
            _write_exec_script(
                self.bin_dir / "okular",
                (
                    "import json, sys\n"
                    f"log = {str(self.okular_log)!r}\n"
                    "with open(log, 'a', encoding='utf-8') as f:\n"
                    "    f.write(json.dumps(sys.argv) + '\\n')\n"
                ),
            )
        if include_pdfinfo:
            _write_exec_script(
                self.bin_dir / "pdfinfo",
                (
                    "import json, sys\n"
                    f"cfg = json.loads(open({str(self.pages_map_path)!r}, encoding='utf-8').read())\n"
                    "args = [a for a in sys.argv[1:] if a != '--']\n"
                    "target = args[-1] if args else ''\n"
                    "val = cfg.get(target, cfg.get('*', 8))\n"
                    "if isinstance(val, dict):\n"
                    "    if val.get('stderr'):\n"
                    "        sys.stderr.write(val['stderr'])\n"
                    "    if val.get('stdout'):\n"
                    "        sys.stdout.write(val['stdout'])\n"
                    "    sys.exit(int(val.get('rc', 1)))\n"
                    "print(f'Pages:          {val}')\n"
                ),
            )
        if include_xdg_mime:
            _write_exec_script(
                self.bin_dir / "xdg-mime",
                (
                    "import os, sys\n"
                    "from pathlib import Path\n"
                    "cfg = Path(os.environ['XDG_CONFIG_HOME']) / 'mimeapps.list'\n"
                    "args = sys.argv[1:]\n"
                    "if len(args) == 3 and args[0] == 'query' and args[1] == 'default':\n"
                    "    mime = args[2]\n"
                    "    if cfg.is_file():\n"
                    "        in_def = False\n"
                    "        for ln in cfg.read_text(encoding='utf-8').splitlines():\n"
                    "            s = ln.strip()\n"
                    "            if s.startswith('['):\n"
                    "                in_def = (s == '[Default Applications]')\n"
                    "            elif in_def and '=' in s:\n"
                    "                k, v = s.split('=', 1)\n"
                    "                if k.strip() == mime:\n"
                    "                    print(v.strip().split(';')[0])\n"
                    "                    sys.exit(0)\n"
                    "    sys.exit(0)\n"
                    "if len(args) == 3 and args[0] == 'default':\n"
                    "    desktop, mime = args[1], args[2]\n"
                    "    lines = cfg.read_text(encoding='utf-8').splitlines() if cfg.is_file() else []\n"
                    "    out = []\n"
                    "    in_def = False\n"
                    "    seen_def = False\n"
                    "    replaced = False\n"
                    "    for ln in lines:\n"
                    "        s = ln.strip()\n"
                    "        if s.startswith('['):\n"
                    "            if in_def and not replaced:\n"
                    "                out.append(f'{mime}={desktop}')\n"
                    "                replaced = True\n"
                    "            in_def = (s == '[Default Applications]')\n"
                    "            if in_def:\n"
                    "                seen_def = True\n"
                    "            out.append(ln)\n"
                    "        elif in_def and '=' in s and s.split('=', 1)[0].strip() == mime:\n"
                    "            out.append(f'{mime}={desktop}')\n"
                    "            replaced = True\n"
                    "        else:\n"
                    "            out.append(ln)\n"
                    "    if not seen_def:\n"
                    "        out.append('[Default Applications]')\n"
                    "        out.append(f'{mime}={desktop}')\n"
                    "    elif in_def and not replaced:\n"
                    "        out.append(f'{mime}={desktop}')\n"
                    "    cfg.parent.mkdir(parents=True, exist_ok=True)\n"
                    "    cfg.write_text('\\n'.join(out) + '\\n', encoding='utf-8')\n"
                    "    sys.exit(0)\n"
                    "sys.exit(1)\n"
                ),
            )
        if include_update_db:
            _write_exec_script(
                self.bin_dir / "update-desktop-database",
                (
                    "import json, sys\n"
                    f"log = {str(self.update_db_log)!r}\n"
                    "with open(log, 'a', encoding='utf-8') as f:\n"
                    "    f.write(json.dumps(sys.argv) + '\\n')\n"
                ),
            )
        if include_notify:
            _write_exec_script(
                self.bin_dir / "notify-send",
                (
                    "import json, sys\n"
                    f"log = {str(self.notify_log)!r}\n"
                    "with open(log, 'a', encoding='utf-8') as f:\n"
                    "    f.write(json.dumps(sys.argv) + '\\n')\n"
                ),
            )

        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.config_home),
            "XDG_DATA_HOME": str(self.data_home),
            "PATH": str(self.bin_dir),
            "STUDY_PLAN_PYTHON": sys.executable,
        }

    def set_pdfinfo_map(self, mapping: dict) -> None:
        self.pages_map_path.write_text(json.dumps(mapping), encoding="utf-8")

    def create_subject(self, name: str, files: list[str], *, subject_id: str | None = None) -> Path:
        subj = self.root / name
        subj.mkdir(parents=True, exist_ok=True)
        ep = subj / ".exam-prep"
        ep.mkdir(mode=0o700, parents=True, exist_ok=True)
        inv_files = {}
        for rel in files:
            target = subj / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"%PDF-1.4\n%fake\n")
            inv_files[rel] = {"role": "course", "sha256": "0" * 64}
        (ep / "inventory.json").write_text(
            json.dumps({"schema_version": "1.2.0", "files": inv_files}, indent=2) + "\n",
            encoding="utf-8",
        )
        if subject_id is not None:
            (ep / "state.json").write_text(
                json.dumps(
                    {
                        "schema_version": "1.2.0",
                        "subject_id": subject_id,
                        "subject_name": name,
                        "subject_root": subj.resolve().as_posix(),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        return subj


@unittest.skipUnless(sys.platform.startswith("linux"), "Desktop setup requires Linux")
class TestNativePdfLifecycle(unittest.TestCase):
    """Seam 2: setup, register/relink, unregister, uninstall, status, conflicts, and tool absence."""

    def test_setup_register_multiple_subjects_repeated_cycles_and_uninstall_preserve_existing_handlers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            subj_a = sandbox.create_subject("math-a", ["Lecture Notes [Series A].pdf"])
            subj_b = sandbox.create_subject("physics-b", ["Quantum [Ch 1].pdf"])

            # Repeated setup is idempotent
            res1 = native_pdf.setup_native_pdf(env=sandbox.env)
            res2 = native_pdf.setup_native_pdf(env=sandbox.env)
            self.assertTrue(res1["ok"])
            self.assertTrue(res2["ok"])

            launcher = sandbox.home / ".local" / "bin" / "study-plan-pdf-open"
            desktop = sandbox.data_home / "applications" / "study-plan-pdf.desktop"
            self.assertTrue(launcher.is_file())
            self.assertEqual(stat.S_IMODE(launcher.stat().st_mode), 0o700)
            self.assertIn(native_pdf.MANAGED_LAUNCHER_MARKER, launcher.read_text(encoding="utf-8"))
            self.assertTrue(desktop.is_file())
            desktop_text = desktop.read_text(encoding="utf-8")
            self.assertIn("NoDisplay=true", desktop_text)
            self.assertIn("Terminal=false", desktop_text)
            self.assertIn("MimeType=x-scheme-handler/study-plan-pdf;", desktop_text)
            self.assertIn(" -I ", desktop_text)
            self.assertIn(native_pdf.MANAGED_DESKTOP_MARKER, desktop_text)

            # Pre-existing associations untouched
            mimeapps_text = sandbox.mimeapps_path.read_text(encoding="utf-8")
            self.assertIn("application/pdf=org.kde.okular.desktop", mimeapps_text)
            self.assertIn("x-scheme-handler/okular=study-qa-okular.desktop", mimeapps_text)
            self.assertIn("x-scheme-handler/study-plan-pdf=study-plan-pdf.desktop", mimeapps_text)

            # Register two distinct subjects concurrently
            reg_a = native_pdf.register_subject(subj_a, env=sandbox.env)
            state = json.loads((subj_a / ".exam-prep/state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["phase"], "init")
            reg_b = native_pdf.register_subject(subj_b, env=sandbox.env)
            self.assertTrue(reg_a["ok"])
            self.assertTrue(reg_b["ok"])
            self.assertNotEqual(reg_a["subject_id"], reg_b["subject_id"])
            self.assertTrue(native_pdf.is_subject_registered(reg_a["subject_id"], env=sandbox.env))
            self.assertTrue(native_pdf.is_subject_registered(reg_b["subject_id"], env=sandbox.env))

            registry_path = sandbox.config_home / "study-plan" / "native-pdf.json"
            self.assertEqual(stat.S_IMODE(registry_path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(registry_path.parent.stat().st_mode), 0o700)

            # Status reports both subjects and preserved associations
            st = native_pdf.native_pdf_status(env=sandbox.env)
            self.assertEqual(st["scheme_handler"], "study-plan-pdf.desktop")
            self.assertEqual(st["pdf_default"], "org.kde.okular.desktop")
            self.assertEqual(st["okular_scheme_handler"], "study-qa-okular.desktop")
            self.assertEqual(len(st["registered_subjects"]), 2)
            self.assertTrue(all(s["valid"] for s in st["registered_subjects"]))

            # Unregister subject A only; subject B and handler stay intact
            unreg_a = native_pdf.unregister_subject(root=subj_a, env=sandbox.env)
            self.assertTrue(unreg_a["ok"])
            self.assertFalse(native_pdf.is_subject_registered(reg_a["subject_id"], env=sandbox.env))
            self.assertTrue(native_pdf.is_subject_registered(reg_b["subject_id"], env=sandbox.env))
            state_a = json.loads((subj_a / ".exam-prep" / "state.json").read_text(encoding="utf-8"))
            self.assertFalse(state_a.get("native_pdf_enabled", False))
            self.assertTrue(launcher.is_file())
            self.assertTrue(desktop.is_file())

            # Repeated unregister is idempotent
            self.assertTrue(native_pdf.unregister_subject(root=subj_a, env=sandbox.env)["ok"])

            # Uninstall removes managed files and our scheme entry only
            un1 = native_pdf.uninstall_native_pdf(env=sandbox.env)
            un2 = native_pdf.uninstall_native_pdf(env=sandbox.env)
            self.assertTrue(un1["ok"])
            self.assertTrue(un2["ok"])
            self.assertFalse(launcher.exists())
            self.assertFalse(desktop.exists())
            self.assertFalse(registry_path.exists())
            mimeapps_after = sandbox.mimeapps_path.read_text(encoding="utf-8")
            self.assertNotIn("x-scheme-handler/study-plan-pdf", mimeapps_after)
            self.assertIn("application/pdf=org.kde.okular.desktop", mimeapps_after)
            self.assertIn("x-scheme-handler/okular=study-qa-okular.desktop", mimeapps_after)

            # Re-setup after uninstall works cleanly
            self.assertTrue(native_pdf.setup_native_pdf(env=sandbox.env)["ok"])
            self.assertTrue(launcher.is_file())
            self.assertTrue(desktop.is_file())

    def test_setup_refuses_same_id_without_managed_local_desktop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            binding = "[Default Applications]\nx-scheme-handler/study-plan-pdf=study-plan-pdf.desktop\n"
            sandbox.mimeapps_path.write_text(binding, encoding="utf-8")
            with self.assertRaises(native_pdf.NativePdfError):
                native_pdf.setup_native_pdf(env=sandbox.env)
            self.assertEqual(sandbox.mimeapps_path.read_text(encoding="utf-8"), binding)
            self.assertFalse((sandbox.data_home / "applications/study-plan-pdf.desktop").exists())
            self.assertFalse((sandbox.home / ".local/bin/study-plan-pdf-open").exists())

    def test_uninstall_removes_kde_associations_only_for_managed_desktop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            native_pdf.setup_native_pdf(env=sandbox.env)
            entry = "x-scheme-handler/study-plan-pdf=study-plan-pdf.desktop"
            with sandbox.mimeapps_path.open("a", encoding="utf-8") as stream:
                stream.write(f"\n[Added Associations]\n{entry};other.desktop;\n")
            native_pdf.uninstall_native_pdf(env=sandbox.env)
            remaining = sandbox.mimeapps_path.read_text(encoding="utf-8")
            self.assertNotIn("study-plan-pdf.desktop", remaining)
            self.assertIn("x-scheme-handler/study-plan-pdf=other.desktop", remaining)

            desktop = sandbox.data_home / "applications" / "study-plan-pdf.desktop"
            desktop.write_text("[Desktop Entry]\nName=Foreign\n", encoding="utf-8")
            foreign = f"[Default Applications]\n{entry}\n"
            sandbox.mimeapps_path.write_text(foreign, encoding="utf-8")
            native_pdf.uninstall_native_pdf(env=sandbox.env)
            self.assertEqual(sandbox.mimeapps_path.read_text(encoding="utf-8"), foreign)
            self.assertTrue(desktop.is_file())

    def test_setup_refuses_when_okular_or_pdfinfo_missing(self) -> None:
        for missing_tool, kwargs in (
            ("okular", {"include_okular": False}),
            ("pdfinfo", {"include_pdfinfo": False}),
        ):
            with self.subTest(missing=missing_tool), tempfile.TemporaryDirectory() as td:
                sandbox = _IsolatedNativeEnv(Path(td), **kwargs)
                before_mime = sandbox.mimeapps_path.read_text(encoding="utf-8")
                with self.assertRaises(native_pdf.NativePdfError) as ctx:
                    native_pdf.setup_native_pdf(env=sandbox.env)
                self.assertEqual(ctx.exception.exit_code, native_pdf.EXIT_MISSING_TOOL)
                self.assertIn(missing_tool, ctx.exception.message.lower())
                self.assertIn("portable", ctx.exception.message.lower())
                self.assertFalse((sandbox.home / ".local" / "bin" / "study-plan-pdf-open").exists())
                self.assertFalse((sandbox.data_home / "applications" / "study-plan-pdf.desktop").exists())
                self.assertEqual(sandbox.mimeapps_path.read_text(encoding="utf-8"), before_mime)

    def test_setup_refuses_foreign_handler_and_unmanaged_files_without_modifying_anything(self) -> None:
        # 1) Foreign scheme handler
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            sandbox.mimeapps_path.write_text(
                "[Default Applications]\n"
                "application/pdf=org.kde.okular.desktop\n"
                "x-scheme-handler/study-plan-pdf=foreign-viewer.desktop\n",
                encoding="utf-8",
            )
            before = sandbox.mimeapps_path.read_text(encoding="utf-8")
            with self.assertRaises(native_pdf.NativePdfError) as ctx:
                native_pdf.setup_native_pdf(env=sandbox.env)
            self.assertEqual(ctx.exception.exit_code, native_pdf.EXIT_CONFLICT)
            self.assertEqual(sandbox.mimeapps_path.read_text(encoding="utf-8"), before)
            self.assertFalse((sandbox.home / ".local" / "bin" / "study-plan-pdf-open").exists())
            # Uninstall must also never remove a foreign scheme binding
            native_pdf.uninstall_native_pdf(env=sandbox.env)
            self.assertEqual(sandbox.mimeapps_path.read_text(encoding="utf-8"), before)

        # 2) Unmanaged launcher file
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            launcher = sandbox.home / ".local" / "bin" / "study-plan-pdf-open"
            launcher.parent.mkdir(parents=True, exist_ok=True)
            launcher.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")
            with self.assertRaises(native_pdf.NativePdfError) as ctx:
                native_pdf.setup_native_pdf(env=sandbox.env)
            self.assertEqual(ctx.exception.exit_code, native_pdf.EXIT_CONFLICT)
            self.assertEqual(launcher.read_text(encoding="utf-8"), "#!/bin/sh\necho custom\n")
            native_pdf.uninstall_native_pdf(env=sandbox.env)
            self.assertTrue(launcher.is_file())

        # 3) Unmanaged desktop file
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            desktop = sandbox.data_home / "applications" / "study-plan-pdf.desktop"
            desktop.parent.mkdir(parents=True, exist_ok=True)
            desktop.write_text("[Desktop Entry]\nName=Custom\n", encoding="utf-8")
            with self.assertRaises(native_pdf.NativePdfError) as ctx:
                native_pdf.setup_native_pdf(env=sandbox.env)
            self.assertEqual(ctx.exception.exit_code, native_pdf.EXIT_CONFLICT)
            self.assertEqual(desktop.read_text(encoding="utf-8"), "[Desktop Entry]\nName=Custom\n")
            native_pdf.uninstall_native_pdf(env=sandbox.env)
            self.assertTrue(desktop.is_file())

    def test_setup_refuses_symlink_mimeapps_and_rolls_back_on_xdg_mime_failure(self) -> None:
        # Symlinked mimeapps.list refused cleanly without modifying anything
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sandbox = _IsolatedNativeEnv(tmp)
            real_mime = tmp / "real-mimeapps.list"
            sandbox.mimeapps_path.rename(real_mime)
            sandbox.mimeapps_path.symlink_to(real_mime)
            with self.assertRaises(native_pdf.NativePdfError) as ctx:
                native_pdf.setup_native_pdf(env=sandbox.env)
            self.assertEqual(ctx.exception.exit_code, native_pdf.EXIT_CONFLICT)
            self.assertTrue(sandbox.mimeapps_path.is_symlink())
            self.assertFalse((sandbox.home / ".local" / "bin" / "study-plan-pdf-open").exists())

        # Failing xdg-mime rolls back newly created launcher and desktop entry
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            _write_exec_script(
                sandbox.bin_dir / "xdg-mime",
                (
                    "import sys\n"
                    "if len(sys.argv) >= 2 and sys.argv[1] == 'query':\n"
                    "    sys.exit(0)\n"
                    "sys.stderr.write('simulated xdg-mime failure\\n')\n"
                    "sys.exit(1)\n"
                ),
            )
            with self.assertRaises(native_pdf.NativePdfError) as ctx:
                native_pdf.setup_native_pdf(env=sandbox.env)
            self.assertEqual(ctx.exception.exit_code, native_pdf.EXIT_LAUNCH_FAILED)
            self.assertFalse((sandbox.home / ".local" / "bin" / "study-plan-pdf-open").exists())
            self.assertFalse((sandbox.data_home / "applications" / "study-plan-pdf.desktop").exists())

    def test_register_does_not_mutate_state_when_registry_is_unsafe_and_desktop_exec_escapes_percent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sandbox = _IsolatedNativeEnv(tmp)
            subj = sandbox.create_subject("math", ["Notes.pdf"], subject_id="subj-keep123")
            state_path = subj / ".exam-prep" / "state.json"
            state_before = state_path.read_text(encoding="utf-8")

            reg_path = sandbox.config_home / "study-plan" / "native-pdf.json"
            reg_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            reg_path.write_text('{"schema_version": 1, "subjects": {}}\n', encoding="utf-8")
            os.chmod(reg_path, 0o664)

            with self.assertRaises(native_pdf.NativePdfError) as ctx:
                native_pdf.register_subject(subj, env=sandbox.env)
            self.assertEqual(ctx.exception.exit_code, native_pdf.EXIT_UNAUTHORIZED)
            self.assertEqual(state_path.read_text(encoding="utf-8"), state_before)

            # Desktop Exec quoting escapes '%' as '%%' and quotes spaces in python_bin
            pct_env = dict(sandbox.env)
            pct_env["STUDY_PLAN_NATIVE_BIN_DIR"] = str(tmp / "bin%20dir")
            pct_env["STUDY_PLAN_PYTHON"] = "/opt/my python/python3"
            native_pdf.setup_native_pdf(env=pct_env)
            desktop_text = (sandbox.data_home / "applications" / "study-plan-pdf.desktop").read_text(encoding="utf-8")
            self.assertIn('Exec="/opt/my python/python3" -I "', desktop_text)
            self.assertIn("bin%%20dir/study-plan-pdf-open", desktop_text)


@unittest.skipUnless(sys.platform.startswith("linux"), "Desktop setup requires Linux")
class TestNativePdfRuntimeOpen(unittest.TestCase):
    """Seam 3: Runtime validation, exact argv dispatch, security boundaries, and folder moves."""

    def _run_launcher(self, sandbox: _IsolatedNativeEnv, *args: str) -> subprocess.CompletedProcess[str]:
        launcher = sandbox.home / ".local" / "bin" / "study-plan-pdf-open"
        return subprocess.run(
            [sys.executable, "-I", str(launcher), *args],
            env=sandbox.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _okular_calls(self, sandbox: _IsolatedNativeEnv) -> list[list[str]]:
        if not sandbox.okular_log.is_file():
            return []
        return [json.loads(line) for line in sandbox.okular_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _notify_calls(self, sandbox: _IsolatedNativeEnv) -> list[list[str]]:
        if not sandbox.notify_log.is_file():
            return []
        return [json.loads(line) for line in sandbox.notify_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_launcher_dispatches_exact_okular_argv_for_spaces_brackets_and_pages_2_6_4(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            subj = sandbox.create_subject(
                "applied-math",
                ["Lecture Notes [Series A].pdf", "Final Exam [Set B].pdf"],
            )
            notes_pdf = (subj / "Lecture Notes [Series A].pdf").resolve()
            exam_pdf = (subj / "Final Exam [Set B].pdf").resolve()
            sandbox.set_pdfinfo_map({str(notes_pdf): 8, str(exam_pdf): 5})

            native_pdf.setup_native_pdf(env=sandbox.env)
            reg = native_pdf.register_subject(subj, env=sandbox.env)
            sid = reg["subject_id"]

            uris = [
                native_pdf.build_native_pdf_uri(sid, "Lecture Notes [Series A].pdf", 2),
                native_pdf.build_native_pdf_uri(sid, "Lecture Notes [Series A].pdf", 6),
                native_pdf.build_native_pdf_uri(sid, "Final Exam [Set B].pdf", 4),
            ]
            for uri in uris:
                proc = self._run_launcher(sandbox, uri)
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)

            calls = self._okular_calls(sandbox)
            okular_bin = str(sandbox.bin_dir / "okular")
            self.assertEqual(
                calls,
                [
                    [okular_bin, "--page", "2", str(notes_pdf)],
                    [okular_bin, "--page", "6", str(notes_pdf)],
                    [okular_bin, "--page", "4", str(exam_pdf)],
                ],
            )
            for argv in calls:
                self.assertNotIn("--unique", argv)

    def test_launcher_accepts_kde_and_journal_file_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            name = "Lecture Notes [Series A].pdf"
            root = sandbox.create_subject("math", [name])
            pdf = str((root / name).resolve())
            sandbox.set_pdfinfo_map({pdf: 8})
            native_pdf.setup_native_pdf(env=sandbox.env)
            sid = native_pdf.register_subject(root, env=sandbox.env)["subject_id"]
            for file_arg in (
                "Lecture%20Notes%20%5BSeries%20A%5D.pdf",
                "Lecture Notes %5BSeries A%5D.pdf",
                "Lecture Notes [Series A].pdf",
                "Lecture Notes%20%5BSeries%20A%5D.pdf",
            ):
                with self.subTest(file_arg=file_arg):
                    uri = f"study-plan-pdf://open?subject={sid}&file={file_arg}&page=2"
                    proc = self._run_launcher(sandbox, uri)
                    self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                    self.assertEqual(
                        self._okular_calls(sandbox)[-1],
                        [str(sandbox.bin_dir / "okular"), "--page", "2", pdf],
                    )

    def test_desktop_spaces_do_not_relax_other_runtime_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            root = sandbox.create_subject("math", ["Lecture Notes.pdf"])
            sandbox.set_pdfinfo_map({str((root / "Lecture Notes.pdf").resolve()): 8})
            native_pdf.setup_native_pdf(env=sandbox.env)
            sid = native_pdf.register_subject(root, env=sandbox.env)["subject_id"]
            uri = f"study-plan-pdf://open?subject={sid}&file=Lecture Notes.pdf&page=2"
            with self.assertRaises(native_pdf.NativePdfError):
                native_pdf.parse_native_pdf_uri(uri)
            for bad in (
                uri.replace("open?", "open ?"),
                uri.replace(sid, sid + " "),
                uri.replace("file=", "file ="),
                uri.replace("page=2", "page= 2"),
                uri.replace(" ", "\t"),
                uri.replace(" ", "\n"),
                uri.replace(" ", "\u00a0"),
                uri.replace("Notes", "%ZZNotes"),
                uri.replace("Lecture", "%2E%2E/Lecture"),
                uri.replace("Lecture", "Other"),
                uri.replace("Lecture", "Lecture;"),
                uri.replace("page=2", "page=9"),
                uri + "&file=Lecture Notes.pdf",
            ):
                with self.subTest(bad=bad):
                    self.assertNotEqual(self._run_launcher(sandbox, bad).returncode, 0)
            self.assertEqual(self._okular_calls(sandbox), [])

    def test_launcher_rejects_missing_or_extra_cli_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            subj = sandbox.create_subject("math", ["Notes.pdf"])
            native_pdf.setup_native_pdf(env=sandbox.env)
            sid = native_pdf.register_subject(subj, env=sandbox.env)["subject_id"]
            uri = native_pdf.build_native_pdf_uri(sid, "Notes.pdf", 1)

            proc_none = self._run_launcher(sandbox)
            proc_extra = self._run_launcher(sandbox, uri, "--extra-arg")
            self.assertEqual(proc_none.returncode, native_pdf.EXIT_INVALID_ARGS)
            self.assertEqual(proc_extra.returncode, native_pdf.EXIT_INVALID_ARGS)
            self.assertEqual(self._okular_calls(sandbox), [])

    def test_security_rejections_authorization_inventory_symlinks_perms_and_cross_subject(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sandbox = _IsolatedNativeEnv(tmp)
            subj_a = sandbox.create_subject("subj-a", ["Notes.pdf", "Sub/Lecture.pdf"])
            subj_b = sandbox.create_subject("subj-b", ["Other.pdf"])
            outside_pdf = tmp / "outside-secret.pdf"
            outside_pdf.write_bytes(b"%PDF-1.4\n%outside\n")

            native_pdf.setup_native_pdf(env=sandbox.env)
            sid_a = native_pdf.register_subject(subj_a, env=sandbox.env)["subject_id"]
            sid_b = native_pdf.register_subject(subj_b, env=sandbox.env)["subject_id"]

            # 1) Unknown subject
            proc = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri("subj-unknown", "Notes.pdf", 1))
            self.assertEqual(proc.returncode, native_pdf.EXIT_UNAUTHORIZED)

            # 2) Cross-subject file attempt (Other.pdf belongs to subj_b, not subj_a)
            proc = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid_a, "Other.pdf", 1))
            self.assertEqual(proc.returncode, native_pdf.EXIT_UNAUTHORIZED)

            # 3) Uninventoried PDF sitting inside subject root
            (subj_a / "Unlisted.pdf").write_bytes(b"%PDF-1.4\n")
            proc = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid_a, "Unlisted.pdf", 1))
            self.assertEqual(proc.returncode, native_pdf.EXIT_UNAUTHORIZED)

            # 4) Symlinked PDF inside root escaping outside (even if listed in inventory!)
            escape_link = subj_a / "Escape.pdf"
            escape_link.symlink_to(outside_pdf)
            inv_path = subj_a / ".exam-prep" / "inventory.json"
            inv = json.loads(inv_path.read_text(encoding="utf-8"))
            inv["files"]["Escape.pdf"] = {"role": "course"}
            # 5) Symlinked PDF staying inside root
            inside_link = subj_a / "InsideLink.pdf"
            inside_link.symlink_to(subj_a / "Notes.pdf")
            inv["files"]["InsideLink.pdf"] = {"role": "course"}
            # 6) Symlinked subdirectory pointing outside
            outside_dir = tmp / "outside-dir"
            outside_dir.mkdir()
            (outside_dir / "Trap.pdf").write_bytes(b"%PDF-1.4\n")
            (subj_a / "SymDir").symlink_to(outside_dir)
            inv["files"]["SymDir/Trap.pdf"] = {"role": "course"}
            inv_path.write_text(json.dumps(inv), encoding="utf-8")

            for bad_rel in ("Escape.pdf", "InsideLink.pdf", "SymDir/Trap.pdf"):
                with self.subTest(bad_rel=bad_rel):
                    proc = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid_a, bad_rel, 1))
                    self.assertEqual(proc.returncode, native_pdf.EXIT_INVALID_TARGET)

            # 7) Mismatched state.json subject_id
            state_b_path = subj_b / ".exam-prep" / "state.json"
            state_b = json.loads(state_b_path.read_text(encoding="utf-8"))
            state_b["subject_id"] = "subj-tampered999"
            state_b_path.write_text(json.dumps(state_b), encoding="utf-8")
            proc = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid_b, "Other.pdf", 1))
            self.assertEqual(proc.returncode, native_pdf.EXIT_UNAUTHORIZED)

            # 8) Group-writable registry file rejected
            reg_path = sandbox.config_home / "study-plan" / "native-pdf.json"
            os.chmod(reg_path, 0o664)
            proc = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid_a, "Notes.pdf", 1))
            self.assertEqual(proc.returncode, native_pdf.EXIT_UNAUTHORIZED)
            os.chmod(reg_path, 0o600)

            # 9) Symlinked subject root rejected on register AND on open (even if replaced after registration)
            sym_root = tmp / "sym-subj"
            sym_root.symlink_to(subj_a)
            with self.assertRaises(native_pdf.NativePdfError) as ctx:
                native_pdf.register_subject(sym_root, env=sandbox.env)
            self.assertEqual(ctx.exception.exit_code, native_pdf.EXIT_INVALID_TARGET)

            subj_c = sandbox.create_subject("subj-c", ["Paper.pdf"])
            sid_c = native_pdf.register_subject(subj_c, env=sandbox.env)["subject_id"]
            moved_c = tmp / "subj-c-real"
            subj_c.rename(moved_c)
            subj_c.symlink_to(moved_c)
            proc = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid_c, "Paper.pdf", 1))
            self.assertEqual(proc.returncode, native_pdf.EXIT_INVALID_TARGET)

            # 10) Symlinked inventory.json and symlinked registry file rejected
            subj_d = sandbox.create_subject("subj-d", ["Doc.pdf"])
            sid_d = native_pdf.register_subject(subj_d, env=sandbox.env)["subject_id"]
            real_inv = tmp / "real-inv.json"
            (subj_d / ".exam-prep" / "inventory.json").rename(real_inv)
            (subj_d / ".exam-prep" / "inventory.json").symlink_to(real_inv)
            proc = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid_d, "Doc.pdf", 1))
            self.assertEqual(proc.returncode, native_pdf.EXIT_UNAUTHORIZED)

            real_reg = tmp / "real-reg.json"
            reg_path.rename(real_reg)
            reg_path.symlink_to(real_reg)
            proc = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid_a, "Notes.pdf", 1))
            self.assertEqual(proc.returncode, native_pdf.EXIT_UNAUTHORIZED)
            reg_path.unlink()
            real_reg.rename(reg_path)

            self.assertEqual(self._okular_calls(sandbox), [])

    def test_page_bounds_and_pdfinfo_or_okular_absence_fail_closed_with_safe_notify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sandbox = _IsolatedNativeEnv(Path(td))
            subj = sandbox.create_subject("math", ["Notes.pdf"])
            notes_pdf = (subj / "Notes.pdf").resolve()
            native_pdf.setup_native_pdf(env=sandbox.env)
            sid = native_pdf.register_subject(subj, env=sandbox.env)["subject_id"]

            # Page out of bounds (5 > 3)
            sandbox.set_pdfinfo_map({str(notes_pdf): 3})
            proc_oob = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid, "Notes.pdf", 5))
            self.assertEqual(proc_oob.returncode, native_pdf.EXIT_INVALID_PAGE)

            # Malformed pdfinfo output
            sandbox.set_pdfinfo_map({str(notes_pdf): {"rc": 0, "stdout": "Title: Broken\n"}})
            proc_bad_info = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid, "Notes.pdf", 1))
            self.assertEqual(proc_bad_info.returncode, native_pdf.EXIT_INVALID_PAGE)

            # Non-zero pdfinfo exit (e.g. encrypted/corrupt PDF)
            sandbox.set_pdfinfo_map({str(notes_pdf): {"rc": 1, "stderr": "Command Line Error"}})
            proc_err_info = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid, "Notes.pdf", 1))
            self.assertEqual(proc_err_info.returncode, native_pdf.EXIT_INVALID_PAGE)

            # Missing pdfinfo binary at click time
            sandbox.set_pdfinfo_map({str(notes_pdf): 8})
            (sandbox.bin_dir / "pdfinfo").unlink()
            proc_no_pdfinfo = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid, "Notes.pdf", 1))
            self.assertEqual(proc_no_pdfinfo.returncode, native_pdf.EXIT_MISSING_TOOL)

            # Restore pdfinfo, remove okular at click time -> fail closed, no xdg-open fallback
            _write_exec_script(sandbox.bin_dir / "pdfinfo", "print('Pages: 8')\n")
            (sandbox.bin_dir / "okular").unlink()
            xdg_open_log = sandbox.logs_dir / "xdg-open.log"
            _write_exec_script(
                sandbox.bin_dir / "xdg-open",
                f"open({str(xdg_open_log)!r}, 'a').write('CALLED\\n')\n",
            )
            proc_no_okular = self._run_launcher(sandbox, native_pdf.build_native_pdf_uri(sid, "Notes.pdf", 2))
            self.assertEqual(proc_no_okular.returncode, native_pdf.EXIT_MISSING_TOOL)
            self.assertFalse(xdg_open_log.exists())

            # Verify notify-send received generic text without leaking private filesystem paths
            notifies = self._notify_calls(sandbox)
            self.assertTrue(notifies)
            for call in notifies:
                joined = " ".join(call[1:])
                self.assertNotIn(str(subj), joined)
                self.assertNotIn(str(td), joined)
            self.assertEqual(self._okular_calls(sandbox), [])

    def test_folder_relocation_fails_safely_until_relink_then_same_uri_works(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sandbox = _IsolatedNativeEnv(tmp)
            orig = sandbox.create_subject("orig-folder", ["Lecture Notes [Series A].pdf"])
            native_pdf.setup_native_pdf(env=sandbox.env)
            sid = native_pdf.register_subject(orig, env=sandbox.env)["subject_id"]
            uri = native_pdf.build_native_pdf_uri(sid, "Lecture Notes [Series A].pdf", 2)

            moved = tmp / "relocated" / "new-folder"
            moved.parent.mkdir(parents=True, exist_ok=True)
            orig.rename(moved)
            moved_pdf = (moved / "Lecture Notes [Series A].pdf").resolve()
            sandbox.set_pdfinfo_map({str(moved_pdf): 8})

            # Before relink: fails safely, status flags missing_or_moved
            proc_stale = self._run_launcher(sandbox, uri)
            self.assertEqual(proc_stale.returncode, native_pdf.EXIT_UNAUTHORIZED)
            self.assertEqual(self._okular_calls(sandbox), [])
            st = native_pdf.native_pdf_status(env=sandbox.env)
            self.assertEqual(st["registered_subjects"][0]["status"], "missing_or_moved")

            # After CLI relink: exact same URI opens the moved PDF with zero Markdown edits
            cli_rc = native_pdf.main(["relink", "--root", str(moved)], env=sandbox.env)
            self.assertEqual(cli_rc, 0)
            proc_ok = self._run_launcher(sandbox, uri)
            self.assertEqual(proc_ok.returncode, 0, msg=proc_ok.stderr)
            self.assertEqual(
                self._okular_calls(sandbox),
                [[str(sandbox.bin_dir / "okular"), "--page", "2", str(moved_pdf)]],
            )


class TestNativePdfMarkdownLint(unittest.TestCase):
    """Seam 4: markdown_lint strict validation of study-plan-pdf:// links and format_source_ref_md."""

    def test_reference_definitions_obey_native_link_policy(self) -> None:
        uri = "study-plan-pdf://open?subject=s&file=a.pdf&page=2"
        body = f"[open][ref]\n\n[ref]: {uri}\n"
        for definition in (body, body.replace("[ref]: ", "[ref]:\n  ")):
            with self.subTest(definition=definition):
                self.assertFalse(markdown_lint.lint_markdown(definition)["ok"])
                self.assertTrue(markdown_lint.lint_markdown(definition, allow_native_pdf_links=True)["ok"])
                invalid = definition.replace("page=2", "page=0")
                self.assertFalse(markdown_lint.lint_markdown(invalid, allow_native_pdf_links=True)["ok"])

    def test_lint_rejects_custom_scheme_by_default_and_validates_strictly_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "Lecture Notes [Series A].pdf").write_bytes(b"%PDF-1.4\n")
            (root / "Notes.md").write_text("# Notes\n", encoding="utf-8")

            valid_native_md = (
                "# Applied Mathematics — Study Plan\n"
                "Revision: 1\n\n"
                "- [ ] T01 Read **[Lecture Notes (Series A).pdf](Lecture%20Notes%20%5BSeries%20A%5D.pdf#page=2)** "
                "— Lecture Notes [Series A].pdf, pp. 2–3 · "
                "[Open p. 2 in Okular](study-plan-pdf://open?subject=subj-abc123&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=2)\n"
            )
            # Default portable lint MUST reject custom scheme links
            res_default = markdown_lint.lint_markdown(valid_native_md, doc_name="Applied Mathematics plan.md", root=root)
            self.assertFalse(res_default["ok"])
            self.assertTrue(any(v["code"] == "custom_scheme_link_disallowed" for v in res_default["violations"]))

            # Enabled opt-in lint MUST accept canonical valid study-plan-pdf:// link
            res_opt = markdown_lint.lint_markdown(
                valid_native_md,
                doc_name="Applied Mathematics plan.md",
                root=root,
                allow_native_pdf_links=True,
            )
            self.assertTrue(res_opt["ok"], msg=res_opt["violations"])

            # Enabled opt-in lint MUST still reject foreign schemes, bad hosts, extra params, missing PDFs, page 0
            bad_targets = [
                "study-plan-pdf://[?subject=subj-abc123&file=Notes.pdf&page=2",
                "study-plan-pdf://open?subject=subj-abc123&file=Lecture Notes %5BSeries A%5D.pdf&page=2",
                "study-plan-pdf://open?subject=subj-abc123&file=Lecture Notes [Series A].pdf&page=2",
                "okular://open?subject=subj-abc123&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=2",
                "file:///tmp/Lecture%20Notes%20%5BSeries%20A%5D.pdf",
                "study-plan-pdf://badhost?subject=subj-abc123&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=2",
                "study-plan-pdf://open?subject=subj-abc123&file=Missing.pdf&page=2",
                "study-plan-pdf://open?subject=subj-abc123&file=Notes.md&page=1",
                "study-plan-pdf://open?subject=subj-abc123&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=0",
                "study-plan-pdf://open?subject=subj-abc123&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=2&extra=1",
                "study-plan-pdf://open?subject=subj-abc123&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=2#frag",
            ]
            for target in bad_targets:
                with self.subTest(target=target):
                    body = f"# Plan\n\n- [ ] T01 [Open]({target})\n"
                    res = markdown_lint.lint_markdown(
                        body, doc_name="Applied Mathematics plan.md", root=root, allow_native_pdf_links=True
                    )
                    self.assertFalse(res["ok"])

    def test_format_source_ref_md_emits_native_action_only_for_valid_paged_pdfs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "Final Exam [Set B].pdf").write_bytes(b"%PDF-1.4\n")
            (root / "TD 02.md").write_text("# TD\n", encoding="utf-8")

            # Portable default: no native action
            portable = markdown_lint.format_source_ref_md(
                "Final Exam [Set B].pdf",
                label="2024 exam",
                pages=4,
                exercise="Question 1",
                subpart="Energy bound",
                root=root,
            )
            self.assertNotIn("study-plan-pdf://", portable)

            # Opt-in paged PDF: retains portable link + visible filename/page/locator + trailing native action
            opt_pdf = markdown_lint.format_source_ref_md(
                "Final Exam [Set B].pdf",
                label="2024 exam",
                pages=4,
                exercise="Question 1",
                subpart="Energy bound",
                root=root,
                native_pdf_subject_id="subj-abc123",
            )
            self.assertEqual(
                opt_pdf,
                "[2024 exam](Final%20Exam%20%5BSet%20B%5D.pdf#page=4) — Final Exam [Set B].pdf, p. 4, Question 1, Energy bound"
                " · [Open p. 4 in Okular](study-plan-pdf://open?subject=subj-abc123&file=Final%20Exam%20%5BSet%20B%5D.pdf&page=4)",
            )

            # Pageless PDF: no native action
            pageless = markdown_lint.format_source_ref_md(
                "Final Exam [Set B].pdf",
                label="2024 exam",
                pages=None,
                root=root,
                native_pdf_subject_id="subj-abc123",
            )
            self.assertNotIn("study-plan-pdf://", pageless)

            # Non-PDF (.md): no native action
            non_pdf = markdown_lint.format_source_ref_md(
                "TD 02.md",
                label="TD 02.md",
                pages=2,
                root=root,
                native_pdf_subject_id="subj-abc123",
            )
            self.assertNotIn("study-plan-pdf://", non_pdf)

            # Known page count from .exam-prep/inventory.json bounds both generation and lint
            ep = root / ".exam-prep"
            ep.mkdir(parents=True, exist_ok=True)
            (ep / "inventory.json").write_text(
                json.dumps({"schema_version": "1.2.0", "files": {"Final Exam [Set B].pdf": {"pages": 5}}}) + "\n",
                encoding="utf-8",
            )
            oob_ref = markdown_lint.format_source_ref_md(
                "Final Exam [Set B].pdf",
                label="2024 exam",
                pages=9,
                root=root,
                native_pdf_subject_id="subj-abc123",
            )
            self.assertNotIn("study-plan-pdf://", oob_ref)
            oob_md = (
                "# Plan\n\n- [ ] T01 [Open p. 9 in Okular]"
                "(study-plan-pdf://open?subject=subj-abc123&file=Final%20Exam%20%5BSet%20B%5D.pdf&page=9)\n"
            )
            oob_lint = markdown_lint.lint_markdown(
                oob_md, doc_name="Plan plan.md", root=root, allow_native_pdf_links=True
            )
            self.assertFalse(oob_lint["ok"])
            self.assertTrue(any(v["code"] == "invalid_native_pdf_link" for v in oob_lint["violations"]))


def _build_publishable_subject(root: Path, *, lang: str = "english") -> tuple[dict, dict]:
    """Create a realistic publishable subject with spaces/brackets PDFs, a non-PDF link, and an exam."""
    root.mkdir(parents=True, exist_ok=True)
    ep = root / ".exam-prep"
    (ep / "planning").mkdir(parents=True, exist_ok=True)
    (ep / "synthesis").mkdir(parents=True, exist_ok=True)

    notes_rel = "Lecture Notes [Series A].pdf"
    exam_rel = "Final Exam [Set B].pdf"
    md_rel = "Notes/TD 02 [Orthogonal].md"
    for rel in (notes_rel, exam_rel):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.4\n%fake\n")
    (root / md_rel).parent.mkdir(parents=True, exist_ok=True)
    (root / md_rel).write_text("# TD 02\n", encoding="utf-8")

    (ep / "inventory.json").write_text(
        json.dumps(
            {
                "schema_version": "1.2.0",
                "files": {
                    notes_rel: {"role": "course", "sha256": "1" * 64},
                    exam_rel: {"role": "exam", "sha256": "2" * 64},
                    md_rel: {"role": "td_tp", "sha256": "3" * 64},
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (ep / "student-profile.json").write_text(
        json.dumps(
            {
                "schema_version": "1.2.0",
                "module_name": "Applied Mathematics",
                "subject": "Applied Mathematics",
                "output_language": lang,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (ep / "state.json").write_text(
        json.dumps(
            {
                "schema_version": "1.2.0",
                "subject_id": "subj-aa11bb22cc33",
                "subject_name": "Applied Mathematics",
                "subject_root": root.resolve().as_posix(),
                "input_revision": 1,
                "output_revision": 0,
                "gate_revision": 1,
                "phase": "publish",
                "status": "active",
                "execution": "autonomous",
                "approvals": {},
                "attempt_ids": [],
                "owner_role": "parent",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    study_plan = {
        "schema_version": "1.2.0",
        "output_language": lang,
        "core_topics": [
            {
                "topic_id": "t_spectral",
                "title": "Spectral Inequalities",
                "recurrence": {"present_sittings": 1, "readable_sittings": 1},
                "question_types": [{"family_id": "f_energy", "label": "Energy bound", "present_sittings": 1}],
                "tasks": [
                    {
                        "id": "T01",
                        "task_key": "read:t_spectral:sum_of_squares",
                        "kind": "read",
                        "topic_id": "t_spectral",
                        "title": "Sum of squares",
                        "passage_label": "Sum of squares",
                        "source_locator": notes_rel,
                        "pages": [2, 3],
                        "justification": {"needed_by_task_ids": ["T03"]},
                        "notes": ["Formula: `∑ k² = n(n + 1)(2n + 1)⁄6`."],
                    },
                    {
                        "id": "T02",
                        "task_key": "read:t_spectral:symmetric_matrices",
                        "kind": "read",
                        "topic_id": "t_spectral",
                        "title": "Symmetric matrices",
                        "passage_label": "Symmetric matrices",
                        "source_locator": notes_rel,
                        "pages": [6, 7],
                        "justification": {"needed_by_task_ids": ["T03"]},
                    },
                    {
                        "id": "T03",
                        "task_key": "exam:f_energy:q1",
                        "kind": "exam_practice",
                        "topic_id": "t_spectral",
                        "title": "Energy bound",
                        "family_label": "Energy bound",
                        "source_locator": exam_rel,
                        "year": 2024,
                        "pages": 4,
                        "exercise": "Question 1",
                    },
                    {
                        "id": "T04",
                        "task_key": "td_tp:t_spectral:orthogonal",
                        "kind": "td_tp",
                        "topic_id": "t_spectral",
                        "title": "Orthogonal worksheet",
                        "exercise_label": "Orthogonal worksheet",
                        "source_locator": md_rel,
                        "pages": 1,
                    },
                    {
                        "id": "T05",
                        "task_key": "read:t_spectral:overview",
                        "kind": "read",
                        "topic_id": "t_spectral",
                        "title": "Overview without page",
                        "passage_label": "Overview without page",
                        "source_locator": notes_rel,
                        "justification": {"needed_by_task_ids": ["T03"]},
                    },
                ],
            }
        ],
        "optional_topics": [],
        "tasks": [],
        "optional_tasks": [],
    }
    study_plan["tasks"] = list(study_plan["core_topics"][0]["tasks"])
    study_plan["task_id_map"] = {t["task_key"]: t["id"] for t in study_plan["tasks"]}

    synthesis_products = {
        "question_bank": {
            "assessments": [
                {
                    "sitting_id": "exam_2024",
                    "canonical_assessment_id": "exam_2024",
                    "year": 2024,
                    "assessment_type": "final",
                    "readability": "readable",
                    "source_locator": exam_rel,
                    "statement_sources": [exam_rel],
                }
            ],
            "questions": [
                {
                    "canonical_id": "q1",
                    "sitting_id": "exam_2024",
                    "year": 2024,
                    "family_id": "f_energy",
                    "prompt": "Prove the energy bound for symmetric matrices.",
                    "source_locator": exam_rel,
                    "pages": 4,
                    "exercise": "Question 1",
                    "subpart": "Energy bound",
                }
            ],
        },
        "frequency_matrix": {
            "by_family": {
                "f_energy": {
                    "label": "Energy bound",
                    "total_readable_sittings": 1,
                    "cohorts": [
                        {
                            "present_sittings": ["exam_2024"],
                            "readable_sittings": 1,
                            "indeterminate_sittings": 0,
                            "years": [2024],
                        }
                    ],
                }
            },
            "by_topic": {
                "t_spectral": {
                    "title": "Spectral Inequalities",
                    "cohorts": [
                        {
                            "present_sittings": ["exam_2024"],
                            "readable_sittings": 1,
                            "indeterminate_sittings": 0,
                            "years": [2024],
                        }
                    ],
                }
            },
        },
        "exercise_patterns": {
            "families": [
                {
                    "family_id": "f_energy",
                    "label": "Energy bound",
                    "topic_ids": ["t_spectral"],
                    "action": "Prove the energy bound.",
                }
            ]
        },
        "topic_priorities": {
            "output_language": lang,
            "priorities": [
                {
                    "rank": 1,
                    "family_id": "f_energy",
                    "label": "Energy bound",
                    "tier": "core",
                    "tier_reason": "Appeared in 1/1 readable exam.",
                    "topic_ids": ["t_spectral"],
                }
            ],
        },
    }
    (ep / "planning" / "study-plan.json").write_text(json.dumps(study_plan, indent=2) + "\n", encoding="utf-8")
    for key, fname in synthesis.SYNTHESIS_FILENAMES.items():
        if key in synthesis_products:
            (ep / "synthesis" / fname).write_text(
                json.dumps(synthesis_products[key], indent=2) + "\n", encoding="utf-8"
            )
    review_for_publication(root, study_plan)
    return study_plan, synthesis_products


class TestNativePdfPublishIntegration(unittest.TestCase):
    """Seam 5: Default portable publish vs opt-in native publish, parity, progress, EN/FR/AR, and relocation."""

    def test_default_publish_is_strictly_portable_and_touches_no_host_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sandbox = _IsolatedNativeEnv(tmp)
            subj = tmp / "applied-math"
            study_plan, products = _build_publishable_subject(subj)
            before_mime = sandbox.mimeapps_path.read_text(encoding="utf-8")

            report = checklist.publish_module_outputs(
                subj,
                module_name="Applied Mathematics",
                study_plan=study_plan,
                synthesis_products=products,
                env=sandbox.env,
            )
            self.assertTrue(report["ok"])
            self.assertFalse(report["native_pdf_enabled"])

            plan_md = (subj / "Applied Mathematics plan.md").read_text(encoding="utf-8")
            mobile_txt = (subj / "Applied Mathematics plan mobile.txt").read_text(encoding="utf-8")
            report_md = (subj / "Applied Mathematics exam patterns.md").read_text(encoding="utf-8")

            self.assertNotIn("study-plan-pdf://", plan_md)
            self.assertNotIn("study-plan-pdf://", mobile_txt)
            self.assertNotIn("study-plan-pdf://", report_md)
            self.assertTrue(markdown_lint.lint_markdown(plan_md, doc_name="Applied Mathematics plan.md", root=subj)["ok"])
            self.assertTrue(markdown_lint.lint_markdown(report_md, doc_name="Applied Mathematics exam patterns.md", root=subj)["ok"])
            self.assertFalse((sandbox.config_home / "study-plan" / "native-pdf.json").exists())
            self.assertEqual(sandbox.mimeapps_path.read_text(encoding="utf-8"), before_mime)
            self.assertTrue(checklist.verify_module_outputs(subj, module_name="Applied Mathematics")["ok"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Desktop setup requires Linux")
    def test_opt_in_publish_emits_portable_plus_native_links_preserves_mobile_and_roundtrips_progress(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sandbox = _IsolatedNativeEnv(tmp)
            subj = tmp / "applied-math"
            study_plan, products = _build_publishable_subject(subj)

            # First publish portable baseline to capture exact #42 mobile text
            checklist.publish_module_outputs(
                subj,
                module_name="Applied Mathematics",
                study_plan=study_plan,
                synthesis_products=products,
                env=sandbox.env,
            )
            portable_mobile = (subj / "Applied Mathematics plan mobile.txt").read_text(encoding="utf-8")

            # Now publish with explicit --native-pdf BEFORE host setup (works without touching host config!)
            opt_report = checklist.publish_module_outputs(
                subj,
                module_name="Applied Mathematics",
                study_plan=study_plan,
                synthesis_products=products,
                native_pdf_opt_in=True,
                env=sandbox.env,
            )
            self.assertTrue(opt_report["ok"])
            self.assertTrue(opt_report["native_pdf_enabled"])
            self.assertEqual(opt_report["native_pdf_subject_id"], "subj-aa11bb22cc33")
            self.assertFalse((sandbox.config_home / "study-plan" / "native-pdf.json").exists())

            plan_md = (subj / "Applied Mathematics plan.md").read_text(encoding="utf-8")
            mobile_txt = (subj / "Applied Mathematics plan mobile.txt").read_text(encoding="utf-8")
            report_md = (subj / "Applied Mathematics exam patterns.md").read_text(encoding="utf-8")

            # Mobile checklist stays 100% plain-text portable (only revision line increments from 1 -> 2)
            self.assertNotIn("study-plan-pdf://", mobile_txt)
            self.assertEqual(
                mobile_txt.replace("Revision: 2", "Revision: 1", 1),
                portable_mobile,
            )

            # Plan retains portable relative link + visible literal filename/range/locator + inline Okular action
            self.assertIn(
                "- [ ] T01 Read **[Lecture Notes (Series A).pdf](Lecture%20Notes%20%5BSeries%20A%5D.pdf#page=2)** "
                "— Lecture Notes [Series A].pdf, pp. 2–3, Sum of squares · "
                "[Open p. 2 in Okular](study-plan-pdf://open?subject=subj-aa11bb22cc33&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=2)",
                plan_md,
            )
            self.assertIn(
                "· [Open p. 6 in Okular](study-plan-pdf://open?subject=subj-aa11bb22cc33&file=Lecture%20Notes%20%5BSeries%20A%5D.pdf&page=6)",
                plan_md,
            )
            self.assertIn(
                "· [Open p. 4 in Okular](study-plan-pdf://open?subject=subj-aa11bb22cc33&file=Final%20Exam%20%5BSet%20B%5D.pdf&page=4)",
                plan_md,
            )
            # Non-PDF (T04) and pageless PDF (T05) emit NO native link
            t04_line = next(ln for ln in plan_md.splitlines() if ln.startswith("- [ ] T04 "))
            t05_line = next(ln for ln in plan_md.splitlines() if ln.startswith("- [ ] T05 "))
            self.assertNotIn("study-plan-pdf://", t04_line)
            self.assertNotIn("study-plan-pdf://", t05_line)

            # Exam pattern report retains portable link + visible filename/page/locator + inline Okular action
            self.assertIn(
                "[2024 exam](Final%20Exam%20%5BSet%20B%5D.pdf#page=4) — Final Exam [Set B].pdf, p. 4, Question 1, Energy bound · "
                "[Open p. 4 in Okular](study-plan-pdf://open?subject=subj-aa11bb22cc33&file=Final%20Exam%20%5BSet%20B%5D.pdf&page=4)",
                report_md,
            )

            # Portable lint rejects opt-in output; allow_native_pdf_links=True accepts both plan and report
            self.assertFalse(markdown_lint.lint_markdown(plan_md, doc_name="Applied Mathematics plan.md", root=subj)["ok"])
            self.assertTrue(
                markdown_lint.lint_markdown(
                    plan_md, doc_name="Applied Mathematics plan.md", root=subj, allow_native_pdf_links=True
                )["ok"]
            )
            self.assertTrue(
                markdown_lint.lint_markdown(
                    report_md, doc_name="Applied Mathematics exam patterns.md", root=subj, allow_native_pdf_links=True
                )["ok"]
            )
            self.assertTrue(checklist.verify_module_outputs(subj, module_name="Applied Mathematics")["ok"])

            # Checkboxes, manual milestone, and student notes round-trip cleanly across repeated republishes
            edited_plan = plan_md.replace("- [ ] T01 ", "- [x] T01 ", 1).replace(
                "- [ ] Essential — 80/20 complete", "- [x] Essential — 80/20 complete", 1
            )
            edited_plan = edited_plan.replace(
                "  - Note — Formula: `∑ k² = n(n + 1)(2n + 1)⁄6`.",
                "  - Note — Formula: `∑ k² = n(n + 1)(2n + 1)⁄6`.\n  - Note — Keep literal `v2.0` note.",
                1,
            )
            (subj / "Applied Mathematics plan.md").write_text(edited_plan, encoding="utf-8")

            # Register subject -> default publish (without --native-pdf flag) honors persisted opt-in
            native_pdf.setup_native_pdf(env=sandbox.env)
            native_pdf.register_subject(subj, env=sandbox.env)
            repub = checklist.publish_module_outputs(
                subj,
                module_name="Applied Mathematics",
                study_plan=study_plan,
                synthesis_products=products,
                env=sandbox.env,
            )
            self.assertTrue(repub["native_pdf_enabled"])
            self.assertIn("T01", repub["preserved_checked"])
            repub_plan = (subj / "Applied Mathematics plan.md").read_text(encoding="utf-8")
            self.assertIn("- [x] T01 ", repub_plan)
            self.assertIn("- [x] Essential — 80/20 complete", repub_plan)
            self.assertIn("Keep literal `v2.0` note.", repub_plan)
            self.assertIn("study-plan-pdf://", repub_plan)

            # CLI flags: --native-pdf + --portable-only conflict is rejected; markdown_lint CLI --allow-native-pdf-links works
            proc_conflict = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "checklist.py"),
                    "publish-module",
                    "--root",
                    str(subj),
                    "--module",
                    "Applied Mathematics",
                    "--native-pdf",
                    "--portable-only",
                ],
                env=sandbox.env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_conflict.returncode, 1)
            proc_lint_default = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "markdown_lint.py"),
                    str(subj / "Applied Mathematics plan.md"),
                    "--root",
                    str(subj),
                ],
                env=sandbox.env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_lint_default.returncode, 1)
            proc_lint_opt = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "markdown_lint.py"),
                    str(subj / "Applied Mathematics plan.md"),
                    "--root",
                    str(subj),
                    "--allow-native-pdf-links",
                ],
                env=sandbox.env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_lint_opt.returncode, 0, msg=proc_lint_opt.stdout)

            # --portable-only strips native links cleanly while preserving progress
            stripped = checklist.publish_module_outputs(
                subj,
                module_name="Applied Mathematics",
                study_plan=study_plan,
                synthesis_products=products,
                portable_only=True,
                env=sandbox.env,
            )
            self.assertFalse(stripped["native_pdf_enabled"])
            stripped_plan = (subj / "Applied Mathematics plan.md").read_text(encoding="utf-8")
            stripped_report = (subj / "Applied Mathematics exam patterns.md").read_text(encoding="utf-8")
            self.assertNotIn("study-plan-pdf://", stripped_plan)
            self.assertNotIn("study-plan-pdf://", stripped_report)
            self.assertIn("- [x] T01 ", stripped_plan)

            # After uninstall, default publish reverts cleanly to portable (no dead links)
            native_pdf.uninstall_native_pdf(env=sandbox.env)
            post_uninstall = checklist.publish_module_outputs(
                subj,
                module_name="Applied Mathematics",
                study_plan=study_plan,
                synthesis_products=products,
                env=sandbox.env,
            )
            self.assertFalse(post_uninstall["native_pdf_enabled"])
            self.assertNotIn(
                "study-plan-pdf://",
                (subj / "Applied Mathematics plan.md").read_text(encoding="utf-8"),
            )

    def test_opt_in_publish_localized_labels_en_fr_ar(self) -> None:
        expected_labels = {
            "english": "[Open p. 2 in Okular](",
            "french": "[Ouvrir p. 2 dans Okular](",
            "arabic": "[فتح ص. 2 في Okular](",
        }
        for lang, expected in expected_labels.items():
            with self.subTest(lang=lang), tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                sandbox = _IsolatedNativeEnv(tmp)
                subj = tmp / f"subj-{lang}"
                study_plan, products = _build_publishable_subject(subj, lang=lang)
                res = checklist.publish_module_outputs(
                    subj,
                    module_name="Applied Mathematics",
                    study_plan=study_plan,
                    synthesis_products=products,
                    native_pdf_opt_in=True,
                    env=sandbox.env,
                )
                self.assertTrue(res["ok"])
                plan_md = (subj / "Applied Mathematics plan.md").read_text(encoding="utf-8")
                mobile_txt = (subj / "Applied Mathematics plan mobile.txt").read_text(encoding="utf-8")
                self.assertIn(expected, plan_md)
                self.assertNotIn("study-plan-pdf://", mobile_txt)
                self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Desktop setup requires Linux")
    def test_published_links_work_after_move_and_relink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sandbox = _IsolatedNativeEnv(tmp)
            orig = tmp / "orig-subject"
            study_plan, products = _build_publishable_subject(orig, lang="english")
            native_pdf.setup_native_pdf(env=sandbox.env)
            native_pdf.register_subject(orig, env=sandbox.env)
            checklist.publish_module_outputs(
                orig,
                module_name="Applied Mathematics",
                study_plan=study_plan,
                synthesis_products=products,
                env=sandbox.env,
            )
            plan_text = (orig / "Applied Mathematics plan.md").read_text(encoding="utf-8")
            report_text = (orig / "Applied Mathematics exam patterns.md").read_text(encoding="utf-8")

            plan_uris = re.findall(r"\((study-plan-pdf://[^)]+)\)", plan_text)
            report_uris = re.findall(r"\((study-plan-pdf://[^)]+)\)", report_text)
            self.assertEqual(len(plan_uris), 3)
            self.assertEqual(len(report_uris), 1)

            # A copied subject folder does NOT inherit native opt-in until explicitly registered at its own root
            copied = tmp / "copied-subject"
            shutil.copytree(orig, copied)
            copied_report = checklist.publish_module_outputs(
                copied,
                module_name="Applied Mathematics",
                study_plan=study_plan,
                synthesis_products=products,
                env=sandbox.env,
            )
            self.assertFalse(copied_report["native_pdf_enabled"])
            self.assertNotIn(
                "study-plan-pdf://",
                (copied / "Applied Mathematics plan.md").read_text(encoding="utf-8"),
            )

            moved = tmp / "moved-subject"
            orig.rename(moved)
            notes_pdf = (moved / "Lecture Notes [Series A].pdf").resolve()
            exam_pdf = (moved / "Final Exam [Set B].pdf").resolve()
            sandbox.set_pdfinfo_map({str(notes_pdf): 8, str(exam_pdf): 5})

            # Portable links remain valid immediately after move
            self.assertTrue(
                markdown_lint.lint_markdown(
                    (moved / "Applied Mathematics plan.md").read_text(encoding="utf-8"),
                    doc_name="Applied Mathematics plan.md",
                    root=moved,
                    allow_native_pdf_links=True,
                )["ok"]
            )

            # Relink without touching Markdown, then launch all 4 generated URIs (2 -> 6 -> 4 -> 4)
            native_pdf.register_subject(moved, env=sandbox.env)
            launcher = sandbox.home / ".local" / "bin" / "study-plan-pdf-open"
            for uri in [*plan_uris, *report_uris]:
                proc = subprocess.run(
                    [sys.executable, "-I", str(launcher), uri],
                    env=sandbox.env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)

            calls = [
                json.loads(line)
                for line in sandbox.okular_log.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            okular_bin = str(sandbox.bin_dir / "okular")
            self.assertEqual(
                calls,
                [
                    [okular_bin, "--page", "2", str(notes_pdf)],
                    [okular_bin, "--page", "6", str(notes_pdf)],
                    [okular_bin, "--page", "4", str(exam_pdf)],
                    [okular_bin, "--page", "4", str(exam_pdf)],
                ],
            )


if __name__ == "__main__":
    unittest.main()
