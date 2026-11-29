# multi-review

**Have a different model check what your coding agent wrote.**

multi-review is a skill and plugin for [Claude Code](https://claude.com/claude-code). It has Claude Code's own
reviewer, OpenAI's [Codex](https://github.com/openai/codex) and Google's Gemini (through the
[Antigravity CLI](https://antigravity.google/), `agy`) review the same change at the same time, without seeing each
other's results. Two of them are enough to start; the default is Claude and Codex. You get one list showing who found
what, with each finding only one reviewer reported checked by the others. You also get a log that shows, on your own
code, which reviewers are worth running.

https://github.com/user-attachments/assets/c1967b24-3a0d-40ee-b390-831fea4d2caa

## Install
As a plugin:
```
/plugin marketplace add metavert-io/multi-review
/plugin install multi-review@multi-review
```
Or from a checkout, linking the skill into `~/.claude/skills`:
```sh
git clone https://github.com/metavert-io/multi-review && cd multi-review && ./install.sh
```
You need Claude Code, Python 3.10+ and git, plus a second reviewer's CLI signed in: `codex`, or Antigravity's `agy` for
Gemini (see [Requirements](#requirements)). Then ask Claude Code to "multi-review my changes".

## Why you should use this
When agents write most of the code, review is where their mistakes get caught, and nobody reads every line at the
speed an agent writes them. The easy reviewer is the agent that wrote the code, for example Claude Code's
`/code-review` on code Claude Code wrote. A model checking its own kind of work tends to miss what it missed the
first time.

Different models do find different bugs. We ran 33 reviews of our own work in November 2026: changes Claude Code
wrote, each reviewed by both Claude and Codex.
- About one in eight confirmed findings was found by both reviewers.
- In 12 of the 33 reviews, one reviewer found a high-severity bug the other missed. Every one of those was a
  security bug.
- Running the same reviewer again was mostly no substitute. We ran five known-bug cases three times with each
  reviewer. On average, a second reviewer added about three times as many new issues as a second run of the same
  reviewer did. Claude was the exception: its results vary so much between runs that a second run of Claude added
  about as much as another reviewer.

Running more reviewers by hand has its own problems:
- **It's tedious.** You point each CLI at the same change and get three reports in three formats, with the same bug
  described three ways.
- **It's noisy.** More reviewers means more findings to sort, and many of a reviewer's lone findings are wrong or a
  matter of taste. The other model disputed about a quarter of Claude's and 6% of Codex's.
- **It's risky.** Another vendor's agent can edit your checkout, and `agy` runs a repository's own hooks without
  asking. Some code, a client's for example, mustn't go to every provider.

And no benchmark, ours below included, can tell you whether an extra reviewer earns its tokens on your code. Only
your own reviews can.

## What it does
Ask Claude Code to "multi-review my changes", and it does five things:
1. **Runs the reviewers blind and at the same time.** The reviews take about as long as the slowest one.
2. **Merges their findings by root cause** into one table, most severe first. Every reviewer's findings are graded on
   the same severity scale, and the table shows who found each one.
3. **Cross-checks the findings only one reviewer reported.** Each goes to the other reviewers, who judge it real, not
   a bug, taste or unsure. You start from what two models agree on and spend your attention on the disputes. Disputed
   findings are shown, never dropped: in our trial, checkers rejected findings that turned out to be the real bug.
4. **Keeps the reviewers from changing your code.** Codex and Gemini run read-only. Claude's reviewer works in your
   checkout, so the checkout is compared before and after it runs. Each repository's code also stays away from any
   provider you've ruled out for it.
5. **Logs every finding and your decision on it.** `log.py report` then shows, from your own reviews, what each
   reviewer adds:
   - confirmed and unique findings, by severity;
   - how often its lone findings are disputed;
   - time and tokens.

## When it's worth it
- Agents write much of your code and you can't review every line yourself.
- The change touches security, permissions, privacy, data sync, migrations or compatibility. In our trial, that's
  where the high-severity bugs only one reviewer caught were.
- You already have Codex or Antigravity signed in and want to know whether it's worth using for review.

The cost is mainly the extra reviewers' tokens. Gemini's reviews are the largest and Codex's the smallest, and the
merge and cross-checks add more. The reviewers run at the same time, so it adds little waiting. For changes that
only touch docs or tests, or small low-risk ones, one reviewer is probably enough.

## How the reviewers compared
Our benchmark has 18 known bugs: real bugs that a later commit fixed, in curl, Django, Go, HAProxy, sudo-rs and
other projects. Here is how each reviewer did on them, one run each, in November 2026:

| Reviewer | caught | partly | missed | didn't run |
|---|---|---|---|---|
| Claude Code (`code-review`, high) | 10 | 5 | 2 | 1 |
| Codex (`codex review`) | 8 | 2 | 8 | 0 |
| Gemini (`agy`, prompted review) | 15 | 2 | 1 | 0 |

Claude and Gemini together caught 16 of the 18 outright, as many as all three. Per case, the median review took
Claude about 3 minutes and 120,000 new tokens, Codex about 1 minute and 45,000, and Gemini about 6 minutes and
300,000. Single runs vary a lot, and the models and CLIs change often: treat these as one data point, and run the cases
yourself (see [Benchmark](#benchmark)).

## Two or three reviewers
You choose the reviewers in the settings: any two or three of `claude`, `codex` and `gemini`. The default is Claude
and Codex. With two reviewers, each finding only one of them reported is checked by the other; with three, by both
others. A reviewer whose CLI isn't installed, or whose provider a repository is kept from, is skipped and logged as
such, and the review goes ahead if at least two can run.

## Requirements
- Claude Code with its built-in `code-review` skill (tested with 2.1.330). Claude Code runs the whole review; Claude's
  own reviewer is an agent in your session.
- Python 3.10+ and git.
- For Codex: the [`codex` CLI](https://github.com/openai/codex), signed in.
- For Gemini: the Antigravity CLI `agy`, signed in. Gemini's reviews are the largest of the three, so a plan with
  generous limits helps.

## Settings
`~/.config/multi-review/config.json` (`$MULTI_REVIEW_CONFIG` to put it elsewhere). Every key is optional:
```json
{
  "reviewers": ["claude", "codex", "gemini"],
  "log_dir": "~/.local/share/multi-review",
  "claude_level": "high",
  "codex_skip": ["~/code/client-work/*"],
  "gemini_skip": ["~/code/client-work/*"],
  "gemini_model": "gemini-4-neon-high"
}
```
- `reviewers`: two or three of `claude`, `codex`, `gemini`.
- `codex_skip` / `gemini_skip`: repositories (paths or globs) whose code must never go to OpenAI or Google. Without
  `gemini_skip`, `codex_skip` applies to Gemini too.
- `log_dir`: where reviews are logged (`$MULTI_REVIEW_DIR` overrides).
- The rest, with their defaults, are listed at the top of
  [`skills/multi-review/mr_config.py`](skills/multi-review/mr_config.py).

If you use Gemini, prove its read-only setup once, and again whenever `agy` updates itself (it does) or you update
multi-review; Gemini's reviewer refuses to run until you have:
```sh
python3 ~/.claude/skills/multi-review/gemini.py canary
```
With the plugin, the script is in the plugin's folder instead; the skill tells Claude where.

## Use
Ask Claude Code for one: "multi-review my changes", "multi-review this branch against main", "have codex and gemini
review PR 42 too". To make it your reviewer for every code review, say so in your `CLAUDE.md`, for example: "When I
ask for a code review, use the multi-review skill."

Before anything is sent, `log.py plan` says which reviewers will run for this repository. Untracked files that look
sensitive stop the review until you say so, because they would go to every provider.

Claude runs its built-in `code-review` as an agent and Codex runs `codex review` read-only. Gemini has no built-in
reviewer, so it runs a prompted review on a read-only copy. Claude then merges the findings without dropping or
softening any.

You decide on each finding: fixed, later, won't fix, not a bug or taste. Your decision goes in the log.
`log.py report` compares the reviewers over every review logged. It also shows how strict each one is when checking
the others' findings.

## Safety
- **What leaves your machine:** each enabled reviewer's provider receives the change and whatever its reviewer
  reads, as it would in normal use of that tool. Use the skip lists for code that mustn't go to a provider. Every
  tool that sends code or findings to a provider checks them itself, and they follow a repository into its linked
  worktrees (a PR checked out elsewhere) and into blind copies made from it. Reviews of commit ranges leave
  untracked files out of Codex's and Gemini's copies.
- **Nothing is changed or posted.** Claude's reviewer is told not to modify, stage, commit or post anything, and the
  checkout is fingerprinted before and after its run. Any change is reported to you, and nothing is restored
  without you.
- **Codex** reviews in its read-only sandbox with approvals off, in a snapshot of your checkout (a temporary linked
  worktree with your uncommitted work copied in), so another reviewer touching the checkout can't change what it
  reads.
- **Gemini:** `agy` has no read-only mode, and it runs a project's own hooks (`.agents/hooks.json`, a documented
  feature) without asking. So `gemini.py` builds one:
  - Gemini reviews a throwaway copy with no git history and every agent-customization folder removed.
  - The session's permissions allow reads inside the copy only.
  - Every tool call is watched as it starts, and anything outside reading and searching ends the run.
  - Every file is compared afterwards.
  - It refuses to run until `gemini.py canary` has shown, on your `agy` version and model, that writes, commands,
    web fetches, hooks and reads outside the copy are all stopped.
  - One gap remains, and the canary reports it: no setting turns `agy`'s web search off. A search query can reach
    Google before the watch stops the run, but that run never produces a review.

## Benchmark
[`skills/multi-review/benchmark/`](skills/multi-review/benchmark/) holds the 18 known-bug cases: 10 written by
people in public projects, and 8 written by an AI coding agent in two of Metavert's public projects.
```sh
bench.py list                                   # the cases
bench.py prep django:1a9fba7 ~/scratch/django   # a blind copy: history up to the bug's parent, the bug staged
```
Then ask for a multi-review of the copy in backfill mode (see the skill's Backfill section), and score it against
the case's answer key. `bench.py export` writes your scores, times and token counts (no code, paths or finding text),
and `bench.py compare` puts them beside [ours](results/). Pull requests adding results are welcome; see
[`results/README.md`](results/README.md).

## Limits
- Most numbers come from single runs, and every model varies from run to run.
- Known bugs are bugs someone later found, so they lean towards findable ones. Every answer key points to a public
  fix, which models trained after it may have seen.
- Claude merges the findings and is also one of the reviewers. The cross-checks, the blind second scoring
  (`blind-score.py`, with Codex or Gemini as the judge) and asking the other models to analyse the log are there to
  offset that.
- The reviewers' set-ups differ. Claude and Codex run their own tools' reviewers; Gemini has none, so it runs a
  prompted review.
- Reviewers read your global instruction files (`CLAUDE.md`, `AGENTS.md`), which may mention the comparison.

## Development
```sh
python3 -m pytest tests        # or run each: python3 tests/test_log.py
```
The tests use temporary settings, logs and caches, a fake `codex`, and no network.

## License
MIT. Copyright (c) 2026 Metavert LLC.
