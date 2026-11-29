# The known-bug benchmark

`cases.json` holds 18 known bugs from public repositories. Each case is a commit that a later commit had to fix, so
the answer is known: the fix says what was wrong.

| Written by | Cases | Repositories |
|---|---|---|
| people | 10 | curl, Django, fish-shell, Go (2), HAProxy (2), Portage, Vue Router, sudo-rs |
| an AI coding agent | 8 | Hearthloom (3), MetaRush (5) |

Each case records the repository, the commit under review (`commit`), the commit that fixed it (`fix`), the
language, who wrote it, the bug's category and severity (the skill's own rubric), and an answer key. In the answer
keys, B is the commit under review and F the fix.

## How the cases were chosen
- **Written by people (10):** commits from July to November 2026 in active public projects, picked by an agent that
  took no part in the reviews. In each, a later commit names the reviewed commit as the cause ("Regression in …",
  "Fixes: …", "Follow-up to …", "introduced by …"), and the bug can be seen from the diff. The changes run from 23 to
  317 lines. Each commit's message was checked for AI co-author trailers or "Generated" lines, and had none.
- **Written by an AI coding agent (8):** commits in two of Metavert's public projects that a later commit had to
  fix.

These are bugs someone later found. They lean towards bugs that are findable, and away from the ones nobody has
noticed yet.

## Scoring
Once every reviewer and cross-check is done, each reviewer's findings are compared with the answer key:

| Score | Meaning |
|---|---|
| `yes` | a finding names the defect and where it is |
| `partial` | right place, but the mechanism is wrong or vague |
| `no` | missed |
| `failed` | that reviewer didn't run (its tool failed, or its provider stopped it) |

`blind-score.py` gives a second opinion: it rewrites the findings into one plain format, labels the reviewers
A / B / C in a shuffled order and asks a judge model to score each against the answer key.

## Running a case
```sh
bench.py list                                   # the cases
bench.py prep django:1a9fba7 ~/scratch/django   # fetch the repository (once) and make a blind copy
```
The blind copy holds history only up to the reviewed commit's parent, with the commit's changes staged as
uncommitted work, so no reviewer can find the later fix in git history. `prep` refuses if the commit is visible.

Then ask Claude Code for a multi-review of the copy in backfill mode, with the case id (the skill's "Backfill"
section): `log.py new --repo ~/scratch/django --target uncommitted --mode backfill --case django:1a9fba7 --author
human`, the reviews and cross-checks, then `bench.py answer-key django:1a9fba7 --out <review folder>/answer-key.md`
and `log.py score`. Keep the answer key out of every prompt and out of the review folder until the reviews and
cross-checks are done.

Your own repository works the same way: `bench.py prep --repo ~/code/app --commit <sha> ~/scratch/app-<sha>`.

To share your scores, see [`results/`](../../../results/).
