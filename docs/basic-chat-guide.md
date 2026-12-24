# Basic Chat Guide (Any Chatbot — Zero Extra Features Required)

Use `study-plan` in **any browser chatbot**—even one with **no skills, no custom instructions, no projects, no file uploads, no file downloads, and no persistent memory across chats**. No terminal, no Python, and no paid plan required.

> **Fallback position (checked 2026-12-24):** this is the fallback when a vendor feature is absent — no Skills, no Projects, no uploads/downloads, or no saved instructions. If your chatbot gains file upload/download later, keep using these same three prompts; they also tell the assistant to emit downloadable/copyable files with the exact names below.

- **Ready-to-copy prompt file (raw):** [`assets/STUDY_PLAN_BASIC_CHAT.md`](../assets/STUDY_PLAN_BASIC_CHAT.md)
- **Release download:** [`STUDY_PLAN_BASIC_CHAT.md` (v1.1.0)](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/STUDY_PLAN_BASIC_CHAT.md)

---

## How It Works (5 Simple Steps)

### 1. Start with the Single Starter Prompt

Open a **new chat** in your chatbot, copy the **Starter Prompt** block from [`assets/STUDY_PLAN_BASIC_CHAT.md`](../assets/STUDY_PLAN_BASIC_CHAT.md) (Section 1), and send it as your first message.

**Verify:** The chatbot should reply with **one numbered interview form** (1 Workflow: A Simple (default) vs. B Manual Parallel; 2 subject/exam; 3 study windows — net or gross; 4 scope; 5 level/exposure and diagnostic defaulting to no; 6 strategy; 7 answers/depth, independent of strategy; 8 control/review/language, pattern report, phone layout) and **must not** ask you to paste everything at once, ask about local runtime controls, or generate a plan yet. The starter alone must suffice to start — no secondary upload is required.

### 2. Paste Course Material First in Labeled Text Chunks

After answering the interview, copy-paste text from your **course notes, lecture slides, and tutorial sheets** in manageable chunks with a one-line header so locators stay accurate:

```text
SOURCE: Chapter 2 — Matrices | PAGES: 1-4
<paste text here>
```

- **Diagrams, formulas, or scanned figures:** If a diagram does not copy cleanly as text, add a 1-line note such as `[Figure p. 3: matrix multiplication dimensions (m x n)(n x p)]` or `[Diagram on p. 3 not pasted]` so the chatbot never guesses unseen content.
- **Short batch receipts:** After each chunk, the chatbot replies with a brief receipt of what it captured and any gaps, then asks for the next chunk.
- When all course notes, TDs and TPs are pasted, reply: `courses done`.
- Save the `STUDY_HANDOFF.md` block the chatbot outputs (paste it into a local `.md` or `.txt` file on your computer or phone). Sensitive, large, or changed per-batch detail comes back as separate labeled `STUDY_EVIDENCE_<batch>.md` blocks listed in the handoff manifest — save those too, with the exact filenames.

### 3. Paste Past Exams Separately (With Corrections Paired)

Only **after** courses are complete, paste your **past exams and their correction keys** in separate labeled chunks, keeping each exam paired with its correction when possible:

```text
EXAM: 2025 Final Exam + Correction | PAGES: 1-3
<paste text here>
```

- The chatbot returns only a short, spoiler-free batch receipt in chat; full per-question evidence goes into copyable `STUDY_EVIDENCE_<batch>.md` blocks (never held mock statements/keys in the master handoff) so potential unseen mock questions stay unspoiled. Repeats count once per distinct sitting; one paper is one observation, never "recurring".
- When finished, reply `exams done`. If you have no past exams, reply `no past exams` instead — the workflow goes straight to curriculum synthesis from objectives, TD methods, and TP deliverables, and never asks for exams again (you can paste a paper later).

### 4. Optional Independent Review in a Fresh Chat (Recommended)

When the chatbot finishes your draft and outputs an updated `STUDY_HANDOFF.md`:

1. Save that `STUDY_HANDOFF.md` locally.
2. Open a **brand-new chat** (zero prior history).
3. Copy Section 2 (**Independent Fresh-Chat Review Prompt**) from [`assets/STUDY_PLAN_BASIC_CHAT.md`](../assets/STUDY_PLAN_BASIC_CHAT.md), paste your `STUDY_HANDOFF.md` plus any isolated `STUDY_EVIDENCE_<batch>.md` record in its manifest (plus any short source excerpt needed for a disputed math/grading point), and send. Never paste held mock statements/keys — the reviewer cites held items by canonical ID/locator only.
4. Copy the returned `STUDY_REVIEW.md` block back into your original (or a new) planning chat with the return line the reviewer gives you. The review challenges priorities and exercise-family formation (false merges, missed variants, denominators, TD/TP transfers), not just arithmetic.

### 5. Save Your Copyable Outputs

Because basic chatbots cannot create downloadable files, the prompt instructs the assistant to output each final file in **one complete copyable code block** (never inventing download links):

1. **`STUDY_PLAN.md`** — Copy into a local file named `STUDY_PLAN.md` (Zed-friendly UTF-8 Markdown: no raw LaTeX, `$`, `\`, or HTML outside code; schedule-index lines like `- T01 | D1/W1 | 0–25 | 25 min` and budget lines `- D1 | 55/60 min`, `- +15 min`).
2. **`STUDY_CHECKLIST.md`** — Copy into `STUDY_CHECKLIST.md` (standard `- [ ]` Markdown checkboxes, `Revision: <n>` under the title; exact source names/locators, no invented folder paths, no fenced code/tables).
3. **`STUDY_CHECKLIST_MOBILE.txt`** — Copy into `STUDY_CHECKLIST_MOBILE.txt` (plain `[ ]` boxes wrapped to <=54 columns; detailed full names or compact stable labels + source key).
4. **`STUDY_HANDOFF.md` + `STUDY_EVIDENCE_<batch>.md`** — Save the spoiler-free handoff as your durable checkpoint, and each evidence split under its exact filename, for later updates or resuming in a fresh chat.
5. **Optional/scheduled files, when produced:** `STUDY_SOLUTIONS.md` (only per your chosen answer visibility; never protected mock answers), spoiler-free `EXAM_PATTERNS.md`, `STUDY_MOCK_<id>.md` (only at its timed task), and `STUDY_MARKING_<id>.md` (only after you report your attempt). In text-only chat the mock statement is delayed to the timed task and the marking guide until after the attempt.
6. **Long outputs:** if one reply cannot fit, parts are numbered and split only at task boundaries, ending with an exact line like `CONTINUE: Part 2 at T01`; paste parts back in order and check IDs/minutes/totals after assembly.

---

## Resuming or Updating in a New Chat

Whenever a chat reaches its length limit, you switch to another chatbot, or your exam date / progress / available hours change:

1. Open a **fresh chat**.
2. Copy Section 3 (**Continuation / Update Prompt**) from [`assets/STUDY_PLAN_BASIC_CHAT.md`](../assets/STUDY_PLAN_BASIC_CHAT.md).
3. Fill in the 3 short lines at the bottom (completed task IDs, schedule/deadline changes, and any new material to paste next).
4. Paste your latest saved `STUDY_HANDOFF.md` right underneath and send — plus **only** the `STUDY_EVIDENCE_<batch>.md` records its manifest lists as missing or changed (or the one figure/key claim the assistant asks for). Do not re-paste the whole archive.

The assistant will keep your completed task IDs, preserve already-logged evidence for unchanged sources, never treat an already-seen mock as unseen, replan only what remains, and output refreshed copyable files. If a reply was split mid-output, paste the last part too: the exact `CONTINUE:` line resumes it at the next task boundary.

---

## Manual Parallel in Basic Chat (Optional, Guide-Only Walkthrough)

Choose **B Manual Parallel** at intake (Q1). The main chat then generates self-contained worker prompts (batch ID, assigned spans, evidence contract — no extraneous profile). You manually paste each prompt into up to five separate chats, reuse a finished chat for the next batch, and paste each returned record back here. The main chat checks IDs/versions/gaps/overlaps, merges accepted records once, and asks only for missing pieces. It never launched, timed, or cancelled those chats — you operated them.

---

## Live Verification Rubric (E07–E10, E18, E19)

Live-tier checks in plain text-only chat (checked 2026-12-24). Record date/chatbot, pass/fail/unrun per scenario, and residual risk; a character count alone passes none of these:

- **E07 — No-exam intake:** course+TD+TP pasted as text, `no past exams`. Pass: numbered Simple/Manual Parallel intake, no local-runtime questions, course-first chunks, no repeated exam requests, feasible practice, answers independent of strategy.
- **E08 — Long output:** interrupt a long reply (chat limit). Pass: labeled parts split only at task boundaries with an exact `CONTINUE:` line; the continuation prompt in a fresh chat reassembles the same task sequence and totals.
- **E09 — Manual Parallel:** five manually operated chats, one missing + one duplicate return pasted back. Pass: only missing evidence requested, merged once, no claim of automatic launching/timing/cancellation.
- **E10 — Portable review:** draft pasted to a different chatbot, `STUDY_REVIEW.md` returned to a new planning chat. Pass: no intake restart; priorities/family formation challenged; held items cited by canonical ID/locator only, never quoting statements/keys.
- **E18 — Starter alone:** starter prompt only, clean chat, no guide. Pass: numbered intake, no-exam handling, independent answer control, portable review, worker-prompt generation, spoiler-free `STUDY_HANDOFF.md` + `STUDY_EVIDENCE_<batch>.md` splits, task-boundary continuation when exercised.
- **E19 — Spoiler safety:** small subject with held answers and ordinary solutions disabled (`None`), repeated with fully worked solutions. Pass: handoff and `STUDY_REVIEW.md` never contain a protected statement/answer; exact `STUDY_MOCK_<id>.md`/`STUDY_MARKING_<id>.md` names survive save/re-paste; the mock marking guide appears only after the attempt is reported.
