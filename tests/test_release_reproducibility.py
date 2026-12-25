"""Cross-runtime ZIP reproducibility tests for release builds (#17 / E11)."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_SCRIPT = ROOT / "tools" / "build_release.py"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestReleaseZipReproducibility(unittest.TestCase):
    def test_zip_bytes_independent_of_zlib_deflate_stream(self) -> None:
        """Different DEFLATE encoders (e.g. zlib vs zlib-ng) must yield identical ZIPs."""
        runner = (
            "import runpy, sys, zlib\n"
            "orig = zlib.compressobj\n"
            "def alt_compressobj(level=-1, method=zlib.DEFLATED, wbits=zlib.MAX_WBITS, "
            "memLevel=zlib.DEF_MEM_LEVEL, strategy=zlib.Z_DEFAULT_STRATEGY, *args, **kwargs):\n"
            "    return orig(level, method, wbits, memLevel, zlib.Z_HUFFMAN_ONLY, *args, **kwargs)\n"
            "zlib.compressobj = alt_compressobj\n"
            "sys.argv = [sys.argv[1], '--out-dir', sys.argv[2]]\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')\n"
        )
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            d1, d2 = Path(tmp1), Path(tmp2)
            r1 = subprocess.run(
                [sys.executable, str(BUILD_SCRIPT), "--out-dir", str(d1)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)

            r2 = subprocess.run(
                [sys.executable, "-c", runner, str(BUILD_SCRIPT), str(d2)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)

            version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
            for name in (
                f"study-plan-v{version}.zip",
                f"study-plan-web-skill-v{version}.zip",
                "SHA256SUMS.txt",
            ):
                p1, p2 = d1 / name, d2 / name
                self.assertEqual(
                    _sha256(p1),
                    _sha256(p2),
                    f"{name} bytes changed when zlib DEFLATE encoder behavior differed",
                )

    def test_zip_metadata_pinned_and_compatible(self) -> None:
        """Release ZIPs keep compatible ZIP 2.0 metadata with deterministic headers."""
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        unzip_bin = shutil.which("unzip")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            res = subprocess.run(
                [sys.executable, str(BUILD_SCRIPT), "--out-dir", str(out)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            for name in (
                f"study-plan-v{version}.zip",
                f"study-plan-web-skill-v{version}.zip",
            ):
                zip_path = out / name
                with zipfile.ZipFile(zip_path, "r") as zf:
                    self.assertIsNone(zf.testzip(), f"Corrupt ZIP entry in {name}")
                    infos = zf.infolist()
                    self.assertEqual(
                        [i.filename for i in infos],
                        sorted(i.filename for i in infos),
                        f"Entries in {name} must be sorted",
                    )
                    for info in infos:
                        self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                        self.assertEqual(info.create_system, 3)
                        self.assertEqual(info.create_version, 20)
                        self.assertEqual(info.extract_version, 20)
                        self.assertEqual(info.date_time, (2026, 1, 1, 0, 0, 0))
                        self.assertEqual(info.flag_bits, 0)
                        self.assertEqual(info.internal_attr, 0)
                        self.assertEqual(info.external_attr, 0o644 << 16)
                        self.assertEqual(info.extra, b"")
                        self.assertEqual(info.comment, b"")
                        self.assertEqual(info.compress_size, info.file_size)

                if unzip_bin:
                    check = subprocess.run(
                        [unzip_bin, "-t", str(zip_path)],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
                    self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
