# Contributing to study-plan

Thank you for your interest in improving `study-plan`.

## License

`study-plan` is open source under the [MIT License](LICENSE).

- By submitting a pull request to this repository, you agree that your contribution will be licensed under the repository's [MIT License](LICENSE) while keeping your commit authorship intact in Git history.
- Do not include third-party copyrighted course notes, real exams, student data, personal contact details, or secrets in issues, examples, fixtures, or pull requests.

## Ways to Contribute

- **Bug reports**: Open an issue with your OS, Python version, host agent, exact command run, and observed vs. expected output.
- **Portability & scripts**: Keep all runtime scripts in `scripts/` strictly Python 3.10+ standard library only (no third-party packages). `scripts/doc_prep.py` may detect optional Poppler tools and already-installed Python PDF libraries, but must degrade cleanly without them.
- **Workflow & review invariants**: Preserve the progressive **Essential (80/20) → Road to Excellence** plan, the eight differentiated roles, the five mandatory audits (`evidence`, `foundations`, `minimality`, `coverage`, `progression`), canonical SHA-256 semantic digest review invalidation, and `GLOSSARY.md` terminology (use **question type**, not retired terms).
- **Opt-in native PDF navigation**: Keep `scripts/native_pdf.py` strictly opt-in, Linux + Zed + Okular only, and reversible without modifying `application/pdf` or `<Module> plan mobile.txt`.
- **Installer UX & safety**: Preserve noninteractive execution, the unified monotonic progress bar (`0% → 100%`) with UTF-8, ASCII, piped, `NO_COLOR`, and `TERM=dumb` (Bash) fallbacks, PowerShell download/extraction overlay suppression, actionable diagnostics, spaces-in-paths safety, automatic backups, and safe uninstall semantics in both `install.sh` and `install.ps1`.
- **Documentation & examples**: Use only synthetic fixtures when adding examples or test cases. Record architectural changes under [`docs/adr/`](docs/adr/) and keep guides scannable on both desktop and mobile (wrap shell snippets cleanly and avoid wide tables).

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

To verify reproducible release archives, build into a second directory and compare checksums:

```bash
python3 tools/build_release.py --out-dir build/repeat
cmp dist/SHA256SUMS.txt build/repeat/SHA256SUMS.txt
```

### Checklist for Pull Requests

- [ ] Runtime helpers in `scripts/` use Python 3.10+ standard library only (zero mandatory third-party packages).
- [ ] Any added or removed runtime helper, reference, or asset is declared in [`distribution-manifest.json`](distribution-manifest.json) (with non-packaged docs/tests/tooling under `non_packaged`) and kept in sync with `install.sh` and `install.ps1`.
- [ ] Development-only files and local scripts stay strictly out of the `web` package membership.
- [ ] All file I/O uses explicit UTF-8 encoding and POSIX-style relative paths in generated Markdown links and JSON indexes.
- [ ] Pinned download URLs match the current `VERSION` file (unless explicitly documenting `main` branch tracking).
- [ ] Tests pass on all applicable platforms (Linux/macOS/Windows via CI), including companion mutation tests for any new audit guard.
- [ ] `python3 tools/audit_repo.py --dist-dir dist` passes with zero warnings or findings.
- [ ] `CHANGELOG.md` is updated if user-facing behavior changed.
