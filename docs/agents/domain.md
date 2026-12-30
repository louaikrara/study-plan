# Domain Docs

How engineering skills read and apply this repository's domain documentation during codebase exploration.

## Read before exploring

- **`GLOSSARY.md`** at the repo root (required and audited in this repository by `audit_domain_terms` in `tools/audit_repo.py`).
- **`docs/adr/`** for ADRs touching the target area.

For optional domain docs not yet present, proceed silently—don't flag their absence or suggest creating them upfront; `/domain-modeling` (via `/grill-with-docs` and `/improve-codebase-architecture`) creates them lazily as terms or decisions resolve.

## Layout

This repository uses a single-context layout: `GLOSSARY.md` and `docs/adr/<NNNN>-<slug>.md` at the repo root. (Multi-context repos use `GLOSSARY-MAP.md` and system-wide `docs/adr/` at root, plus `src/<context>/GLOSSARY.md` and `src/<context>/docs/adr/`.)

## Vocabulary

Use `GLOSSARY.md` terms in issue titles, refactor proposals, hypotheses, and test names, following each term's `_Avoid_` list. When a needed concept is missing from `GLOSSARY.md`, record the gap for `/domain-modeling` rather than inventing synonyms.

## ADR conflicts

Surface any contradiction with an existing ADR explicitly instead of overriding it silently:

> _Contradicts ADR-`<NNNN>` (<decision title>), but worth reopening because…_
