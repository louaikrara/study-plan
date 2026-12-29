"""Tests for structured Zed Markdown preview verification CLI and completion gating (#34)."""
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

from scripts import subject_state, zed_preview  # noqa: E402


def _make_checks(status: str = "pass", note: str = "") -> dict[str, dict[str, str]]:
    return {
        "wide_pane": {"status": status, "note": note},
        "narrow_pane": {"status": status, "note": note},
        "formulas": {"status": status, "note": note},
        "arabic_latin_bidi": {"status": status, "note": note},
        "ordinary_links": {"status": status, "note": note},
        "portable_pdf_references": {"status": status, "note": note},
        "checkbox_toggle": {"status": status, "note": note},
        "layout_spacing": {"status": status, "note": note},
    }


def _make_legacy_checks(status: str = "pass", note: str = "") -> dict[str, dict[str, str]]:
    return {
        "wide_pane": {"status": status, "note": note},
        "narrow_pane": {"status": status, "note": note},
        "formulas": {"status": status, "note": note},
        "arabic_latin_bidi": {"status": status, "note": note},
        "links_and_pdf_jumps": {"status": status, "note": note},
        "checkbox_toggle": {"status": status, "note": note},
        "layout_spacing": {"status": status, "note": note},
    }


def _make_record(**overrides: object) -> dict[str, object]:
    record: dict[str, object] = {
        "schema_version": zed_preview.ZED_PREVIEW_SCHEMA_VERSION,
        "zed_version": "1.34.0",
        "platform": "linux",
        "checks": _make_checks("pass"),
        "editor_limitations": [],
    }
    record.update(overrides)
    return record


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "zed_preview.py"), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class TestZedPreviewSchemaValidation(unittest.TestCase):
    def test_valid_record_with_all_required_checks_passes_validation(self) -> None:
        rec = _make_record(
            editor_limitations=[
                {
                    "id": "zed-1.34-rtl-wrap",
                    "description": "Multi-line wrapped Arabic paragraphs render wrapped lines in reverse vertical order.",
                    "affected_checks": ["arabic_latin_bidi", "narrow_pane"],
                    "mitigation": "Keep Arabic task rows and callouts concise.",
                }
            ]
        )
        result = zed_preview.validate_record(rec)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["errors"], [])

    def test_rejects_missing_or_empty_metadata_and_bad_checks(self) -> None:
        cases: list[tuple[str, object]] = [
            ("non-dict", []),
            ("missing zed_version", {k: v for k, v in _make_record().items() if k != "zed_version"}),
            ("empty zed_version", _make_record(zed_version="   ")),
            ("missing platform", {k: v for k, v in _make_record().items() if k != "platform"}),
            ("empty platform", _make_record(platform="")),
            ("missing checks", {k: v for k, v in _make_record().items() if k != "checks"}),
            (
                "missing required check",
                _make_record(checks={k: v for k, v in _make_checks().items() if k != "checkbox_toggle"}),
            ),
            (
                "unknown check key",
                _make_record(checks={**_make_checks(), "extra_check": {"status": "pass", "note": ""}}),
            ),
            (
                "invalid check status",
                _make_record(checks={**_make_checks(), "formulas": {"status": "skipped", "note": ""}}),
            ),
            (
                "check entry not object",
                _make_record(checks={**_make_checks(), "wide_pane": "pass"}),
            ),
            (
                "non-string check note",
                _make_record(checks={**_make_checks(), "layout_spacing": {"status": "pass", "note": 123}}),
            ),
        ]
        for label, payload in cases:
            with self.subTest(label=label):
                res = zed_preview.validate_record(payload)  # type: ignore[arg-type]
                self.assertFalse(res["ok"], f"Expected failure for {label}")
                self.assertTrue(res["errors"])

    def test_rejects_malformed_editor_limitations_and_optional_fields(self) -> None:
        cases: list[tuple[str, dict[str, object]]] = [
            ("limitations not list", _make_record(editor_limitations="bad")),
            ("empty string limitation", _make_record(editor_limitations=["   "])),
            ("dict missing description", _make_record(editor_limitations=[{"id": "lim-1"}])),
            (
                "dict unknown affected_check",
                _make_record(
                    editor_limitations=[{"description": "known bug", "affected_checks": ["bogus_check"]}]
                ),
            ),
            ("files_checked not list", _make_record(files_checked="plan.md")),
            ("files_checked empty item", _make_record(files_checked=[""])),
        ]
        for label, rec in cases:
            with self.subTest(label=label):
                res = zed_preview.validate_record(rec)
                self.assertFalse(res["ok"], f"Expected failure for {label}")
                self.assertTrue(res["errors"])


class TestZedPreviewRecordPersistence(unittest.TestCase):
    def test_writes_validated_record_to_private_planning_path_and_enforces_parent_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()

            with self.assertRaises(subject_state.WriterOwnershipError):
                zed_preview.record_zed_preview(
                    root,
                    zed_version="1.34.0",
                    platform="linux",
                    checks=_make_checks("pass"),
                    owner_role="reviewer",
                )
            record_path = root / zed_preview.ZED_PREVIEW_REL
            self.assertFalse(record_path.exists())

            saved = zed_preview.record_zed_preview(
                root,
                zed_version="1.34.0",
                platform="linux",
                checks=_make_checks("pass", note="Verified in live Zed 1.34.0"),
                editor_limitations=[
                    "Zed 1.34.0 renders multi-line wrapped Arabic paragraphs in reverse vertical order."
                ],
                files_checked=["Linear Algebra plan.md", "Linear Algebra exam patterns.md"],
            )
            self.assertTrue(record_path.is_file())
            on_disk = json.loads(record_path.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["zed_version"], "1.34.0")
            self.assertEqual(on_disk["platform"], "linux")
            self.assertEqual(on_disk["schema_version"], zed_preview.ZED_PREVIEW_SCHEMA_VERSION)
            self.assertEqual(on_disk["files_checked"], ["Linear Algebra plan.md", "Linear Algebra exam patterns.md"])
            self.assertTrue(on_disk["recorded_at"])
            self.assertEqual(saved["record"], on_disk)
            self.assertEqual(saved["path"], zed_preview.ZED_PREVIEW_REL)

            # Invalid update must not overwrite existing valid record.
            original_bytes = record_path.read_bytes()
            with self.assertRaises(zed_preview.ZedPreviewValidationError):
                zed_preview.record_zed_preview(
                    root,
                    zed_version="1.34.0",
                    platform="linux",
                    checks={**_make_checks("pass"), "formulas": {"status": "bad", "note": ""}},
                )
            self.assertEqual(record_path.read_bytes(), original_bytes)


class TestZedPreviewCompletionGate(unittest.TestCase):
    def test_all_pass_allows_clean_completion_without_disclosure(self) -> None:
        limitations = [
            "Zed 1.34.0 renders multi-line wrapped Arabic paragraphs in reverse vertical order.",
        ]
        rec = _make_record(editor_limitations=limitations)
        gate = zed_preview.evaluate_record(rec)
        self.assertTrue(gate["ok"])
        self.assertTrue(gate["gate_passed"])
        self.assertFalse(gate["blocks_completion"])
        self.assertEqual(gate["status"], "pass")
        self.assertFalse(gate["disclosure_required"])
        self.assertIsNone(gate["disclosure"])
        self.assertEqual(gate["failed_checks"], [])
        self.assertEqual(gate["unverified_checks"], [])
        self.assertEqual(len(gate["passed_checks"]), len(zed_preview.REQUIRED_CHECKS))
        self.assertEqual(gate["editor_limitations"], limitations)

    def test_any_fail_blocks_completion_even_with_unverified_checks(self) -> None:
        checks = _make_checks("pass")
        checks["arabic_latin_bidi"] = {"status": "fail", "note": "Leading N/M ratio dropped before Arabic text."}
        checks["checkbox_toggle"] = {"status": "unverified", "note": "Stopped after bidi failure."}
        rec = _make_record(checks=checks)
        gate = zed_preview.evaluate_record(rec)
        self.assertFalse(gate["ok"])
        self.assertFalse(gate["gate_passed"])
        self.assertTrue(gate["blocks_completion"])
        self.assertEqual(gate["status"], "blocked_failed_checks")
        self.assertFalse(gate["disclosure_required"])
        self.assertIsNone(gate["disclosure"])
        self.assertEqual(gate["failed_checks"], ["arabic_latin_bidi"])
        self.assertEqual(gate["unverified_checks"], ["checkbox_toggle"])

    def test_unverified_without_failures_passes_only_with_explicit_disclosure(self) -> None:
        rec = _make_record(
            zed_version="unavailable",
            platform="linux",
            checks=_make_checks("unverified", note="Zed is not installed in CI."),
        )
        gate = zed_preview.evaluate_record(rec)
        self.assertTrue(gate["ok"])
        self.assertTrue(gate["gate_passed"])
        self.assertFalse(gate["blocks_completion"])
        self.assertEqual(gate["status"], "pass_with_disclosure")
        self.assertTrue(gate["disclosure_required"])
        self.assertIsInstance(gate["disclosure"], str)
        self.assertIn("unverified", gate["disclosure"].lower())
        for check_name in zed_preview.REQUIRED_CHECKS:
            self.assertIn(check_name, gate["disclosure"])
        self.assertEqual(gate["failed_checks"], [])
        self.assertEqual(set(gate["unverified_checks"]), set(zed_preview.REQUIRED_CHECKS))

    def test_mixed_pass_and_unverified_discloses_only_unverified_checks(self) -> None:
        checks = _make_checks("pass")
        checks["narrow_pane"] = {"status": "unverified", "note": "Mobile-width pane skipped."}
        gate = zed_preview.evaluate_record(_make_record(checks=checks))
        self.assertEqual(gate["status"], "pass_with_disclosure")
        self.assertTrue(gate["disclosure_required"])
        self.assertEqual(gate["unverified_checks"], ["narrow_pane"])
        self.assertIn("narrow_pane", gate["disclosure"])
        self.assertNotIn("formulas", gate["disclosure"])

    def test_gate_blocks_on_missing_or_invalid_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            missing = zed_preview.evaluate_gate(root)
            self.assertFalse(missing["ok"])
            self.assertTrue(missing["blocks_completion"])
            self.assertEqual(missing["status"], "missing_record")

            bad_path = root / zed_preview.ZED_PREVIEW_REL
            bad_path.parent.mkdir(parents=True, exist_ok=True)
            bad_path.write_text('{"zed_version": "1.34.0"}', encoding="utf-8")
            invalid = zed_preview.evaluate_gate(root)
            self.assertFalse(invalid["ok"])
            self.assertTrue(invalid["blocks_completion"])
            self.assertEqual(invalid["status"], "invalid_record")
            self.assertTrue(invalid["errors"])


class TestZedPreviewCLI(unittest.TestCase):
    def test_cli_record_validate_and_gate_pass_fail_unverified_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()

            # Missing record blocks gate and fails validate.
            missing_val = _run_cli("validate", "--root", str(root), "--json", cwd=root)
            self.assertEqual(missing_val.returncode, 1)
            missing_gate = _run_cli("gate", "--root", str(root), "--json", cwd=root)
            self.assertEqual(missing_gate.returncode, 1)
            self.assertEqual(json.loads(missing_gate.stdout)["status"], "missing_record")

            # Unverified (Zed unavailable) writes record and gates exit 0 with explicit disclosure.
            rec_unv = _run_cli(
                "record",
                "--root",
                str(root),
                "--zed-version",
                "unavailable",
                "--platform",
                "linux",
                "--all-unverified",
                "--note",
                "Zed not installed in environment.",
                "--json",
                cwd=root,
            )
            self.assertEqual(rec_unv.returncode, 0, rec_unv.stdout + rec_unv.stderr)
            gate_unv = _run_cli("gate", "--root", str(root), "--json", cwd=root)
            self.assertEqual(gate_unv.returncode, 0, gate_unv.stdout + gate_unv.stderr)
            payload_unv = json.loads(gate_unv.stdout)
            self.assertEqual(payload_unv["status"], "pass_with_disclosure")
            self.assertTrue(payload_unv["disclosure_required"])
            self.assertIn("unverified", payload_unv["disclosure"].lower())

            # Failed check records validly (exit 0) and blocks gate (exit 1).
            rec_fail = _run_cli(
                "record",
                "--root",
                str(root),
                "--zed-version",
                "1.34.0",
                "--platform",
                "linux",
                "--all-pass",
                "--check",
                "arabic_latin_bidi=fail:Leading N/M ratio dropped before Arabic text.",
                "--limitation",
                "Zed 1.34.0 reverses wrapped multi-line Arabic paragraphs vertically.",
                "--json",
                cwd=root,
            )
            self.assertEqual(rec_fail.returncode, 0, rec_fail.stdout + rec_fail.stderr)
            val_fail = _run_cli("validate", "--root", str(root), "--json", cwd=root)
            self.assertEqual(val_fail.returncode, 0, val_fail.stdout + val_fail.stderr)
            gate_fail = _run_cli("gate", "--root", str(root), "--json", cwd=root)
            self.assertEqual(gate_fail.returncode, 1, gate_fail.stdout + gate_fail.stderr)
            payload_fail = json.loads(gate_fail.stdout)
            self.assertEqual(payload_fail["status"], "blocked_failed_checks")
            self.assertEqual(payload_fail["failed_checks"], ["arabic_latin_bidi"])
            self.assertEqual(len(payload_fail["editor_limitations"]), 1)

            # Fix and recheck -> all pass exits 0 cleanly with zero disclosure.
            lim_obj = json.dumps(
                {
                    "id": "zed-1.34-rtl-wrap",
                    "description": "Multi-line wrapped Arabic paragraphs render in reverse vertical order.",
                    "affected_checks": ["arabic_latin_bidi"],
                    "mitigation": "Keep Arabic rows concise.",
                }
            )
            rec_pass = _run_cli(
                "record",
                "--root",
                str(root),
                "--zed-version",
                "1.34.0",
                "--platform",
                "linux",
                "--all-pass",
                "--check",
                "arabic_latin_bidi=pass:Fixed with Arabic label first and parenthesized counts.",
                "--limitation",
                lim_obj,
                "--file",
                "Linear Algebra plan.md",
                "--json",
                cwd=root,
            )
            self.assertEqual(rec_pass.returncode, 0, rec_pass.stdout + rec_pass.stderr)
            gate_pass = _run_cli("gate", "--root", str(root), "--json", cwd=root)
            self.assertEqual(gate_pass.returncode, 0, gate_pass.stdout + gate_pass.stderr)
            payload_pass = json.loads(gate_pass.stdout)
            self.assertEqual(payload_pass["status"], "pass")
            self.assertFalse(payload_pass["disclosure_required"])
            self.assertIsNone(payload_pass["disclosure"])
            self.assertEqual(payload_pass["editor_limitations"][0]["id"], "zed-1.34-rtl-wrap")

    def test_cli_record_accepts_input_json_and_rejects_malformed_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            src_json = root / "input.json"
            src_json.write_text(json.dumps(_make_record(editor_limitations=["Known limit"])), encoding="utf-8")

            ok_in = _run_cli("record", "--root", str(root), "--input", str(src_json), "--json", cwd=root)
            self.assertEqual(ok_in.returncode, 0, ok_in.stdout + ok_in.stderr)
            self.assertTrue((root / zed_preview.ZED_PREVIEW_REL).is_file())

            bad_check = _run_cli(
                "record",
                "--root",
                str(root),
                "--zed-version",
                "1.34.0",
                "--platform",
                "linux",
                "--check",
                "invalid_syntax_no_equals",
                "--json",
                cwd=root,
            )
            self.assertEqual(bad_check.returncode, 2)

            bad_both = _run_cli(
                "record",
                "--root",
                str(root),
                "--zed-version",
                "1.34.0",
                "--platform",
                "linux",
                "--all-pass",
                "--all-unverified",
                "--json",
                cwd=root,
            )
            self.assertEqual(bad_both.returncode, 2)


class TestZedPreviewSplitChecksAndLegacyPreservation(unittest.TestCase):
    def test_legacy_links_and_pdf_jumps_failure_remains_blocking_and_unmigrated(self) -> None:
        legacy_checks = _make_legacy_checks("pass")
        legacy_checks["links_and_pdf_jumps"] = {
            "status": "fail",
            "note": "Relative exam PDF link opened unsupported binary tab in Zed 1.34.0.",
        }
        legacy_checks["arabic_latin_bidi"] = {
            "status": "unverified",
            "note": "Arabic intentionally unverified.",
        }
        legacy_rec = _make_record(checks=legacy_checks)

        # Historical record remains valid under the old schema on read.
        val = zed_preview.validate_record(legacy_rec)
        self.assertTrue(val["ok"], val["errors"])
        self.assertEqual(val.get("schema_mode"), "legacy")

        # Historical failure MUST still block — never migrated to pass or unverified.
        gate = zed_preview.evaluate_record(legacy_rec)
        self.assertFalse(gate["ok"])
        self.assertFalse(gate["gate_passed"])
        self.assertTrue(gate["blocks_completion"])
        self.assertEqual(gate["status"], "blocked_failed_checks")
        self.assertEqual(gate["failed_checks"], ["links_and_pdf_jumps"])
        self.assertEqual(gate["unverified_checks"], ["arabic_latin_bidi"])

        # Writing a fresh record must reject legacy schema and require split checks.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            with self.assertRaises(zed_preview.ZedPreviewValidationError):
                zed_preview.record_zed_preview(
                    root,
                    zed_version="1.34.0",
                    platform="linux",
                    checks=legacy_checks,
                )

            # Even a saved legacy record on disk blocks via CLI gate with exit 1.
            rec_path = root / zed_preview.ZED_PREVIEW_REL
            rec_path.parent.mkdir(parents=True, exist_ok=True)
            rec_path.write_text(json.dumps(legacy_rec), encoding="utf-8")
            cli_val = _run_cli("validate", "--root", str(root), "--json", cwd=root)
            self.assertEqual(cli_val.returncode, 0, cli_val.stdout + cli_val.stderr)
            cli_gate = _run_cli("gate", "--root", str(root), "--json", cwd=root)
            self.assertEqual(cli_gate.returncode, 1, cli_gate.stdout + cli_gate.stderr)
            payload = json.loads(cli_gate.stdout)
            self.assertEqual(payload["status"], "blocked_failed_checks")
            self.assertEqual(payload["failed_checks"], ["links_and_pdf_jumps"])

    def test_legacy_record_without_failures_still_requires_fresh_split_record(self) -> None:
        legacy_pass = _make_record(checks=_make_legacy_checks("pass"))
        gate = zed_preview.evaluate_record(legacy_pass)
        self.assertFalse(gate["ok"])
        self.assertFalse(gate["gate_passed"])
        self.assertTrue(gate["blocks_completion"])
        self.assertEqual(gate["status"], "legacy_schema_requires_fresh_record")
        self.assertTrue(gate["errors"])

    def test_mixing_legacy_and_split_checks_is_rejected(self) -> None:
        mixed = {**_make_checks("pass"), "links_and_pdf_jumps": {"status": "fail", "note": ""}}
        res = zed_preview.validate_record(_make_record(checks=mixed))
        self.assertFalse(res["ok"])
        self.assertTrue(res["errors"])

    def test_optional_native_pdf_navigation_failure_disclosed_when_required_checks_pass(self) -> None:
        checks = _make_checks("pass")
        checks["native_pdf_navigation"] = {
            "status": "fail",
            "note": "Zed 1.34.0 opens relative PDF links in unsupported binary tab.",
        }
        rec = _make_record(
            checks=checks,
            editor_limitations=[
                {
                    "id": "zed-1.34-pdf-binary-tab",
                    "description": "Relative PDF links open unsupported binary tab instead of jumping to #page=N.",
                    "affected_checks": ["native_pdf_navigation"],
                    "mitigation": "Use visible literal filename, exact page range, and passage/question locator.",
                }
            ],
        )
        val = zed_preview.validate_record(rec)
        self.assertTrue(val["ok"], val["errors"])

        gate = zed_preview.evaluate_record(rec)
        self.assertTrue(gate["ok"])
        self.assertTrue(gate["gate_passed"])
        self.assertFalse(gate["blocks_completion"])
        self.assertEqual(gate["status"], "pass_with_disclosure")
        self.assertTrue(gate["disclosure_required"])
        self.assertEqual(gate["failed_checks"], [])
        self.assertEqual(gate["optional_failed_checks"], ["native_pdf_navigation"])
        self.assertIn("native_pdf_navigation", gate["disclosure"])
        self.assertIn("fail", gate["disclosure"].lower())

    def test_optional_native_failure_plus_unverified_arabic_discloses_both(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            root.mkdir()
            rec_res = _run_cli(
                "record",
                "--root",
                str(root),
                "--zed-version",
                "1.34.0",
                "--platform",
                "linux",
                "--all-pass",
                "--check",
                "arabic_latin_bidi=unverified:Arabic live rendering intentionally unverified.",
                "--check",
                "native_pdf_navigation=fail:Relative PDF links do not jump directly in Zed 1.34.0.",
                "--json",
                cwd=root,
            )
            self.assertEqual(rec_res.returncode, 0, rec_res.stdout + rec_res.stderr)
            gate_res = _run_cli("gate", "--root", str(root), "--json", cwd=root)
            self.assertEqual(gate_res.returncode, 0, gate_res.stdout + gate_res.stderr)
            payload = json.loads(gate_res.stdout)
            self.assertEqual(payload["status"], "pass_with_disclosure")
            self.assertTrue(payload["disclosure_required"])
            self.assertEqual(payload["unverified_checks"], ["arabic_latin_bidi"])
            self.assertEqual(payload["optional_failed_checks"], ["native_pdf_navigation"])
            self.assertIn("arabic_latin_bidi", payload["disclosure"])
            self.assertIn("native_pdf_navigation", payload["disclosure"])

    def test_required_portable_or_ordinary_link_failure_blocks_even_if_optional_passes(self) -> None:
        for req_check in ("ordinary_links", "portable_pdf_references"):
            with self.subTest(req_check=req_check):
                checks = _make_checks("pass")
                checks[req_check] = {"status": "fail", "note": "Broken reference."}
                checks["arabic_latin_bidi"] = {"status": "unverified", "note": "Not tested."}
                checks["native_pdf_navigation"] = {"status": "pass", "note": "Custom handler worked."}
                gate = zed_preview.evaluate_record(_make_record(checks=checks))
                self.assertFalse(gate["ok"])
                self.assertFalse(gate["gate_passed"])
                self.assertTrue(gate["blocks_completion"])
                self.assertEqual(gate["status"], "blocked_failed_checks")
                self.assertEqual(gate["failed_checks"], [req_check])
                self.assertEqual(gate["unverified_checks"], ["arabic_latin_bidi"])

    def test_optional_native_unverified_is_disclosed_and_pass_needs_no_disclosure(self) -> None:
        checks_unv = _make_checks("pass")
        checks_unv["native_pdf_navigation"] = {"status": "unverified", "note": "Not attempted."}
        gate_unv = zed_preview.evaluate_record(_make_record(checks=checks_unv))
        self.assertTrue(gate_unv["gate_passed"])
        self.assertEqual(gate_unv["status"], "pass_with_disclosure")
        self.assertTrue(gate_unv["disclosure_required"])
        self.assertEqual(gate_unv["optional_unverified_checks"], ["native_pdf_navigation"])
        self.assertIn("native_pdf_navigation", gate_unv["disclosure"])

        checks_pass = _make_checks("pass")
        checks_pass["native_pdf_navigation"] = {"status": "pass", "note": "Opt-in viewer verified."}
        gate_pass = zed_preview.evaluate_record(_make_record(checks=checks_pass))
        self.assertTrue(gate_pass["gate_passed"])
        self.assertEqual(gate_pass["status"], "pass")
        self.assertFalse(gate_pass["disclosure_required"])
        self.assertEqual(gate_pass["optional_passed_checks"], ["native_pdf_navigation"])
