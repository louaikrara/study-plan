# Output contract

In the subject root keep the student-facing files. Save structured inputs under .exam-prep. In a new run, preserve any unrelated existing files. Before updates back up the old plan, structured inputs, reports and outputs together in a dated history directory. Never overwrite student edits without reconciling them.

## Plan

STUDY_PLAN.md is the reviewed stand-alone plan in the student's language. Include scope, target, time and assumptions, ranked topics with evidence, prerequisites, drills with locators, gates, daily schedule, corrections, contingency, omissions and ranked extras. Keep held questions anonymous until scheduled. Use UTF-8 headings, bullets, balanced inline code, Unicode math and relative percent-encoded file links. No HTML, LaTeX, raw dollar signs, backslashes, triple emphasis or code fences. Avoid complex tables and nested markup. In prose spell out currency when necessary. Test Markdown structure and link targets. Only claim a Zed preview test if actually run.

Use an exact budget summary in the plan, one bullet per ordered day ID even when zero, then total optional minutes. The numerator is scheduled study including mocks and corrections. Denominator is net capacity after breaks and buffer. Label the last bullet as extra time in surrounding prose.

- D1 | 25/30 min
- +10 min

## Structured data

Example student-profile.json fragment. Extend with the actual intake. Day keys are ISO dates or D1, D2 etc in chronological order. The reserved word extra is never a day. Use canonical topic and question IDs. Include aliases across copies. Use null marks for unknowns in evidence. Keep source versions tied to inventory hashes.

```json
{"strategy":"A","days":{"D1":30},"diagnostic":false,
 "topics":["trees"],"excluded":["graphs"],"completed":[],
 "held":[],"aliases":{"photo-copy-q1":"2024-q1"}}
```

Example tasks.json. Use stable IDs that never change meaning. Labels can be localized. All text fields use single-line plain text. Default to one achievable 10–35 minute action per task, shorter when needed. Keep a timed assessment intact. Prefer exact page and subpart over generic reading. Use the PDF viewer's one-based physical pages, including cover sheets.

```json
{"title":"Tree practice","labels":{"extra":"If time remains","done":"Done when","help":"If stuck"},
 "tasks":[
  {"id":"T01","day":"D1","min":25,"kind":"practice","topics":["trees"],"needs":[],
   "action":"Trace the three traversals from memory.",
   "refs":[{"file":"TD 3.pdf","pages":[1,1],"part":"Ex 2 Q1","qid":"td3-e2-q1"}],
   "done":"All three orders match the checked solution.","stuck":"Redraw each subtree separately."},
  {"id":"T02","day":"extra","min":10,"kind":"retry","topics":["trees"],"needs":["T01"],
   "action":"Repeat with the left and right branches exchanged.","refs":[],"self_test":true,
   "done":"Explain which traversal visits the root last."}
 ]}
```

- Kinds are learn, practice, review, diagnostic, mock, correction and retry. Every exercise reference needs part and qid. For a PDF include pages as [first,last]. Other sources need a filename and useful locator. Only original recall, practice or reflection with no source may use self_test. Supply needs for all actual prerequisites. Put extras last, never required for core.
- Use held only for scheduled unseen questions. For mocks and corrections give one reference per question, including qid. Use self_test only for original items with no source. A held ID first appears in a mock reference, then only in correction or retry. Do not leak its content through reading ranges, answer keys, aliases, adjacent photos, draft summaries or the plan. Check these semantically.
- inventory.py reports missing page counts if pdfinfo is absent. Verify those and authorized locked documents with a reader before supplying status indexed and pages in inventory.json. Never invent coverage. For unusual Markdown filenames use a safe local alias in the subject folder and record the original path. Do not rename originals.

## Validation sequence

Run in the subject directory.

```sh
python3 "$S/scripts/checklist.py" progress
python3 "$S/scripts/checklist.py" build
python3 "$S/scripts/checklist.py" verify
```

Before any update, merge checked IDs from either existing file with tasks.json and reported progress. On a same-schedule refresh retain rows with checked true. For replanning, archive completed rows with evidence and dates, list IDs in profile.completed, and schedule only the remainder. Do not count completed work against remaining time or treat an attempted mock as unseen. Preserve manual notes separately. The renderer refuses to drop checked IDs silently and backs up existing checklists.

Resolve validation.json failures and rerun. The script checks declared constraints and matching files. Independently verify the constraints themselves against evidence. Check complete inventory coverage, real page and exercise content, implicit dependencies and exclusions, repeated or leaked questions, mark sums, level and strategy, language, realistic estimates, budget including breaks, held mock start times and exam cutoff. Inspect the actual phone text and Markdown including non-ASCII names. On inconsistent evidence, complicated revisions or unresolved risks, use the preselected extra checker with a fresh context, final files, profile, evidence and validation result. Request only concrete defects with locations and fixes. Save its report and your decisions. Rerun checks after edits. Write semantic findings separately to .exam-prep/quality.md. Report unresolved gaps explicitly.
