"""Track 2 web/chat asset parity and web-only audit mutation tests (#40)."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB_ASSET_PATHS = (
    "assets/web-skill/SKILL.md",
    "assets/STUDY_PLAN_GEMINI.md",
    "assets/STUDY_PLAN_BASIC_CHAT.md",
)
BIDI_CONTROL_RE = re.compile(r"[\u200e\u200f\u2066-\u2069]")


def _tracked_rel_paths() -> list[str]:
    raw = subprocess.run(
        ["git", "ls-files", "-z", "--cached"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout
    return [p.decode("utf-8") for p in raw.split(b"\0") if p]


def _copy_tracked_repo(dest: Path, tracked_rel: list[str]) -> None:
    for rel in tracked_rel:
        src = ROOT / rel
        if src.is_file():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
    subprocess.run(["git", "add", "."], cwd=dest, check=True)


def _run_audit(repo_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "tools" / "audit_repo.py"), "--root", str(repo_dir)],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _extract_web_core(rel: str) -> str:
    text = (ROOT / rel).read_text(encoding="utf-8")
    if rel == "assets/web-skill/SKILL.md":
        parts = text.split("---", 2)
        assert len(parts) == 3 and parts[0].strip() == ""
        return parts[2].strip()
    blocks = [
        body.strip()
        for lang, body in re.findall(r"```([a-zA-Z0-9_-]*)\n(.*?)\n```", text, flags=re.S)
        if lang.strip() == "text"
    ]
    if rel == "assets/STUDY_PLAN_GEMINI.md":
        return blocks[2]
    return blocks[0]


class TestWebAssetTrack2Parity(unittest.TestCase):
    def test_all_three_web_assets_enforce_track2_contract(self) -> None:
        for rel in WEB_ASSET_PATHS:
            core = _extract_web_core(rel)
            lowered = core.lower()
            self.assertLessEqual(len(core), 8000, f"{rel} exceeds 8000-char ceiling ({len(core)})")
            self.assertIsNone(BIDI_CONTROL_RE.search(core), f"{rel} must not contain raw Unicode bidi controls")

            # 5-item intake form (strategy question removed, no new prior-knowledge question)
            numbers = {int(m.group(1)) for m in re.finditer(r"^([1-9])\.", core, flags=re.M)}
            self.assertEqual(numbers, {1, 2, 3, 4, 5}, f"{rel} must have 5-item intake form, got {sorted(numbers)}")

            # Progressive two-section plan, manual Essential milestone, continuous numbering, grouped S2, empty S2
            for token in (
                "essential",
                "80/20",
                "road to excellence",
                "milestone",
                "continuous",
                "zero prior knowledge",
                "mastered",
                "missing foundation",
                "disjoint",
                "verbatim",
                "reading minimality",
                "never leak",
                "arabic, english, or french",
                "bidi",
                "44",
                "unicode math",
                "zed",
                "unverified",
            ):
                self.assertIn(token, lowered, f"{rel} missing Track 2 directive {token!r}")

            # Zero stale strategy, custom-language, explicit-undo, or RTL-marker regressions
            for stale in (
                "choose 80/20",
                "custom mix",
                "how to handle technical vocabulary",
                "explicit undo",
                "insert rlm",
                "insert lrm",
            ):
                self.assertNotIn(stale, lowered, f"{rel} still contains stale directive {stale!r}")

    def test_basic_chat_review_block_challenges_reading_minimality_and_zed_disclosure(self) -> None:
        text = (ROOT / "assets" / "STUDY_PLAN_BASIC_CHAT.md").read_text(encoding="utf-8")
        blocks = [
            body.strip()
            for lang, body in re.findall(r"```([a-zA-Z0-9_-]*)\n(.*?)\n```", text, flags=re.S)
            if lang.strip() == "text"
        ]
        self.assertEqual(len(blocks), 3)
        review_lower = blocks[1].lower()
        self.assertIn("reading minimality", review_lower)
        self.assertIn("zed", review_lower)
        self.assertIn("unverified", review_lower)


class TestWebAssetAuditMutationGuards(unittest.TestCase):
    def test_audit_repo_web_guards_catch_mutations_and_exempt_scratch(self) -> None:
        tracked_rel = _tracked_rel_paths()

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # Baseline passes
            baseline = base / "baseline"
            _copy_tracked_repo(baseline, tracked_rel)
            ok = _run_audit(baseline)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("AUDIT OK", ok.stdout)

            # 1. Stale selectable strategy prompt in each web asset must fail audit
            for idx, rel in enumerate(WEB_ASSET_PATHS):
                repo = base / f"stale-strategy-{idx}"
                _copy_tracked_repo(repo, tracked_rel)
                target = repo / rel
                target.write_text(
                    target.read_text(encoding="utf-8")
                    + "\n2. Choose 80/20 for a small core or Excellence for full coverage.\n",
                    encoding="utf-8",
                )
                res = _run_audit(repo)
                self.assertNotEqual(res.returncode, 0, f"Stale strategy in {rel} must fail audit")
                self.assertIn(rel, res.stderr)

            # 2. Stale custom mixed-language prompt in each web asset must fail audit
            for idx, rel in enumerate(WEB_ASSET_PATHS):
                repo = base / f"stale-custom-lang-{idx}"
                _copy_tracked_repo(repo, tracked_rel)
                target = repo / rel
                target.write_text(
                    target.read_text(encoding="utf-8")
                    + "\n4. Choose Arabic, English, French or a custom mix.\n",
                    encoding="utf-8",
                )
                res = _run_audit(repo)
                self.assertNotEqual(res.returncode, 0, f"Stale custom mix in {rel} must fail audit")
                self.assertIn(rel, res.stderr)

            # 3. Stale generated RTL/bidi control marker rule or literal bidi control in each web asset must fail audit
            for idx, rel in enumerate(WEB_ASSET_PATHS):
                repo = base / f"stale-bidi-rule-{idx}"
                _copy_tracked_repo(repo, tracked_rel)
                target = repo / rel
                target.write_text(
                    target.read_text(encoding="utf-8")
                    + "\nInsert RLM and LRI markers before Latin tokens in RTL text.\n",
                    encoding="utf-8",
                )
                res = _run_audit(repo)
                self.assertNotEqual(res.returncode, 0, f"Stale RTL-marker rule in {rel} must fail audit")
                self.assertIn(rel, res.stderr)

            repo_raw_bidi = base / "raw-bidi-char"
            _copy_tracked_repo(repo_raw_bidi, tracked_rel)
            skill_path = repo_raw_bidi / "assets/web-skill/SKILL.md"
            skill_path.write_text(
                skill_path.read_text(encoding="utf-8") + "\n\u200fArabic line\n",
                encoding="utf-8",
            )
            res_raw_bidi = _run_audit(repo_raw_bidi)
            self.assertNotEqual(res_raw_bidi.returncode, 0, "Literal bidi control in web asset must fail audit")
            self.assertIn("assets/web-skill/SKILL.md", res_raw_bidi.stderr)

            # 4. Removing live Zed preview unverified disclosure from a web asset must fail audit
            repo_no_zed = base / "missing-zed-disclosure"
            _copy_tracked_repo(repo_no_zed, tracked_rel)
            gemini_path = repo_no_zed / "assets/STUDY_PLAN_GEMINI.md"
            gemini_text = gemini_path.read_text(encoding="utf-8")
            mutated_gemini = re.sub(r"zed", "editor", gemini_text, flags=re.I)
            self.assertNotEqual(mutated_gemini, gemini_text)
            gemini_path.write_text(mutated_gemini, encoding="utf-8")
            res_no_zed = _run_audit(repo_no_zed)
            self.assertNotEqual(res_no_zed.returncode, 0, "Missing Zed preview disclosure must fail audit")
            self.assertIn("assets/STUDY_PLAN_GEMINI.md", res_no_zed.stderr)

            # 5. Exemption: untracked local .scratch notes with stale text must NOT fail audit
            repo_scratch = base / "exempt-scratch"
            _copy_tracked_repo(repo_scratch, tracked_rel)
            scratch_note = repo_scratch / ".scratch" / "track2-notes.md"
            scratch_note.parent.mkdir(parents=True, exist_ok=True)
            scratch_note.write_text(
                "Legacy note: Choose 80/20 or Excellence, custom mix, insert RLM markers \u200f.\n",
                encoding="utf-8",
            )
            res_scratch = _run_audit(repo_scratch)
            self.assertEqual(res_scratch.returncode, 0, res_scratch.stdout + res_scratch.stderr)
            self.assertIn("AUDIT OK", res_scratch.stdout)

            # 6. Exemption: historical CHANGELOG.md with legacy strategy/custom-mix mentions must NOT fail audit
            repo_changelog = base / "exempt-changelog"
            _copy_tracked_repo(repo_changelog, tracked_rel)
            cl = repo_changelog / "CHANGELOG.md"
            cl.write_text(
                cl.read_text(encoding="utf-8")
                + "\n- Historical v2.0.0 note: Choose 80/20 or Excellence and custom mix.\n",
                encoding="utf-8",
            )
            res_changelog = _run_audit(repo_changelog)
            self.assertEqual(res_changelog.returncode, 0, res_changelog.stdout + res_changelog.stderr)
            self.assertIn("AUDIT OK", res_changelog.stdout)


if __name__ == "__main__":
    unittest.main()
