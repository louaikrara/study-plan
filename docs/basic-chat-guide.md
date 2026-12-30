# Basic Chat Guide

Use `study-plan` in any text-only chatbot with no skills, projects, file uploads, or memory. Copy the **Starter** block from [`assets/STUDY_PLAN_BASIC_CHAT.md`](../assets/STUDY_PLAN_BASIC_CHAT.md) (or download [`STUDY_PLAN_BASIC_CHAT.md`](https://github.com/louaikrara/study-plan/releases/download/v3.0.0/STUDY_PLAN_BASIC_CHAT.md) from the `v3.0.0` release — open source under the [MIT License](../LICENSE)) into a new conversation, paste text in small labeled chunks, and save each returned block under its suggested filename.

## Run a Module

1. Paste the Starter block and ask for a study plan. Answer the single numbered form in one reply (module name, execution mode, standalone Arabic/English/French output language, optional guidance, and guided chat vs. Manual Parallel).
2. Provide course notes, TDs, and TPs in labeled chunks while keeping page numbers and original titles verbatim. Pair corrections with their matching past papers. With no past exams, request curriculum priorities and two files (`<Module> plan.md` and `<Module> plan mobile.txt`).
3. Expect **one progressive plan**: **Essential (80/20)** built from **zero prior knowledge** (with inline missing-foundation callouts and disjoint targeted readings), a plain manual **Essential milestone** checkbox, and **Road to Excellence** continuing in priority order with distinct learning value and repetitive drills skipped.
4. For **Manual Parallel**, open a fresh chat for each assigned batch, paste its instructions and only the relevant sources, then return the labeled findings to the planning chat. Keep `STUDY_EVIDENCE_<batch>.md` private.
5. Paste the **Review** block into a separate fresh chat to run the **five mandatory audits** (Evidence, Foundations, Minimality, Coverage, Progression) and log cited proof in private `STUDY_REVIEW.md`.
6. Save `<Module> plan.md` (inline-code Unicode math, zero generated Unicode bidi controls), `<Module> plan mobile.txt` (44-char plain-text copy with matching IDs), and `<Module> exam patterns.md` (only when past papers exist). Checking and unchecking are 100% manual in your saved files; bring back edited copies to update progress. To resume later, paste the **Continuation** block alongside private `STUDY_HANDOFF.md`.

This guide is the text-only fallback when file features are missing; start from the [Starter block](../assets/STUDY_PLAN_BASIC_CHAT.md#starter). Note that live Zed Markdown preview verification cannot run inside a browser chat and is disclosed as unverified.

## Live Verification Rubric

These are checks to perform on your host. Interface references date from 2026-12-24 and availability may vary.

- **E07** — confirm a single intake (standalone Arabic, English, or French) and clear source requests.
- **E08** — check a course-only run produces two outputs with the milestone and Road to Excellence empty disclosure when applicable.
- **E09** — add a paper and verify `<Module> exam patterns.md` against the original.
- **E10** — return worker findings, reconcile duplicates, and run the five mandatory audits independently.
- **E18** — check matching mobile IDs, manual checkbox toggling (including the Essential milestone), and that updates never re-check boxes unchecked on disk.
- **E19** — resume from `STUDY_HANDOFF.md` and confirm unchanged answers are retained.
