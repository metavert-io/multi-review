# multi-review

Code review by two or three different models at once, for [Claude Code](https://claude.com/claude-code). Claude
Code's built-in reviewer, OpenAI's [Codex](https://github.com/openai/codex) and Google's Gemini (through the
[Antigravity CLI](https://antigravity.google/), `agy`) each review the same change without seeing the others' results.
Their findings are merged into one list that shows who found what. Each finding only one reviewer reported is checked
by the others, and every finding is logged with what you decided, so over time you can see what each reviewer adds.

Different models miss different things. On the 18 known bugs in this repository's benchmark (real bugs that a later
commit fixed, in curl, Django, Go, HAProxy, sudo-rs and others), one run each, November 2026:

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

What happens:
1. `log.py plan` says which reviewers run for this repository. Untracked files that look sensitive stop the review
   until you say so: they would go to every provider.
2. The reviewers run at the same time, blind. Claude runs its built-in `code-review` as an agent, Codex runs `codex
   review` read-only, and Gemini runs a prompted review on a read-only copy.
3. Claude merges the findings by root cause, never dropping or softening one, with one severity scale for all.
4. Each finding only one reviewer reported goes to the others to check: real, not a bug, taste, or unsure.
5. You get one table, most severe first, with the disputes marked. Your decision on each (fixed, later, won't fix,
   not a bug, taste) goes in the log.

`log.py report` then compares the reviewers over every review: findings confirmed, unique finds (high severity
especially), how often each one's lone findings were disputed, time, tokens, and how strict each is as a checker.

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
