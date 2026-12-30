# Claude Web Guide (`claude.ai`)

Use `study-plan` directly in **Claude on the web** ([claude.ai](https://claude.ai)) with **native Claude Skills** (ZIP upload) or **Claude Projects**—no local terminal, no Python, and no Claude Code CLI required.

> **Claude Web vs. Claude Code / API:** This guide is strictly for the `claude.ai` website. If you use **Claude Code** locally in a terminal, use the local installer (`./install.sh --agent claude`) in [README.md](../README.md) instead. **Do not upload the local agent archive (`study-plan-v2.0.0.zip`) to `claude.ai`**—it instructs local Python scripts and local subagents that browser chats cannot run. Use the dedicated web-compatible skill ZIP below.

---

## Option 1: Native Claude.ai Skill via ZIP Upload (Recommended)

### Availability & Prerequisites (Checked 2026-12-24)

- Anthropic documents Skills on **Free, Pro, Max, Ultra, Team, and Enterprise** plans, provided **Code execution and file creation** (labeled **Create and edit files** in the updated Settings layout) is enabled ([What are skills?](https://support.claude.com/en/articles/12512176-what-are-skills), [Use skills in Claude](https://support.claude.com/en/articles/12512180-use-skills-in-claude)).
- On **Team** and **Enterprise** plans, an organization Owner must allow both **Cloud code execution and file creation** and **Skills** (rolling into the unified **Plugins** page across plans starting late 2026: [Manage plugins, skills, and connectors from one Plugins page](https://support.claude.com/en/articles/17740565-manage-plugins-skills-and-connectors-from-one-plugins-page)).

### Install Steps

1. **Download the web-compatible Skill ZIP:**
   - [`study-plan-web-skill-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-web-skill-v2.0.0.zip) (verify with [`SHA256SUMS.txt`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/SHA256SUMS.txt))
   - Packaged to Anthropic's documented structure ([How to create custom skills](https://support.claude.com/en/articles/12512198-how-to-create-custom-skills)): exactly `study-plan/SKILL.md` (with valid YAML frontmatter: `name` <= 64 chars, `description` <= 1,024 chars) and `study-plan/LICENSE.txt` — plain-text files only, well under Claude's 200 MB ZIP limit, and with zero local scripts (the ZIP is regenerated from [`assets/web-skill/SKILL.md`](../assets/web-skill/SKILL.md) by the release build; if an older ZIP is cached, re-download it rather than editing the copy in Claude).
2. **Enable code execution / file creation:**
   - On individual plans (Free, Pro, Max, Ultra): open **Settings -> Capabilities** and turn on **Code execution and file creation** (or **Create and edit files**).
3. **Upload the ZIP:**
   - Click **Plugins** in the sidebar (or visit `claude.ai/plugins`) -> click **Add** -> select **Upload plugin** -> upload `study-plan-web-skill-v2.0.0.zip`.
   - *(If your sidebar still shows **Customize**, go to **Customize -> Skills** -> click **+** -> **+ Create skill** -> **Upload a skill**.)*
4. Confirm `study-plan` is enabled in your skills/plugins list. Do **not** pack your personal course PDFs or past exams into the skill ZIP; upload them inside each subject's chat when Claude asks.

## Option 2: Claude Projects (Works Even Without Code Execution / Skills)

If code execution or Skills is disabled on your account or organization, use **Claude Projects**:

- **Availability (checked 2026-12-24):** Available on all plans including **Free** (Free accounts can create up to **5 projects**; paid plans automatically enable RAG when project knowledge grows — [What are projects?](https://support.claude.com/en/articles/9517075-what-are-projects), [How can I create and manage projects?](https://support.claude.com/en/articles/9519177-how-can-i-create-and-manage-projects)).

### Setup Steps

1. Open **Projects** in the sidebar (`claude.ai/projects`) -> click **+ New Project** and name it for your subject (e.g., `Linear Algebra Exam Prep`).
2. Click **Set project instructions**.
3. Copy the full **Instructions** body from [`assets/web-skill/SKILL.md`](../assets/web-skill/SKILL.md) (everything below the second `---` line—or the **Instructions** block in [docs/gemini-web-guide.md](gemini-web-guide.md)), paste it into Project instructions, and click **Save instructions**.
4. Start a chat inside the project and send `"Help me build an exam study plan"`.

Keep personal materials out of reusable instructions. Share only the relevant pages in each chat. For independent review, use a fresh chat outside the project.

---

## Run a module

Ask for a study plan and answer the single numbered form in one reply (module name, execution mode, standalone Arabic/English/French output language, optional guidance, and guided chat vs. Manual Parallel). Provide course notes, TDs, and TPs in labeled chunks while keeping page numbers and original titles verbatim. Pair corrections with the corresponding past papers. With no past exams, request curriculum priorities and two files (`<Module> plan.md` and `<Module> plan mobile.txt`).

Claude generates **one progressive plan**: **Essential (80/20)** built from **zero prior knowledge** (disjoint targeted readings and bold inline missing-foundation callouts), a plain manual **Essential milestone** checkbox, and **Road to Excellence** continuing in priority order with distinct learning value and repetitive drills skipped. Prose uses standalone Arabic, English, or French with zero generated Unicode bidi controls and inline-code Unicode math, paired with a matching 44-char plain-text mobile copy.

For **Manual Parallel**, open a fresh chat for each assigned batch, paste its instructions and only the relevant sources, then return the labeled findings to the planning chat. Keep `STUDY_EVIDENCE_<batch>.md` private. Use a separate fresh chat to run the **five mandatory audits** (Evidence, Foundations, Minimality, Coverage, Progression) and log cited proof in private `STUDY_REVIEW.md`. Checking and unchecking are 100% manual in your saved files; bring back edited copies to update progress. If file features are missing, use the [text-only fallback](../assets/STUDY_PLAN_BASIC_CHAT.md). Live Zed Markdown preview verification is disclosed as unverified.

`study-plan` is open source under the [MIT License](../LICENSE) (included inside the web ZIP as `study-plan/LICENSE.txt`).

## Live verification rubric

These are checks to perform on your host. Interface references date from 2026-12-24 and availability may vary.

- **E07** — confirm a single intake (standalone Arabic, English, or French) and clear source requests.
- **E08** — check a course-only run produces two outputs with the milestone and Road to Excellence disclosure when applicable.
- **E09** — add a paper and verify `<Module> exam patterns.md` against the original.
- **E10** — return worker findings, reconcile duplicates, and run the five mandatory audits independently.
- **E18** — check matching mobile IDs, manual checkbox toggling (including the Essential milestone), and that updates never re-check boxes unchecked on disk.
- **E19** — resume from `STUDY_HANDOFF.md` and confirm unchanged answers are retained.

## Official Sources (Checked 2026-12-24)

- Claude Help Center — [What are skills?](https://support.claude.com/en/articles/12512176-what-are-skills)
- Claude Help Center — [Use skills in Claude](https://support.claude.com/en/articles/12512180-use-skills-in-claude)
- Claude Help Center — [How to create custom skills](https://support.claude.com/en/articles/12512198-how-to-create-custom-skills)
- Claude Help Center — [Manage plugins, skills, and connectors from one Plugins page](https://support.claude.com/en/articles/17740565-manage-plugins-skills-and-connectors-from-one-plugins-page)
- Claude Help Center — [What are projects?](https://support.claude.com/en/articles/9517075-what-are-projects)
- Claude Help Center — [How can I create and manage projects?](https://support.claude.com/en/articles/9519177-how-can-i-create-and-manage-projects)
