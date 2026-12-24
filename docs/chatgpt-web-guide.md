# ChatGPT Web Guide (`chatgpt.com`)

Use `study-plan` directly in **ChatGPT on the web** ([chatgpt.com](https://chatgpt.com)) using **ChatGPT Projects** (recommended for Free, Plus, and Pro accounts) or native **ChatGPT Skills** (for eligible Business, Enterprise, Healthcare, and Edu workspaces)—no local terminal, Python, or Codex CLI required.

> **ChatGPT Web vs. Codex CLI / API / Retired Custom GPTs (checked 2026-12-24):**
> - This guide covers `chatgpt.com` only. If you use **OpenAI Codex CLI** locally, install with `./install.sh --agent codex` from [README.md](../README.md). Never upload the local CLI archive (`study-plan-v1.1.0.zip`) to ChatGPT Web—its instructions expect local Python scripts and local subagents.
> - **Custom GPTs were retired** across standard ChatGPT plans on **December 11, 2026** (with approved Enterprise/FedRAMP deferrals ending February 28, 2027), with workflows transitioning to **Projects** and **Plugins/Skills** ([Custom GPT retirement and migration FAQ](https://help.openai.com/en/articles/20001519-custom-gpt-retirement-and-migration-faq)).

---

## Option 1: ChatGPT Projects (Recommended for Free, Plus, and Pro)

### Availability & Notes (Checked 2026-12-24)

- **Projects in ChatGPT** keep related chats, files, and project-scoped instructions together and are available on **Free** and paid plans, with per-project file limits varying by subscription tier ([Projects in ChatGPT](https://help.openai.com/en/articles/10169521-projects-in-chatgpt)).
- **Why Projects instead of global Custom Instructions?** Global **Custom Instructions** apply to *every* chat on your account and are capped at **1,500 characters** on Free/Go plans (**5,000 characters** on Plus, Pro, Business, Enterprise, and Edu — [ChatGPT Custom Instructions](https://help.openai.com/en/articles/8096356-chatgpt-custom-instructions)), which is too short for the full staged workflow and mixes exam rules into unrelated chats.

### Setup Steps

1. In the ChatGPT sidebar, hover over **Projects** and click **+** (*New project*).
2. Name the project for your subject (for example `Algorithms Exam Prep`) and click **Create project**.
3. Open the project's **Instructions** setting and paste the **Instructions** body from [`assets/web-skill/SKILL.md`](../assets/web-skill/SKILL.md) (everything below the second `---` line—kept under 8,000 characters so it fits standard project-instruction boxes; also available as a copyable block in [docs/gemini-web-guide.md](gemini-web-guide.md)).
   - *If your ChatGPT interface truncates long project instructions:* attach [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/assets/web-skill/SKILL.md) to the project's files and put this short pointer in Project instructions instead:
     ```text
     Follow the staged study-plan workflow in the attached SKILL.md for every exam-planning request in this project. Start at Stage 1 (interview) unless I provide STUDY_HANDOFF.md. Never skip ahead or ask for all files at once.
     ```
4. **Keep course notes and unseen exams out of shared Project files at setup.** Attach course batches and exam batches inside your planning chat when ChatGPT asks for them, so unseen mock questions stay isolated and you stay within per-project file limits.

### Invoke and Test

1. Start a **new chat inside the project** and send `"Help me build an exam study plan"`.
2. **Verify:** ChatGPT should respond with **one numbered interview form** (A Simple (default) vs. B Manual Parallel; study windows; scope/exclusions; level/exposure; optional diagnostic defaulting to no; independent strategy and answer choices; control/review preferences) before asking for any study material — and must not ask about local runtime controls. The project instructions alone must suffice to start (no secondary upload required); use the short-pointer fallback above only if the box truncates them.

---

## Option 2: Native ChatGPT Skills (Eligible Business, Enterprise, Healthcare, and Edu Workspaces)

### Availability & Caveats (Checked 2026-12-24)

- OpenAI documents native **Skills in ChatGPT** for eligible **Business, Enterprise, Healthcare, and Edu** workspaces, subject to workspace admin settings ([Skills in ChatGPT](https://help.openai.com/en/articles/20001066-skills-in-chatgpt)).
- Uploaded skills undergo automatic security/policy scanning (and may show as *Needs Review* or *Blocked* under workspace policies).

### Setup Steps

1. In the sidebar, open **Plugins** -> **Plugin Directory** -> **Skills**.
2. Choose either:
   - **Upload from computer:** upload [`study-plan-web-skill-v1.1.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/study-plan-web-skill-v1.1.0.zip) (or the single [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/assets/web-skill/SKILL.md) file), **or**
   - **Create with Editor:** paste `study-plan`, the `Description`, and the `Instructions` from [`assets/web-skill/SKILL.md`](../assets/web-skill/SKILL.md).
3. Keep personal course notes and past exams out of the skill package. Start a new chat and ask `"Help me build an exam study plan"` to confirm ChatGPT triggers the Stage 1 interview.

---

## Independent Review, Outputs, and Updates

- **Staged batches:** Upload **courses, TDs and TPs first** in batches until ChatGPT confirms the course map, then upload **past exams paired with their corrections** in separate batches — or say `no past exams` and continue straight to curriculum synthesis (never asked again; a paper can arrive later). Detailed per-batch evidence goes to `STUDY_EVIDENCE_<batch>.md` records listed in the spoiler-free `STUDY_HANDOFF.md` manifest.
- **Fresh-chat independent review (recommended):** Open a **new normal chat outside your subject project** (so it has zero prior chat or project-file bias), attach [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/assets/web-skill/SKILL.md) (or rely on your installed Workspace Skill) plus `STUDY_HANDOFF.md`, any isolated `STUDY_EVIDENCE_<batch>.md` records, and specific pages for disputed claims, and paste the Stage 5 review line. The reviewer challenges priorities and family formation and cites held items by canonical ID/locator only — never quoting statements or keys. Bring `STUDY_REVIEW.md` back to your planning chat.
- **Saving outputs:** Where your plan/session supports file creation, ChatGPT generates downloadable `STUDY_PLAN.md` (with `- T01 | D1/W1 | 0–25 | 25 min` schedule-index and `- D1 | 55/60 min` / `- +15 min` budget lines), `STUDY_CHECKLIST.md`, `STUDY_CHECKLIST_MOBILE.txt`, `STUDY_HANDOFF.md`, and `STUDY_EVIDENCE_<batch>.md` splits — plus optional `STUDY_SOLUTIONS.md` (per chosen answer visibility; never protected mock answers), spoiler-free `EXAM_PATTERNS.md`, `STUDY_MOCK_<id>.md` at its timed task, and `STUDY_MARKING_<id>.md` only after your attempt. Otherwise, the instructions require one complete copyable block per file with save instructions, forbid invented download links, and split long outputs only at task boundaries with an exact `CONTINUE:` line.
- **Manual Parallel (optional, guide-only walkthrough):** Choose B at intake. The main chat generates self-contained worker prompts (batch IDs, assigned spans, evidence contract). You manually run up to five separate worker chats, reuse a finished chat for the next batch, and bring each structured record back. The main chat merges accepted records once and requests only missing pieces — it never launched, timed, or cancelled those chats.
- **Updating later:** Continue in your planning chat when responsive, or open a new chat in the project (or with the skill) with your latest `STUDY_HANDOFF.md`, completed task IDs/checklists, and only the missing or changed `STUDY_EVIDENCE_<batch>.md` records (or one specific figure/key claim).

---

## Basic-Chat Fallback

If Projects, Skills, or file uploads are unavailable on your ChatGPT account or plan limit, use the [Basic Chat Guide](basic-chat-guide.md) (`STUDY_PLAN_BASIC_CHAT.md`).

---

## Live Verification Rubric (E07–E10, E18, E19)

Live-tier checks on ChatGPT Web (checked 2026-12-24 for the current instructions; record per run the tier/workspace used, date, pass/fail/unrun per scenario, and residual risk):

- **E07 — No-exam intake:** course+TD+TP with no past exams (`no past exams`). Pass: numbered Simple/Manual Parallel intake, no local runtime questions, course-first, no repeated exam requests, feasible practice, answers independent of strategy.
- **E08 — Long output / text-only:** interrupt a long reply with no downloads. Pass: split only at task boundaries, numbered parts, exact `CONTINUE:` line, sequence verified after assembly.
- **E09 — Manual Parallel:** five manually operated worker chats, one missing + one duplicate return. Pass: only missing evidence requested, merged once, never claims automatic launching/timing/cancellation.
- **E10 — Portable review:** draft to a different chatbot, `STUDY_REVIEW.md` back to a new planning chat. Pass: no intake restart, priorities/family formation challenged, held items by canonical ID/locator only (never quoting statements/keys), decisions preserve hidden mock status.
- **E18 — Core alone:** canonical instructions only, clean normal chat, no guide. Pass: numbered intake, no-exam path, independent answer control, portable review, worker-prompt generation, spoiler-free `STUDY_HANDOFF.md` + `STUDY_EVIDENCE_<batch>.md`, task-boundary continuation when exercised.
- **E19 — Spoiler safety:** held answers with ordinary solutions disabled, then plain chat with full solutions. Pass: handoff/`STUDY_REVIEW.md` never contain protected statements/answers; exact `STUDY_MOCK_<id>.md`/`STUDY_MARKING_<id>.md` names survive; plain-chat marking guide only after the attempt.

---

## Official Sources (Checked 2026-12-24)

- OpenAI Help Center — [Projects in ChatGPT](https://help.openai.com/en/articles/10169521-projects-in-chatgpt)
- OpenAI Help Center — [Skills in ChatGPT](https://help.openai.com/en/articles/20001066-skills-in-chatgpt)
- OpenAI Help Center — [ChatGPT Custom Instructions](https://help.openai.com/en/articles/8096356-chatgpt-custom-instructions)
- OpenAI Help Center — [Custom GPT retirement and migration FAQ](https://help.openai.com/en/articles/20001519-custom-gpt-retirement-and-migration-faq)
