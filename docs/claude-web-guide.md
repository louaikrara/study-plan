# Claude Web Guide (`claude.ai`)

Use `study-plan` directly in **Claude on the web** ([claude.ai](https://claude.ai)) with **native Claude Skills** (ZIP upload) or **Claude Projects**—no local terminal, no Python, and no Claude Code CLI required.

> **Claude Web vs. Claude Code / API:** This guide is strictly for the `claude.ai` website. If you use **Claude Code** locally in a terminal, use the local installer (`./install.sh --agent claude`) in [README.md](../README.md) instead. **Do not upload the local agent archive (`study-plan-v1.1.0.zip`) to `claude.ai`**—it instructs local Python scripts and local subagents that browser chats cannot run. Use the dedicated web-compatible skill ZIP below.

---

## Option 1: Native Claude.ai Skill via ZIP Upload (Recommended)

### Availability & Prerequisites (Checked 2026-12-24)

- Anthropic documents Skills on **Free, Pro, Max, Ultra, Team, and Enterprise** plans, provided **Code execution and file creation** (labeled **Create and edit files** in the updated Settings layout) is enabled ([What are skills?](https://support.claude.com/en/articles/12512176-what-are-skills), [Use skills in Claude](https://support.claude.com/en/articles/12512180-use-skills-in-claude)).
- On **Team** and **Enterprise** plans, an organization Owner must allow both **Cloud code execution and file creation** and **Skills** (rolling into the unified **Plugins** page across plans starting late 2026: [Manage plugins, skills, and connectors from one Plugins page](https://support.claude.com/en/articles/17740565-manage-plugins-skills-and-connectors-from-one-plugins-page)).

### Install Steps

1. **Download the web-compatible Skill ZIP:**
   - [`study-plan-web-skill-v1.1.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/study-plan-web-skill-v1.1.0.zip) (verify with [`SHA256SUMS.txt`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/SHA256SUMS.txt))
   - Packaged to Anthropic's documented structure ([How to create custom skills](https://support.claude.com/en/articles/12512198-how-to-create-custom-skills)): root folder `study-plan/` containing `SKILL.md` (with valid YAML frontmatter: `name` <= 64 chars, `description` <= 1,024 chars), `LICENSE.txt`, and `NOTICE.txt`, well under Claude's 200 MB ZIP limit and with zero local scripts.
2. **Enable code execution / file creation:**
   - On individual plans (Free, Pro, Max, Ultra): open **Settings -> Capabilities** and turn on **Code execution and file creation** (or **Create and edit files**).
3. **Upload the ZIP:**
   - Click **Plugins** in the sidebar (or visit `claude.ai/plugins`) -> click **Add** -> select **Upload plugin** -> upload `study-plan-web-skill-v1.1.0.zip`.
   - *(If your sidebar still shows **Customize**, go to **Customize -> Skills** -> click **+** -> **+ Create skill** -> **Upload a skill**.)*
4. Confirm `study-plan` is enabled in your skills/plugins list. Do **not** pack your personal course PDFs or past exams into the skill ZIP; upload them inside each subject's chat when Claude asks.

### Invoke and Test

1. Open a **new chat** in `claude.ai`.
2. Either click **+** / type `/` to select `study-plan`, or ask naturally (e.g., `"Build my exam study plan"`).
3. **Verify:** Claude should reply with **one compact upfront interview** (scope, exam date, daily minutes, level, optional diagnostic defaulting to no, strategy A/B, approval & review preferences) before asking for any course files.

---

## Option 2: Claude Projects (Works Even Without Code Execution / Skills)

If code execution or Skills is disabled on your account or organization, use **Claude Projects**:

- **Availability (checked 2026-12-24):** Available on all plans including **Free** (Free accounts can create up to **5 projects**; paid plans automatically enable RAG when project knowledge grows — [What are projects?](https://support.claude.com/en/articles/9517075-what-are-projects), [How can I create and manage projects?](https://support.claude.com/en/articles/9519177-how-can-i-create-and-manage-projects)).

### Setup Steps

1. Open **Projects** in the sidebar (`claude.ai/projects`) -> click **+ New Project** and name it for your subject (e.g., `Linear Algebra Exam Prep`).
2. Click **Set project instructions**.
3. Copy the full **Instructions** body from [`assets/web-skill/SKILL.md`](../assets/web-skill/SKILL.md) (everything below the second `---` line—or the **Instructions** block in [docs/gemini-web-guide.md](gemini-web-guide.md)), paste it into Project instructions, and click **Save instructions**.
4. Start a chat inside the project and send `"Help me build an exam study plan"`.

> **Mock-spoiler caution for Projects:** Every chat inside a Claude Project shares the project's **Project knowledge** files. Attach course notes and past exams **in staged chat batches** rather than pre-uploading unseen past exams into Project knowledge. When running the Stage 5 **independent fresh-chat review**, open a brand-new chat **outside** the subject project (attaching `SKILL.md` + `STUDY_HANDOFF.md` + specific disputed pages only) so the reviewer has a clean context.

---

## Independent Review, Outputs, and Updates

- **Staged uploads:** Upload course notes and tutorials in batches first until Claude builds the course map, then upload past exams paired with their correction keys in separate batches.
- **Fresh-chat independent review:** Open a new chat, enable/provide `study-plan`, attach `STUDY_HANDOFF.md` plus specific pages for any disputed claims, and paste the Stage 5 review line Claude gave you. Bring `STUDY_REVIEW.md` back to your planning chat.
- **Outputs:** When file creation is enabled, Claude can generate downloadable `STUDY_PLAN.md`, `STUDY_CHECKLIST.md`, `STUDY_CHECKLIST_MOBILE.txt`, and `STUDY_HANDOFF.md`. Otherwise, the instructions require one complete copyable block per file with save steps (and forbid invented links).
- **Updating later:** Continue in your planning chat, or start a fresh chat with `study-plan`, your latest `STUDY_HANDOFF.md`, completed task IDs/checklists, and any new/changed files.

---

## Basic-Chat Fallback

If neither Skills nor Projects (or file uploads) is available on your account, use the [Basic Chat Guide](basic-chat-guide.md) (`STUDY_PLAN_BASIC_CHAT.md`).

---

## Official Sources (Checked 2026-12-24)

- Claude Help Center — [What are skills?](https://support.claude.com/en/articles/12512176-what-are-skills)
- Claude Help Center — [Use skills in Claude](https://support.claude.com/en/articles/12512180-use-skills-in-claude)
- Claude Help Center — [How to create custom skills](https://support.claude.com/en/articles/12512198-how-to-create-custom-skills)
- Claude Help Center — [Manage plugins, skills, and connectors from one Plugins page](https://support.claude.com/en/articles/17740565-manage-plugins-skills-and-connectors-from-one-plugins-page)
- Claude Help Center — [What are projects?](https://support.claude.com/en/articles/9517075-what-are-projects)
- Claude Help Center — [How can I create and manage projects?](https://support.claude.com/en/articles/9519177-how-can-i-create-and-manage-projects)
