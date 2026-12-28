# Study-plan v2.0.0 verification

## Reproduce locally

Run from the repository root with Python 3.10+ and PowerShell available for the installer tests. Use two empty build directories.

```sh
python3 -m unittest discover -s tests
python3 tools/build_release.py --out-dir dist/v2.0.0
python3 tools/build_release.py --out-dir build/repeat
cmp dist/v2.0.0/SHA256SUMS.txt build/repeat/SHA256SUMS.txt
(cd dist/v2.0.0 && sha256sum -c SHA256SUMS.txt)
python3 tools/audit_repo.py --dist-dir dist/v2.0.0
```

The local ZIP contains the skill, references, Python helpers, metadata, assets and license files. The web ZIP contains only the browser skill, license and notice. The checksum list covers both ZIPs and both standalone prompts. Check the [manifest](../distribution-manifest.json) for exact membership.

## Live acceptance

The local autonomous 80/20 run used Arabic with original technical vocabulary. Antigravity Gemini Neon Medium ran the main session and fresh planner. Gemini Helium Medium ran the readers, independent review and mandatory final check. These choices apply only to this acceptance run.

After corrections, recurrence matched distinct sittings within each comparison group. The two checklists agreed on all 62 tasks. All 251 local links resolved and five representative targets were opened on the final pass. Cross-device progress import and explicit undo were exercised. An unchanged resume left published files intact. All 67 original file hashes matched.

Mixed-direction text was inspected in an offline Qt reader at desktop and phone widths. An adjacent pair of colons can appear at a direction boundary in the report. Physical phones, Zed and hosted browser integrations were not tested. Unknown instructor or syllabus continuity limits comparisons. Live documents and private execution records are excluded from distribution.
