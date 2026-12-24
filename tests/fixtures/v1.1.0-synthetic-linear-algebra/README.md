# Frozen v1.1.0 fixture — synthetic linear algebra

This directory is a **frozen, clean v1.1.0** snapshot of the synthetic
linear-algebra subject. Do not edit it in place and do not build inside it:
`tests/test_progress_migration.py` copies it to a temporary subject root,
assembles `.exam-prep/` from `sample-state/`, and exercises v1.1.0-to-v1.2.0
migration (E03, E13) against the copy.

The v1.2.0 synthetic example lives in
`examples/synthetic-linear-algebra/`; this fixture intentionally retains the
legacy shapes (daily-summary profile, sequential `needs` chains, no
`Revision:` line, combined Question 1 + held Question 2 exam file) that
migration must preserve safely.
