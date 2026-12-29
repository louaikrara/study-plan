# Five unified mandatory audits with automatic digest-based review invalidation

We unify independent review around five mandatory top-level audits — **Evidence**, **Foundations**, **Minimality**, **Coverage**, and **Progression** — and enforce automatic approval invalidation by comparing canonical SHA-256 digests of the reviewed semantic artifacts (`study-plan.json`, `prerequisite-graph.json`, `selection-rationale.json`, `.exam-prep/synthesis/*.json`, and planning-relevant `profile.json` fields) at adjudication and publication gates. Any non-pass audit blocks approval, and any semantic change to a reviewed artifact invalidates prior approval automatically even when no agent sets a `material: true` flag.

## Considered Options

- **Add a separate second reviewer agent or maintain two disconnected audit schemas**: Rejected because adding another role increases orchestration overhead and keeping legacy flat challenge areas separate from the five audits invites drift and checklist fatigue.
- **Rely on agents to set `material: true` manually during adjudication**: Rejected because an omitted flag allows material edits to slip past independent re-review before publication.

## Consequences

- Existing detailed review checks (question-type merge checks, zero-prior-knowledge chains, reading minimality, distinct-learning-value exercise checks, and Essential-to-Excellence ordering) fold under the five top-level audits with concrete evidence required for every check.
- Timestamps and run metadata are excluded from the canonical semantic digest so non-material bookkeeping does not trigger spurious re-reviews.
- Historical v2.0.0 review records remain readable on upgrade, while all new runs enforce the unified five-audit schema and digest validation strictly.
