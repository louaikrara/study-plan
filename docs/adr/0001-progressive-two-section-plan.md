# One progressive two-section study plan with manual checking

We replaced the selectable `80/20` and `Excellence` setup strategies with a single progressive study plan containing two sequential sections — **Essential — 80/20** followed by **Beyond 80/20 — Road to Excellence** — separated by a plain manually checkable **Essential milestone** box on both desktop and mobile. Day-to-day progress tracking stays 100% manual (checking and unchecking directly in Zed or on mobile with no sync engine, no `checklist.py undo`, and no script-computed milestone counter), while plan upgrades and rebuilds read the current on-disk `[x]` boxes and inline notes directly so completed work is preserved without overriding manual unchecks.

## Considered Options

- **Keep `80/20` and `Excellence` as selectable setup strategies**: Rejected because switching modes mid-preparation forces a rebuild and adds an unnecessary setup decision.
- **Put all core-topic variations in Section 1 and reserve Section 2 for rare topics**: Rejected because harder variations of core topics belong after the 80/20 core, grouped under numbered Section 2 headings without repeating earlier prerequisites.
- **Script-computed milestone banner + active cross-device sync / `checklist.py undo`**: Rejected in favor of direct manual editing of checkboxes (including the milestone) in Zed and mobile without extra scripts or sync machinery getting in the way.
- **Plain non-checkable divider for the milestone**: Rejected because a plain manual checkbox lets the student mark the core finished directly in either file with zero scripting.
