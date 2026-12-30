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


GEMINI_PROMPT_FIELDS = ("Name", "Description", "Instructions")
WEB_SKILL_PATH = "assets/web-skill/SKILL.md"
GEMINI_ASSET_PATH = "assets/STUDY_PLAN_GEMINI.md"
GEMINI_GUIDE_PATH = "docs/gemini-web-guide.md"
GEMINI_DOC_PATHS = (GEMINI_GUIDE_PATH, GEMINI_ASSET_PATH, WEB_SKILL_PATH)
_GEMINI_FIELD_BLOCK_RE = re.compile(r"^(## (Name|Description|Instructions)\n+```text\n)(.*?)(\n```)$", re.M | re.S)


def _extract_web_skill_prompts(text: str) -> dict[str, str]:
    frontmatter, sep, body = text[4:].partition("\n---\n") if text.startswith("---\n") else ("", "", "")
    if not sep or not body.startswith("\n") or not body.endswith("\n"):
        raise AssertionError(f"{WEB_SKILL_PATH}: invalid YAML frontmatter or body delimiter")
    fields: dict[str, str] = {}
    for line in frontmatter.split("\n"):
        key, colon, value = line.partition(":")
        if not colon or not value.startswith(" ") or key in fields:
            raise AssertionError(f"{WEB_SKILL_PATH}: invalid frontmatter line: {line!r}")
        fields[key] = value[1:]
    if set(fields) != {"name", "description"}:
        raise AssertionError(f"{WEB_SKILL_PATH}: expected name/description, got {sorted(fields)}")
    return {"Name": fields["name"], "Description": fields["description"], "Instructions": body[1:-1]}


def _extract_gemini_prompts(text: str, rel: str) -> dict[str, str]:
    matches = _GEMINI_FIELD_BLOCK_RE.findall(text)
    found = tuple(field for _, field, _, _ in matches)
    if found != GEMINI_PROMPT_FIELDS:
        raise AssertionError(f"{rel}: expected fenced text blocks {GEMINI_PROMPT_FIELDS}, got {found}")
    return {field: value for _, field, value, _ in matches}


def _assert_gemini_guide_parity(docs: dict[str, str]) -> None:
    extracted = {
        p: _extract_web_skill_prompts(docs[p]) if p == WEB_SKILL_PATH else _extract_gemini_prompts(docs[p], p)
        for p in GEMINI_DOC_PATHS
    }
    pairs = (
        (GEMINI_ASSET_PATH, WEB_SKILL_PATH),
        (GEMINI_GUIDE_PATH, GEMINI_ASSET_PATH),
        (GEMINI_GUIDE_PATH, WEB_SKILL_PATH),
    )
    mismatches = [
        f"{p} {f} drifted from {ref}"
        for p, ref in pairs
        for f in GEMINI_PROMPT_FIELDS
        if extracted[p][f] != extracted[ref][f]
    ]
    if mismatches:
        raise AssertionError("\n".join(mismatches))


def _extract_web_core(rel: str) -> str:
    text = (ROOT / rel).read_text(encoding="utf-8")
    if rel == WEB_SKILL_PATH:
        return _extract_web_skill_prompts(text)["Instructions"]
    if rel == GEMINI_ASSET_PATH:
        return _extract_gemini_prompts(text, rel)["Instructions"]
    blocks = [
        body.strip()
        for lang, body in re.findall(r"```([a-zA-Z0-9_-]*)\n(.*?)\n```", text, flags=re.S)
        if lang.strip() == "text"
    ]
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

    def test_gemini_guide_prompt_blocks_match_standalone_and_web_skill(self) -> None:
        _assert_gemini_guide_parity({p: (ROOT / p).read_text(encoding="utf-8") for p in GEMINI_DOC_PATHS})

    def test_gemini_guide_parity_detects_field_and_whitespace_drift(self) -> None:
        docs = {p: (ROOT / p).read_text(encoding="utf-8") for p in GEMINI_DOC_PATHS}
        prompts = _extract_gemini_prompts(docs[GEMINI_GUIDE_PATH], GEMINI_GUIDE_PATH)
        _assert_gemini_guide_parity({**docs, GEMINI_GUIDE_PATH: docs[GEMINI_GUIDE_PATH] + "\nExtra note.\n"})
        mutations = (
            ("marker", lambda v: f"{v} [drift]"),
            ("leading space", lambda v: f" {v}"),
            ("trailing space", lambda v: f"{v} "),
            ("leading blank line", lambda v: f"\n{v}"),
            ("trailing blank line", lambda v: f"{v}\n"),
        )
        for path in GEMINI_DOC_PATHS:
            for field in GEMINI_PROMPT_FIELDS:
                for label, mutate in mutations:
                    if path == WEB_SKILL_PATH and field != "Instructions" and "blank" in label:
                        continue
                    with self.subTest(doc=path, field=field, mutation=label):
                        if path == WEB_SKILL_PATH:
                            pre = "\n---\n\n" if field == "Instructions" else f"{field.lower()}: "
                            old = f"{pre}{prompts[field]}\n"
                            mutated = docs[path].replace(old, f"{pre}{mutate(prompts[field])}\n", 1)
                        else:
                            mutated = _GEMINI_FIELD_BLOCK_RE.sub(
                                lambda m: f"{m[1]}{mutate(m[3])}{m[4]}" if m[2] == field else m[0], docs[path]
                            )
                        self.assertNotEqual(mutated, docs[path])
                        with self.assertRaises(AssertionError) as ctx:
                            _assert_gemini_guide_parity({**docs, path: mutated})
                        self.assertEqual(set(re.findall(r"\b(\w+) drifted\b", str(ctx.exception))), {field})


if __name__ == "__main__":
    unittest.main()
