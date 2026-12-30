"""Repository audit, web-skill packaging, parity, link, and release tests."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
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
        with tempfile.TemporaryDirectory() as tmp:
            dist_dir = Path(tmp) / "dist"
            build_release.build_release(dist_dir)
            res = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "audit_repo.py"), "--dist-dir", str(dist_dir)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("AUDIT OK", res.stdout)

    def test_audit_repo_handles_non_ascii_tracked_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            tracked = self._copy_tracked_repo(repo)
            non_ascii = [p for p in tracked if not p.isascii()]
            self.assertTrue(non_ascii)
            ok = self._run_repo_audit(repo)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn(f"checked {len(tracked)} files", ok.stdout)

            # Injecting a forbidden pattern into a non-ASCII tracked file must be caught.
            sample = non_ascii[0]
            sample_path = repo / sample
            sample_path.write_text(
                sample_path.read_text(encoding="utf-8") + "\n" + "/".join(["", "home", "alice", "secret.txt"]) + "\n",
                encoding="utf-8",
            )
            bad = self._run_repo_audit(repo)
            self.assertNotEqual(bad.returncode, 0, f"Forbidden pattern in {sample} must fail audit")
            self.assertIn(sample, bad.stderr)

    def test_audit_allows_untracked_local_metadata_but_flags_undeclared_tracked_and_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # Untracked local metadata outside packaged dirs must pass audit.
            r_meta = base / "untracked-meta"
            self._copy_tracked_repo(r_meta)
            (r_meta / ".scratch" / "v1.2.0").mkdir(parents=True)
            (r_meta / ".scratch" / "v1.2.0" / "notes.md").write_text("local scratch note\n", encoding="utf-8")
            (r_meta / "docs" / "agents").mkdir(parents=True, exist_ok=True)
            (r_meta / "docs" / "agents" / "local.md").write_text("local doc note\n", encoding="utf-8")
            ok = self._run_repo_audit(r_meta)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("AUDIT OK", ok.stdout)

            # Untracked new runtime helper in scripts/ must still fail audit.
            r_helper = base / "untracked-helper"
            self._copy_tracked_repo(r_helper)
            (r_helper / "scripts" / "untracked_helper.py").write_text('"""Undeclared."""\n', encoding="utf-8")
            bad_helper = self._run_repo_audit(r_helper)
            self.assertNotEqual(bad_helper.returncode, 0, "Untracked runtime helper must fail audit")
            self.assertIn("untracked_helper.py", bad_helper.stderr)

            # Tracked undeclared file outside packaged dirs must fail audit.
            r_tracked = base / "tracked-undeclared"
            self._copy_tracked_repo(r_tracked)
            (r_tracked / "NEW_TRACKED.md").write_text("undeclared tracked file\n", encoding="utf-8")
            subprocess.run(["git", "add", "NEW_TRACKED.md"], cwd=r_tracked, check=True)
            bad_tracked = self._run_repo_audit(r_tracked)
            self.assertNotEqual(bad_tracked.returncode, 0, "Tracked undeclared file must fail audit")
            self.assertIn("NEW_TRACKED.md", bad_tracked.stderr)

    def test_distribution_manifest_is_authoritative_and_excludes_dev_from_web(self) -> None:
        manifest_path = ROOT / "distribution-manifest.json"
        self.assertTrue(manifest_path.is_file(), "Missing authoritative distribution-manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(manifest.get("version"), version)

        files = manifest.get("files", {})
        self.assertIsInstance(files, dict)
        expected_helpers = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "scripts").glob("*.py"))
        self.assertGreaterEqual(len(expected_helpers), 16)
        for rel in expected_helpers:
            self.assertIn(rel, files, f"Helper missing from distribution manifest: {rel}")
            entry = files[rel]
            self.assertTrue(entry["local"], f"Helper must be in local membership: {rel}")
            self.assertFalse(entry["web"], f"Helper must be excluded from web membership: {rel}")
            self.assertTrue(entry["release"], f"Helper must be in release membership: {rel}")
            self.assertEqual(entry["disposition"], "runtime_helper")

        local_list = [rel for rel, entry in files.items() if entry.get("local")]
        self.assertEqual(build_release.load_local_files(), local_list)

        web_entries = [
            (entry["web_archive_path"], rel)
            for rel, entry in files.items()
            if entry.get("web")
        ]
        self.assertEqual(sorted(build_release.load_web_entries()), sorted(web_entries))
        for arcname, src_rel in web_entries:
            self.assertTrue(arcname.startswith("study-plan/"))
            self.assertFalse(src_rel.startswith(("scripts/", "tests/", "tools/", ".github/")))
            self.assertIn(Path(arcname).suffix, {".md", ".txt"})

    def test_openai_discovery_metadata_supports_courses_tds_tps_and_optional_exams(self) -> None:
        meta = (ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")
        self.assertIn("courses", meta.lower())
        self.assertIn("tds", meta.lower())
        self.assertIn("tps", meta.lower())
        self.assertIn("optional past exams", meta.lower())
        self.assertNotIn("daily checklists", meta.lower())

    def test_version_is_300_and_skill_aligned(self) -> None:
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(version, "3.0.0")
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8").lower()
        for token in (
            "courses",
            "tds",
            "tps",
            "optional past exams",
            "queue_manager.py",
            "review_flow.py",
            "doc_prep.py",
            "native_pdf.py",
            "zed_preview.py",
            "publish-module",
            "progress.py",
            "80/20",
            "excellence",
        ):
            self.assertIn(token, skill, f"SKILL.md missing v3.0.0 reference: {token}")

    def test_local_workflow_uses_module_outputs_without_legacy_planning_steps(self) -> None:
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        outputs = (ROOT / "references/outputs.md").read_text(encoding="utf-8")
        for retired in ("schedule.py", "mock_isolation.py", "availability-window schedules", "disable-solutions", 'checklist.py" undo'):
            self.assertNotIn(retired, skill + outputs)
        for operation in ("publish-module", "verify", "import-progress"):
            self.assertIn(f'checklist.py" {operation}', outputs)
        self.assertNotIn('checklist.py" build', outputs)

    def test_release_audit_mutation_guards_e17(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # Baseline temp copy passes audit with built dist dir
            baseline = base / "baseline"
            tracked_rel = self._copy_tracked_repo(baseline)
            base_dist = base / "base-dist"
            build_release.build_release(base_dist)
            r_ok = self._run_repo_audit(baseline, base_dist)
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            self.assertIn(f"({len(tracked_rel)} tracked)", r_ok.stdout)

            # 1. Omit a helper from install.sh
            m1 = base / "m1-sh"
            self._copy_tracked_repo(m1)
            sh_path = m1 / "install.sh"
            sh_text = sh_path.read_text(encoding="utf-8")
            self.assertIn('"scripts/updates.py"', sh_text)
            sh_path.write_text(sh_text.replace('  "scripts/updates.py"\n', ""), encoding="utf-8")
            r1 = self._run_repo_audit(m1)
            self.assertNotEqual(r1.returncode, 0, "Omitting helper from install.sh must fail audit")
            self.assertIn("install.sh", r1.stderr)
            self.assertIn("scripts/updates.py", r1.stderr)

            # 2. Omit a helper from install.ps1
            m2 = base / "m2-ps1"
            self._copy_tracked_repo(m2)
            ps_path = m2 / "install.ps1"
            ps_text = ps_path.read_text(encoding="utf-8")
            mutated_ps = re.sub(r'[ \t]*"scripts/updates\.py",?\n', "", ps_text, count=1)
            self.assertNotEqual(mutated_ps, ps_text, "Mutation must actually remove scripts/updates.py from install.ps1")
            ps_path.write_text(mutated_ps, encoding="utf-8")
            r2 = self._run_repo_audit(m2)
            self.assertNotEqual(r2.returncode, 0, "Omitting helper from install.ps1 must fail audit")
            self.assertIn("install.ps1", r2.stderr)
            self.assertIn("scripts/updates.py", r2.stderr)

            # 3. Omit a runtime file from the built local release archive
            bad_dist = base / "m3-bad-dist"
            build_release.build_release(bad_dist)
            version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
            zip_path = bad_dist / f"study-plan-v{version}.zip"
            trimmed_zip = bad_dist / "trimmed.zip"
            with zipfile.ZipFile(zip_path, "r") as zin, zipfile.ZipFile(trimmed_zip, "w") as zout:
                for info in zin.infolist():
                    if info.filename != "study-plan/scripts/updates.py":
                        zout.writestr(info, zin.read(info.filename))
            shutil.move(str(trimmed_zip), str(zip_path))
            # Update checksum so archive-content check (not just checksum) catches omission
            self._rewrite_checksum(bad_dist / "SHA256SUMS.txt", zip_path)
            r3 = self._run_repo_audit(baseline, bad_dist)
            self.assertNotEqual(r3.returncode, 0, "Omitting runtime file from archive must fail audit")
            self.assertIn("scripts/updates.py", r3.stderr)

            # 4. Outdated pinned download URL in current setup doc fails audit
            m4 = base / "m4-url"
            self._copy_tracked_repo(m4)
            guide = m4 / "docs" / "gemini-web-guide.md"
            guide.write_text(
                guide.read_text(encoding="utf-8")
                + "\nOld link: https://github.com/louaikrara/study-plan/releases/download/v1.1.0/STUDY_PLAN_GEMINI.md\n",
                encoding="utf-8",
            )
            r4 = self._run_repo_audit(m4)
            self.assertNotEqual(r4.returncode, 0, "Outdated pinned URL in guide must fail audit")
            self.assertIn("v1.1.0", r4.stderr)

            # 5. Historical changelog entry with older release URL remains exempt
            m5 = base / "m5-changelog-exempt"
            self._copy_tracked_repo(m5)
            cl = m5 / "CHANGELOG.md"
            cl.write_text(
                cl.read_text(encoding="utf-8")
                + "\nHistorical ref: https://github.com/louaikrara/study-plan/releases/download/v1.0.0/study-plan-v1.0.0.zip\n",
                encoding="utf-8",
            )
            r5 = self._run_repo_audit(m5)
            self.assertEqual(r5.returncode, 0, r5.stdout + r5.stderr)

            # 6. Undeclared runtime helper in scripts/ fails audit
            m6 = base / "m6-undeclared"
            self._copy_tracked_repo(m6)
            extra_script = m6 / "scripts" / "undeclared_helper.py"
            extra_script.write_text('"""Undeclared helper."""\n', encoding="utf-8")
            subprocess.run(["git", "add", "scripts/undeclared_helper.py"], cwd=m6, check=True)
            r6 = self._run_repo_audit(m6)
            self.assertNotEqual(r6.returncode, 0, "Undeclared runtime helper must fail audit")
            self.assertIn("undeclared_helper.py", r6.stderr)

            # 7. Local script placed in web membership fails audit
            m7 = base / "m7-web-leak"
            self._copy_tracked_repo(m7)
            mp = m7 / "distribution-manifest.json"
            mdata = json.loads(mp.read_text(encoding="utf-8"))
            mdata["files"]["scripts/inventory.py"]["web"] = True
            mdata["files"]["scripts/inventory.py"]["web_archive_path"] = "study-plan/inventory.py"
            mp.write_text(json.dumps(mdata, indent=2) + "\n", encoding="utf-8")
            r7 = self._run_repo_audit(m7)
            self.assertNotEqual(r7.returncode, 0, "Local script in web membership must fail audit")
            self.assertIn("scripts/inventory.py", r7.stderr)

            # 8. Corrupted SHA256SUMS.txt fails audit
            corrupt_dist = base / "m8-bad-sum"
            build_release.build_release(corrupt_dist)
            csums = corrupt_dist / "SHA256SUMS.txt"
            csums.write_text(csums.read_text(encoding="utf-8").replace(
                csums.read_text(encoding="utf-8")[:4], "0000", 1
            ), encoding="utf-8")
            r8 = self._run_repo_audit(baseline, corrupt_dist)
            self.assertNotEqual(r8.returncode, 0, "Corrupted SHA256SUMS.txt must fail audit")
            self.assertIn("checksum", r8.stderr.lower())

    def test_license_audit_mutation_guards(self) -> None:
        raw_tracked = subprocess.run(
            ["git", "ls-files", "-z", "--cached"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout
        tracked_rel = [p.decode("utf-8") for p in raw_tracked.split(b"\0") if p]

        def copy_repo(dest: Path) -> None:
            for rel in tracked_rel:
                src = ROOT / rel
                if src.is_file():
                    target = dest / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, target)
            subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
            subprocess.run(["git", "add", "."], cwd=dest, check=True)

        def run_audit(repo_dir: Path) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, str(ROOT / "tools" / "audit_repo.py"), "--root", str(repo_dir)],
                cwd=repo_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )

        # Build stale probes dynamically so this test file itself stays clean.
        probe_hyphen = "-".join(["source", "available"])
        probe_wrapped = "No-Sale\n" + "License"
        probe_notice_path = "study-plan/" + "NOTICE.txt"
        probe_notice_link = "[NOTICE](" + "NOTICE)"

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Truncated/corrupted LICENSE (notice-preservation paragraph removed) fails audit.
            m_lic = base / "m-license-truncated"
            copy_repo(m_lic)
            lic_path = m_lic / "LICENSE"
            lic_text = lic_path.read_text(encoding="utf-8")
            notice_para = (
                "The above copyright notice and this permission notice shall be included in all\n"
                "copies or substantial portions of the Software.\n"
            )
            self.assertIn(notice_para, lic_text)
            lic_path.write_text(lic_text.replace(notice_para, ""), encoding="utf-8")
            r_lic = run_audit(m_lic)
            self.assertNotEqual(r_lic.returncode, 0, "Truncated LICENSE must fail audit")
            self.assertIn("LICENSE", r_lic.stderr)

            # 2. README.md without MIT License reference fails audit.
            m_readme = base / "m-readme-no-mit"
            copy_repo(m_readme)
            readme_path = m_readme / "README.md"
            readme_text = readme_path.read_text(encoding="utf-8")
            mutated_readme = re.sub(r"mit license", "custom terms", readme_text, flags=re.I)
            self.assertNotEqual(mutated_readme, readme_text)
            readme_path.write_text(mutated_readme, encoding="utf-8")
            r_readme = run_audit(m_readme)
            self.assertNotEqual(r_readme.returncode, 0, "README.md missing MIT License must fail audit")
            self.assertIn("README.md", r_readme.stderr)

            # 3. Stale license strings (including line-wrapped and NOTICE variants) in a tracked file fail audit.
            for idx, (label, probe) in enumerate(
                [
                    ("hyphenated-stale", probe_hyphen),
                    ("wrapped-stale", probe_wrapped),
                    ("notice-path", probe_notice_path),
                    ("notice-link", probe_notice_link),
                ],
                start=1,
            ):
                m_stale = base / f"m-stale-{idx}-{label}"
                copy_repo(m_stale)
                target = m_stale / "CONTRIBUTING.md"
                target.write_text(
                    target.read_text(encoding="utf-8") + f"\nLegacy note: {probe}\n",
                    encoding="utf-8",
                )
                r_stale = run_audit(m_stale)
                self.assertNotEqual(r_stale.returncode, 0, f"Stale license probe ({label}) must fail audit")
                self.assertIn("CONTRIBUTING.md", r_stale.stderr)

            # 4. Those same stale license strings are allowed in CHANGELOG.md and untracked local files.
            m_exempt = base / "m-exempt"
            copy_repo(m_exempt)
            all_probes = "\n".join([probe_hyphen, probe_wrapped, probe_notice_path, probe_notice_link])
            changelog = m_exempt / "CHANGELOG.md"
            changelog.write_text(
                changelog.read_text(encoding="utf-8") + f"\nHistorical note:\n{all_probes}\n",
                encoding="utf-8",
            )
            scratch_note = m_exempt / ".scratch" / "notes.md"
            scratch_note.parent.mkdir(parents=True, exist_ok=True)
            scratch_note.write_text(f"Local scratch:\n{all_probes}\n", encoding="utf-8")
            r_exempt = run_audit(m_exempt)
            self.assertEqual(r_exempt.returncode, 0, r_exempt.stdout + r_exempt.stderr)
            self.assertIn("AUDIT OK", r_exempt.stdout)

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
        for token in ("<Module> plan.md", "<Module> exam patterns.md", "<Module> plan mobile.txt", "STUDY_HANDOFF.md", "STUDY_REVIEW.md"):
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
        for token in ("STUDY_HANDOFF.md", "STUDY_REVIEW.md", "<Module> plan.md", "<Module> exam patterns.md", "<Module> plan mobile.txt"):
            self.assertIn(token, starter)
        self.assertIn("STUDY_REVIEW.md", review)
        self.assertIn("STUDY_HANDOFF.md", cont)

    # Both browser routes must follow the same v2 publication contract.
    _CORE_TOKENS = (
        "STUDY_HANDOFF.md", "STUDY_EVIDENCE_<batch>.md", "STUDY_REVIEW.md",
        "<Module> plan.md", "<Module> plan mobile.txt", "<Module> exam patterns.md",
        "Manual Parallel", "up to five", "CONTINUE:", "task boundaries", "80/20", "Excellence",
    )
    _CORE_LOWER = (
        "union of sittings", "no exams", "canonical id", "never quote",
        "question type grouping", "worker prompt", "no secondary upload is required to start",
        "never claim you launched, timed, or cancelled", "100% manual", "stable ids",
        "independent review", "instructor guidance", "prerequisites", "rtl",
    )
    _FORBIDDEN_BROWSER_CONTROLS = (
        "study_solutions.md", "study_checklist", "study_plan.md", "study_mock_",
        "study_marking_", "exam_patterns.md", "solution depth", "study windows",
        "answer visibility", "diagnostic", "phone layout",
        "spending limit",
        "runtime ceiling",
        "runtime limit",
        "provider grant",
        "automated checker",
        "retry limit",
        "retry cap",
        "slot limit",
        "fallback model",
        "temporary render",
        "temp-render",
        "local dispatch",
    )

    def _basic_blocks(self) -> list[str]:
        content = (ROOT / "assets" / "STUDY_PLAN_BASIC_CHAT.md").read_text(encoding="utf-8")
        return [body for lang, body in extract_fenced_blocks(content) if lang == "text"]

    def test_browser_cores_carry_v300_directives_within_budget(self) -> None:
        _name, _desc, body = parse_web_skill()
        starter, _review, _cont = self._basic_blocks()
        for label, core in (("web skill", body), ("basic starter", starter)):
            self.assertLessEqual(len(core.strip()), 8000, f"{label} core exceeds 8000 chars")
            for token in self._CORE_TOKENS:
                self.assertIn(token, core, f"{label} core missing v3.0.0 directive token: {token}")
            lowered = core.lower()
            for token in self._CORE_LOWER:
                self.assertIn(token, lowered, f"{label} core missing directive: {token}")
            for token in ("td", "tp", "readable", "plain text", "reconcil", "completion", "subpart"):
                self.assertIn(token, lowered, f"{label} core missing directive: {token}")
            # One numbered intake: visible numbers 1-5 as line starts (strategy question removed).
            numbers = {int(m.group(1)) for m in re.finditer(r"^([1-9])\.", core, flags=re.M)}
            self.assertEqual(numbers, {1, 2, 3, 4, 5}, f"{label} intake not numbered 1-5: {sorted(numbers)}")
            for forbidden in self._FORBIDDEN_BROWSER_CONTROLS:
                self.assertNotIn(forbidden, lowered, f"{label} core must omit local control: {forbidden}")

    def test_basic_review_and_continuation_blocks_synchronized(self) -> None:
        _starter, review, cont = self._basic_blocks()
        review_lower = review.lower()
        for token in ("study_review.md", "question type grouping", "canonical id"):
            self.assertIn(token, review_lower)
        self.assertIn("never quote", review_lower)
        self.assertIn("priorities", review_lower)
        cont_lower = cont.lower()
        self.assertIn("STUDY_HANDOFF.md", cont)
        self.assertIn("STUDY_EVIDENCE_<batch>.md", cont)
        self.assertIn("missing or changed", cont_lower)
        self.assertIn("CONTINUE:", cont)

    def test_web_skill_description_supports_td_tp_and_optional_exams(self) -> None:
        _name, desc, _body = parse_web_skill()
        self.assertIn("TD", desc)
        self.assertIn("TP", desc)
        self.assertIn("optional past exams", desc.lower())

    def test_all_four_browser_guides_carry_live_rubrics_and_fallbacks(self) -> None:
        guides = {
            "docs/gemini-web-guide.md": (),
            "docs/chatgpt-web-guide.md": (),
            "docs/claude-web-guide.md": ("study-plan/SKILL.md", "study-plan/LICENSE.txt"),
            "docs/basic-chat-guide.md": (),
        }
        for rel, artifacts in guides.items():
            text = (ROOT / rel).read_text(encoding="utf-8")
            lowered = text.lower()
            self.assertIn("2026-12-24", text, f"{rel} missing checked date")
            self.assertIn("fallback", lowered, f"{rel} missing absent-feature fallback")
            self.assertIn("manual parallel", lowered, f"{rel} missing manual-parallel walkthrough")
            self.assertIn("STUDY_EVIDENCE_<batch>.md", text, f"{rel} missing progressive-evidence split")
            self.assertIn("no past exams", lowered, f"{rel} missing no-exam path")
            for scenario in ("E07", "E08", "E09", "E10", "E18", "E19"):
                self.assertIn(scenario, text, f"{rel} live rubric missing {scenario}")
            self.assertIn("live", lowered)
            for artifact in artifacts:
                self.assertIn(artifact, text, f"{rel} missing ZIP artifact {artifact}")
        self.assertIn("zero local scripts", (ROOT / "docs" / "claude-web-guide.md").read_text(encoding="utf-8").lower())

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

    def test_domain_docs_declared_and_architecture_counts_match_manifest(self) -> None:
        manifest = json.loads((ROOT / "distribution-manifest.json").read_text(encoding="utf-8"))
        files = manifest["files"]
        non_pkg_exact = manifest["non_packaged"]["exact"]
        domain_docs = (
            "GLOSSARY.md",
            "docs/adr/0001-progressive-two-section-plan.md",
            "docs/adr/0002-native-bidi-no-rtl-markers.md",
            "docs/adr/0003-zed-preview-and-unicode-math.md",
            "docs/adr/0004-stdlib-document-preparation-and-cache.md",
            "docs/adr/0005-five-audits-and-digest-review-invalidation.md",
        )
        for rel in domain_docs:
            self.assertTrue((ROOT / rel).is_file(), f"Missing domain doc: {rel}")
            self.assertNotIn(rel, files, f"Domain doc must not be packaged: {rel}")
            self.assertEqual(non_pkg_exact.get(rel), "documentation", f"Domain doc missing explicit manifest declaration: {rel}")

        local_files = [rel for rel, entry in files.items() if entry.get("local")]
        py_helpers = [rel for rel in local_files if rel.endswith(".py")]
        arch = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
        self.assertIn(f"{len(local_files)} files including all {len(py_helpers)} Python helpers", arch)
        self.assertIn("zed-preview.json", arch)
        self.assertNotIn("with explicit undo", arch)

    def _copy_tracked_repo(self, dest: Path) -> list[str]:
        raw_tracked = subprocess.run(
            ["git", "ls-files", "-z", "--cached"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout
        tracked_rel = [p.decode("utf-8") for p in raw_tracked.split(b"\0") if p]
        for rel in tracked_rel:
            src = ROOT / rel
            if src.is_file():
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
        subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
        subprocess.run(["git", "add", "."], cwd=dest, check=True)
        return tracked_rel

    def _rewrite_checksum(self, sums_path: Path, archive_path: Path) -> None:
        new_hash = build_release.sha256_file(archive_path)
        updated = []
        for line in sums_path.read_text(encoding="utf-8").splitlines():
            _, name = line.split("  ", 1)
            updated.append(f"{new_hash}  {name}" if name == archive_path.name else line)
        sums_path.write_text("\n".join(updated) + "\n", encoding="utf-8")

    def _run_repo_audit(self, repo_dir: Path, dist_dir: Path | None = None) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, str(ROOT / "tools" / "audit_repo.py"), "--root", str(repo_dir)]
        if dist_dir is not None:
            cmd.extend(["--dist-dir", str(dist_dir)])
        return subprocess.run(cmd, cwd=repo_dir, capture_output=True, text=True, encoding="utf-8", errors="replace")

    def test_track3_vocabulary_and_exemptions(self) -> None:
        retired = "question " + "family"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._copy_tracked_repo(repo)
            glossary = repo / "GLOSSARY.md"
            original = glossary.read_text(encoding="utf-8")
            subprocess.run(["git", "rm", "--cached", "-q", glossary.name], cwd=repo, check=True)
            result = self._run_repo_audit(repo)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Missing tracked GLOSSARY.md", result.stderr)
            subprocess.run(["git", "add", glossary.name], cwd=repo, check=True)
            for term in ("Question type", "Evidence gap"):
                glossary.write_text(original.replace(f"**{term}**:", "**Removed**:"), encoding="utf-8")
                result = self._run_repo_audit(repo)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"GLOSSARY.md: missing definition for {term}", result.stderr)
            glossary.write_text(original, encoding="utf-8")
            for rel in ("GLOSSARY.md", "references/planning.md", "assets/web-skill/SKILL.md"):
                path = repo / rel
                before = path.read_text(encoding="utf-8")
                path.write_text(before + "\nUse " + retired, encoding="utf-8")
                result = self._run_repo_audit(repo)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"{rel}: retired", result.stderr)
                path.write_text(before, encoding="utf-8")
            scratch = repo / ".scratch/GLOSSARY.md"
            scratch.parent.mkdir(exist_ok=True)
            scratch.write_text(retired, encoding="utf-8")
            result = self._run_repo_audit(repo)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_document_preparation_distribution_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._copy_tracked_repo(repo)
            path = repo / "distribution-manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            helper = "scripts/doc_prep.py"
            entry = manifest["files"][helper]
            for change in ({"local": False}, {"release": False}, {"web": True}, {"disposition": "development"}, None):
                with self.subTest(change=change):
                    if change is None:
                        del manifest["files"][helper]
                    else:
                        manifest["files"][helper] = entry | change
                    path.write_text(json.dumps(manifest), encoding="utf-8")
                    result = self._run_repo_audit(repo)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("scripts/doc_prep.py must be a local", result.stderr)
            shutil.copy2(ROOT / path.name, path)
            for name in ("install.sh", "install.ps1"):
                installer = repo / name
                original = installer.read_text(encoding="utf-8")
                installer.write_text(original.replace(helper, "scripts/removed.py"), encoding="utf-8")
                result = self._run_repo_audit(repo)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(helper, result.stderr)
                installer.write_text(original + "\n# local note\n", encoding="utf-8")
            result = self._run_repo_audit(repo)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_track3_workflow_directives(self) -> None:
        directives = {
            "SKILL.md": ("role-assignment table", "doc_prep.py", "prerequisite-graph.json",
                         "selection-rationale.json", "five mandatory audits", "semantic digest",
                         "retry only missing or rejected slices", "already approved"),
            "references/intake.md": ("role-assignment table", "high + vision", "medium + vision",
                                     "explicit intake override"),
            "references/delegation.md": ("doc_prep.py", "already approved", "missing or rejected slices"),
            "references/planning.md": ("prerequisite-graph.json", "selection-rationale.json",
                                       "five mandatory audits", "semantic digest"),
            "references/outputs.md": ("semantic digest", "cache hits", "slice retries", "unavailable"),
        }
        browser = ("five mandatory audits", "evidence (", "foundations (", "minimality (", "coverage (",
                   "progression (", "distinct learning value", "skip repetitive drills",
                   "recursive prerequisites", "course, td, tp", "diagrams", "unverified visual as an evidence gap")
        for asset in ("assets/web-skill/SKILL.md", "assets/STUDY_PLAN_GEMINI.md", "assets/STUDY_PLAN_BASIC_CHAT.md"):
            directives[asset] = browser
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._copy_tracked_repo(repo)
            for rel, markers in directives.items():
                path = repo / rel
                original = path.read_text(encoding="utf-8")
                for marker in markers:
                    with self.subTest(rel=rel, marker=marker):
                        path.write_text(re.sub(re.escape(marker), "removed", original, flags=re.I), encoding="utf-8")
                        result = self._run_repo_audit(repo)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(f"{rel}: missing Track 3 directive {marker!r}", result.stderr)
                path.write_text(original + "\n", encoding="utf-8")
            result = self._run_repo_audit(repo)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_basic_starter_cannot_borrow_audits_from_review_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._copy_tracked_repo(repo)
            path = repo / "assets/STUDY_PLAN_BASIC_CHAT.md"
            starter, divider, review = path.read_text(encoding="utf-8").partition("## Review")
            marker = "five mandatory audits"
            self.assertIn(marker, review)
            path.write_text(starter.replace(marker, "checks") + divider + review, encoding="utf-8")
            result = self._run_repo_audit(repo)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"missing Track 3 directive {marker!r}", result.stderr)
            path.write_text(starter + divider + review.replace(marker, "five required audits"), encoding="utf-8")
            result = self._run_repo_audit(repo)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_web_asset_mutations_and_exemptions(self) -> None:
        assets = ("assets/web-skill/SKILL.md", "assets/STUDY_PLAN_GEMINI.md", "assets/STUDY_PLAN_BASIC_CHAT.md")
        probes = (
            ("Choose 80/20", "stale selectable 80/20"),
            ("Excellence strategy", "stale selectable strategy terminology"),
            ("80/20 strategy", "stale selectable strategy terminology"),
            ("custom mix", "stale custom mixed-language"),
            ("How to handle technical vocabulary", "stale mixed-language technical vocabulary"),
            ("Insert RLM", "stale generated Unicode bidi"),
            ("explicit undo", "stale explicit undo"),
            ("\u200f", "literal Unicode bidi control"),
        )
        markers = ("essential", "road to excellence", "milestone", "zero prior knowledge",
                   "missing foundation", "disjoint", "reading minimality", "verbatim",
                   "arabic, english, or french", "bidi", "44", "unicode math", "zed", "unverified")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._copy_tracked_repo(repo)

            def rejected(rel, message):
                result = self._run_repo_audit(repo)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(any(rel in line and message in line for line in result.stderr.splitlines()),
                                result.stderr)

            for rel in assets:
                target = repo / rel
                original = target.read_text(encoding="utf-8")
                for probe, message in probes:
                    with self.subTest(rel=rel, probe=probe):
                        target.write_text(original + "\n" + probe, encoding="utf-8")
                        rejected(rel, message)
                for marker in markers:
                    with self.subTest(rel=rel, marker=marker):
                        target.write_text(re.sub(re.escape(marker), "removed", original, flags=re.I), encoding="utf-8")
                        rejected(rel, f"expected {marker!r}")
                target.write_bytes(b"\xff")
                rejected(rel, "non-UTF-8 web/chat asset")
                target.unlink()
                rejected(rel, "Missing tracked web/chat asset")
                target.write_text(original, encoding="utf-8")
                subprocess.run(["git", "rm", "--cached", "-q", rel], cwd=repo, check=True)
                rejected(rel, "Missing tracked web/chat asset")
                subprocess.run(["git", "add", rel], cwd=repo, check=True)

            # The same historical wording outside packaged assets is exempt.
            scratch = repo / ".scratch" / "web.md"
            scratch.parent.mkdir(exist_ok=True)
            for path in (scratch, repo / "CHANGELOG.md"):
                with path.open("a", encoding="utf-8") as stream:
                    stream.write("\n" + "\n".join(probe for probe, _ in probes))
            restored = self._run_repo_audit(repo)
            self.assertEqual(restored.returncode, 0, restored.stderr)

    def test_local_strategy_audit_guard_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            failing_cases = [
                ("SKILL.md", "\n80/20 mode\n", "retired 80/20 or Excellence mode/strategy"),
                ("agents/openai.yaml", "\n# Regression: prepare an 80/20 or Excellence study plan\n", "agents/openai.yaml"),
                ("SKILL.md", "\nCapture **strategy**.\n", "strategy capture requirement"),
                ("SKILL.md", "\nA 80/20 / B Excellence\n", "selectable A/B strategy option"),
                ("references/intake.md", "\nStudy strategy\n", "study strategy intake prompt"),
                ("references/planning.md", "\nCheck strategy fit (80/20 vs. Excellence).\n", "references/planning.md"),
                ("references/outputs.md", "\nPut extra work under `## Optional work`.\n", "references/outputs.md"),
                (
                    "examples/synthetic-linear-algebra/README.md",
                    "\nAsk your agent for `$study-plan`, choose English and 80/20.\n",
                    "examples/synthetic-linear-algebra/README.md",
                ),
            ]
            for idx, (rel, snippet, expected_token) in enumerate(failing_cases):
                repo = base / f"strat-fail-{idx}"
                self._copy_tracked_repo(repo)
                target = repo / rel
                target.write_text(target.read_text(encoding="utf-8") + snippet, encoding="utf-8")
                res = self._run_repo_audit(repo)
                self.assertNotEqual(res.returncode, 0, f"Strategy regression in {rel} must fail audit")
                self.assertIn(expected_token, res.stderr)
                self.assertIn("strategy", res.stderr.lower())

            # Untracked local .scratch notes and exempt ADR/CHANGELOG entries must stay exempt from strategy guard.
            exempt_repo = base / "strat-exempt"
            self._copy_tracked_repo(exempt_repo)
            scratch = exempt_repo / ".scratch" / "design.md"
            scratch.parent.mkdir(parents=True)
            scratch.write_text("".join(snippet for _, snippet, _ in failing_cases), encoding="utf-8")
            adr = exempt_repo / "docs" / "adr" / "0001-progressive-two-section-plan.md"
            adr.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "docs" / "adr" / "0001-progressive-two-section-plan.md", adr)
            subprocess.run(["git", "add", "docs/adr/0001-progressive-two-section-plan.md"], cwd=exempt_repo, check=True)
            res = self._run_repo_audit(exempt_repo)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertNotIn("docs/adr/0001-progressive-two-section-plan.md", res.stderr)

    def test_synthetic_linear_algebra_example_track2_contract(self) -> None:
        sys.path.insert(0, str(ROOT / "scripts"))
        import checklist  # noqa: E402
        import markdown_lint  # noqa: E402

        ex_dir = ROOT / "examples" / "synthetic-linear-algebra"
        plan_path = ex_dir / "Linear Algebra plan.md"
        mobile_path = ex_dir / "Linear Algebra plan mobile.txt"
        report_path = ex_dir / "Linear Algebra exam patterns.md"
        readme_path = ex_dir / "README.md"

        plan_text = plan_path.read_text(encoding="utf-8")
        mobile_text = mobile_path.read_text(encoding="utf-8")
        report_text = report_path.read_text(encoding="utf-8")
        readme_text = readme_path.read_text(encoding="utf-8")

        for path in (plan_path, report_path):
            lint_res = markdown_lint.lint_file(path, root=ex_dir)
            self.assertTrue(lint_res["ok"], f"{path.name} failed markdown lint: {lint_res['violations']}")
        for path, text in ((plan_path, plan_text), (mobile_path, mobile_text), (report_path, report_text), (readme_path, readme_text)):
            self.assertIsNone(markdown_lint.find_bidi_control(text), f"{path.name} contains a Unicode bidi control")

        parity = checklist.validate_module_parity(plan_text, mobile_text)
        self.assertTrue(parity["ok"], f"Example parity failed: {parity['violations']}")

        self.assertIn("## Essential — 80/20", plan_text)
        self.assertIn("## Beyond 80/20 — Road to Excellence", plan_text)
        self.assertIn("- [ ] Essential — 80/20 complete", plan_text)
        self.assertIn("============================\nEssential — 80/20\n============================", mobile_text)
        self.assertIn("----------------------------\n[ ] Essential — 80/20 complete\n    Stop here or continue below.\n----------------------------", mobile_text)
        self.assertIn("### 3. Vectors", plan_text)
        self.assertIn("### 4. Matrices", plan_text)
        self.assertNotIn("Optional work", plan_text)

        for idx, line in enumerate(mobile_text.splitlines(), start=1):
            self.assertLessEqual(len(line), 44, f"Mobile example line {idx} exceeds 44 chars ({len(line)}): {line!r}")

        self.assertIn("Historical recurrence", report_text)
        self.assertIn("Upcoming exam guidance", report_text)
        self.assertNotIn("80/20 example", readme_text.lower())
        self.assertNotIn("choose english and 80/20", readme_text.lower())

    def test_local_language_audit_guard_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            failing_cases = [
                ("SKILL.md", "\nOutput language: Arabic, English, French, or custom mix with instructions.\n"),
                ("references/intake.md", "\nOption: `D Custom mix` with mixing instructions.\n"),
                (
                    "references/outputs.md",
                    "\nKeep the confirmed module name, language, mixing instructions and exam guidance.\n",
                ),
                ("examples/synthetic-linear-algebra/README.md", "\nAsk for custom mixed-language output.\n"),
                ("agents/openai.yaml", "\n# Ask for language_mix_instructions during intake\n"),
            ]
            for idx, (rel, snippet) in enumerate(failing_cases):
                repo = base / f"lang-fail-{idx}"
                self._copy_tracked_repo(repo)
                target = repo / rel
                target.write_text(target.read_text(encoding="utf-8") + snippet, encoding="utf-8")
                res = self._run_repo_audit(repo)
                self.assertNotEqual(res.returncode, 0, f"Custom language regression in {rel} must fail audit")
                self.assertIn(rel, res.stderr)
                self.assertIn("local language", res.stderr.lower())

            exempt_repo = base / "lang-exempt"
            self._copy_tracked_repo(exempt_repo)
            scratch = exempt_repo / ".scratch" / "language-notes.md"
            scratch.parent.mkdir(parents=True)
            scratch.write_text("Old note: D Custom mix with language_mix_instructions.\n", encoding="utf-8")
            adr = exempt_repo / "docs" / "adr" / "0002-native-bidi-no-rtl-markers.md"
            adr.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "docs" / "adr" / "0002-native-bidi-no-rtl-markers.md", adr)
            subprocess.run(["git", "add", "docs/adr/0002-native-bidi-no-rtl-markers.md"], cwd=exempt_repo, check=True)
            cl = exempt_repo / "CHANGELOG.md"
            cl.write_text(cl.read_text(encoding="utf-8") + "\nHistorical: D Custom mix removed.\n", encoding="utf-8")
            res = self._run_repo_audit(exempt_repo)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_local_bidi_audit_guard_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            failing_cases = [
                ("examples/synthetic-linear-algebra/Linear Algebra plan.md", "\n\u200fArabic line\n"),
                ("SKILL.md", "\n\u2066isolated token\u2069\n"),
                ("references/outputs.md", "\nInsert RLM/LRI/PDI markers around Latin tokens.\n"),
                ("references/planning.md", "\nEmit RTL markers for Arabic headings.\n"),
                ("examples/synthetic-linear-algebra/README.md", "\nWrap Latin words in bidi isolate controls.\n"),
            ]
            for idx, (rel, snippet) in enumerate(failing_cases):
                repo = base / f"bidi-fail-{idx}"
                self._copy_tracked_repo(repo)
                target = repo / rel
                target.write_text(target.read_text(encoding="utf-8") + snippet, encoding="utf-8")
                res = self._run_repo_audit(repo)
                self.assertNotEqual(res.returncode, 0, f"Bidi regression in {rel} must fail audit")
                self.assertIn(rel, res.stderr)
                self.assertIn("local bidi", res.stderr.lower())

            exempt_repo = base / "bidi-exempt"
            self._copy_tracked_repo(exempt_repo)
            scratch = exempt_repo / ".scratch" / "bidi-notes.md"
            scratch.parent.mkdir(parents=True)
            scratch.write_text("Old note: \u200f Insert RLM/LRI/PDI markers around Latin tokens.\n", encoding="utf-8")
            adr = exempt_repo / "docs" / "adr" / "0002-native-bidi-no-rtl-markers.md"
            adr.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "docs" / "adr" / "0002-native-bidi-no-rtl-markers.md", adr)
            subprocess.run(["git", "add", "docs/adr/0002-native-bidi-no-rtl-markers.md"], cwd=exempt_repo, check=True)
            out_ref = exempt_repo / "references" / "outputs.md"
            out_ref.write_text(
                out_ref.read_text(encoding="utf-8") + "\nNever insert RLM or generate RTL markers.\n",
                encoding="utf-8",
            )
            res = self._run_repo_audit(exempt_repo)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_local_preview_and_manual_audit_guard_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            for rel in ("SKILL.md", "references/outputs.md"):
                for marker in ("zed_preview.py", "zed-preview.json"):
                    with self.subTest(rel=rel, marker=marker):
                        repo = base / (Path(rel).stem + marker)
                        self._copy_tracked_repo(repo)
                        target = repo / rel
                        target.write_text(target.read_text(encoding="utf-8").replace(marker, "removed"), encoding="utf-8")
                        result = self._run_repo_audit(repo)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(f"{rel}: local preview gate contract violation (missing required reference {marker!r})", result.stderr)

            # 3. Reintroducing checklist.py undo workflow in references/outputs.md fails audit
            r3 = base / "prev-undo"
            self._copy_tracked_repo(r3)
            outputs3 = r3 / "references" / "outputs.md"
            outputs3.write_text(
                outputs3.read_text(encoding="utf-8") + '\nRun `python3 "$S/scripts/checklist.py" undo --task T01`.\n',
                encoding="utf-8",
            )
            res3 = self._run_repo_audit(r3)
            self.assertNotEqual(res3.returncode, 0)
            self.assertIn("references/outputs.md", res3.stderr)
            self.assertIn("local preview", res3.stderr.lower())

            # 4. Untracked .scratch notes and ADR 0001 remain exempt
            exempt_repo = base / "prev-exempt"
            self._copy_tracked_repo(exempt_repo)
            scratch = exempt_repo / ".scratch" / "preview.md"
            scratch.parent.mkdir(parents=True)
            scratch.write_text("Old note: run checklist.py undo --task T01.\n", encoding="utf-8")
            adr = exempt_repo / "docs" / "adr" / "0001-progressive-two-section-plan.md"
            adr.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "docs" / "adr" / "0001-progressive-two-section-plan.md", adr)
            subprocess.run(["git", "add", "docs/adr/0001-progressive-two-section-plan.md"], cwd=exempt_repo, check=True)
            res_ok = self._run_repo_audit(exempt_repo)
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)

    def test_local_portable_preview_audit_guard_mutations_and_exemptions(self) -> None:
        combined_key = "links_and_" + "pdf_jumps"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Removing split check references from SKILL.md or references/outputs.md fails audit.
            for rel in ("SKILL.md", "references/outputs.md"):
                for token in ("ordinary_links", "portable_pdf_references", "native_pdf_navigation"):
                    with self.subTest(rel=rel, missing_token=token):
                        repo = base / f"miss-{Path(rel).stem}-{token}"
                        self._copy_tracked_repo(repo)
                        target = repo / rel
                        target.write_text(target.read_text(encoding="utf-8").replace(token, "removed"), encoding="utf-8")
                        res = self._run_repo_audit(repo)
                        self.assertNotEqual(res.returncode, 0)
                        self.assertIn(
                            f"{rel}: local portable preview contract violation (missing required check reference {token!r})",
                            res.stderr,
                        )

            # 2. Reintroducing combined links_and_pdf_jumps as an active requirement fails audit (local & web).
            for idx, (rel, snippet) in enumerate([
                ("SKILL.md", f"\nRecord verdicts for `{combined_key}` on fresh runs.\n"),
                ("references/outputs.md", f"\nRequire `{combined_key}=pass` before delivery.\n"),
                ("examples/synthetic-linear-algebra/README.md", f"\nCheck `{combined_key}` in preview.\n"),
                ("assets/web-skill/SKILL.md", f"\nCheck `{combined_key}` in preview.\n"),
            ]):
                with self.subTest(active_regression=rel):
                    repo = base / f"combined-fail-{idx}"
                    self._copy_tracked_repo(repo)
                    target = repo / rel
                    target.write_text(target.read_text(encoding="utf-8") + snippet, encoding="utf-8")
                    res = self._run_repo_audit(repo)
                    self.assertNotEqual(res.returncode, 0, f"Active {combined_key} regression in {rel} must fail audit")
                    self.assertIn(rel, res.stderr)
                    self.assertIn("local portable preview contract violation", res.stderr)

            # 3. Historical preservation wording (before or after token), untracked .scratch notes, and ADR-0003 stay exempt.
            exempt_repo = base / "portable-exempt"
            self._copy_tracked_repo(exempt_repo)
            scratch = exempt_repo / ".scratch" / "preview-notes.md"
            scratch.parent.mkdir(parents=True)
            scratch.write_text(f"Draft note: require {combined_key}=pass.\n", encoding="utf-8")
            out_ref = exempt_repo / "references" / "outputs.md"
            out_ref.write_text(
                out_ref.read_text(encoding="utf-8")
                + f"\nPreserve historical `{combined_key}=fail` records under the old schema.\n"
                + f"Never migrate `{combined_key}=fail` under the old schema.\n",
                encoding="utf-8",
            )
            adr = exempt_repo / "docs" / "adr" / "0003-zed-preview-and-unicode-math.md"
            adr.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "docs" / "adr" / "0003-zed-preview-and-unicode-math.md", adr)
            subprocess.run(["git", "add", "docs/adr/0003-zed-preview-and-unicode-math.md"], cwd=exempt_repo, check=True)
            res_ok = self._run_repo_audit(exempt_repo)
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)

    def test_contributor_agent_docs_policy_and_non_packaged_guards(self) -> None:
        contributor_docs = (
            "AGENTS.md",
            "CODING_STANDARDS.md",
            "docs/agents/domain.md",
            "docs/agents/issue-tracker.md",
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Baseline copy with built release archives passes and excludes all contributor docs from outputs.
            baseline = base / "baseline"
            self._copy_tracked_repo(baseline)
            base_dist = base / "base-dist"
            artifacts = build_release.build_release(base_dist)
            ok = self._run_repo_audit(baseline, base_dist)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            for zip_key in ("zip", "web_zip"):
                with zipfile.ZipFile(artifacts[zip_key], "r") as zf:
                    member_names = set(zf.namelist())
                for rel in contributor_docs:
                    self.assertNotIn(f"study-plan/{rel}", member_names)
            sh_text = (ROOT / "install.sh").read_text(encoding="utf-8")
            ps_text = (ROOT / "install.ps1").read_text(encoding="utf-8")
            for rel in contributor_docs:
                self.assertNotIn(rel, sh_text)
                self.assertNotIn(rel, ps_text)

            # 2. Removing any contributor doc from git tracking or disk fails audit.
            for idx, rel in enumerate(contributor_docs):
                with self.subTest(missing_contributor_doc=rel):
                    repo = base / f"missing-doc-{idx}"
                    self._copy_tracked_repo(repo)
                    subprocess.run(["git", "rm", "--cached", "-q", rel], cwd=repo, check=True)
                    res = self._run_repo_audit(repo)
                    self.assertNotEqual(res.returncode, 0, f"Untracked {rel} must fail audit")
                    self.assertIn(f"Missing tracked contributor agent doc: {rel}", res.stderr)

                    subprocess.run(["git", "add", rel], cwd=repo, check=True)
                    (repo / rel).unlink()
                    res_disk = self._run_repo_audit(repo)
                    self.assertNotEqual(res_disk.returncode, 0, f"Deleted {rel} must fail audit")
                    self.assertIn(f"Missing tracked contributor agent doc: {rel}", res_disk.stderr)

            # 3. Removing /writing-for-agents, narrowing scope, or dropping update trigger from AGENTS.md fails audit.
            doc_hdr = "## Documentation standard\n\n"
            lead = "- **Agent-consumed documents:** "
            policy_core = (
                "Apply `/writing-for-agents` when creating or updating "
                "any agent-consumed document, regardless of file extension"
            )
            policy_mutations: tuple[tuple[str, object], ...] = (
                ("missing-skill", lambda s: s.replace("/writing-for-agents", "style guide")),
                ("missing-target", lambda s: re.sub(r"any agent-consumed document", "README files", s, flags=re.I)),
                (
                    "missing-extension-scope",
                    lambda s: re.sub(r",?\s*regardless of (?:the )?file extension", " in Markdown files", s, flags=re.I),
                ),
                ("missing-update-verb", lambda s: re.sub(r"(?:creating|writing) or updating", "reading", s, flags=re.I)),
                (
                    "split-across-unrelated-bullets",
                    "- Apply `/writing-for-agents` to docs.\n"
                    "- Note: this applies to any agent-consumed document, regardless of file extension, when creating or updating.\n",
                ),
                ("negated-policy", f"- Do NOT {policy_core[0].lower()}{policy_core[1:]}.\n"),
                (
                    "negated-extension-scope",
                    "- Apply `/writing-for-agents` when creating or updating "
                    "any agent-consumed document only in Markdown, not regardless of file extension.\n",
                ),
                ("html-commented-policy", f"<!-- {policy_core}. -->\n"),
                ("fenced-block-policy", f"```md\n{policy_core}.\n```\n"),
                (
                    "negated-then-split-sentence",
                    "Never use `/writing-for-agents`.\n"
                    "Check docs when creating or updating any agent-consumed document regardless of file extension.\n",
                ),
                ("optionally-apply", f"- Optionally {policy_core[0].lower()}{policy_core[1:]}.\n"),
                ("skip-policy", f"- Skip {policy_core.removeprefix('Apply ')}.\n"),
                ("trailing-except-yaml", f"- {policy_core}, except for YAML files.\n"),
                ("trailing-not-required", f"- {policy_core}, or is not required.\n"),
                ("skill-suffix-legacy", f"- {policy_core.replace('/writing-for-agents', '/writing-for-agents-legacy')}.\n"),
                ("fence-indented-2-spaces", f"  ```md\n  {policy_core}.\n  ```\n"),
                ("fence-indented-3-spaces-tilde", f"   ~~~md\n   {policy_core}.\n   ~~~\n"),
                ("nested-4-tick-fence", f"````md\n```md\nexample\n```\n{policy_core}.\n````\n"),
                ("indented-code-block", f"    {policy_core}.\n"),
                ("indented-code-after-heading", f"## Documentation standard\n    {policy_core}.\n"),
                ("indented-code-after-bullet-blank", f"- Example:\n\n    {policy_core}.\n"),
                ("curly-dont-apply", f"- Don\u2019t {policy_core[0].lower()}{policy_core[1:]}.\n"),
                ("discouraged-policy", f"- {policy_core}, is discouraged.\n"),
                ("question-policy", f"- Should we {policy_core[0].lower()}{policy_core[1:]}?\n"),
                ("imperative-question-policy", f"- {policy_core}?\n"),
                ("exception-inside-example", f"- {policy_core} (including non-Markdown files except YAML).\n"),
                ("carveout-not-yaml", f"- {policy_core} (including non-Markdown files, not YAML).\n"),
                ("carveout-markdown-only", f"- {policy_core} (including Markdown only).\n"),
                ("carveout-omitting-yaml", f"- {policy_core} (including non-Markdown files, omitting YAML).\n"),
                ("carveout-without-openai-yaml", f"- {policy_core} (such as foo.md without agents/openai.yaml).\n"),
                ("carveout-skip-yaml", f"- {policy_core} (including non-Markdown files, skip YAML).\n"),
                ("carveout-outside-agents", f"- {policy_core} (e.g. foo.md, outside agents/).\n"),
                ("repeated-dots-path", f"- {policy_core} (including agents/openai..yaml).\n"),
                ("repeated-dots-filename", f"- {policy_core} (e.g. foo..md).\n"),
                ("unpaired-backtick-path", f"- {policy_core} (including `agents/openai.yaml).\n"),
            )
            expected_policy_err = (
                "AGENTS.md: must explicitly require /writing-for-agents when creating or updating "
                "any agent-consumed document regardless of file extension"
            )
            for label, spec in policy_mutations:
                with self.subTest(policy_mutation=label):
                    repo = base / f"policy-{label}"
                    self._copy_tracked_repo(repo)
                    agents_path = repo / "AGENTS.md"
                    original = agents_path.read_text(encoding="utf-8")
                    if callable(spec):
                        mutated = spec(original)
                    elif spec.startswith("## "):
                        mutated = spec
                    else:
                        mutated = doc_hdr + spec
                    self.assertNotEqual(mutated, original, f"Mutation {label} did not alter AGENTS.md")
                    agents_path.write_text(mutated, encoding="utf-8")
                    res = self._run_repo_audit(repo)
                    self.assertNotEqual(res.returncode, 0, f"AGENTS.md mutation ({label}) must fail audit")
                    self.assertIn(expected_policy_err, res.stderr)

            valid_prefix = f"{lead}Apply `/writing-for-agents` whenever creating or updating any agent-consumed document"
            valid_policies = (
                ("yaml-before-scope", f"{valid_prefix} (including `agents/openai.yaml`), regardless of file extension.\n"),
                ("not-only-markdown", f"{valid_prefix} (not only Markdown), regardless of file extension.\n"),
                (
                    "yaml-and-not-only-markdown",
                    f"{valid_prefix} (`agents/openai.yaml`, not only Markdown files), regardless of file extension.\n",
                ),
                (
                    "policy-after-nested-4-tick-fence",
                    f"````md\n```md\nExample only.\n```\n````\n\n{valid_prefix}, regardless of file extension.\n",
                ),
                (
                    "policy-with-inline-html-comment",
                    f"{lead}Apply `/writing-for-agents` <!-- policy --> whenever creating or updating "
                    "any agent-consumed document, regardless of file extension.\n",
                ),
                ("eg-yaml-before-scope", f"{valid_prefix} (e.g. agents/openai.yaml), regardless of file extension.\n"),
                ("comma-eg-yaml-before-scope", f"{valid_prefix}, e.g. agents/openai.yaml, regardless of file extension.\n"),
                (
                    "non-markdown-metadata-and-prompts",
                    f"{valid_prefix} in this repository, regardless of file extension "
                    "(including non-Markdown metadata such as `agents/openai.yaml` and standalone prompts).\n",
                ),
                (
                    "non-markdown-files-multi-path",
                    f"{valid_prefix} (including non-Markdown files such as `agents/openai.yaml` and `prompts/review.txt`), "
                    "regardless of file extension.\n",
                ),
                ("hidden-dir-path", f"{valid_prefix} (e.g. `.github/workflows/ci.yml`), regardless of file extension.\n"),
                (
                    "indented-code-unclosed-html-comment",
                    f"    <!-- example opener\n\n{valid_prefix}, regardless of file extension.\n",
                ),
            )
            for label, body in valid_policies:
                with self.subTest(valid_policy=label):
                    repo = base / f"valid-policy-{label}"
                    self._copy_tracked_repo(repo)
                    (repo / "AGENTS.md").write_text(doc_hdr + body, encoding="utf-8")
                    res = self._run_repo_audit(repo)
                    self.assertEqual(res.returncode, 0, f"Valid AGENTS.md ({label}) failed:\n{res.stdout}{res.stderr}")

            # 4. Packaging a contributor doc in manifest 'files', dropping it from non_packaged.exact,
            #    or assigning a non-'documentation' category fails audit.
            for idx, rel in enumerate(contributor_docs):
                with self.subTest(manifest_packaged=rel):
                    repo = base / f"pkg-doc-{idx}"
                    self._copy_tracked_repo(repo)
                    mp = repo / "distribution-manifest.json"
                    data = json.loads(mp.read_text(encoding="utf-8"))
                    data["files"][rel] = {
                        "disposition": "documentation",
                        "local": True,
                        "web": False,
                        "release": True,
                    }
                    mp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                    res = self._run_repo_audit(repo)
                    self.assertNotEqual(res.returncode, 0, f"Packaging {rel} must fail audit")
                    self.assertIn(f"must not be packaged in 'files': {rel}", res.stderr)

                with self.subTest(manifest_non_packaged_missing=rel):
                    repo = base / f"unclassified-doc-{idx}"
                    self._copy_tracked_repo(repo)
                    mp = repo / "distribution-manifest.json"
                    data = json.loads(mp.read_text(encoding="utf-8"))
                    del data["non_packaged"]["exact"][rel]
                    mp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                    res = self._run_repo_audit(repo)
                    self.assertNotEqual(res.returncode, 0, f"Unclassified {rel} must fail audit")
                    self.assertIn(f"must be declared as 'documentation' under non_packaged.exact: {rel}", res.stderr)

                with self.subTest(manifest_non_packaged_bad_category=rel):
                    repo = base / f"badcat-doc-{idx}"
                    self._copy_tracked_repo(repo)
                    mp = repo / "distribution-manifest.json"
                    data = json.loads(mp.read_text(encoding="utf-8"))
                    data["non_packaged"]["exact"][rel] = ""
                    mp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                    res = self._run_repo_audit(repo)
                    self.assertNotEqual(res.returncode, 0, f"Empty category for {rel} must fail audit")
                    self.assertIn(f"must be declared as 'documentation' under non_packaged.exact: {rel}", res.stderr)

            # 5. Injecting contributor docs into built local or web release ZIPs fails audit.
            for zip_key, leaked_rel in (("zip", "AGENTS.md"), ("web_zip", "docs/agents/issue-tracker.md")):
                with self.subTest(zip_leak=zip_key, leaked=leaked_rel):
                    bad_dist = base / f"bad-dist-leak-{zip_key}"
                    bad_artifacts = build_release.build_release(bad_dist)
                    archive_path = bad_artifacts[zip_key]
                    with zipfile.ZipFile(archive_path, "a") as zf:
                        zf.writestr(f"study-plan/{leaked_rel}", (ROOT / leaked_rel).read_bytes())
                    self._rewrite_checksum(bad_dist / "SHA256SUMS.txt", archive_path)
                    res_zip = self._run_repo_audit(baseline, bad_dist)
                    self.assertNotEqual(res_zip.returncode, 0, f"Leaking {leaked_rel} into {zip_key} must fail audit")
                    self.assertIn(f"unexpected entries: study-plan/{leaked_rel}", res_zip.stderr)

            # 6. Injecting contributor docs or docs/agents copies/globs into install.sh or install.ps1 fails audit
            #    with the specific installer exclusion diagnostic (even when list parity also fails).
            doc_diag = "contributor agent doc must not be referenced in installer: "
            dir_diag = "contributor agent doc directory must not be referenced in installer: docs/agents"
            installer_leaks: tuple[tuple[str, str, str | None, str, str], ...] = (
                ("sh-array-entry", "install.sh", '  "SKILL.md"\n', '  "SKILL.md"\n  "AGENTS.md"\n', doc_diag + "AGENTS.md"),
                ("sh-direct-copy", "install.sh", None, '\ncp "$PAYLOAD_SOURCE/AGENTS.md" "$STAGE_DIR/AGENTS.md"\n', doc_diag + "AGENTS.md"),
                ("sh-docs-agents-dir", "install.sh", None, '\ncp -R "$PAYLOAD_SOURCE/docs/agents" "$STAGE_DIR/docs/agents"\n', dir_diag),
                ("sh-docs-agents-glob", "install.sh", None, '\ncp "$PAYLOAD_SOURCE"/docs/agents/* "$STAGE_DIR/"\n', dir_diag),
                ("sh-docs-agents-star", "install.sh", None, '\ncp -R "$PAYLOAD_SOURCE"/docs/agents* "$STAGE_DIR/"\n', dir_diag),
                ("sh-docs-agents-star-slash", "install.sh", None, '\ncp "$PAYLOAD_SOURCE"/docs/agents*/* "$STAGE_DIR/"\n', dir_diag),
                ("sh-docs-agents-doublestar", "install.sh", None, '\ncp -R "$PAYLOAD_SOURCE"/docs/agents** "$STAGE_DIR/"\n', dir_diag),
                ("sh-doc-with-trailing-comment", "install.sh", None, '\ncp "$PAYLOAD_SOURCE/AGENTS.md" "$STAGE_DIR/AGENTS.md" # copy doc\n', doc_diag + "AGENTS.md"),
                ("sh-quoted-hash-not-comment", "install.sh", None, '\necho "not a comment # AGENTS.md"\n', doc_diag + "AGENTS.md"),
                ("sh-lowercase-doc", "install.sh", None, '\ncp "$PAYLOAD_SOURCE/agents.md" "$STAGE_DIR/agents.md"\n', doc_diag + "AGENTS.md"),
                ("ps1-array-entry", "install.ps1", '    "SKILL.md",\n', '    "SKILL.md",\n    "CODING_STANDARDS.md",\n', doc_diag + "CODING_STANDARDS.md"),
                ("ps1-direct-copy-backslash", "install.ps1", None, '\nCopy-Item "docs\\agents\\domain.md" "$Dest"\n', doc_diag + "docs/agents/domain.md"),
                ("ps1-windows-upper-backslash", "install.ps1", None, '\nCopy-Item "DOCS\\AGENTS\\ISSUE-TRACKER.MD" "$Dest"\n', doc_diag + "docs/agents/issue-tracker.md"),
                ("ps1-windows-lowercase", "install.ps1", None, '\nCopy-Item "$Source\\agents.md" "$Dest"\n', doc_diag + "AGENTS.md"),
                ("ps1-docs-agents-dir", "install.ps1", None, '\nCopy-Item -LiteralPath "$Source\\docs\\agents" -Destination "$Dest" -Recurse\n', dir_diag),
                ("ps1-docs-agents-glob", "install.ps1", None, '\nCopy-Item "$Source\\docs\\agents\\*" "$Dest" -Recurse\n', dir_diag),
                ("ps1-docs-agents-star", "install.ps1", None, '\nCopy-Item "$Source\\docs\\agents*" "$Dest" -Recurse\n', dir_diag),
                ("ps1-docs-agents-star-slash", "install.ps1", None, '\nCopy-Item "$Source\\docs\\agents*\\*" "$Dest" -Recurse\n', dir_diag),
                ("ps1-docs-agents-doublestar", "install.ps1", None, '\nCopy-Item "$Source\\docs\\agents**" "$Dest" -Recurse\n', dir_diag),
                ("ps1-unquoted-hash-bareword", "install.ps1", None, '\nCopy-Item foo#bar/AGENTS.md "$Dest"\n', doc_diag + "AGENTS.md"),
                ("ps1-herestring-hash-leak", "install.ps1", None, '\n$Note = @"\n# AGENTS.md\n"@\n', doc_diag + "AGENTS.md"),
                ("ps1-single-herestring-hash-leak", "install.ps1", None, "\n$Note = @'\n# AGENTS.md\n'@\n", doc_diag + "AGENTS.md"),
                (
                    "ps1-after-block-comment-and-trailing-slash",
                    "install.ps1",
                    None,
                    '\n<#\nnote\n#>\nWrite-Output "ok"; <# skip #> Copy-Item "$Source\\docs\\agents\\" "$Dest" # copy\n',
                    dir_diag,
                ),
                ("ps1-quoted-hash-not-comment", "install.ps1", None, '\nWrite-Output "not a comment # AGENTS.md"\n', doc_diag + "AGENTS.md"),
                ("ps1-quoted-block-comment-not-comment", "install.ps1", None, '\nWrite-Output "literal <# AGENTS.md"\n', doc_diag + "AGENTS.md"),
            )
            for label, inst_name, anchor, replacement, expected_diag in installer_leaks:
                with self.subTest(installer_leak=label):
                    inst_repo = base / f"inst-leak-{label}"
                    self._copy_tracked_repo(inst_repo)
                    inst_path = inst_repo / inst_name
                    orig = inst_path.read_text(encoding="utf-8")
                    if anchor is None:
                        mutated = orig + replacement
                    else:
                        self.assertIn(anchor, orig, f"Expected anchor missing from {inst_name} ({label})")
                        mutated = orig.replace(anchor, replacement, 1)
                    inst_path.write_text(mutated, encoding="utf-8")
                    res_inst = self._run_repo_audit(inst_repo)
                    self.assertNotEqual(res_inst.returncode, 0, f"Installer leak ({label}) must fail audit")
                    self.assertIn(f"{inst_name}:", res_inst.stderr)
                    self.assertIn(expected_diag, res_inst.stderr)
                    if label == "ps1-after-block-comment-and-trailing-slash":
                        expected_line = len(orig.splitlines()) + 5
                        self.assertIn(f"{inst_name}:{expected_line}: {expected_diag}", res_inst.stderr)

            # 7. Untracked .scratch/AGENTS.md, comments/unrelated filenames in both installers, and wrapped AGENTS.md stay exempt.
            exempt_repo = base / "contrib-exempt"
            self._copy_tracked_repo(exempt_repo)
            scratch_agents = exempt_repo / ".scratch" / "AGENTS.md"
            scratch_agents.parent.mkdir(parents=True)
            scratch_agents.write_text("draft without policy\n", encoding="utf-8")
            inst_sh = exempt_repo / "install.sh"
            inst_sh.write_text(
                inst_sh.read_text(encoding="utf-8")
                + "\n# Note: AGENTS.md is intentionally non-packaged.\n"
                + 'echo ok # Note: AGENTS.md and docs/agents/* are excluded.\n'
                + 'echo "$PAYLOAD_SOURCE/SUBAGENTS.md"\n'
                + 'echo "$PAYLOAD_SOURCE/mydocs/agents/note.md" "$PAYLOAD_SOURCE/docs/agents-extra/note.md"\n'
                + 'echo "$PAYLOAD_SOURCE/docs/agents-extra" "$PAYLOAD_SOURCE/docs/agents?" "$PAYLOAD_SOURCE/docs/agents[1]"\n'
                + 'echo "$PAYLOAD_SOURCE/docs/agents*?" "$PAYLOAD_SOURCE/docs/agents*[1]" "$PAYLOAD_SOURCE/docs/agents*-extra"\n'
                + 'echo "$PAYLOAD_SOURCE/docs/agents*.md" "$PAYLOAD_SOURCE/mydocs/agents*" # docs/agents*\n',
                encoding="utf-8",
            )
            inst_ps1 = exempt_repo / "install.ps1"
            inst_ps1.write_text(
                inst_ps1.read_text(encoding="utf-8")
                + "\n# Note: CODING_STANDARDS.md is intentionally non-packaged.\n"
                + 'Write-Output "ok" # Note: AGENTS.md and docs\\agents\\* are excluded.\n'
                + 'Write-Output "ok"# AGENTS.md\n'
                + "Write-Output 'ok'# AGENTS.md\n"
                + '(Write-Output "ok")# AGENTS.md\n'
                + 'if ($true) { Write-Output "ok" }# AGENTS.md\n'
                + "<#\nAGENTS.md\ndocs\\agents\\domain.md\ndocs\\agents\\*\n#>\n"
                + 'Write-Output "ok" <# AGENTS.md #>\n'
                + '$SafeDouble = @"\nSUBAGENTS.md\n"@ # AGENTS.md\n'
                + "$SafeSingle = @'\nSUBAGENTS.md\n'@# AGENTS.md\n"
                + 'Write-Output "$Source\\SUBAGENTS.md"\n'
                + 'Write-Output "$Source\\mydocs\\agents\\note.md" "$Source\\docs\\agents-extra\\note.md"\n'
                + 'Write-Output "$Source\\docs\\agents-extra" "$Source\\docs\\agents?" "$Source\\docs\\agents[1]"\n'
                + 'Write-Output "$Source\\docs\\agents*?" "$Source\\docs\\agents*[1]" "$Source\\docs\\agents*-extra"\n'
                + 'Write-Output "$Source\\docs\\agents*.md" "$Source\\mydocs\\agents*" # docs\\agents*\n',
                encoding="utf-8",
            )
            wrapped_agents = exempt_repo / "AGENTS.md"
            wrapped_orig = wrapped_agents.read_text(encoding="utf-8")
            wrapped_mut = wrapped_orig.replace(
                "whenever creating or updating any agent-consumed document",
                "whenever creating or updating\n  any agent-consumed document",
            )
            self.assertNotEqual(wrapped_mut, wrapped_orig, "Wrapped AGENTS.md mutation did not alter text")
            wrapped_agents.write_text(wrapped_mut, encoding="utf-8")
            res_exempt = self._run_repo_audit(exempt_repo)
            self.assertEqual(res_exempt.returncode, 0, res_exempt.stdout + res_exempt.stderr)

    def test_contributor_directory_at_shell_boundaries(self) -> None:
        for path in ("docs/agents*&& echo ok", "docs/agents| cat", "docs//agents"):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "directory"
                self._copy_tracked_repo(repo)
                with (repo / "install.sh").open("a", encoding="utf-8") as sh:
                    sh.write(f'\ncp -R -t "$STAGE_DIR" "$PAYLOAD_SOURCE"/{path}\n')
                result = self._run_repo_audit(repo)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("contributor agent doc directory must not be referenced", result.stderr)

    def test_installer_comment_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "comments"
            self._copy_tracked_repo(repo)
            with (repo / "install.ps1").open("a", encoding="utf-8") as ps:
                ps.write("\n<# note #># AGENTS.md\n$a[0]# AGENTS.md\n")
            with (repo / "install.sh").open("a", encoding="utf-8") as sh:
                sh.write("\n(echo ok)# AGENTS.md\necho docs//agents-extra| cat\necho docs/agents*.md&& echo ok\n")
            result = self._run_repo_audit(repo)
            self.assertEqual(result.returncode, 0, result.stderr)

            with (repo / "install.ps1").open("a", encoding="utf-8") as ps:
                ps.write('Copy-Item foo[0]#AGENTS.md "$Dest"\n')
            result = self._run_repo_audit(repo)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("install.ps1", result.stderr)
            self.assertIn("contributor agent doc must not be referenced in installer: AGENTS.md", result.stderr)

    def test_bash_expansion_hash_keeps_following_copy_visible(self) -> None:
        for word in ("$(echo ok)", "$((1+1))", "<(true)", ">(true)", r"\)"):
            with self.subTest(word=word), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp) / "expansion"
                self._copy_tracked_repo(repo)
                with (repo / "install.sh").open("a", encoding="utf-8") as sh:
                    sh.write(f'\necho {word}#tag && cp "$PAYLOAD_SOURCE/AGENTS.md" "$STAGE_DIR/"\n')
                result = self._run_repo_audit(repo)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("contributor agent doc must not be referenced in installer: AGENTS.md", result.stderr)

    def test_readme_desktop_mobile_and_v3_contract(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        lowered = readme.lower()

        # Desktop + mobile layout: no 4-column table, collapsible secondary presets, GFM admonitions.
        self.assertIsNone(
            re.search(r"^\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|", readme, re.M),
            "README.md must not use a wide 4-column Markdown table",
        )
        self.assertIn("<details>", readme)
        self.assertIn("</details>", readme)
        self.assertIsNotNone(re.search(r"^>\s*\[!(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]", readme, re.M))

        # No long unwrapped lines inside install shell/powershell fences that force mobile horizontal scroll.
        for lang, body in extract_fenced_blocks(readme):
            if lang in {"bash", "sh", "powershell", "pwsh"}:
                for line in body.splitlines():
                    self.assertLessEqual(
                        len(line),
                        90,
                        f"README.md {lang} block line exceeds 90 chars ({len(line)}): {line}",
                    )

        # Required v3 content overview markers.
        for marker in (
            "essential (80/20)",
            "road to excellence",
            "essential milestone",
            "zero prior knowledge",
            "arabic",
            "english",
            "french",
            "verbatim",
            "bidi",
            "zed",
            "okular",
            "native_pdf.py",
            "study-plan-pdf://",
            "doc_prep.py",
            "five mandatory audits",
            "semantic digest",
            "progress bar",
            "no_color",
            "contributing.md",
            "changelog.md",
        ):
            self.assertIn(marker, lowered, f"README.md missing expected v3 overview marker: {marker!r}")

        # Zero stale v2 strategy, custom-mix, undo, or domain-term regressions.
        # (MIT License, stale license, and npx guards are owned by tools/audit_repo.py.)
        stale_phrases = (
            "use " + "80/20",
            "custom " + "mixed-language",
            "keep " + "french technical terms",
            "explicit " + "undo",
            "question " + "family",
            "question " + "families",
        )
        for phrase in stale_phrases:
            self.assertNotIn(phrase, lowered, f"README.md contains stale phrase: {phrase!r}")

        # Follow /create-readme: link to dedicated metadata files rather than duplicating standalone sections.
        for heading in ("license", "contributing", "changelog"):
            self.assertIsNone(
                re.search(rf"^##\s+{heading}\b", lowered, re.M),
                f"README.md should link to {heading.upper()} in the footer instead of a standalone ## {heading} section",
            )

    def test_contributing_and_human_guides_aligned_with_v3(self) -> None:
        manifest = json.loads((ROOT / "distribution-manifest.json").read_text(encoding="utf-8"))
        local_count = sum(1 for entry in manifest["files"].values() if entry.get("local"))
        py_count = sum(
            1 for entry in manifest["files"].values()
            if entry.get("local") and entry.get("disposition") == "runtime_helper"
        )
        human_docs = (
            "CONTRIBUTING.md",
            "docs/architecture.md",
            "docs/basic-chat-guide.md",
            "docs/benchmark.md",
            "docs/chatgpt-web-guide.md",
            "docs/claude-web-guide.md",
            "docs/gemini-web-guide.md",
            "docs/release-evidence.md",
            "docs/troubleshooting.md",
            "docs/upgrading-and-uninstall.md",
        )
        # Stale license patterns are owned by tools/audit_repo.py (STALE_LICENSE_PATTERNS).
        stale_phrases = (
            "explicit " + "undo",
            "16 local " + "helper",
            "all 16 " + "helpers",
            "question " + "family",
            "question " + "families",
            "exercise " + "family",
            "exercise " + "families",
            "80/20 " + "strategy",
            "80/20 " + "mode",
            "excellence " + "strategy",
            "excellence " + "mode",
            "optional " + "work",
            "custom " + "mix",
            "custom " + "mixed-language",
        )
        for rel in human_docs:
            text = (ROOT / rel).read_text(encoding="utf-8")
            lowered = text.lower()
            with self.subTest(doc=rel, check="stale_phrases"):
                for phrase in stale_phrases:
                    self.assertNotIn(phrase, lowered, f"{rel} contains stale phrase: {phrase!r}")
            with self.subTest(doc=rel, check="mobile_shell_width"):
                for lang, body in extract_fenced_blocks(text):
                    if lang in {"bash", "sh", "powershell", "pwsh"}:
                        for line in body.splitlines():
                            self.assertLessEqual(
                                len(line),
                                90,
                                f"{rel} {lang} line exceeds 90 chars ({len(line)}): {line}",
                            )
            with self.subTest(doc=rel, check="in_page_anchors"):
                stripped = re.sub(r"```.*?```", "", text, flags=re.S)
                headings = {
                    re.sub(r"[^\w\s-]", "", h.strip().lower()).replace(" ", "-")
                    for h in re.findall(r"^#{1,6}\s+(.+)$", stripped, flags=re.M)
                }
                for anchor in re.findall(r"\]\(#([^)]+)\)", stripped):
                    self.assertIn(anchor, headings, f"{rel} has broken in-page anchor: #{anchor}")

        with self.subTest(check="manifest_counts"):
            self.assertIn(
                f"{local_count} files including all {py_count} Python helpers",
                (ROOT / "docs/architecture.md").read_text(encoding="utf-8"),
            )
            release_ev = (ROOT / "docs/release-evidence.md").read_text(encoding="utf-8")
            self.assertIn(f"contains {local_count} files", release_ev)
            self.assertIn(f"all {py_count} Python helpers", release_ev)
            self.assertIn(
                f"{py_count} local helper scripts",
                (ROOT / "docs/troubleshooting.md").read_text(encoding="utf-8"),
            )
            self.assertIn(
                f"all {py_count} helpers",
                (ROOT / "docs/upgrading-and-uninstall.md").read_text(encoding="utf-8"),
            )

        with self.subTest(check="v3_feature_coverage"):
            expected_markers = {
                "CONTRIBUTING.md": (
                    "doc_prep.py", "five mandatory audits", "semantic digest",
                    "progress bar", "native_pdf.py", "glossary.md",
                ),
                "docs/architecture.md": (
                    "eight differentiated roles", "doc_prep.py", "five mandatory audits",
                    "distinct learning value", "semantic digest", "native_pdf.py",
                    "study-plan-pdf://", "okular", "mit license", "progress bar",
                ),
                "docs/troubleshooting.md": (
                    "doc_prep.py", "native_pdf.py", "relink", "okular",
                    "progress bar", "no_color", "<module> plan mobile.txt",
                    "publish-module", "import-progress",
                ),
                "docs/upgrading-and-uninstall.md": (
                    "native_pdf.py", "uninstall", "relink", "progress bar",
                    "five mandatory audits", "mit license", "unresolvable",
                ),
                "docs/release-evidence.md": (
                    "distinct learning value", "five mandatory audits", "mit license",
                ),
            }
            for rel in (
                "docs/gemini-web-guide.md",
                "docs/claude-web-guide.md",
                "docs/chatgpt-web-guide.md",
                "docs/basic-chat-guide.md",
            ):
                expected_markers[rel] = (
                    "essential (80/20)", "road to excellence", "five mandatory audits",
                    "zero prior knowledge", "mit license",
                )
            for rel, markers in expected_markers.items():
                lowered = (ROOT / rel).read_text(encoding="utf-8").lower()
                for token in markers:
                    self.assertIn(token, lowered, f"{rel} missing v3 marker: {token!r}")

        with self.subTest(check="factual_guards"):
            arch = (ROOT / "docs/architecture.md").read_text(encoding="utf-8")
            self.assertNotIn("`native_pdf_navigation` and `validate`", arch)
            trouble = (ROOT / "docs/troubleshooting.md").read_text(encoding="utf-8")
            self.assertNotIn("`import-progress` honors on-disk", trouble)

    def test_scripts_stdlib_only_audit_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. Failing cases: top-level and from-import third-party packages in scripts/.
            for idx, snippet in enumerate([
                "import " + "requests\n",
                "from " + "yaml import safe_load\n",
            ]):
                with self.subTest(failing=snippet.strip()):
                    repo = base / f"stdlib-fail-{idx}"
                    self._copy_tracked_repo(repo)
                    target = repo / "scripts" / "timer.py"
                    target.write_text(target.read_text(encoding="utf-8") + "\n" + snippet, encoding="utf-8")
                    res = self._run_repo_audit(repo)
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn("scripts/timer.py", res.stderr)
                    self.assertIn("non-stdlib import in scripts/", res.stderr)

            # 2. Exempt cases: stdlib + sibling script imports in scripts/, third-party imports in tests/, and untracked .scratch/.
            repo = base / "stdlib-exempt"
            self._copy_tracked_repo(repo)
            script_target = repo / "scripts" / "timer.py"
            script_target.write_text(
                script_target.read_text(encoding="utf-8")
                + "\nimport json\nfrom scripts import subject_state\n",
                encoding="utf-8",
            )
            test_target = repo / "tests" / "test_scripts.py"
            test_target.write_text(
                test_target.read_text(encoding="utf-8")
                + "\ndef _unused_probe():\n    import " + "requests\n",
                encoding="utf-8",
            )
            scratch = repo / ".scratch" / "probe.py"
            scratch.parent.mkdir(parents=True)
            scratch.write_text("import " + "requests\n", encoding="utf-8")
            res_ok = self._run_repo_audit(repo)
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)

    def test_utf8_io_audit_guards(self) -> None:
        rt = "read" + "_text"
        wt = "write" + "_text"
        op = "op" + "en"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. Failing cases across scripts/ and tests/: missing encoding or non-UTF-8 encoding.
            failing_probes = [
                ("scripts/timer.py", f"def _p(p):\n    return p.{rt}()\n", "read_text() missing explicit UTF-8 encoding"),
                ("tests/test_scripts.py", f"def _p(p):\n    p.{wt}('x')\n", "write_text() missing explicit UTF-8 encoding"),
                ("scripts/timer.py", f"def _p():\n    return {op}('f', 'w')\n", "open() missing explicit UTF-8 encoding"),
                ("tests/test_scripts.py", f"def _p(p):\n    return p.{op}('r')\n", "Path.open() missing explicit UTF-8 encoding"),
                ("scripts/timer.py", f"def _p(p):\n    return p.{rt}(encoding='latin-1')\n", "read_text() missing explicit UTF-8 encoding"),
            ]
            for idx, (rel, snippet, expected_msg) in enumerate(failing_probes):
                with self.subTest(rel=rel, expected_msg=expected_msg):
                    repo = base / f"utf8-fail-{idx}"
                    self._copy_tracked_repo(repo)
                    target = repo / rel
                    target.write_text(target.read_text(encoding="utf-8") + "\n" + snippet, encoding="utf-8")
                    res = self._run_repo_audit(repo)
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn(rel, res.stderr)
                    self.assertIn(expected_msg, res.stderr)

            # 2. Exempt cases: explicit UTF-8 / UTF-8-SIG, binary modes, os.open / mod.open, and untracked .scratch/.
            repo = base / "utf8-exempt"
            self._copy_tracked_repo(repo)
            exempt_snippet = (
                f"\ndef _exempt(p, mod, os):\n"
                f"    p.{rt}(encoding='utf-8')\n"
                f"    p.{wt}('x', encoding='utf-8-sig')\n"
                f"    {op}('f', 'rb')\n"
                f"    p.{op}('wb')\n"
                f"    os.{op}('f', 0)\n"
                f"    mod.{op}('f')\n"
            )
            target = repo / "scripts" / "timer.py"
            target.write_text(target.read_text(encoding="utf-8") + exempt_snippet, encoding="utf-8")
            scratch = repo / ".scratch" / "probe.py"
            scratch.parent.mkdir(parents=True)
            scratch.write_text(f"def _s(p):\n    return p.{rt}()\n", encoding="utf-8")
            res_ok = self._run_repo_audit(repo)
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)

    def test_install_ps1_pure_ascii_and_no_bom_audit_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Clean repo passes pure-ASCII / no-BOM check.
            clean_repo = base / "ps1-clean"
            self._copy_tracked_repo(clean_repo)
            res_clean = self._run_repo_audit(clean_repo)
            self.assertEqual(res_clean.returncode, 0, res_clean.stdout + res_clean.stderr)

            # 2. Non-ASCII character in install.ps1 fails audit (Windows PowerShell 5.1 mojibake guard).
            non_ascii_repo = base / "ps1-non-ascii"
            self._copy_tracked_repo(non_ascii_repo)
            ps_path = non_ascii_repo / "install.ps1"
            ps_path.write_text(
                ps_path.read_text(encoding="utf-8") + "\n# block: \u2588\n",
                encoding="utf-8",
            )
            res_non_ascii = self._run_repo_audit(non_ascii_repo)
            self.assertNotEqual(res_non_ascii.returncode, 0, "Non-ASCII byte in install.ps1 must fail audit")
            self.assertIn("install.ps1", res_non_ascii.stderr)
            self.assertIn("pure ASCII", res_non_ascii.stderr)

            # 3. UTF-8 BOM prefix on install.ps1 fails audit.
            bom_repo = base / "ps1-bom"
            self._copy_tracked_repo(bom_repo)
            bom_ps = bom_repo / "install.ps1"
            bom_ps.write_bytes(b"\xef\xbb\xbf" + bom_ps.read_bytes())
            res_bom = self._run_repo_audit(bom_repo)
            self.assertNotEqual(res_bom.returncode, 0, "UTF-8 BOM in install.ps1 must fail audit")
            self.assertIn("UTF-8 BOM", res_bom.stderr)


if __name__ == "__main__":
    unittest.main()
