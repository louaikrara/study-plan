"""Repository audit and deterministic release packaging tests."""
from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_release  # noqa: E402


class TestValidationAndRelease(unittest.TestCase):
    def test_audit_repo_passes(self) -> None:
        res = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "audit_repo.py")],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("AUDIT OK", res.stdout)

    def test_deterministic_release_archive_and_checksums(self) -> None:
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            a1 = build_release.build_release(Path(tmp1))
            a2 = build_release.build_release(Path(tmp2))

            h1 = build_release.sha256_file(a1["zip"])
            h2 = build_release.sha256_file(a2["zip"])
            self.assertEqual(h1, h2, "Release ZIP should be deterministic")

            # Verify ZIP contents
            with zipfile.ZipFile(a1["zip"], "r") as zf:
                names = set(zf.namelist())
            expected = {f"study-plan/{rel}" for rel in build_release.SKILL_FILES}
            self.assertEqual(names, expected)

            # Verify standalone Gemini file matches asset byte-for-byte
            self.assertEqual(
                a1["gemini"].read_bytes(),
                (ROOT / "assets" / "STUDY_PLAN_GEMINI.md").read_bytes(),
            )

            # Verify SHA256SUMS.txt matches both files
            sums = {}
            for line in a1["checksums"].read_text(encoding="utf-8").splitlines():
                digest, filename = line.split("  ", 1)
                sums[filename] = digest
            self.assertEqual(sums[a1["zip"].name], hashlib.sha256(a1["zip"].read_bytes()).hexdigest())
            self.assertEqual(sums[a1["gemini"].name], hashlib.sha256(a1["gemini"].read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
