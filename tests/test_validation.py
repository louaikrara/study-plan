"""Repository audit, web-skill packaging, parity, link, and release tests."""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_release  # noqa: E402


def parse_web_skill() -> tuple[str, str, str]:
    raw = (ROOT / "assets" / "web-skill" / "SKILL.md").read_text(encoding="utf-8")
    parts = raw.split("---", 2)
    if len(parts) != 3 or parts[0].strip() != "":
        raise AssertionError("assets/web-skill/SKILL.md must start with YAML frontmatter delimited by ---")
    fm_lines = [line for line in parts[1].strip().splitlines() if line.strip()]
    meta: dict[str, str] = {}
    for line in fm_lines:
        if ":" not in line:
            raise AssertionError(f"Invalid YAML frontmatter line: {line}")
        k, v = line.split(":", 1)
        meta[k.strip()] = v.strip()
    return meta.get("name", ""), meta.get("description", ""), parts[2].strip()


def extract_fenced_blocks(text: str) -> list[tuple[str, str]]:
    return [
        (lang.strip(), body.strip())
        for lang, body in re.findall(r"```([a-zA-Z0-9_-]*)\n(.*?)\n```", text, flags=re.S)
    ]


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

    def test_deterministic_release_archives_and_checksums(self) -> None:
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            a1 = build_release.build_release(Path(tmp1))
            a2 = build_release.build_release(Path(tmp2))

            self.assertEqual(
                build_release.sha256_file(a1["zip"]),
                build_release.sha256_file(a2["zip"]),
                "Local agent release ZIP should be deterministic",
            )
            self.assertEqual(
                build_release.sha256_file(a1["web_zip"]),
                build_release.sha256_file(a2["web_zip"]),
                "Web skill release ZIP should be deterministic",
            )

            # Verify local agent ZIP contents
            with zipfile.ZipFile(a1["zip"], "r") as zf:
                names = set(zf.namelist())
            expected = {f"study-plan/{rel}" for rel in build_release.SKILL_FILES}
            self.assertEqual(names, expected)

            # Verify web skill ZIP structure (Claude.ai & Agent Skills ZIP rules)
            with zipfile.ZipFile(a1["web_zip"], "r") as zf:
                web_names = sorted(zf.namelist())
                self.assertEqual(
                    web_names,
                    [
                        "study-plan/LICENSE.txt",
                        "study-plan/NOTICE.txt",
                        "study-plan/SKILL.md",
                    ],
                )
                for member in web_names:
                    self.assertTrue(member.startswith("study-plan/"), f"Must reside inside study-plan/: {member}")
                    self.assertFalse(Path(member).name.startswith("."), f"No hidden files: {member}")
                    self.assertIn(Path(member).suffix, {".md", ".txt"}, f"Plain-text only: {member}")
                self.assertEqual(
                    zf.read("study-plan/SKILL.md"),
                    (ROOT / "assets" / "web-skill" / "SKILL.md").read_bytes(),
                )
                self.assertEqual(zf.read("study-plan/LICENSE.txt"), (ROOT / "LICENSE").read_bytes())
                self.assertEqual(zf.read("study-plan/NOTICE.txt"), (ROOT / "NOTICE").read_bytes())
            self.assertLess(a1["web_zip"].stat().st_size, 1_000_000)

            # Verify standalone release files match assets byte-for-byte
            self.assertEqual(
                a1["gemini"].read_bytes(),
                (ROOT / "assets" / "STUDY_PLAN_GEMINI.md").read_bytes(),
            )
            self.assertEqual(
                a1["basic_chat"].read_bytes(),
                (ROOT / "assets" / "STUDY_PLAN_BASIC_CHAT.md").read_bytes(),
            )

            # Verify SHA256SUMS.txt matches all four release artifacts
            sums = {}
            for line in a1["checksums"].read_text(encoding="utf-8").splitlines():
                digest, filename = line.split("  ", 1)
                sums[filename] = digest
            for key in ("zip", "web_zip", "gemini", "basic_chat"):
                path = a1[key]
                self.assertIn(path.name, sums)
                self.assertEqual(sums[path.name], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_web_skill_metadata_limits_and_isolation(self) -> None:
        name, desc, body = parse_web_skill()
        self.assertEqual(name, "study-plan")
        self.assertRegex(name, r"^[a-z0-9-]+$")
        self.assertLessEqual(len(name), 64)
        self.assertGreater(len(desc), 20)
        self.assertLessEqual(len(desc), 1024)
        self.assertGreater(len(body), 1000)
        # Keep instructions comfortably under ChatGPT Project ~8,000-char box ceiling
        self.assertLessEqual(len(body), 8000, f"Web skill body is {len(body)} chars (max 8000)")
        self.assertLess((ROOT / "assets" / "web-skill" / "SKILL.md").stat().st_size, 1_000_000)

        # Must never direct web users to inaccessible local scripts or CLI commands
        for forbidden in ("inventory.py", "checklist.py", "timer.py", ".exam-prep", "$study-plan", "install.sh", "install.ps1"):
            self.assertNotIn(forbidden, body, f"Web skill must not reference local CLI artifact: {forbidden}")

        # Attribution & core outputs must remain intact
        self.assertIn("louaikrara", body)
        self.assertIn("https://github.com/louaikrara/study-plan", body)
        for token in ("STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt", "STUDY_HANDOFF.md", "STUDY_REVIEW.md"):
            self.assertIn(token, body)

    def test_gemini_assets_and_guide_match_canonical_web_skill(self) -> None:
        name, desc, body = parse_web_skill()
        for rel in ("assets/STUDY_PLAN_GEMINI.md", "docs/gemini-web-guide.md"):
            content = (ROOT / rel).read_text(encoding="utf-8")
            blocks = extract_fenced_blocks(content)
            self.assertGreaterEqual(len(blocks), 3, f"{rel} must include Name, Description, and Instructions blocks")
            self.assertEqual(blocks[0][1], name, f"{rel} Name block drifted from assets/web-skill/SKILL.md")
            self.assertEqual(blocks[1][1], desc, f"{rel} Description block drifted from assets/web-skill/SKILL.md")
            self.assertEqual(blocks[2][1], body, f"{rel} Instructions block drifted from assets/web-skill/SKILL.md")

    def test_basic_chat_prompt_structure_and_size(self) -> None:
        content = (ROOT / "assets" / "STUDY_PLAN_BASIC_CHAT.md").read_text(encoding="utf-8")
        blocks = [body for lang, body in extract_fenced_blocks(content) if lang == "text"]
        self.assertEqual(len(blocks), 3, "Basic chat file must have Starter, Review, and Continuation prompt blocks")
        starter, review, cont = blocks
        self.assertLessEqual(len(starter), 8000, f"Basic chat starter prompt is {len(starter)} chars (max 8000)")
        for token in ("STUDY_HANDOFF.md", "STUDY_REVIEW.md", "STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"):
            self.assertIn(token, starter)
        self.assertIn("STUDY_REVIEW.md", review)
        self.assertIn("STUDY_HANDOFF.md", cont)

    def test_version_coherence_across_installers_and_docs(self) -> None:
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        tag = f"v{version}"
        install_sh = (ROOT / "install.sh").read_text(encoding="utf-8")
        install_ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

        self.assertIn(f'DEFAULT_REF="{tag}"', install_sh)
        self.assertIn(f'[string]$Ref = "{tag}"', install_ps1)
        self.assertIn(f"study-plan-{tag}.zip", readme)
        self.assertIn(f"study-plan-web-skill-{tag}.zip", readme)
        self.assertIn(f"## [{version}]", changelog)

    def test_relative_markdown_links_resolve(self) -> None:
        md_files = [
            ROOT / "README.md",
            ROOT / "SKILL.md",
            ROOT / "CONTRIBUTING.md",
            *(ROOT / "docs").glob("*.md"),
            *(ROOT / "assets").glob("*.md"),
            *(ROOT / "assets" / "web-skill").glob("*.md"),
        ]
        link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
        for md in md_files:
            text = md.read_text(encoding="utf-8")
            # Strip fenced code blocks so example snippets are ignored
            stripped = re.sub(r"```.*?```", "", text, flags=re.S)
            for target in link_re.findall(stripped):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                path_part = target.split("#", 1)[0]
                if not path_part:
                    continue
                resolved = (md.parent / path_part).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"Broken relative link in {md.relative_to(ROOT).as_posix()}: {target}",
                )


if __name__ == "__main__":
    unittest.main()
