"""Tests for code-safe Markdown linting, bracketed filenames, compact mobile layout, and parity (B13, D15, D22, E06, E15)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import markdown_lint  # noqa: E402


def _run_py(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class TestMarkdownLintD22(unittest.TestCase):
    def test_fenced_and_inline_code_allowed_per_doc_policy_and_literal_syntax_preserved(self) -> None:
        code_sample = (
            "# Practical Lab\n\n"
            "Use `#include <stdio.h>`, `List<T>`, `\\n`, and `$HOME` inline.\n\n"
            "```c\n"
            "#include <stdio.h>\n"
            "// List<T> example, $HOME, \\n, ***not emphasis***, <div>\n"
            "// [not a link](missing-file.pdf)\n"
            "# not a heading\n"
            "```\n"
        )
        for doc_name in (
            "STUDY_SOLUTIONS.md",
            "STUDY_MOCK_M01.md",
            "STUDY_MARKING_M01.md",
            "EXAM_PATTERNS.md",
        ):
            res = markdown_lint.lint_markdown(code_sample, doc_name=doc_name)
            self.assertTrue(res["ok"], f"{doc_name} failed: {res['violations']}")
            self.assertEqual(res["fenced_blocks"], 1)
            self.assertEqual(res["inline_code_spans"], 4)

        # Nested backtick fence using 4 backticks / tildes also passes.
        nested = (
            "# Solutions\n\n"
            "````markdown\n"
            "```c\n"
            "#include <stdio.h>\n"
            "```\n"
            "````\n\n"
            "~~~sh\n"
            "echo $HOME\n"
            "~~~\n"
        )
        nested_res = markdown_lint.lint_markdown(nested, doc_name="STUDY_SOLUTIONS.md")
        self.assertTrue(nested_res["ok"], nested_res["violations"])
        self.assertEqual(nested_res["fenced_blocks"], 2)

        # STUDY_PLAN.md allows fenced code inside practical/TP sections only.
        plan_ok = (
            "# Study Plan\n\n"
            "## Budget\n\n"
            "- D1 | 30/30 min\n"
            "- +0 min\n\n"
            "## TP1 — C Lab\n\n"
            "### Step 1: Compile\n\n"
            "```c\n"
            "#include <stdio.h>\n"
            "int main(void) { return 0; }\n"
            "```\n"
        )
        res_plan_ok = markdown_lint.lint_markdown(plan_ok, doc_name="STUDY_PLAN.md")
        self.assertTrue(res_plan_ok["ok"], res_plan_ok["violations"])

        plan_bad = (
            "# Study Plan\n\n"
            "## TP1 — C Lab\n\n"
            "```c\n"
            "int x = 1;\n"
            "```\n\n"
            "## Overview\n\n"
            "```text\n"
            "not in practical section\n"
            "```\n"
        )
        res_plan_bad = markdown_lint.lint_markdown(plan_bad, doc_name="STUDY_PLAN.md")
        self.assertFalse(res_plan_bad["ok"])
        self.assertTrue(any(v["code"] == "fenced_code_disallowed" for v in res_plan_bad["violations"]))

        # STUDY_CHECKLIST.md disallows fenced code blocks, allows inline code.
        checklist_inline_ok = (
            "# Checklist\n"
            "Revision: 1\n\n"
            "## D1\n\n"
            "- [ ] T01 (20 min) Check `#include <stdio.h>`, `List<T>`, `\\n`, and `$HOME`.\n"
        )
        res_chk_inline = markdown_lint.lint_markdown(checklist_inline_ok, doc_name="STUDY_CHECKLIST.md")
        self.assertTrue(res_chk_inline["ok"], res_chk_inline["violations"])

        checklist_fence_bad = checklist_inline_ok + "\n```c\nint x = 0;\n```\n"
        res_chk_fence = markdown_lint.lint_markdown(checklist_fence_bad, doc_name="STUDY_CHECKLIST.md")
        self.assertFalse(res_chk_fence["ok"])
        self.assertTrue(any(v["code"] == "fenced_code_disallowed" for v in res_chk_fence["violations"]))

    def test_prose_rejects_raw_latex_dollar_backslash_triple_emphasis_and_html(self) -> None:
        cases = [
            ("Raw $HOME outside code", "raw_dollar"),
            ("Raw \\frac{1}{2} outside code", "raw_backslash"),
            ("Raw ***emphasis*** here", "triple_emphasis"),
            ("Raw <b>bold</b> tag", "html_tag"),
            ("Raw #include <stdio.h> outside code", "html_tag"),
            ("Raw List<T> outside code", "html_tag"),
        ]
        for line, expected_code in cases:
            res = markdown_lint.lint_markdown(f"# Doc\n\n{line}\n", doc_name="STUDY_SOLUTIONS.md")
            self.assertFalse(res["ok"], f"Expected failure for {line!r}")
            self.assertTrue(
                any(v["code"] == expected_code for v in res["violations"]),
                f"Expected {expected_code} for {line!r}, got {res['violations']}",
            )

    def test_table_rules_and_unbalanced_delimiters_and_cli(self) -> None:
        # 4-col table <= 100 chars passes in STUDY_PLAN.md / STUDY_SOLUTIONS.md.
        good_table = (
            "# Plan\n\n"
            "- T01 | D1/W1 | 0–25 | 25 min\n\n"
            "| Topic | Priority | Status | Gap |\n"
            "| --- | --- | --- | --- |\n"
            "| Arrays | Core | Planned | None |\n"
        )
        res_good = markdown_lint.lint_markdown(good_table, doc_name="STUDY_PLAN.md")
        self.assertTrue(res_good["ok"], res_good["violations"])
        self.assertEqual(res_good["tables"], 1)

        # Table disallowed in STUDY_CHECKLIST.md (while schedule-like single pipe line is not a table).
        res_chk_table = markdown_lint.lint_markdown(good_table, doc_name="STUDY_CHECKLIST.md")
        self.assertFalse(res_chk_table["ok"])
        self.assertTrue(any(v["code"] == "table_disallowed" for v in res_chk_table["violations"]))

        # 5-column table rejected elsewhere.
        wide_cols = (
            "# Notes\n\n"
            "| C1 | C2 | C3 | C4 | C5 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| a | b | c | d | e |\n"
        )
        res_cols = markdown_lint.lint_markdown(wide_cols, doc_name="STUDY_SOLUTIONS.md")
        self.assertFalse(res_cols["ok"])
        self.assertTrue(any(v["code"] == "table_too_wide_columns" for v in res_cols["violations"]))

        # Table line > 100 chars rejected elsewhere.
        long_cell = "x" * 95
        wide_line = (
            "# Notes\n\n"
            "| Col | Val |\n"
            "| --- | --- |\n"
            f"| A | {long_cell} |\n"
        )
        res_line = markdown_lint.lint_markdown(wide_line, doc_name="EXAM_PATTERNS.md")
        self.assertFalse(res_line["ok"])
        self.assertTrue(any(v["code"] == "table_too_wide_line" for v in res_line["violations"]))

        # Unbalanced fence rejected.
        unclosed_fence = "# Sol\n\n```python\nprint('hi')\n"
        res_uf = markdown_lint.lint_markdown(unclosed_fence, doc_name="STUDY_SOLUTIONS.md")
        self.assertFalse(res_uf["ok"])
        self.assertTrue(any(v["code"] == "unbalanced_fence" for v in res_uf["violations"]))

        # Unbalanced inline code rejected (even when a double-backtick span exists elsewhere).
        unclosed_inline = "# Sol\n\nUse ``a ` b`` and `oops\n"
        res_ui = markdown_lint.lint_markdown(unclosed_inline, doc_name="STUDY_SOLUTIONS.md")
        self.assertFalse(res_ui["ok"])
        self.assertTrue(any(v["code"] == "unbalanced_inline_code" for v in res_ui["violations"]))

        # CLI check returns exit code 0 on clean file and 1 on failing file, never executing code.
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            sentinel = work / "should-not-exist"
            sol = work / "STUDY_SOLUTIONS.md"
            sol.write_text(
                "# Solutions\n\n```sh\ntouch should-not-exist\n```\n",
                encoding="utf-8",
            )
            ok_run = _run_py(SCRIPTS / "markdown_lint.py", str(sol), cwd=work)
            self.assertEqual(ok_run.returncode, 0, ok_run.stdout + ok_run.stderr)
            self.assertTrue(json.loads(ok_run.stdout)["ok"])
            self.assertFalse(sentinel.exists())

            chk = work / "STUDY_CHECKLIST.md"
            chk.write_text("# Checklist\n\n```sh\necho hi\n```\n", encoding="utf-8")
            bad_run = _run_py(SCRIPTS / "markdown_lint.py", str(chk), cwd=work)
            self.assertEqual(bad_run.returncode, 1)
            self.assertFalse(json.loads(bad_run.stdout)["ok"])


class TestBracketedFilenameHelpersB13(unittest.TestCase):
    def test_encoding_helpers_and_link_validation(self) -> None:
        raw_name = "notes/TD [1] — algèbre [corrigé].pdf"
        self.assertEqual(
            markdown_lint.format_md_display_label(raw_name),
            "notes/TD (1) — algèbre (corrigé).pdf",
        )
        self.assertNotIn("\\", markdown_lint.format_md_display_label(raw_name))
        encoded = markdown_lint.encode_md_link_target(raw_name)
        self.assertIn("%5B1%5D", encoded)
        self.assertIn("%5Bcorrig%C3%A9%5D", encoded)
        self.assertNotIn("[", encoded)
        self.assertNotIn("]", encoded)
        self.assertEqual(
            markdown_lint.format_md_link(raw_name),
            f"[notes/TD (1) — algèbre (corrigé).pdf]({encoded})",
        )
        self.assertEqual(markdown_lint.format_mobile_path(raw_name), raw_name)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target_file = root / raw_name
            target_file.parent.mkdir(parents=True)
            target_file.write_text("pdf stub", encoding="utf-8")

            good_md = f"# Plan\n\nSee {markdown_lint.format_md_link(raw_name)}.\n"
            res_ok = markdown_lint.lint_markdown(good_md, doc_name="STUDY_PLAN.md", root=root)
            self.assertTrue(res_ok["ok"], res_ok["violations"])
            self.assertEqual(res_ok["links"], [encoded])

            # Raw brackets in display label rejected.
            bad_label = f"# Plan\n\nSee [{raw_name}]({encoded}).\n"
            res_lbl = markdown_lint.lint_markdown(bad_label, doc_name="STUDY_PLAN.md", root=root)
            self.assertFalse(res_lbl["ok"])
            self.assertTrue(any(v["code"] == "unsafe_link_label_brackets" for v in res_lbl["violations"]))

            # Unmatched ']' in display label rejected.
            bad_close = f"# Plan\n\nSee [notes/TD 1].pdf]({encoded}).\n"
            res_close = markdown_lint.lint_markdown(bad_close, doc_name="STUDY_PLAN.md", root=root)
            self.assertFalse(res_close["ok"])
            self.assertTrue(any(v["code"] in {"unsafe_link_label_brackets", "broken_link_syntax"} for v in res_close["violations"]))

            # Unencoded brackets in target rejected.
            bad_target = f"# Plan\n\nSee [notes/TD (1).pdf]({raw_name}).\n"
            res_tgt = markdown_lint.lint_markdown(bad_target, doc_name="STUDY_PLAN.md", root=root)
            self.assertFalse(res_tgt["ok"])
            self.assertTrue(any(v["code"] == "invalid_local_link" for v in res_tgt["violations"]))

            # Backslash in link target rejected.
            bad_bs = "# Plan\n\nSee [notes/file.pdf](notes\\file.pdf).\n"
            res_bs = markdown_lint.lint_markdown(bad_bs, doc_name="STUDY_PLAN.md", root=root)
            self.assertFalse(res_bs["ok"])

            # Original file untouched and no alias files created.
            self.assertEqual([p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()], [raw_name])


def _make_v12_subject(
    root: Path,
    *,
    phone_layout: str = "detailed",
    revision: int = 3,
    include_marking: bool = True,
    include_unreferenced_held: bool = False,
    bracketed_source: str = "notes/TP [1] — algèbre.md",
    bracketed_answer: str = "notes/corrigé [1] — clé.md",
    plan_extra: str = "",
) -> dict[str, Path]:
    """Create a synthetic v1.2.0 subject directory for checklist/mobile integration tests."""
    root.mkdir(parents=True, exist_ok=True)
    ep = root / ".exam-prep"
    ep.mkdir(parents=True, exist_ok=True)

    src_path = root / bracketed_source
    src_path.parent.mkdir(parents=True, exist_ok=True)
    src_path.write_text("Practical C lab instructions\n", encoding="utf-8")

    ans_path = root / bracketed_answer
    ans_path.parent.mkdir(parents=True, exist_ok=True)
    ans_path.write_text("Worked exercise reference\n", encoding="utf-8")

    sol_path = root / "STUDY_SOLUTIONS.md"
    sol_path.write_text(
        "# Solutions\n\n"
        "## T01\n\n"
        "Check `#include <stdio.h>`, `List<T>`, `\\n`, and `$HOME`.\n\n"
        "```c\n"
        "#include <stdio.h>\n"
        "int main(void) { puts(\"ok\"); return 0; }\n"
        "```\n",
        encoding="utf-8",
    )

    patterns_path = root / "EXAM_PATTERNS.md"
    patterns_path.write_text(
        "# Patterns\n\n"
        "| Pattern | Action | Notes | Gap |\n"
        "| --- | --- | --- | --- |\n"
        "| P01 | Trace C code | Loop bounds | None |\n\n"
        "```c\n"
        "for (int i = 0; i < n; i++) {}\n"
        "```\n",
        encoding="utf-8",
    )

    mock_path = root / "STUDY_MOCK_M01.md"
    mock_path.write_text(
        "# Mock M01\n\n"
        "Write a small function using `List<T>`.\n\n"
        "```c\n"
        "#include <stdio.h>\n"
        "```\n",
        encoding="utf-8",
    )

    marking_path = root / "STUDY_MARKING_M01.md"
    marking_path.write_text(
        "# Marking Guide M01\n\n"
        "Grading rubric: synthetic-secret-marker-42\n\n"
        "```c\n"
        "printf(\"%d\\n\", 42);\n"
        "```\n",
        encoding="utf-8",
    )

    # Optional unreferenced held PDF in inventory & label map.
    held_pdf = root / "exams" / "held-secret [2025].pdf"
    if include_unreferenced_held:
        held_pdf.parent.mkdir(parents=True, exist_ok=True)
        held_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    inv_files: dict[str, dict] = {
        bracketed_source: {
            "source_id": "S001",
            "locator": bracketed_source,
            "status": "indexed",
            "file_type": "md",
            "role": "tp",
            "pages": 1,
            "sha256": "a" * 64,
        },
        bracketed_answer: {
            "source_id": "S002",
            "locator": bracketed_answer,
            "status": "indexed",
            "file_type": "md",
            "role": "correction",
            "pages": 1,
            "sha256": "b" * 64,
        },
    }
    if include_unreferenced_held:
        inv_files["exams/held-secret [2025].pdf"] = {
            "source_id": "S003",
            "locator": "exams/held-secret [2025].pdf",
            "status": "indexed",
            "file_type": "pdf",
            "role": "exam",
            "pages": 2,
            "sha256": "c" * 64,
        }

    (ep / "inventory.json").write_text(
        json.dumps({"schema_version": "1.2.0", "files": inv_files, "delta": {"added": [], "removed": [], "changed": [], "renamed": []}}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    from scripts import subject_state

    reg = subject_state.ArtifactRegistry(root)
    reg.register(
        artifact_id="art-sol",
        kind="STUDY_SOLUTIONS.md",
        revision=revision,
        locator="STUDY_SOLUTIONS.md",
        exposure_rule="post_attempt",
        status="active",
    )
    reg.register(
        artifact_id="art-mock-m01",
        kind="STUDY_MOCK_M01.md",
        revision=revision,
        locator="STUDY_MOCK_M01.md",
        linked_mock_id="M01",
        exposure_rule="mock_release",
        status="active",
    )
    reg.register(
        artifact_id="art-mark-m01",
        kind="STUDY_MARKING_M01.md",
        revision=revision,
        locator="STUDY_MARKING_M01.md",
        linked_mock_id="M01",
        exposure_rule="post_attempt_only",
        status="active",
    )

    profile = {
        "schema_version": "1.2.0",
        "subject": "Systems Lab",
        "strategy": "A",
        "diagnostic": False,
        "solution_depth": "balanced",
        "answer_visibility": "full",
        "phone_layout": phone_layout,
        "topics": ["c_io", "pointers"],
        "excluded": [],
        "held": ["m01-q1"],
        "aliases": {},
        "completed": [],
        "windows": [
            {"day_id": "D1", "window_id": "W1", "net_min": 90, "start": "09:00", "end": "10:30", "tz": "UTC"}
        ],
    }
    if include_unreferenced_held:
        profile["holds"] = [
            {
                "qid": "held-unreferenced-q1",
                "sources": [{"file": "exams/held-secret [2025].pdf", "pages": [1, 2], "role": "key"}],
                "answer_snippets": ["unreferenced-held-key-999"],
            }
        ]
    (ep / "student-profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")

    tasks = [
        {
            "id": "T01",
            "day": "D1",
            "window": "W1",
            "start": 0,
            "end": 25,
            "min": 25,
            "kind": "practical",
            "topics": ["c_io"],
            "needs": [],
            "action": "Compile lab using `#include <stdio.h>`, `List<T>`, `\\n`, and `$HOME` safely.",
            "refs": [{"file": bracketed_source, "part": "Step 1"}],
            "answer_refs": [
                {"file": bracketed_answer, "part": "Ex 1"},
                {"file": "STUDY_SOLUTIONS.md", "part": "T01"},
            ],
            "done": "Binary compiles with `#include <stdio.h>` and matches expected output.",
            "stuck": "After 5 min, trace line 1 in `STUDY_SOLUTIONS.md` and rerun the build.",
            "checked": True,
        },
        {
            "id": "T02",
            "day": "D1",
            "window": "W1",
            "start": 25,
            "end": 55,
            "min": 30,
            "kind": "mock",
            "mock_id": "M01",
            "topics": ["pointers"],
            "needs": [],
            "soft_needs": ["T01"],
            "action": "Complete closed-book synthetic sprint M01 on pointer tracing.",
            "refs": [{"file": "STUDY_MOCK_M01.md", "part": "Q1", "qid": "m01-q1"}],
            "done": "All pointer outputs written before stopping the timer.",
            "pacing": "Spend 25 min drafting and 5 min verifying boundary cases; skip nothing.",
            "checked": False,
        },
    ]
    if include_marking:
        tasks.append(
            {
                "id": "T03",
                "day": "D1",
                "window": "W1",
                "start": 55,
                "end": 80,
                "min": 25,
                "kind": "correction",
                "topics": ["pointers"],
                "needs": ["T02"],
                "action": "Grade sprint M01 and log each lost point against the rubric.",
                "refs": [{"file": "STUDY_MOCK_M01.md", "part": "Q1", "qid": "m01-q1"}],
                "answer_refs": [{"file": "STUDY_MARKING_M01.md", "part": "Q1"}],
                "done": "Every mismatch is categorized with a written fix.",
                "checked": False,
            }
        )
        index_block = (
            "- T01 | D1/W1 | 0–25 | 25 min\n"
            "- T02 | D1/W1 | 25–55 | 30 min\n"
            "- T03 | D1/W1 | 55–80 | 25 min\n"
            "- D1 | 80/90 min\n"
            "- +0 min\n"
        )
    else:
        index_block = (
            "- T01 | D1/W1 | 0–25 | 25 min\n"
            "- T02 | D1/W1 | 25–55 | 30 min\n"
            "- D1 | 55/90 min\n"
            "- +0 min\n"
        )

    tasks_doc = {
        "title": "Systems Lab Plan",
        "revision": revision,
        "labels": {"extra": "If time remains", "done": "Done when", "help": "If stuck", "pacing": "Pacing", "answers": "Answers"},
        "tasks": tasks,
    }
    (ep / "tasks.json").write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    (ep / "mocks.json").write_text(
        json.dumps(
            {
                "mocks": {
                    "M01": {
                        "mock_id": "M01",
                        "paper_type": "newly_generated",
                        "unseen": True,
                        "source_provenance": [bracketed_source],
                        "target_duration_min": 30,
                        "actual_duration_min": 30,
                        "difficulty": "standard",
                        "syllabus_fit": "full",
                        "representativeness": "Original synthetic timed drill; not historical.",
                        "rubric": {
                            "official": False,
                            "constructed": True,
                            "total_marks": 10,
                            "items": [{"id": "Q1", "marks": 10}],
                        },
                        "question_ids": ["m01-q1"],
                        "mock_file": "STUDY_MOCK_M01.md",
                        "marking_file": "STUDY_MARKING_M01.md",
                        "answer_snippets": ["synthetic-secret-marker-42"],
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    plan_text = (
        "# Systems Lab Study Plan\n\n"
        "## Schedule Index\n\n"
        f"{index_block}\n"
        "## TP1 — C Practical\n\n"
        "```c\n"
        "#include <stdio.h>\n"
        "int main(void) { return 0; }\n"
        "```\n"
        f"\nSource: {markdown_lint.format_md_link(bracketed_source)}\n"
        f"{plan_extra}"
    )
    (root / "STUDY_PLAN.md").write_text(plan_text, encoding="utf-8")
    return {
        "source": src_path,
        "answer": ans_path,
        "solutions": sol_path,
        "patterns": patterns_path,
        "mock": mock_path,
        "marking": marking_path,
    }


class TestChecklistV12BracketedAndCodeSafety(unittest.TestCase):
    def test_revision_header_bracketed_refs_and_code_safe_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "systems subject"
            _make_v12_subject(root, phone_layout="detailed", revision=3)
            before_files = sorted(p.relative_to(root).as_posix() for p in (root / "notes").iterdir())

            build = _run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            report = json.loads(build.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["revision"], 3)

            md_text = (root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8")
            txt_text = (root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8")

            # Revision: <n> directly below title in both checklists.
            self.assertEqual(md_text.splitlines()[0], "# Systems Lab Plan")
            self.assertEqual(md_text.splitlines()[1], "Revision: 3")
            self.assertEqual(txt_text.splitlines()[0], "Systems Lab Plan")
            self.assertEqual(txt_text.splitlines()[1], "Revision: 3")

            # Bracketed filenames use (/) display + %5B/%5D target in Markdown, intact brackets in mobile.
            self.assertIn(
                "[notes/TP (1) — algèbre.md](notes/TP%20%5B1%5D%20%E2%80%94%20alg%C3%A8bre.md)",
                md_text,
            )
            self.assertIn(
                "[notes/corrigé (1) — clé.md](notes/corrig%C3%A9%20%5B1%5D%20%E2%80%94%20cl%C3%A9.md)",
                md_text,
            )
            self.assertNotIn("\\", md_text.replace("`\\n`", ""))
            self.assertIn("notes/TP [1] — algèbre.md", txt_text)
            self.assertIn("notes/corrigé [1] — clé.md", txt_text)
            self.assertNotIn("](", txt_text)

            # No alias files created and originals unchanged.
            after_files = sorted(p.relative_to(root).as_posix() for p in (root / "notes").iterdir())
            self.assertEqual(after_files, before_files)

            verify = _run_py(SCRIPTS / "checklist.py", "verify", "--root", str(root), cwd=root)
            self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

            # Fenced code in STUDY_PLAN.md outside TP section fails build.
            plan_path = root / "STUDY_PLAN.md"
            good_plan = plan_path.read_text(encoding="utf-8")
            plan_path.write_text(good_plan + "\n## Summary\n\n```text\noutside tp\n```\n", encoding="utf-8")
            bad_plan = _run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertNotEqual(bad_plan.returncode, 0)
            self.assertIn("practical", bad_plan.stdout.lower())
            plan_path.write_text(good_plan, encoding="utf-8")

            # Wide table in STUDY_SOLUTIONS.md fails build.
            sol_path = root / "STUDY_SOLUTIONS.md"
            good_sol = sol_path.read_text(encoding="utf-8")
            sol_path.write_text(
                good_sol + "\n| A | B | C | D | E |\n| --- | --- | --- | --- | --- |\n| 1 | 2 | 3 | 4 | 5 |\n",
                encoding="utf-8",
            )
            bad_sol = _run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertNotEqual(bad_sol.returncode, 0)
            self.assertIn("table", bad_sol.stdout.lower())
            sol_path.write_text(good_sol, encoding="utf-8")

            # Tampering STUDY_CHECKLIST.md with fenced code fails verify.
            chk_path = root / "STUDY_CHECKLIST.md"
            good_chk = chk_path.read_text(encoding="utf-8")
            chk_path.write_text(good_chk + "\n```c\nint x = 1;\n```\n", encoding="utf-8")
            bad_ver = _run_py(SCRIPTS / "checklist.py", "verify", "--root", str(root), cwd=root)
            self.assertNotEqual(bad_ver.returncode, 0)


class TestCompactMobileAndPersistentLabels(unittest.TestCase):
    def test_d15_and_e06_compact_54_col_wrapping_source_key_and_no_answer_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "compact subject"
            long_src = "notes/01 very long practical guide with spaces [edition 2] — algèbre linéaire.md"
            long_ident = "MODULE_ALPHA_BETA_GAMMA_DELTA_EPSILON_CHECK_999999"
            _make_v12_subject(
                root,
                phone_layout="compact",
                revision=2,
                include_marking=True,
                include_unreferenced_held=True,
                bracketed_source=long_src,
            )
            # Inject long identifier into T01 action to verify no mid-identifier wrapping.
            tasks_p = root / ".exam-prep" / "tasks.json"
            tasks_doc = json.loads(tasks_p.read_text(encoding="utf-8"))
            tasks_doc["tasks"][0]["action"] = (
                f"Compile and verify {long_ident} with safe pointer checks and boundary tests."
            )
            tasks_p.write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")

            build = _run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            report = json.loads(build.stdout)
            self.assertEqual(report["phone_layout"], "compact")

            txt = (root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8")
            lines = txt.splitlines()
            self.assertEqual(lines[0], "Systems Lab Plan")
            self.assertEqual(lines[1], "Revision: 2")
            self.assertNotIn("](", txt)
            self.assertNotIn("synthetic-secret-marker-42", txt)
            self.assertNotIn("held-secret [2025].pdf", txt)

            # Long identifier stays unbroken on a single line; prose lines wrap <= 54 chars.
            self.assertIn(long_ident, txt)
            self.assertIn(long_src, txt)
            # Ordinary prose lines (not containing long_ident or " = ") stay <= 54 chars.
            for line in lines:
                if long_ident in line or " = " in line:
                    continue
                self.assertLessEqual(len(line), 54, f"Prose line exceeds 54 cols ({len(line)}): {line!r}")

            # D15: actionable hard task with gate, recovery hint, and mock pacing rule.
            self.assertIn("Done when —", txt)
            self.assertIn("If stuck —", txt)
            self.assertIn("Pacing —", txt)

            # Source key appears AFTER the last task (T03), and STUDY_MARKING_M01.md is isolated in post-attempt footer.
            t03_pos = txt.index("T03 ")
            sources_pos = txt.index("\nSources\n")
            marking_pos = txt.index("\nPost-attempt marking guides\n")
            self.assertLess(t03_pos, sources_pos)
            self.assertLess(sources_pos, marking_pos)

            sources_block = txt[sources_pos:marking_pos]
            marking_block = txt[marking_pos:]
            self.assertIn(long_src, sources_block)
            self.assertIn("STUDY_SOLUTIONS.md", sources_block)
            self.assertIn("STUDY_MOCK_M01.md", sources_block)
            self.assertNotIn("STUDY_MARKING_M01.md", sources_block)
            self.assertIn("STUDY_MARKING_M01.md", marking_block)

    def test_e15_persistent_non_recycled_labels_and_unreferenced_marking_omission(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "labels subject"
            _make_v12_subject(
                root,
                phone_layout="compact",
                revision=1,
                include_marking=True,
                include_unreferenced_held=True,
            )
            r1 = _run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)

            labels_path = root / ".exam-prep" / "source-labels.json"
            self.assertTrue(labels_path.is_file())
            doc1 = json.loads(labels_path.read_text(encoding="utf-8"))
            map1 = {k: v["label"] for k, v in doc1["labels"].items()}
            self.assertIn("S001", map1)
            self.assertIn("S002", map1)
            self.assertIn("S003", map1)  # unreferenced held PDF
            self.assertIn("art-sol", map1)
            self.assertIn("art-mock-m01", map1)
            self.assertIn("art-mark-m01", map1)
            # No duplicate labels.
            self.assertEqual(len(set(map1.values())), len(map1))

            # Unreferenced held PDF never appears in compact checklist source key.
            txt1 = (root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8")
            self.assertNotIn("held-secret", txt1)

            # Add alphabetically earlier file (S004) and rename S001 (preserving source_id).
            early_file = root / "notes" / "00-aaa-early.md"
            early_file.write_text("Earlier alphabetically\n", encoding="utf-8")
            old_s1 = root / "notes" / "TP [1] — algèbre.md"
            new_s1_rel = "notes/TP [1] — algèbre renamed.md"
            old_s1.rename(root / new_s1_rel)

            inv_p = root / ".exam-prep" / "inventory.json"
            inv = json.loads(inv_p.read_text(encoding="utf-8"))
            entry_s1 = inv["files"].pop("notes/TP [1] — algèbre.md")
            entry_s1["locator"] = new_s1_rel
            entry_s1["renamed_from"] = "notes/TP [1] — algèbre.md"
            inv["files"][new_s1_rel] = entry_s1
            inv["files"]["notes/00-aaa-early.md"] = {
                "source_id": "S004",
                "locator": "notes/00-aaa-early.md",
                "status": "indexed",
                "file_type": "md",
                "role": "course",
                "pages": 1,
                "sha256": "d" * 64,
            }
            inv_p.write_text(json.dumps(inv, ensure_ascii=False, indent=2), encoding="utf-8")

            tasks_p = root / ".exam-prep" / "tasks.json"
            tasks_doc = json.loads(tasks_p.read_text(encoding="utf-8"))
            tasks_doc["tasks"][0]["refs"] = [{"file": new_s1_rel, "part": "Step 1"}]
            tasks_doc["revision"] = 2
            tasks_p.write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            plan_p = root / "STUDY_PLAN.md"
            plan_p.write_text(
                plan_p.read_text(encoding="utf-8").replace(
                    markdown_lint.format_md_link("notes/TP [1] — algèbre.md"),
                    markdown_lint.format_md_link(new_s1_rel),
                ),
                encoding="utf-8",
            )

            r2 = _run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            doc2 = json.loads(labels_path.read_text(encoding="utf-8"))
            map2 = {k: v["label"] for k, v in doc2["labels"].items()}
            # Existing labels strictly preserved across rename + alphabetically earlier addition!
            for old_id, old_lbl in map1.items():
                self.assertEqual(map2[old_id], old_lbl, f"Label changed for {old_id}")
            self.assertEqual(doc2["labels"]["S001"]["locator"], new_s1_rel)
            s4_lbl = map2["S004"]
            self.assertNotIn(s4_lbl, map1.values())

            # Retire S004 and add S005 -> S004's label must NEVER be recycled.
            inv["files"].pop("notes/00-aaa-early.md")
            early_file.unlink()
            late_file = root / "notes" / "zzz-late.md"
            late_file.write_text("Later file\n", encoding="utf-8")
            inv["files"]["notes/zzz-late.md"] = {
                "source_id": "S005",
                "locator": "notes/zzz-late.md",
                "status": "indexed",
                "file_type": "md",
                "role": "course",
                "pages": 1,
                "sha256": "e" * 64,
            }
            inv_p.write_text(json.dumps(inv, ensure_ascii=False, indent=2), encoding="utf-8")

            # Also remove T03 (no correction/retry cites STUDY_MARKING_M01.md) -> footer must vanish.
            tasks_doc["tasks"] = tasks_doc["tasks"][:2]
            tasks_doc["revision"] = 3
            tasks_p.write_text(json.dumps(tasks_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            plan_p = root / "STUDY_PLAN.md"
            plan_txt = plan_p.read_text(encoding="utf-8")
            plan_txt = plan_txt.replace("- T03 | D1/W1 | 55–80 | 25 min\n", "")
            plan_txt = plan_txt.replace("- D1 | 80/90 min", "- D1 | 55/90 min")
            plan_p.write_text(plan_txt, encoding="utf-8")

            r3 = _run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            doc3 = json.loads(labels_path.read_text(encoding="utf-8"))
            self.assertEqual(doc3["labels"]["S004"]["status"], "retired")
            self.assertIn(s4_lbl, doc3["retired_labels"])
            self.assertNotEqual(doc3["labels"]["S005"]["label"], s4_lbl)
            self.assertNotEqual(doc3["labels"]["S005"]["label"], map1["S001"])

            txt3 = (root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8")
            self.assertNotIn("STUDY_MARKING_M01.md", txt3)
            self.assertNotIn("Post-attempt marking guides", txt3)
            self.assertNotIn("held-secret", txt3)

            # Switch to detailed and back to compact -> labels remain identical.
            prof_p = root / ".exam-prep" / "student-profile.json"
            prof = json.loads(prof_p.read_text(encoding="utf-8"))
            prof["phone_layout"] = "detailed"
            prof_p.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
            r4 = _run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
            self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
            doc4 = json.loads(labels_path.read_text(encoding="utf-8"))
            self.assertEqual(
                {k: v["label"] for k, v in doc4["labels"].items()},
                {k: v["label"] for k, v in doc3["labels"].items()},
            )
            self.assertIn(new_s1_rel, (root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8"))


class TestParityValidatorE06E15(unittest.TestCase):
    def test_parity_passes_for_detailed_and_compact_and_catches_every_mismatch(self) -> None:
        from scripts import checklist

        with tempfile.TemporaryDirectory() as tmp:
            for layout in ("detailed", "compact"):
                root = Path(tmp) / f"parity-{layout}"
                _make_v12_subject(
                    root,
                    phone_layout=layout,
                    revision=4,
                    include_marking=True,
                    include_unreferenced_held=True,
                    bracketed_source="notes/TP [1] — 線形代数.md",
                    bracketed_answer="notes/corrigé [1] — été.md",
                )
                build = _run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=root)
                self.assertEqual(build.returncode, 0, build.stdout + build.stderr)

                md_text = (root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8")
                txt_text = (root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8")
                tasks_doc = json.loads((root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
                label_doc = json.loads((root / ".exam-prep" / "source-labels.json").read_text(encoding="utf-8"))
                task_kinds = {t["id"]: t["kind"] for t in tasks_doc["tasks"]}

                res = checklist.validate_checklist_parity(
                    md_text,
                    txt_text,
                    labels=tasks_doc["labels"],
                    phone_layout=layout,
                    expected_label_map=label_doc,
                    task_kinds=task_kinds,
                )
                self.assertTrue(res["ok"], f"{layout} failed: {res['violations']}")
                self.assertEqual(res["count"], 3)
                self.assertEqual(res["revision"], 4)
                self.assertEqual(res["phone_layout"], layout)

                if layout == "compact":
                    # Negative checks against compact mobile.
                    # 1. Revision mismatch
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            txt_text.replace("Revision: 4", "Revision: 5", 1),
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 2. Duration mismatch
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            txt_text.replace("(25 min)", "(20 min)", 1),
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 3. Task meaning mismatch
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            txt_text.replace("pointer tracing", "graph tracing", 1),
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 4. Completion state mismatch
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            txt_text.replace("[x] T01 ", "[ ] T01 ", 1),
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 5. Recovery hint (If stuck) mismatch
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            txt_text.replace("trace line 1", "trace line 9", 1),
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 6. Pacing mismatch
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            txt_text.replace("skip nothing", "skip hard ones", 1),
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 7. Gate (Done when) mismatch
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            txt_text.replace("expected output", "wrong output", 1),
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 8. Locator mismatch (compact label remapped to wrong Unicode file)
                    bad_loc = txt_text.replace("notes/TP [1] — 線形代数.md", "notes/OTHER [1].md")
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            bad_loc,
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 9. Markdown link leaked into mobile
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            txt_text.replace("T01", "[T01](STUDY_SOLUTIONS.md)", 1),
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 10. Unreferenced held source injected into compact source key
                    leaked_key = txt_text.replace(
                        "\nPost-attempt marking guides\n",
                        "R99 = exams/held-secret [2025].pdf\n\nPost-attempt marking guides\n",
                    )
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            leaked_key,
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 11. Marking guide misplaced into Sources instead of Post-attempt footer
                    mark_line = [ln for ln in txt_text.splitlines() if ln.endswith("STUDY_MARKING_M01.md")][0]
                    misplaced = (
                        txt_text.replace(f"\nPost-attempt marking guides\n{mark_line}\n", "\n")
                        .replace("\nSources\n", f"\nSources\n{mark_line}\n")
                    )
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            misplaced,
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )
                    # 12. Marking guide in footer disallowed when no correction/retry task exists
                    wrong_kinds = {"T01": "practical", "T02": "mock", "T03": "practice"}
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            md_text,
                            txt_text,
                            labels=tasks_doc["labels"],
                            task_kinds=wrong_kinds,
                        )["ok"]
                    )
                    # 13. Task order mismatch
                    t1_start = md_text.index("- [x] T01 ")
                    t2_start = md_text.index("- [ ] T02 ")
                    t3_start = md_text.index("- [ ] T03 ")
                    swapped_md = (
                        md_text[:t1_start]
                        + md_text[t2_start:t3_start]
                        + md_text[t1_start:t2_start]
                        + md_text[t3_start:]
                    )
                    self.assertFalse(
                        checklist.validate_checklist_parity(
                            swapped_md,
                            txt_text,
                            labels=tasks_doc["labels"],
                            task_kinds=task_kinds,
                        )["ok"]
                    )


if __name__ == "__main__":
    unittest.main()
