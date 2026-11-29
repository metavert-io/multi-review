---
name: multi-review
description: Code review by two or three different models at once — Claude Code's built-in reviewer, OpenAI Codex's `codex review` and Google's Gemini (through Antigravity's `agy`, read-only), whichever the settings name — run blind and in parallel, merged into one list showing who found what, each reviewer's unique findings checked by the others, and every finding logged so the reviewers can be compared over time. Use when the user asks for a multi-review, a multi-model, cross-model or second-opinion review, or wants several models to look at a change ("have codex look at it too", "review it with claude and gemini"), and for every code review when the user's instructions make this their reviewer. Not when the user types /code-review themselves (that runs only Claude's) or names a single reviewer.
argument-hint: [target: uncommitted | branch <name> | commit <sha> | PR <n>]
---

# Multi-review: blind, merged, logged

## Why this exists
Different models miss different things. This skill gets two or three reviews of the same change, none seeing
another's, then records every finding with who found it, what the other models thought of it and what the user
decided. The log is the point: over weeks it shows what each reviewer adds, how noisy each is and where running more
than one pays off.

## Settings
`~/.config/multi-review/config.json` (`$MULTI_REVIEW_CONFIG` overrides; every key optional; `mr_config.py` documents
them all):
```json
{ "reviewers": ["claude", "codex"], "log_dir": "~/some/folder", "codex_skip": ["~/code/client-x/*"],
  "gemini_skip": ["~/code/client-x/*"], "claude_level": "high", "gemini_model": "gemini-4-neon-high" }
```
- `reviewers`: any two or three of `claude`, `codex`, `gemini` (default `["claude", "codex"]`).
- `log_dir`: where reviews are logged (default `~/.local/share/multi-review`; `$MULTI_REVIEW_DIR` overrides).
- `codex_skip` / `gemini_skip`: repository paths (globs) whose code must not go to OpenAI / Google. Those reviews
  skip that reviewer, logged `skipped`. Without a `gemini_skip`, Gemini uses `codex_skip`.
- `claude_level`, `gemini_model`: keep them fixed while comparing reviewers.

Tools in this folder (`<skill>` below = this skill's folder): `log.py` (the log; `log.py -h`), `codex.py` (Codex's
reviewer `arm` and its `crosscheck`, read-only, no prompts, on a snapshot), `gemini.py` (Gemini's reviewer `arm`, its
`crosscheck`, `ask`, and the `canary` that proves its read-only setup), `tree.py` (the checkout's fingerprint, and the
snapshots Codex reads), `usage.py` (each run's tokens, read from what each tool records), `bench.py` (benchmark
cases: blind copies, results export and comparison), `blind-score.py`, `mr_config.py` (the settings),
`crosscheck.schema.json`, `gemini-review.schema.json`. Everything needs Python 3.10+ and git; Codex's reviewer needs
the `codex` CLI, Gemini's the `agy` CLI.

### Codex reads a snapshot, and the checkout is checked around Claude's run
Claude Code's built-in code review can stash the tree and restore it while it runs, so a reviewer reading the live
checkout at the same moment may see a clean tree. `codex.py` therefore runs Codex in a snapshot: a linked worktree at
HEAD inside the review folder (`codex-tree`), with the checkout's uncommitted and untracked files and its staging
copied in and checked against it, the repository's hooks not run, removed when Codex finishes. Ignored files (build
output, dependencies, `.env`) aren't in it, apart from `CLAUDE.md`/`AGENTS.md` at the root. Gemini reads its own copy.
Claude's reviewer works on the checkout itself, so when Claude reviews, the skill fingerprints the checkout before the
reviews start and compares it after Claude's run.

### Gemini's reviewer is read-only by construction, not by a flag
`agy` has no read-only mode, its default headless mode approves edits, and it runs a project's own hooks
(`.agents/hooks.json`) without asking. So `gemini.py` reviews a throwaway copy (the tree exported at the change's
commit plus uncommitted work; no git history; every `.agents`/`.agent`/`_agents`/`_agent`/`.gemini` folder stripped),
allows reads inside the copy only, denies writes, commands, web and MCP, watches each tool call as it starts (anything
outside the read/search tools ends the run and fails the reviewer) and compares every file afterwards. It refuses to
run until `gemini.py canary` has passed on the installed agy version, the model and this version of `gemini.py`,
`mr_config.py` and `tree.py` (agy updates itself): run the canary when it says so, and never use Gemini if the canary fails. No
setting turns agy's web search off: one query can reach Google (which has the code anyway) before the watch stops the
run, and a run that searched never yields a review. The reviewer refuses a folder that already holds a Gemini attempt
(move it aside first, e.g. to `gemini-attempt1/`), and exit code 3 means Gemini's usage quota is used up (the note
says when it resets); log it `failed` and carry on with the others.
Gemini has no built-in reviewer, so its review is a prompted one (logged as such); Claude's and Codex's are their
tools' own reviewers.

## Steps

### 1. Target and pre-flight
1. Pick the target: `uncommitted` (default when the tree has changes), `base:<branch>` (the current branch since it
   left `<branch>`), `commit:<sha>`, or a PR: `gh pr view <n> --json headRefName,baseRefName`, check the head out in a
   worktree, fetch the base, and use `base:<baseRefName>` with `--pr <n>`.
2. `<skill>/log.py plan --repo <path>`: each reviewer is `run`, `skip (why)` (configured, but its CLI isn't installed
   or the repository is on its skip list) or `off` (not configured). Tell the user in one line who reviews. If fewer
   than two can run (exit 1), stop: say why, and offer the user's own `/code-review` instead.
3. **Untracked files go to every provider** in an `uncommitted` review: list them (`git ls-files --others
   --exclude-standard`). If any could be sensitive (`.env*`, keys/certs, credentials, database dumps, exports,
   CSV/SQLite data, anything large and not code), stop and ask before running any reviewer. (For `base:` and
   `commit:` reviews Codex's and Gemini's copies leave untracked files out; Claude's reviewer reads the checkout as
   it is.)
4. Author of the change: `Co-Authored-By` trailers on the commits in range (a model's name → `claude`/`codex`/
   `gemini`), `human` if none, `mixed` if more than one; for uncommitted work, what this session knows (it wrote it →
   `claude`), else `unknown`.
5. `<skill>/log.py new --repo <path> --target <target> --mode live --author <who> [--pr <n>]` → prints the review id
   and its folder (the configured reviewers are recorded; `--reviewers a,b` overrides for one review). Everything raw
   goes in that folder. For each reviewer `plan` said to skip: `log.py arm --review <id> --arm <arm> --status skipped
   --note "<why>"`.

### 2. The reviews, blind, at the same time (one turn, one call per reviewer that runs)
If Claude reviews, first save the checkout as it is: `<skill>/tree.py state --repo <repo> --out
<folder>/tree-before.json`. Then, for each reviewer that runs, Codex and Gemini first (they copy the checkout in their
first seconds, before Claude's review can touch it), Claude in the same turn:
- **Codex**: Bash with `run_in_background: true`: `python3 <skill>/codex.py arm <repo> <target> <folder>`.
- **Gemini**: Bash with `run_in_background: true`: `python3 <skill>/gemini.py arm <repo> <target> <folder>`.
- **Claude**: Agent (general-purpose, background) with exactly this prompt, filled in:
  > You are one of several independent code reviewers; the other reviewers' results are not available to you. Review
  > <target in words: "the uncommitted changes (git diff HEAD, plus untracked files)" / "the changes on this branch since
  > it left <base> (git diff <base>...HEAD)" / "commit <sha>"> in the git repository at <repo>. Use Claude Code's built-in
  > code-review skill: call the Skill tool with skill "code-review" and args "<claude_level> <repo>" (the agent may not
  > start inside the repository; without the path the skill finds no diff), and follow its
  > instructions, except: do not post anything and do not fix anything. Do not modify, stage or commit any files.
  > Write every finding the review produced, unfiltered and unedited, to <folder>/claude.json as a JSON array
  > [{"ref": "C1", "file": "...", "line": N, "title": "...", "detail": "...", "failure_scenario": "..."}]. Final
  > message: one line — whether the built-in skill ran (yes / no + why) and how many findings you wrote.
- Give no reviewer anything else: no description of what the change is for, no suspicions, no earlier findings.
- **Open no reviewer's output (`claude.json`, `codex.md`, `gemini.json`) until every reviewer has finished.** The
  merge has to start from independent lists.
- Record each reviewer: `log.py arm --review <id> --arm codex --secs $(cat <folder>/codex.secs)` (status `failed` if
  `codex.exit` ≠ 0, with the last lines of `codex.log` as the note; exit 4 means the snapshot couldn't be made, and
  `codex.snapshot.log` says why); `--arm gemini --secs $(cat <folder>/gemini.secs)
  --usage <folder>/gemini.usage.json` (status `failed` if `gemini.exit` ≠ 0, note = `gemini.note`); `--arm claude
  --secs <agent duration>`. Exit code 5 from `codex.py` or `gemini.py` means it refused because the repository is
  on that provider's skip list (each checks for itself): log that reviewer `--status skipped` with the reason it
  printed. Then `<skill>/usage.py fill --review <id>`: it reads each run's tokens from the Claude
  agent's transcripts (its own agents included), Codex's session files and `gemini.usage.json`, in one shape.
  If one reviewer fails, carry on with the others and say so. If a provider's safeguards stop a reviewer, log it
  `failed` with the reason and pass the message on to the user; don't retry it on another model or do its review
  yourself. Failures are part of the comparison.
- **The checkout after Claude's run** (when Claude reviewed): `<skill>/tree.py state --repo <repo> --compare
  <folder>/tree-before.json`. `unchanged` is the expected answer. On `changed: …` (HEAD moved, files differ, what's
  staged or the stash list changed), tell the user exactly what it printed, show them `git status` and `git stash
  list`, and add it to the claude reviewer's note (`log.py arm … --note "checkout changed during the review: …"`).
  Don't restore anything yourself: the change may be the user's own work. Codex's and Gemini's reviews are
  unaffected (they read copies); check Codex's with `<skill>/tree.py compare <folder>/tree-before.json
  <folder>/codex.tree.json --only head,index,changes` (`unchanged` means it reviewed the tree as it was before the
  reviews began).

### 3. Merge
Read the outputs of the reviewers that ran (`claude.json`, `codex.md`, `gemini.json`). Write `<folder>/merged.json`, a
list of findings: `{"title", "file", "line", "severity", "category", "found_by", "claude_ref", "codex_ref",
"gemini_ref", "codex_priority", "gemini_priority", "detail"}`, where `found_by` names every reviewer that found it,
joined by `+` in the order claude, codex, gemini (`claude`, `codex+gemini`, `claude+codex+gemini`, …). Then
`log.py findings --review <id> --file <folder>/merged.json`.
- **Same finding** = same underlying defect (same root cause), even if the lines or wording differ. Two symptoms of one
  cause are one finding; one finding that bundles two separate defects becomes two, each credited to whoever named it.
- Never drop, soften or improve a reviewer's finding; titles are neutral and describe the defect, not the reviewer.
  A finding with a wrong file:line keeps it as given, with a note; the cross-checks judge it.
- Severity and category come from the rubric below, applied the same way to every reviewer; Codex's and Gemini's own
  `P0`–`P3` go in `codex_priority` / `gemini_priority`.

| Severity | Meaning |
|---|---|
| high | wrong results, data loss, a security hole or a crash on a normal path |
| medium | a bug on an edge case, wrong error handling, a broken contract, a race that needs bad timing |
| low | minor performance, cosmetic, maintainability, log noise |

Categories: `correctness`, `security`, `concurrency`, `error-handling`, `data-handling`, `resource`, `performance`,
`tests`, `api-contract`, `style`.

### 4. Cross-check (every finding one reviewer alone reported is checked by each of the others that ran)
Findings two or more reviewers found need no cross-check. For each other reviewer, collect the single-reviewer
findings it didn't find as `[{id, file, line, title, detail}]`, and run every checker in parallel:
- **→ Codex** (`<folder>/to-codex.json`): `python3 <skill>/codex.py crosscheck <repo> <target> <folder>/to-codex.json
  <folder>/crosscheck-codex.json`.
- **→ Gemini** (`<folder>/to-gemini.json`): `python3 <skill>/gemini.py crosscheck <repo> <target>
  <folder>/to-gemini.json <folder>/crosscheck-gemini.json`.
- **→ Claude** (`<folder>/to-claude.json`): a fresh Claude agent (general-purpose), told: "A reviewer reported the
  findings below about <target in words> in <repo>. Check each against the code yourself. Verdict per finding: real
  (the code really behaves as described and it matters), not-a-bug (wrong, or already handled — say where), taste
  (style or preference), unsure (say what would settle it). One or two sentences with file:line evidence each. Do not
  modify any files. Write {"verdicts": [{"finding", "verdict", "note"}]} to <folder>/crosscheck-claude.json."
- Combine into `[{finding, checker, verdict, note}]` and `log.py crosscheck --review <id> --file …`. With two
  reviewers each single-reviewer finding has one checker. With three it has two: confirmed **strictly** when both say
  real and **leniently** when one does; a split is worth showing. When a reviewer was skipped or failed, its findings
  are checked by the ones that ran.

### 5. Show the user, then record their decisions
One table, most severe first: `# | finding | where | severity | found by | other models' verdicts`. Flag disputes
(any verdict `not-a-bug` or `unsure`, or a split) for the user's call. Don't editorialise about which reviewer did
better; the report does that later. Ask what to do with each: **fixed** (or fix now), **later**, **wont-fix** (real,
not worth it), **not-a-bug**, **taste**. Apply fixes only when asked.
Record each decision as it's made: `log.py outcome --review <id> --finding F1 F3 --outcome fixed [--note …]`.
`log.py pending` lists live findings still waiting; bring them up at the next review.

## Backfill (known bugs, for the comparison)
Past commits that a later commit had to fix are the only cases with a known answer. The benchmark in
`<skill>/benchmark/cases.json` holds public ones (`bench.py list`); a user's own repository works the same way.
For each case:
1. A blind copy: `python3 <skill>/bench.py prep <case-id> <scratch>/<case-dir>` for a benchmark case, or `python3
   <skill>/bench.py prep --repo <repo> --commit <buggy-sha> <scratch>/<case-dir>` for the user's own (history only up
   to the commit's parent, its changes staged as uncommitted work; it refuses if the commit is visible). The copy
   records where it came from, so the skip lists that cover the original cover the copy too.
2. `log.py new --repo <copy> --target uncommitted --mode backfill --case <case-id> --author <from trailers>`.
3. Steps 1.2 and 2–4 as above, adding to Claude's prompt: "Use only the repository at <copy>. Don't open other copies
   of this project elsewhere on disk or look for its later history." and to Codex's runs `--extra-instructions "Use
   only this repository. Don't open other copies of this project elsewhere on disk or look for its later history."`
   (Agents otherwise find the original checkout and read the fix; Gemini's copy has no history and it can't read
   outside it.) The answer key stays out of every prompt and out of the review folder until every reviewer and the
   cross-checks are done.
4. Score: write the answer key to `<folder>/answer-key.md`, then `log.py score --review <id> --answer-key …
   --<arm> yes|partial|no|failed [--<arm>-ref F2]` for each reviewer that was meant to run. `yes` = names the defect
   and where; `partial` = right place, wrong or vague mechanism; `no` = missed; `failed` = it didn't run. Scoring a
   reviewer later (one added after the case was scored) passes only that reviewer; the others keep their scores.
5. Second opinion on the scoring: `<skill>/blind-score.py <folder>` rewrites the raw outputs into one plain format,
   labels them Reviewer A / B / C in a shuffled order and has a judge (Codex or Gemini, `blind_judge`; never one
   whose provider the repository's skip list excludes) score each against the answer key (`blind-score.json`).
   Record disagreements in the score note.
6. If a reviewer failed (e.g. stopped by safeguards), score it `failed` and don't send that code to the same provider
   again for its cross-check; its share of the cross-checks stays empty.
To compare with other people's runs: `bench.py export --label <name> --out results/<name>.json` writes the benchmark
cases' scores, times and token counts (no code, paths or finding text), and `bench.py compare a.json b.json` puts
results side by side.

## Report
`log.py report` (add `--json`). Each reviewer's numbers are computed over the reviews where it ran, so reviews with
two reviewers and with three mix; the `pair` and `three-way` lines compare reviewers on the same reviews only. The
decision rests on: confirmed findings per reviewer (by severity), unique confirmed findings (especially high), the
disputed share, overlap, time and tokens (`median_tokens` = everything processed, cache reads included;
`median_new_tokens` = new input + output; the providers cache differently, so give both), the backfill catch rate,
and each reviewer's strictness as a checker. Prefer the confirmed counts to "real": "real" counts anything fixed, and
a fix can be a standing instruction rather than a ruling. Say plainly what the data can't show:
- single runs per reviewer, and every model varies from run to run;
- backfill bugs are ones somebody later found, so they lean towards findable bugs;
- who wrote the code: if one model wrote most of it, the others may do better simply for being different;
- the merger is Claude, one of the contestants (hence the cross-checks, the blind scoring and an outside analysis);
- the reviewers' set-ups differ: Claude runs its own review tool on the real checkout, Codex its own on a snapshot
  of it (with history, ignored files left out), Gemini a prompted review on a history-less copy;
- reviewers read the user's global instruction files, which may mention the comparison.
Then ask the other reviewers for their own analyses of the log and show them. Each gets a copy without the reviews
of repositories on its skip list: `log.py share --for codex --out <dir>` (then `codex exec -s read-only -C <dir> …`)
and `log.py share --for gemini --out <dir>` (then `gemini.py ask <dir> <prompt-file> <out.md>`; never `agy`
directly).

## Checks before saying a review is done
1. Every configured reviewer ran (or the skipped/failed one is logged with why), and none saw another's output first.
2. Every finding from every raw output appears in `merged.json`, none dropped.
3. Every single-reviewer finding has a verdict from each other reviewer that ran.
4. The user's decisions are in the log (or `log.py pending` shows them waiting).
5. When Claude reviewed: the checkout check after its run said `unchanged`, or what changed was reported to the user
   and noted on the claude reviewer.
