## Agent steering

- **Issue tracker:** GitHub Issues (`louaikrara/study-plan`) via `gh` CLI — read [`docs/agents/issue-tracker.md`](docs/agents/issue-tracker.md) when reading, creating, linking, triaging, or closing issues.
- **Domain docs:** Single-context layout (`GLOSSARY.md` and `docs/adr/` at repo root) — read [`docs/agents/domain.md`](docs/agents/domain.md) before exploring the codebase.
- **Coding standards:** Read [`CODING_STANDARDS.md`](CODING_STANDARDS.md) when changing or reviewing `tools/audit_repo.py`, `scripts/`, installers, or tests.

## Documentation standard

- **Agent-consumed documents:** Apply `/writing-for-agents` whenever creating or updating any agent-consumed document in this repository, regardless of file extension—including Markdown docs, skill files, standalone prompts, contributor steering docs, and non-Markdown metadata such as `agents/openai.yaml`.

## Workflow & audit

- Start PR work on a feature branch off `main` before committing.
- `tools/audit_repo.py` scans tracked files and non-ignored untracked files; scope tracked-only guards explicitly to `tracked_files` so local `.scratch/` notes stay exempt.
