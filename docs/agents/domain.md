# Domain Docs

How engineering skills read and apply this repository's domain documentation during codebase exploration.

## Read before exploring

- **`GLOSSARY.md`** at the repo root—or **`GLOSSARY-MAP.md`** if present, following it to each relevant context's `GLOSSARY.md`.
- **`docs/adr/`** for ADRs touching the target area (in multi-context repos, also `src/<context>/docs/adr/`).

When any of these files are absent, proceed silently; `/domain-modeling` (via `/grill-with-docs` and `/improve-codebase-architecture`) creates them lazily as terms or decisions resolve.

## Layouts

- **Single-context (this repo):** `GLOSSARY.md` and `docs/adr/<NNNN>-<slug>.md` at the repo root.
- **Multi-context:** `GLOSSARY-MAP.md` and system-wide `docs/adr/` at the repo root, plus `src/<context>/GLOSSARY.md` and `src/<context>/docs/adr/` per context.

## Vocabulary

Use `GLOSSARY.md` terms in issue titles, refactor proposals, hypotheses, and test names, and follow each term's `_Avoid_` list. When a needed concept is missing from `GLOSSARY.md`, reconsider inventing project-external wording or note the gap for `/domain-modeling`.

## ADR conflicts

Surface any contradiction with an existing ADR explicitly instead of overriding it silently:

> _Contradicts ADR-0007 (<decision title>), but worth reopening because…_
