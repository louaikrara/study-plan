# Basic Chat Guide (Any Chatbot — Zero Extra Features Required)

Use `study-plan` in **any browser chatbot**—even one with **no skills, no custom instructions, no projects, no file uploads, no file downloads, and no persistent memory across chats**. No terminal, no Python, and no paid plan required.

- **Ready-to-copy prompt file (raw):** [`assets/STUDY_PLAN_BASIC_CHAT.md`](../assets/STUDY_PLAN_BASIC_CHAT.md)
- **Release download:** [`STUDY_PLAN_BASIC_CHAT.md` (v1.1.0)](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/STUDY_PLAN_BASIC_CHAT.md)

---

## How It Works (5 Simple Steps)

### 1. Start with the Single Starter Prompt

Open a **new chat** in your chatbot, copy the **Starter Prompt** block from [`assets/STUDY_PLAN_BASIC_CHAT.md`](../assets/STUDY_PLAN_BASIC_CHAT.md) (Section 1), and send it as your first message.

**Verify:** The chatbot should reply with **one compact interview form** (exam date, realistic daily minutes, scope/exclusions, level, optional diagnostic defaulting to no, strategy A or B, approval and review choices) and **must not** ask you to paste everything at once or generate a plan yet.

### 2. Paste Course Material First in Labeled Text Chunks

After answering the interview, copy-paste text from your **course notes, lecture slides, and tutorial sheets** in manageable chunks with a one-line header so locators stay accurate:

```text
SOURCE: Chapter 2 — Matrices | PAGES: 1-4
<paste text here>
```

- **Diagrams, formulas, or scanned figures:** If a diagram does not copy cleanly as text, add a 1-line note such as `[Figure p. 3: matrix multiplication dimensions (m x n)(n x p)]` or `[Diagram on p. 3 not pasted]` so the chatbot never guesses unseen content.
- **Short batch receipts:** After each chunk, the chatbot replies with a brief receipt of what it captured and any gaps, then asks for the next chunk.
- When all course notes and tutorials are pasted, reply: `courses done`.
- Save the `STUDY_HANDOFF.md` block the chatbot outputs (paste it into a local `.md` or `.txt` file on your computer or phone).

### 3. Paste Past Exams Separately (With Corrections Paired)

Only **after** courses are complete, paste your **past exams and their correction keys** in separate labeled chunks, keeping each exam paired with its correction when possible:

```text
EXAM: 2025 Final Exam + Correction | PAGES: 1-3
<paste text here>
```

- The chatbot returns only a short batch receipt in chat and stores full per-question evidence inside the copyable `STUDY_HANDOFF.md` block (labeled as potentially containing spoilers) so potential unseen mock questions stay unspoiled.
- When finished (or if you have no past exams), reply `exams done` (or `no past exams`).

### 4. Optional Independent Review in a Fresh Chat (Recommended)

When the chatbot finishes your draft and outputs an updated `STUDY_HANDOFF.md`:

1. Save that `STUDY_HANDOFF.md` locally.
2. Open a **brand-new chat** (zero prior history).
3. Copy Section 2 (**Independent Fresh-Chat Review Prompt**) from [`assets/STUDY_PLAN_BASIC_CHAT.md`](../assets/STUDY_PLAN_BASIC_CHAT.md), paste your `STUDY_HANDOFF.md` right below it (plus any short source excerpt needed for a disputed math/grading point), and send.
4. Copy the returned `STUDY_REVIEW.md` block back into your original planning chat with the return line the reviewer gives you.

### 5. Save Your Copyable Outputs

Because basic chatbots cannot create downloadable files, the prompt instructs the assistant to output each final file in **one complete copyable code block** (never inventing download links):

1. **`STUDY_PLAN.md`** — Copy into a local file named `STUDY_PLAN.md` (Zed-friendly UTF-8 Markdown: no raw LaTeX, `$`, `\`, or HTML).
2. **`STUDY_CHECKLIST.md`** — Copy into `STUDY_CHECKLIST.md` (standard `- [ ]` Markdown checkboxes; exact source names/locators, no invented folder paths).
3. **`STUDY_CHECKLIST_MOBILE.txt`** — Copy into `STUDY_CHECKLIST_MOBILE.txt` (plain `[ ]` boxes wrapped to <=54 columns for easy viewing/checking on a phone).
4. **`STUDY_HANDOFF.md`** — Save as your durable checkpoint for later updates or resuming in a fresh chat.

---

## Resuming or Updating in a New Chat

Whenever a chat reaches its length limit, you switch to another chatbot, or your exam date / progress / available hours change:

1. Open a **fresh chat**.
2. Copy Section 3 (**Continuation / Update Prompt**) from [`assets/STUDY_PLAN_BASIC_CHAT.md`](../assets/STUDY_PLAN_BASIC_CHAT.md).
3. Fill in the 3 short lines at the bottom (completed task IDs, schedule/deadline changes, and any new material to paste next).
4. Paste your latest saved `STUDY_HANDOFF.md` right underneath and send.

The assistant will keep your completed task IDs, preserve already-logged evidence for unchanged sources, never treat an already-seen mock as unseen, replan only what remains, and output refreshed copyable files.
