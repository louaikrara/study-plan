# ChatGPT Web Guide (`chatgpt.com`)

Use `study-plan` directly in **ChatGPT on the web** ([chatgpt.com](https://chatgpt.com)) using **ChatGPT Projects** (recommended for Free, Plus, and Pro accounts) or native **ChatGPT Skills** (for eligible Business, Enterprise, Healthcare, and Edu workspaces)—no local terminal, Python, or Codex CLI required.

> **ChatGPT Web vs. Codex CLI / API / Retired Custom GPTs (checked 2026-12-24):**
> - This guide covers `chatgpt.com` only. If you use **OpenAI Codex CLI** locally, install with `./install.sh --agent codex` from [README.md](../README.md). Never upload the local CLI archive (`study-plan-v2.0.0.zip`) to ChatGPT Web—its instructions expect local Python scripts and local subagents.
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
   - *If your ChatGPT interface truncates long project instructions:* attach [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/assets/web-skill/SKILL.md) to the project's files and put this short pointer in Project instructions instead:
     ```text
     Follow the staged study-plan workflow in the attached SKILL.md for every exam-planning request in this project. Start at the numbered intake unless I provide STUDY_HANDOFF.md. Never skip ahead or ask for all files at once.
     ```
Keep personal materials out of reusable instructions. Share only the relevant pages in each chat. For independent review, use a fresh chat outside the project.

## Option 2: Native ChatGPT Skills (Eligible Business, Enterprise, Healthcare, and Edu Workspaces)

### Availability & Caveats (Checked 2026-12-24)

- OpenAI documents native **Skills in ChatGPT** for eligible **Business, Enterprise, Healthcare, and Edu** workspaces, subject to workspace admin settings ([Skills in ChatGPT](https://help.openai.com/en/articles/20001066-skills-in-chatgpt)).
- Uploaded skills undergo automatic security/policy scanning (and may show as *Needs Review* or *Blocked* under workspace policies).

### Setup Steps

1. In the sidebar, open **Plugins** -> **Plugin Directory** -> **Skills**.
2. Choose either:
   - **Upload from computer:** upload [`study-plan-web-skill-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-web-skill-v2.0.0.zip) (or the single [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/assets/web-skill/SKILL.md) file), **or**
   - **Create with Editor:** paste `study-plan`, the `Description`, and the `Instructions` from [`assets/web-skill/SKILL.md`](../assets/web-skill/SKILL.md).
3. Keep personal course notes and past exams out of the skill package. Start a new chat and ask `"Help me build an exam study plan"` to confirm ChatGPT triggers the numbered intake.

---

## Run a module

Ask for a study plan and answer the single numbered form in one reply (module name, execution mode, standalone Arabic/English/French output language, optional guidance, and guided chat vs. Manual Parallel). Provide course notes, TDs, and TPs in labeled chunks while keeping page numbers and original titles verbatim. Pair corrections with the corresponding past papers. With no past exams, request curriculum priorities and two files (`<Module> plan.md` and `<Module> plan mobile.txt`).

ChatGPT generates **one progressive plan**: **Essential (80/20)** built from **zero prior knowledge** (disjoint targeted readings and bold inline missing-foundation callouts), a plain manual **Essential milestone** checkbox, and **Road to Excellence** continuing in priority order with distinct learning value and repetitive drills skipped. Prose uses standalone Arabic, English, or French with zero generated Unicode bidi controls and inline-code Unicode math, paired with a matching 44-char plain-text mobile copy.

For **Manual Parallel**, open a fresh chat for each assigned batch, paste its instructions and only the relevant sources, then return the labeled findings to the planning chat. Keep `STUDY_EVIDENCE_<batch>.md` private. Use a separate fresh chat to run the **five mandatory audits** (Evidence, Foundations, Minimality, Coverage, Progression) and log cited proof in private `STUDY_REVIEW.md`. Checking and unchecking are 100% manual in your saved files; bring back edited copies to update progress. If file features are missing, use the [text-only fallback](../assets/STUDY_PLAN_BASIC_CHAT.md). Live Zed Markdown preview verification is disclosed as unverified.

`study-plan` is open source under the [MIT License](../LICENSE).

## Live verification rubric

These are checks to perform on your host. Interface references date from 2026-12-24 and availability may vary.

- **E07** — confirm a single intake (standalone Arabic, English, or French) and clear source requests.
- **E08** — check a course-only run produces two outputs with the milestone and Road to Excellence disclosure when applicable.
- **E09** — add a paper and verify `<Module> exam patterns.md` against the original.
- **E10** — return worker findings, reconcile duplicates, and run the five mandatory audits independently.
- **E18** — check matching mobile IDs, manual checkbox toggling (including the Essential milestone), and that updates never re-check boxes unchecked on disk.
- **E19** — resume from `STUDY_HANDOFF.md` and confirm unchanged answers are retained.

## Official Sources (Checked 2026-12-24)

- OpenAI Help Center — [Projects in ChatGPT](https://help.openai.com/en/articles/10169521-projects-in-chatgpt)
- OpenAI Help Center — [Skills in ChatGPT](https://help.openai.com/en/articles/20001066-skills-in-chatgpt)
- OpenAI Help Center — [ChatGPT Custom Instructions](https://help.openai.com/en/articles/8096356-chatgpt-custom-instructions)
- OpenAI Help Center — [Custom GPT retirement and migration FAQ](https://help.openai.com/en/articles/20001519-custom-gpt-retirement-and-migration-faq)
