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
2. **Verify:** ChatGPT should respond with **one compact interview form** (exam date, daily minutes, scope/exclusions, level, optional diagnostic defaulting to no, mode A/B, approval & review preferences) before asking for any study material.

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

- **Staged batches:** Upload **courses and tutorials first** in batches until ChatGPT confirms the course map, then upload **past exams paired with their corrections** in separate batches.
- **Fresh-chat independent review (recommended):** Open a **new chat outside your subject project** (so it has zero prior chat or project-file bias), attach [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/assets/web-skill/SKILL.md) (or rely on your installed Workspace Skill) plus `STUDY_HANDOFF.md` and specific pages for disputed claims, and paste the Stage 5 review line. Bring `STUDY_REVIEW.md` back to your planning chat.
- **Saving outputs:** Where your plan/session supports file creation, ChatGPT generates downloadable `STUDY_PLAN.md`, `STUDY_CHECKLIST.md`, `STUDY_CHECKLIST_MOBILE.txt`, and `STUDY_HANDOFF.md`. Otherwise, the instructions require one complete copyable block per file with save instructions and forbid invented download links.
- **Updating later:** Continue in your planning chat when responsive, or open a new chat in the project (or with the skill) with your latest `STUDY_HANDOFF.md`, completed task IDs/checklists, and any new/changed sources.

---

## Basic-Chat Fallback

If Projects, Skills, or file uploads are unavailable on your ChatGPT account or plan limit, use the [Basic Chat Guide](basic-chat-guide.md) (`STUDY_PLAN_BASIC_CHAT.md`).

---

## Official Sources (Checked 2026-12-24)

- OpenAI Help Center — [Projects in ChatGPT](https://help.openai.com/en/articles/10169521-projects-in-chatgpt)
- OpenAI Help Center — [Skills in ChatGPT](https://help.openai.com/en/articles/20001066-skills-in-chatgpt)
- OpenAI Help Center — [ChatGPT Custom Instructions](https://help.openai.com/en/articles/8096356-chatgpt-custom-instructions)
- OpenAI Help Center — [Custom GPT retirement and migration FAQ](https://help.openai.com/en/articles/20001519-custom-gpt-retirement-and-migration-faq)
