# Contributing to study-plan

Thank you for your interest in improving `study-plan`.

## License Notice

`study-plan` is **source-available** (not OSI open source) under the [Study-Plan Source-Available Attribution and No-Sale License (v1.0)](LICENSE).

- You may freely fork, modify, and share improvements at no charge with clear attribution to `louaikrara` and a link to `https://github.com/louaikrara/study-plan`.
- By submitting a pull request to this repository, you agree that your contribution may be distributed under this repository's `LICENSE` while keeping your commit authorship intact in Git history.
- Do not include third-party copyrighted course notes, real exams, student data, personal contact details, or secrets in issues, examples, fixtures, or pull requests.

## Ways to Contribute

- **Bug reports**: Open an issue describing your OS, Python version, host agent, exact command run, and observed vs. expected output.
- **Portability & script improvements**: Keep runtime scripts in `scripts/` strictly Python 3.10+ standard library only (no third-party packages).
- **Documentation & examples**: Use only synthetic fixtures when adding examples or test cases.
- **Installer fixes**: Preserve noninteractive execution, spaces-in-paths safety, automatic backups, and safe uninstall semantics in both `install.sh` and `install.ps1`.

## Local Verification Before Opening a Pull Request

Run the test suite, deterministic release build, and repository audit from the repository root:

```bash
python3 -m unittest discover -s tests -v
python3 tools/build_release.py --out-dir dist
python3 tools/audit_repo.py --dist-dir dist
```

On Windows PowerShell:

```powershell
py -3 -m unittest discover -s tests -v
py -3 tools/build_release.py --out-dir dist
py -3 tools/audit_repo.py --dist-dir dist
```

### Checklist for Pull Requests

- [ ] Runtime helpers in `scripts/` use Python 3.10+ standard library only.
- [ ] Any added or removed runtime helper, reference, or asset is declared in `distribution-manifest.json` and kept in sync with `install.sh` and `install.ps1` (development-only files and local scripts stay out of `web`).
- [ ] All file I/O uses explicit UTF-8 encoding and POSIX-style relative paths in generated Markdown links and JSON indexes.
- [ ] Tests pass on all applicable platforms (Linux/macOS/Windows via CI).
- [ ] `python3 tools/audit_repo.py --dist-dir dist` passes with zero warnings or findings.
- [ ] `CHANGELOG.md` updated if user-facing behavior changed.
