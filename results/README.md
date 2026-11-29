# Results

Each file here is one set of scores on the [known-bug benchmark](../skills/multi-review/benchmark/): for every case,
whether each reviewer caught the bug, with its time, token counts and set-up.

## Baseline: `metavert-2026-11.json`
All three reviewers on all 18 cases, November 2026, one run per reviewer per case. Claude Code's built-in
code-review ran at level `high`, Codex's `codex review` ran with `gpt-6-astra` at high reasoning effort, and Gemini was
`gemini-4-neon-high` through Antigravity's `agy`. The file records each reviewer's set-up.

| Reviewer | yes | partial | no | failed |
|---|---|---|---|---|
| Claude | 10 | 5 | 2 | 1 |
| Codex | 8 | 2 | 8 | 0 |
| Gemini | 15 | 2 | 1 | 0 |

One case, `hearthloom:9f3194e`, has no Claude score: Anthropic's safety classifier stopped that review run. The skill
logs such a run as `failed` and doesn't retry it on another model.

Single runs are noisy. In a separate test, five cases were run three times each. One reviewer caught 2 of the 5 bugs
on its first run and all 5 across three runs.

## Format (`multi-review-results/1`)
```json
{
  "format": "multi-review-results/1",
  "label": "your-label",
  "exported": "2026-11-29",
  "cases": [
    {"case": "django:1a9fba7", "reviewed": "2026-11-28",
     "arms": {"claude": {"caught": "yes", "status": "ok", "secs": 203, "new_tokens": 123803,
                         "processed_tokens": 993531, "engine": "built-in code-review", "level": "high"},
              "codex":  {"caught": "yes", "status": "ok", "secs": 54, "new_tokens": 32587,
                         "processed_tokens": 176971, "engine": "codex review", "model": "...", "cli": "..."}}}
  ]
}
```
- `caught`: `yes` (names the defect and where), `partial` (right place, wrong or vague mechanism), `no`, or
  `failed` (the reviewer didn't run).
- `new_tokens`: new input plus output. `processed_tokens` also counts cache reads. The providers cache differently,
  so compare both.
- An arm appears only if it ran or was scored. A file from a two-reviewer set-up simply has two arms.

The file holds only scores, times, token counts and each reviewer's set-up. It never includes repository paths,
findings' text or notes.

## Make one
Review the cases (see the benchmark's README), then:
```sh
bench.py export --label yourname-2026-12 --out results/yourname-2026-12.json
bench.py compare results/metavert-2026-11.json results/yourname-2026-12.json
```
`export` reads your review log and takes the latest review of each benchmark case.

## Add yours
Open a pull request that adds `results/<label>.json`. In the description, say which models and CLI versions you
ran, at what settings, and anything you changed in the prompts or steps.

## Caveats
- **Contamination:** every answer key points to a public fix. Models trained after a fix was published may have
  seen it. Each case records when it was added; scores on newer cases say more.
- **Known bugs are findable bugs:** someone found each of these later. A high score here doesn't measure the bugs
  nobody has found yet.
- **Scoring needs judgment.** Whoever runs the cases scores them against the answer keys. `blind-score.py` gives a
  second opinion with the reviewers' identities hidden.
