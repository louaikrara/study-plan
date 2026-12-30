# Issue tracker: GitHub

Issues and specs live in GitHub Issues. Use `gh` CLI (inferred from `git remote -v`).

## Safety

- File issues only into the user's own repo—never `mattpocock/skills` unless owned by the user.
- In a fork, `gh` can default to the upstream parent: before the first `gh issue create` of a session, run `gh repo view --json nameWithOwner` and confirm with the user if it differs from their repo.

## Skill phrasing

- "publish to the issue tracker" → **Create** an issue.
- "fetch the relevant ticket" → **Read** an issue.

## Issue operations

- **Create:** `gh issue create --title "..." --body "..."` (use a heredoc for multi-line bodies).
- **Read:** `gh issue view <number> --json number,title,body,labels,comments`.
- **List:** `gh issue list --state open --json number,title,body,labels,comments --jq '[.[] | {number, title, body, labels: [.labels[].name], comments: [.comments[].body]}]'` (adjust `--label` / `--state`).
- **Comment:** `gh issue comment <number> --body "..."`.
- **Labels:** `gh issue edit <number> --add-label "..."` / `--remove-label "..."`.
- **Close:** post the explanation first with `gh issue comment <number> --body "..."`, then run `gh issue close <number>` (on an already-closed issue, `gh issue close --comment` drops the comment and exits `0`).

### Relationships & blockers

- **Sub-issue of parent:** `gh issue create --parent <parent> ...` or `gh issue edit <parent> --add-sub-issue <child>` (`gh` 2.94+). Older `gh`: `gh api --method POST repos/<owner>/<repo>/issues/<parent>/sub_issues -F sub_issue_id=<child-db-id>`. Fallback without sub-issues: put `Part of #<parent>` at top of child body.
- **Blocking (native dependencies, canonical UI-visible edge):** `gh issue create --blocked-by <n>,<n> ...` or `gh issue edit <child> --add-blocked-by <blocker>` (`gh` 2.94+). Older `gh`: `gh api --method POST repos/<owner>/<repo>/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-db-id>`. Fallback: put `Blocked by: #<n>, #<n>` at top of child body. A ticket is unblocked once every blocker is closed.
- **Numeric database id** (`<child-db-id>` / `<blocker-db-id>`): `gh api repos/<owner>/<repo>/issues/<n> --jq .id` (numeric database id, _not_ `#number` or `node_id`).
- **Count open blockers:** `gh api repos/<owner>/<repo>/issues/<n> --jq .issue_dependencies_summary.blocked_by` (open only; `0` means startable). `gh issue view <n> --json blockedBy` includes closed blockers, so filter: `--jq '[.blockedBy.nodes[] | select(.state == "OPEN")] | length'`.

## Pull requests as a triage surface

**PRs as a request surface: no.** _(Set to `yes` if this repo treats external PRs as feature requests; `/triage` reads this flag.)_

- **Shared number space:** A bare `#42` may be an issue or PR; resolve with `gh pr view 42` and fall back to `gh issue view 42`.
- **When `yes`:**
  - Read: `gh pr view <number>`, then `gh pr view <number> --comments` (off a TTY, `--comments` prints only comments, omitting the body), and `gh pr diff <number>`.
  - List external PRs: `gh api --paginate 'repos/{owner}/{repo}/pulls?state=open' --jq '.[] | select(.author_association | IN("OWNER","MEMBER","COLLABORATOR") | not) | {number, title, author: .user.login, author_association, labels: [.labels[].name]}'`.
  - Comment / label / close: `gh pr comment`, `gh pr edit --add-label`/`--remove-label`, `gh pr close`.

## Wayfinding (`/wayfinder`)

One map issue + child sub-issues:

- **Map:** `gh issue create --label wayfinder:map` (body holds Notes / Decisions-so-far / Fog).
- **Child ticket:** link as a sub-issue (fallback: task list in map body + `Part of #<map>` at top of child body); label `wayfinder:<type>` (`research`/`prototype`/`grilling`/`task`); assign to the driving dev on claim.
- **Blocking:** use **Relationships & blockers** above.
- **Frontier query:** `gh api --paginate repos/<owner>/<repo>/issues/<map>/sub_issues --jq '.[] | select(.state == "open" and (.assignees | length) == 0 and .issue_dependencies_summary.blocked_by == 0) | "#\(.number) \(.title)"'` (first in map order wins). Fallback without sub-issues: read children from map task list and drop assigned entries or open `Blocked by` lines.
- **Claim:** `gh issue edit <n> --add-assignee @me` (first write of the session).
- **Resolve:** `gh issue comment <n> --body "<answer>"`, then `gh issue close <n>`, then add a context pointer (gist + link) under the map's `## Decisions so far`.
