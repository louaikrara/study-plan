"""Track 2 web/chat asset parity (#40)."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB_ASSET_PATHS = (
    "assets/web-skill/SKILL.md",
    "assets/STUDY_PLAN_GEMINI.md",
    "assets/STUDY_PLAN_BASIC_CHAT.md",
)
BIDI_CONTROL_RE = re.compile(r"[\u200e\u200f\u2066-\u2069]")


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


if __name__ == "__main__":
    unittest.main()
