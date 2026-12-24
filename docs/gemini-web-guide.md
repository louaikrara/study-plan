# Gemini Web Standalone Guide

You can use `study-plan` directly in Google Gemini (web or mobile) with zero local installation, no Python, and no terminal commands.

## 1. Get the Standalone File

Download [`STUDY_PLAN_GEMINI.md`](https://github.com/louaikrara/study-plan/releases/download/v1.0.0/STUDY_PLAN_GEMINI.md) from the latest GitHub release (or view [`assets/STUDY_PLAN_GEMINI.md`](../assets/STUDY_PLAN_GEMINI.md) in this repository).

## 2. Start a Planning Conversation

1. Open a new Gemini conversation (or create a custom Gem and paste `STUDY_PLAN_GEMINI.md` into its instructions).
2. If not using a Gem, attach `STUDY_PLAN_GEMINI.md` to your first message.
3. Send:

```text
/study-plan
```

Gemini will ask one concise intake questionnaire before requesting any course or exam uploads.

## 3. Upload Materials in Staged Batches

Follow Gemini's prompts rather than uploading every PDF at once:

1. **Courses and tutorials first**: upload lecture notes and exercise sheets in manageable batches until Gemini confirms the course map.
2. **Past exams and corrections next**: upload past papers paired with their correction keys in batches. Gemini records detailed question evidence in a downloadable `STUDY_HANDOFF.md` so potential mock questions are not spoiled in chat.

## 4. Independent Review in a Fresh Chat (Recommended)

Once Gemini drafts the plan and exports `STUDY_HANDOFF.md`:

1. Open a **fresh** Gemini conversation.
2. Attach `STUDY_PLAN_GEMINI.md`, your latest `STUDY_HANDOFF.md`, and any specific pages needed to verify uncertain claims.
3. Paste the exact review handoff line Gemini gave you.
4. Save the returned `STUDY_REVIEW.md`.
5. Return to your original planning chat, attach `STUDY_REVIEW.md`, and paste the exact decision line Gemini gave you.

## 5. Save Your Final Files

After adjudicating the review, Gemini produces:

- `STUDY_PLAN.md`
- `STUDY_CHECKLIST.md`
- `STUDY_CHECKLIST_MOBILE.txt`
- An updated `STUDY_HANDOFF.md` for future updates or schedule changes

If your Gemini session cannot generate file downloads directly, the workflow instructs Gemini to output each file in a single copyable block with save instructions instead of inventing broken download links.

## 6. Updating Later

When your exam date, available hours, or completed progress changes:

- Continue in the same chat if it is still responsive, **or**
- Open a fresh chat, attach `STUDY_PLAN_GEMINI.md`, your latest `STUDY_HANDOFF.md`, any updated checklists/files, and describe what changed.
