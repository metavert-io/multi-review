#!/usr/bin/env python3
"""The skip lists hold wherever a repository's code could go: linked worktrees, blind copies, empty entries, and
codex.py refusing on its own. Also codex.py's early exits and snapshot ownership, tree.py's snapshot of a file
replaced by a folder and of committed targets, and bench.py's export and compare fixes.

Run: python3 tests/test_exclusions.py, or pytest. No network; a fake `codex`."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "skills" / "multi-review"

FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys
open(os.environ["FAKE_OUT"], "w").write(json.dumps({"cwd": os.getcwd(), "args": sys.argv[1:],
                                                    "files": sorted(os.listdir("."))}))
print("fake review")
'''


def env_for(tmp, settings):
    cfg = tmp / "config.json"
    cfg.write_text(json.dumps(settings))
    gitconfig = tmp / "gitconfig"
    gitconfig.write_text("[init]\n\tdefaultBranch = main\n[user]\n\tname = t\n\temail = t@example.com\n")
    bin_ = tmp / "bin"
    bin_.mkdir(exist_ok=True)
    (bin_ / "codex").write_text(FAKE_CODEX)
    (bin_ / "codex").chmod(0o755)
    return {**os.environ, "MULTI_REVIEW_CONFIG": str(cfg), "MULTI_REVIEW_DIR": str(tmp / "log"),
            "XDG_CACHE_HOME": str(tmp / "cache"), "GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1",
            "PATH": f"{bin_}:{os.environ['PATH']}", "FAKE_OUT": str(tmp / "seen.json")}


def run(env, *args, ok=True):
    p = subprocess.run([sys.executable, *map(str, args)], env=env, capture_output=True, text=True)
    if ok and p.returncode:
        raise AssertionError(f"{args} failed ({p.returncode}): {p.stdout}{p.stderr}")
    return p


def git(env, repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def make_repo(env, path):
    path.mkdir(parents=True)
    git(env, path, "init", "-q")
    (path / "a.txt").write_text("one\n")
    git(env, path, "add", "-A")
    git(env, path, "commit", "-qm", "first")
    (path / "a.txt").write_text("one\ntwo\n")
    git(env, path, "commit", "-qam", "second")
    return path


def plan(env, repo):
    return json.loads(run(env, HERE / "log.py", "plan", "--repo", repo, "--json", ok=False).stdout)


def test_skip_lists_follow_worktrees_and_copies():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        client = tmp / "client-work"
        env = env_for(tmp, {"reviewers": ["claude", "codex"], "codex_skip": [str(client) + "/*"]})
        repo = make_repo(env, client / "app")
        assert plan(env, repo)["codex"]["do"] == "skip"
        # a PR checked out in a linked worktree elsewhere
        wt = tmp / "scratch" / "pr-42"
        git(env, repo, "worktree", "add", "-q", "--detach", str(wt), "HEAD")
        got = plan(env, wt)["codex"]
        assert got["do"] == "skip" and "codex_skip" in got["why"], got
        # a blind copy for a backfill case, made from the skip-listed repository
        head = git(env, repo, "rev-parse", "HEAD")
        copy = tmp / "scratch" / "app-copy"
        run(env, HERE / "bench.py", "prep", "--repo", repo, "--commit", head, copy)
        got = plan(env, copy)["codex"]
        assert got["do"] == "skip", got
        # an unrelated repository still runs
        other = make_repo(env, tmp / "mine" / "tool")
        assert plan(env, other)["codex"]["do"] == "run"
        # codex.py refuses on its own, and writes what the log step reads
        out = tmp / "review"
        p = run(env, HERE / "codex.py", "arm", wt, "uncommitted", out, ok=False)
        assert p.returncode == 5 and "codex_skip" in p.stderr, (p.returncode, p.stderr)
        assert (out / "codex.exit").read_text().strip() == "5" and (out / "codex.secs").read_text().strip() == "0"
        assert not (tmp / "seen.json").exists(), "codex never ran"
        findings = tmp / "f.json"
        findings.write_text("[]")
        p = run(env, HERE / "codex.py", "crosscheck", copy, "uncommitted", findings, tmp / "xc.json", ok=False)
        assert p.returncode == 5, p.stderr
        # Gemini without its own list follows codex_skip, and says so
        Path(env["MULTI_REVIEW_CONFIG"]).write_text(json.dumps({"reviewers": ["claude", "gemini"],
                                                                "codex_skip": [str(client) + "/*"]}))
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import mr_config; "
                "print(mr_config.excluded('gemini', sys.argv[2]))")
        why = subprocess.run([sys.executable, "-c", code, str(HERE), str(wt)], env=env, capture_output=True,
                             text=True, check=True).stdout
        assert "codex_skip, which applies to Gemini too" in why, why


def test_an_empty_skip_entry_is_refused():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = env_for(tmp, {"codex_skip": ["", str(tmp) + "/*"]})
        repo = make_repo(env, tmp / "app")
        p = run(env, HERE / "log.py", "plan", "--repo", repo, ok=False)
        assert p.returncode == 1 and "empty entry" in p.stderr, (p.stdout, p.stderr)
        p = run(env, HERE / "codex.py", "arm", repo, "uncommitted", tmp / "out", ok=False)
        assert p.returncode == 5 and "settings" in p.stderr, p.stderr
        Path(env["MULTI_REVIEW_CONFIG"]).write_text(json.dumps({"codex_skip": ["/"]}))
        assert plan(env, repo)["codex"]["do"] == "skip", '"/" keeps every repository from Codex'


def test_codex_early_exits_and_snapshot_ownership():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = env_for(tmp, {})
        repo = make_repo(env, tmp / "app")
        # no codex: exit 127 with the files the log step reads
        bare = {**env, "PATH": "/usr/bin:/bin"}
        out = tmp / "r1"
        p = run(bare, HERE / "codex.py", "arm", repo, "uncommitted", out, ok=False)
        assert p.returncode == 127 and (out / "codex.secs").read_text().strip() == "0"
        # another run's snapshot folder is never removed
        out = tmp / "r2"
        live = out / "codex-tree"
        live.mkdir(parents=True)
        (live / "keep.txt").write_text("another run's\n")
        p = run(env, HERE / "codex.py", "arm", repo, "uncommitted", out, ok=False)
        assert p.returncode == 4 and (live / "keep.txt").exists(), "the existing folder is left alone"
        assert (out / "codex.secs").read_text().strip() == "0"


def test_snapshots_of_committed_targets_and_of_a_file_replaced_by_a_folder():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = env_for(tmp, {})
        repo = make_repo(env, tmp / "app")
        (repo / "secret.env").write_text("TOKEN=x\n")  # untracked, not ignored
        # a commit review leaves untracked files out of Codex's snapshot
        run(env, HERE / "codex.py", "arm", repo, "commit:HEAD", tmp / "r1")
        seen = json.loads((tmp / "seen.json").read_text())
        assert "secret.env" not in seen["files"] and "a.txt" in seen["files"], seen["files"]
        # an uncommitted review includes them (the pre-flight asks about them first)
        run(env, HERE / "codex.py", "arm", repo, "uncommitted", tmp / "r2")
        assert "secret.env" in json.loads((tmp / "seen.json").read_text())["files"]
        # a tracked file replaced by a folder of the same name
        (repo / "a.txt").unlink()
        (repo / "a.txt").mkdir()
        (repo / "a.txt" / "inner.txt").write_text("now a folder\n")
        dest = tmp / "snap"
        run(env, HERE / "tree.py", "snapshot", "--repo", repo, "--dest", dest)
        assert (dest / "a.txt" / "inner.txt").read_text() == "now a folder\n"
        run(env, HERE / "tree.py", "drop", "--repo", repo, "--dest", dest)
        assert not dest.exists()


def test_bench_export_and_compare_fixes():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = env_for(tmp, {})
        cases = json.loads((HERE / "benchmark" / "cases.json").read_text())["cases"]
        cid = cases[0]["id"]
        rdir = tmp / "log" / "reviews" / "r1"
        rdir.mkdir(parents=True)
        (rdir / "review.json").write_text(json.dumps({
            "id": "r1", "mode": "backfill", "case": cid, "created": "2026-11-29T10:00:00", "repo": "/somewhere",
            "arms": {"claude": {"status": "ok", "secs": 10}, "codex": {"status": "ok", "secs": 5},
                     "gemini": {"status": "skipped", "note": "the repository is on gemini_skip"}},
            "backfill": {"caught": {"claude": "yes", "codex": "no"}}, "findings": []}))
        res = json.loads(run(env, HERE / "bench.py", "export", "--label", "a").stdout)
        assert set(res["cases"][0]["arms"]) == {"claude", "codex"}, "a skipped, unscored reviewer isn't exported"
        a = tmp / "a.json"
        a.write_text(json.dumps(res))
        out = run(env, HERE / "bench.py", "compare", a, a).stdout
        assert "a:claude" in out and "a#2:claude" in out, out
        res["cases"][0]["arms"]["codex"]["caught"] = None
        a.write_text(json.dumps(res))
        out = run(env, HERE / "bench.py", "compare", a).stdout
        assert "not scored 1  (of 1)" in out, out


def load_gemini(env):
    import importlib.util
    os.environ.update({k: env[k] for k in ("MULTI_REVIEW_CONFIG", "MULTI_REVIEW_DIR")})
    spec = importlib.util.spec_from_file_location("gemini_under_test", HERE / "gemini.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_recheck_fixes():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        client = tmp / "client-work"
        env = env_for(tmp, {"reviewers": ["claude", "codex", "gemini"], "codex_skip": [str(client) + "/*"],
                            "gemini_skip": [str(client) + "/*"]})
        repo = make_repo(env, client / "app")
        # a blind copy made from a worktree of a skip-listed repository leads back to it
        wt = tmp / "scratch" / "wt"
        git(env, repo, "worktree", "add", "-q", "--detach", str(wt), "HEAD")
        copy = tmp / "scratch" / "copy-of-wt"
        run(env, HERE / "bench.py", "prep", "--repo", wt, "--commit", "HEAD", copy)
        assert plan(env, copy)["codex"]["do"] == "skip"
        # a review of the copy, logged, then the copy and the worktree removed: share still leaves it out
        rid = run(env, HERE / "log.py", "new", "--repo", copy, "--target", "uncommitted", "--mode", "backfill",
                  "--case", "x:1").stdout.split()[0]
        other = make_repo(env, tmp / "mine" / "tool")
        run(env, HERE / "log.py", "new", "--repo", other, "--target", "uncommitted", "--mode", "live")
        subprocess.run(["rm", "-rf", str(copy)], check=True)
        git(env, repo, "worktree", "remove", "--force", str(wt))
        out = tmp / "shared"
        said = run(env, HERE / "log.py", "share", "--for", "codex", "--out", out).stdout
        names = [p.name for p in (out / "reviews").iterdir()]
        assert rid not in names and len(names) == 1, (said, names)
        # a review whose repository is gone and that recorded no identities stays out too
        old = tmp / "log" / "reviews" / "old-review"
        old.mkdir()
        (old / "review.json").write_text(json.dumps({"id": "old-review", "mode": "live", "repo": str(tmp / "gone"),
                                                     "arms": {}, "findings": []}))
        out2 = tmp / "shared2"
        run(env, HERE / "log.py", "share", "--for", "codex", "--out", out2)
        assert "old-review" not in [p.name for p in (out2 / "reviews").iterdir()]
        # re-scoring another reviewer leaves the owner's later decision on a ref alone
        mf = tmp / "m.json"
        mf.write_text(json.dumps([{"title": "t", "found_by": "codex", "severity": "high", "category": "security"}]))
        r2 = run(env, HERE / "log.py", "new", "--repo", other, "--target", "uncommitted", "--mode", "backfill",
                 "--case", "y:1").stdout.split()[0]
        run(env, HERE / "log.py", "findings", "--review", r2, "--file", mf)
        key = tmp / "k.md"
        key.write_text("the bug")
        run(env, HERE / "log.py", "score", "--review", r2, "--answer-key", key, "--codex", "yes", "--codex-ref", "F1")
        run(env, HERE / "log.py", "outcome", "--review", r2, "--finding", "F1", "--outcome", "not-a-bug")
        run(env, HERE / "log.py", "score", "--review", r2, "--gemini", "no")
        f1 = json.loads((tmp / "log" / "reviews" / r2 / "review.json").read_text())["findings"][0]
        assert f1["outcome"] == "not-a-bug", f1
        # Gemini's copy: a new untracked symlink is in the patch, not in the copy; a commit review ignores the
        # working files (an unreadable one doesn't stop it)
        g = load_gemini(env)
        (other / "link").symlink_to("/etc/hosts")
        ws, _, _, _, notes = g.make_copy(str(other), "uncommitted")
        try:
            patch = (ws / g.REVIEW_DIR / "change.patch").read_text()
            assert "new file mode 120000" in patch and "+/etc/hosts" in patch, patch
            assert not (ws / "link").exists() and not (ws / "link").is_symlink()
        finally:
            subprocess.run(["rm", "-rf", str(ws)])
        (other / "link").unlink()
        locked = other / "locked.bin"
        locked.write_text("x")
        locked.chmod(0)
        try:
            ws, *_ = g.make_copy(str(other), "commit:HEAD")
            subprocess.run(["rm", "-rf", str(ws)])
        finally:
            locked.chmod(0o644)


if __name__ == "__main__":
    test_skip_lists_follow_worktrees_and_copies()
    test_an_empty_skip_entry_is_refused()
    test_codex_early_exits_and_snapshot_ownership()
    test_snapshots_of_committed_targets_and_of_a_file_replaced_by_a_folder()
    test_bench_export_and_compare_fixes()
    test_recheck_fixes()
    print("test_exclusions: ok")
