#!/usr/bin/env python3
"""Codex's reviewer and cross-checker: OpenAI Codex's CLI, read-only, without prompts, on a snapshot.

Usage:
  codex.py arm <repo> <target> <out-dir> [--extra-instructions TEXT]
      Codex's own reviewer (`codex review`). Writes <out-dir>/codex.md (the review), codex.log (Codex's working
      transcript), codex.secs, codex.exit, codex.cwd (the snapshot's path; usage.py matches Codex's session by it),
      codex.tree.json (the checkout's fingerprint when the snapshot was taken) and codex.snapshot.log.
  codex.py crosscheck <repo> <target> <findings.json> <out.json> [--extra-instructions TEXT]
      Codex checks findings other reviewers reported. findings.json: [{"id", "file", "line", "title", "detail"}].
      Writes <out.json>: {"verdicts": [{"finding", "verdict": real|not-a-bug|taste|unsure, "note"}]}, plus
      <out>.log and <out>.snapshot.log.
  target: uncommitted | base:<branch> | commit:<sha>
Exit codes: Codex's own, 127 codex isn't installed, 4 the snapshot couldn't be made, 5 the repository is on
codex_skip (nothing is sent), 2 bad arguments.

Codex reads a snapshot, not the live checkout: a linked worktree at HEAD with the checkout's uncommitted and untracked
files and its staging copied in (tree.py snapshot), removed when the run ends, however it ends. Another reviewer working
on the checkout at the same time (Claude Code's built-in review can stash and restore it) can't change what Codex
reads. Ignored files (build output, dependencies, .env) aren't in the snapshot, and for base: and commit: targets
(which review commits) neither are untracked files.
"""
import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mr_config  # noqa: E402

TREE = HERE / "tree.py"
SCHEMA = HERE / "crosscheck.schema.json"
CONVENTIONS = ("Before reviewing, read CLAUDE.md and AGENTS.md at the repository root, if present, for the project "
               "conventions. Do not modify any files.")


def toml_string(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def review_flag(target):
    if target == "uncommitted":
        return ["--uncommitted"]
    if target.startswith("base:") and len(target) > 5:
        return ["--base", target[5:]]
    if target.startswith("commit:") and len(target) > 7:
        return ["--commit", target[7:]]
    return None


def target_words(target):
    if target == "uncommitted":
        return "the uncommitted changes (git diff HEAD, plus untracked files)"
    if target.startswith("base:"):
        b = target[5:]
        return f"the changes on this branch since it left {b} (git diff {b}...HEAD)"
    if target.startswith("commit:"):
        c = target[7:]
        return f"commit {c} (git show {c})"
    return None


class Snapshot:
    """tree.py's snapshot of <repo> at <dest>, dropped on leaving, a signal included. Only a snapshot this run made
    is dropped: a folder that was already there (another run's) is left alone."""

    def __init__(self, repo, dest, log, state=None, skip_untracked=False):
        self.repo, self.dest, self.log, self.state = repo, dest, log, state
        self.skip_untracked, self.made = skip_untracked, False

    def __enter__(self):
        if os.path.lexists(self.dest):
            Path(self.log).write_text(f"codex.py: {self.dest} already exists (another run's snapshot, or a "
                                      "leftover: tree.py drop removes one); not touching it\n")
            return None
        args = [sys.executable, str(TREE), "snapshot", "--repo", str(self.repo), "--dest", str(self.dest)]
        if self.state:
            args += ["--state", str(self.state)]
        if self.skip_untracked:
            args.append("--skip-untracked")
        self.made = True  # from here the folder, if any, is this run's (tree.py cleans up after its own failures)
        with open(self.log, "w") as log:
            ok = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT).returncode == 0
        return self.dest if ok else None

    def drop(self):
        if not self.made:
            return
        with open(self.log, "a") as log:
            subprocess.run([sys.executable, str(TREE), "drop", "--repo", str(self.repo), "--dest", str(self.dest)],
                           stdout=log, stderr=subprocess.STDOUT)

    def __exit__(self, *exc):
        self.drop()
        return False


def stop_on_signals():
    """A signal ends the run through the normal exit path, so the snapshot is dropped."""
    def handler(signum, _frame):
        raise SystemExit(130)
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, handler)


def run_child(args, cwd, stdout, stderr):
    """Run Codex; a signal to us stops it too."""
    p = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
    try:
        return p.wait()
    except BaseException:
        p.terminate()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
        raise


def tail(path, n=5):
    try:
        return "\n".join(Path(path).read_text(errors="replace").splitlines()[-n:])
    except OSError:
        return ""


def ended_early(out, rc, why):
    """An arm that never ran Codex: the files the log step reads, with the reason."""
    (out / "codex.log").write_text(why.rstrip() + "\n")
    (out / "codex.secs").write_text("0\n")
    (out / "codex.exit").write_text(f"{rc}\n")
    print(why.splitlines()[0], file=sys.stderr)
    return rc


def refusal(repo):
    """Why this repository's code mustn't go to OpenAI, or None (checked here, whatever the caller checked)."""
    try:
        return mr_config.excluded("codex", repo)
    except mr_config.ConfigError as e:
        return f"the settings can't be read: {e}"


def cmd_arm(a):
    flag = review_flag(a.target)
    if not flag:
        print("codex.py: target must be uncommitted, base:<branch> or commit:<sha>", file=sys.stderr)
        return 2
    repo = Path(a.repo).expanduser().resolve()
    out = Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    out = out.resolve()
    why = refusal(repo)
    if why:
        return ended_early(out, 5, f"codex.py: not run: {why}")
    if not shutil.which("codex"):
        return ended_early(out, 127, "codex.py: the codex CLI isn't installed")
    tree = out / "codex-tree"
    with Snapshot(repo, tree, out / "codex.snapshot.log", state=out / "codex.tree.json",
                  skip_untracked=a.target != "uncommitted") as snap:
        if snap is None:
            return ended_early(out, 4, "codex.py: couldn't make the snapshot for Codex to review:\n"
                               + tail(out / "codex.snapshot.log"))
        (out / "codex.cwd").write_text(str(tree.resolve()) + "\n")
        instructions = CONVENTIONS + (" " + a.extra_instructions if a.extra_instructions else "")
        # `codex review` refuses a free-text prompt beside a target flag, so instructions go in as developer
        # instructions.
        args = ["codex", "review", "--strict-config", *flag,
                "-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"',
                "-c", "developer_instructions=" + toml_string(instructions)]
        start = time.time()
        with open(out / "codex.md", "w") as md, open(out / "codex.log", "w") as log:
            rc = run_child(args, tree, md, log)
        (out / "codex.secs").write_text(f"{round(time.time() - start)}\n")
        (out / "codex.exit").write_text(f"{rc}\n")
        return rc


def cmd_crosscheck(a):
    what = target_words(a.target)
    if not what:
        print("codex.py: target must be uncommitted, base:<branch> or commit:<sha>", file=sys.stderr)
        return 2
    repo = Path(a.repo).expanduser().resolve()
    why = refusal(repo)
    if why:
        print(f"codex.py: not run: {why}", file=sys.stderr)
        return 5
    if not shutil.which("codex"):
        print("codex.py: the codex CLI isn't installed", file=sys.stderr)
        return 127
    out = Path(a.out).expanduser().resolve()
    stem = str(out)[:-5] if str(out).endswith(".json") else str(out)
    findings = Path(a.findings).read_text()
    prompt = (f"A reviewer reported the findings below about {what} in this repository. Check each one against the "
              "code yourself.\nFor each finding give one verdict:\n"
              "- real: the code really behaves as described and it matters to a user, caller or maintainer\n"
              "- not-a-bug: the claim is wrong, or the case is already handled (say where, file:line)\n"
              "- taste: a matter of style or preference, not a defect\n"
              "- unsure: you cannot tell from the code; say what would settle it\n"
              "Keep each note to one or two sentences with file:line evidence. Do not modify any files. Use only "
              "this repository: don't open other copies of the project elsewhere on disk or look for its later "
              "history." + (" " + a.extra_instructions if a.extra_instructions else "")
              + "\n\nFindings:\n" + findings)
    tree = Path(stem + "-tree")
    with Snapshot(repo, tree, Path(stem + ".snapshot.log"), skip_untracked=a.target != "uncommitted") as snap:
        if snap is None:
            print(f"codex.py: couldn't make the snapshot for Codex to read (see {stem}.snapshot.log)",
                  file=sys.stderr)
            return 4
        args = ["codex", "exec", "-C", str(tree.resolve()), "-s", "read-only", "-c", 'approval_policy="never"',
                "--output-schema", str(SCHEMA), "-o", str(out), prompt]
        # stdin is closed: with it open, `codex exec` waits to read more prompt from it.
        with open(stem + ".log", "w") as log:
            return run_child(args, tree, subprocess.DEVNULL, log)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("arm")
    s.add_argument("repo"); s.add_argument("target"); s.add_argument("out")
    s.add_argument("--extra-instructions")
    s = sub.add_parser("crosscheck")
    s.add_argument("repo"); s.add_argument("target"); s.add_argument("findings"); s.add_argument("out")
    s.add_argument("--extra-instructions")
    a = p.parse_args()
    stop_on_signals()
    sys.exit({"arm": cmd_arm, "crosscheck": cmd_crosscheck}[a.cmd](a))


if __name__ == "__main__":
    main()
