#!/usr/bin/env python3
"""tree.py and codex.py's snapshots, on a scratch repository and a fake `codex`. Run: python3 tests/test_tree.py, or pytest."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "skills" / "multi-review"

FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
where = args[args.index("-C") + 1] if "-C" in args else os.getcwd()
seen = {}
for d, dirs, files in os.walk(where):
    dirs[:] = [x for x in dirs if x != ".git"]
    for f in files:
        p = os.path.join(d, f)
        seen[os.path.relpath(p, where)] = "link" if os.path.islink(p) else open(p, "rb").read().decode(errors="replace")
base = subprocess.run(["git", "-C", where, "rev-parse", "--verify", "-q", "base"], capture_output=True, text=True)
with open(os.environ["FAKE_OUT"], "w") as fh:
    json.dump({"cwd": os.path.realpath(where), "args": args, "files": seen, "base": base.stdout.strip()}, fh)
if args[0] == "exec":
    with open(args[args.index("-o") + 1], "w") as fh:
        json.dump({"verdicts": []}, fh)
else:
    print("fake review")
sys.exit(int(os.environ.get("FAKE_RC", "0")))
'''


def run(*args, ok=True, **kw):
    p = subprocess.run(list(args), capture_output=True, text=True, **kw)
    if ok and p.returncode:
        raise SystemExit(f"{' '.join(map(str, args))} failed ({p.returncode}): {p.stdout}{p.stderr}")
    return p


def tree(*args, ok=True):
    return run(sys.executable, str(HERE / "tree.py"), *args, ok=ok)


def git(repo, *args):
    return run("git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args).stdout


def test_tree():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(os.path.realpath(tmp))
        repo = tmp / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        (repo / "a.txt").write_text("one\n")
        (repo / "b.txt").write_text("bee\n")
        (repo / "run.sh").write_text("echo hi\n")
        (repo / "link").symlink_to("a.txt")
        (repo / ".gitignore").write_text(".env\nAGENTS.md\nbuild/\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "one")
        git(repo, "branch", "base")
        (repo / "a.txt").write_text("two\n")
        git(repo, "commit", "-q", "-am", "two")
        head = git(repo, "rev-parse", "HEAD").strip()
        # A hook in the repository must not run while a snapshot is made.
        for name in ("post-checkout", "post-index-change"):
            hook = repo / ".git" / "hooks" / name
            hook.write_text(f"#!/bin/sh\necho {name} >> {tmp}/hook-ran\n")
            hook.chmod(0o755)

        # The live tree: an unstaged edit, a staged new file, a deletion, a mode change, an untracked binary in a
        # subfolder, and ignored files (one of them AGENTS.md, which a snapshot still carries).
        (repo / "a.txt").write_text("three\n")
        (repo / "new.txt").write_text("new\n")
        git(repo, "add", "new.txt")
        (repo / "b.txt").unlink()
        (repo / "run.sh").chmod(0o755)
        (repo / "u").mkdir()
        (repo / "u" / "x.bin").write_bytes(b"\x00\x01\xff")
        (repo / ".env").write_text("SECRET=1\n")
        (repo / "AGENTS.md").write_text("conventions\n")
        (repo / "build").mkdir()
        (repo / "build" / "out.o").write_text("obj\n")

        s = json.loads(tree("state", "--repo", str(repo)).stdout)
        assert s["head"] == head
        assert set(s["changes"]) == {"a.txt", "new.txt", "b.txt", "run.sh", "u/x.bin"}, s["changes"]
        assert s["changes"]["b.txt"] == "deleted" and s["changes"]["run.sh"].endswith(":x")
        assert set(s["untracked"]) == {"u/x.bin"}, s["untracked"]

        # compare: unchanged; then the stash-and-restore that Claude's built-in review can do
        before = tmp / "before.json"
        tree("state", "--repo", str(repo), "--out", str(before))
        assert tree("state", "--repo", str(repo), "--compare", str(before)).stdout.strip() == "unchanged"
        git(repo, "add", "a.txt")
        staged = tmp / "staged.json"
        tree("state", "--repo", str(repo), "--out", str(staged))
        p = tree("state", "--repo", str(repo), "--compare", str(before), ok=False)
        assert p.returncode == 1 and "staged" in p.stdout, p.stdout
        git(repo, "stash", "push", "-q", "-u", "-m", "t")
        p = tree("state", "--repo", str(repo), "--compare", str(staged), ok=False)
        assert p.returncode == 1 and "no longer differ" in p.stdout and "stash list" in p.stdout, p.stdout
        git(repo, "stash", "pop", "-q")          # without --index: a.txt comes back unstaged
        p = tree("state", "--repo", str(repo), "--compare", str(staged), ok=False)
        assert p.returncode == 1 and "staged" in p.stdout, p.stdout
        assert tree("state", "--repo", str(repo), "--compare", str(before), "--only", "head,changes,stash").returncode == 0
        p = tree("compare", str(before), str(staged), "--only", "head,changes")
        assert p.stdout.strip() == "unchanged"

        # snapshot: HEAD plus the uncommitted and untracked files and the staging, ignored ones left out, no hook run
        (tmp / "hook-ran").unlink(missing_ok=True)   # the test's own git commands above run the hooks
        pre = tmp / "pre.json"
        tree("state", "--repo", str(repo), "--out", str(pre))
        snap = tmp / "review" / "codex-tree"
        rec = tmp / "snap.json"
        tree("snapshot", "--repo", str(repo), "--dest", str(snap), "--state", str(rec))
        assert not (tmp / "hook-ran").exists(), "a repository hook ran: " + (tmp / "hook-ran").read_text()
        assert git(snap, "rev-parse", "HEAD").strip() == head
        assert (snap / "a.txt").read_text() == "three\n" and (snap / "new.txt").read_text() == "new\n"
        assert not (snap / "b.txt").exists() and os.access(snap / "run.sh", os.X_OK)
        assert (snap / "u" / "x.bin").read_bytes() == b"\x00\x01\xff" and os.readlink(snap / "link") == "a.txt"
        assert not (snap / ".env").exists() and not (snap / "build").exists()
        assert (snap / "AGENTS.md").read_text() == "conventions\n"
        assert git(snap, "rev-parse", "--verify", "-q", "base").strip(), "the snapshot sees the repository's branches"
        assert json.loads(rec.read_text())["snapshot"] == str(snap)
        assert git(snap, "status", "--porcelain") == git(repo, "status", "--porcelain"), "staged and unstaged as in the checkout"
        assert git(snap, "diff", "--cached") == git(repo, "diff", "--cached")
        assert tree("snapshot", "--repo", str(repo), "--dest", str(snap), ok=False).returncode != 0, "refuses an existing folder"
        tree("drop", "--repo", str(repo), "--dest", str(snap))
        assert not snap.exists() and str(snap) not in git(repo, "worktree", "list")
        assert tree("state", "--repo", str(repo), "--compare", str(pre)).returncode == 0, \
            "making and dropping a snapshot leaves the checkout exactly as it was"

        # codex.py arm and crosscheck with a fake codex: it runs in the snapshot, which is gone afterwards
        bin_ = tmp / "bin"
        bin_.mkdir()
        (bin_ / "codex").write_text(FAKE_CODEX)
        (bin_ / "codex").chmod(0o755)
        seen = tmp / "seen.json"
        env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", FAKE_OUT=str(seen))
        for target, flag in (("uncommitted", ["--uncommitted"]), ("base:base", ["--base", "base"])):
            out = tmp / "reviews" / target.replace(":", "-")
            run(sys.executable, str(HERE / "codex.py"), "arm", str(repo), target, str(out), env=env)
            got = json.loads(seen.read_text())
            assert got["cwd"] == str(out / "codex-tree"), got["cwd"]
            assert got["args"][:2 + len(flag)] == ["review", "--strict-config", *flag], got["args"]
            assert "sandbox_mode=\"read-only\"" in got["args"] and "approval_policy=\"never\"" in got["args"]
            assert got["files"]["a.txt"] == "three\n" and ".env" not in got["files"]
            # untracked files are in an uncommitted review's snapshot, and left out of a commit-range review's
            assert ("u/x.bin" in got["files"]) == (target == "uncommitted"), (target, sorted(got["files"]))
            assert got["base"], "base:<branch> resolves in the snapshot"
            assert (out / "codex.md").read_text().strip() == "fake review" and (out / "codex.exit").read_text().strip() == "0"
            assert (out / "codex.cwd").read_text().strip() == str(out / "codex-tree")
            assert json.loads((out / "codex.tree.json").read_text())["head"] == head
            assert not (out / "codex-tree").exists(), "the snapshot is removed after the run"
        out = tmp / "reviews" / "failing"
        p = run(sys.executable, str(HERE / "codex.py"), "arm", str(repo), "uncommitted", str(out), env=dict(env, FAKE_RC="3"), ok=False)
        assert p.returncode == 3 and (out / "codex.exit").read_text().strip() == "3"
        assert not (out / "codex-tree").exists(), "the snapshot is removed when Codex fails too"
        findings = tmp / "to-codex.json"
        findings.write_text(json.dumps([{"id": "F1", "file": "a.txt", "line": 1, "title": "t", "detail": "d"}]))
        xc = tmp / "reviews" / "crosscheck-codex.json"
        run(sys.executable, str(HERE / "codex.py"), "crosscheck", str(repo), "uncommitted", str(findings), str(xc), env=env)
        got = json.loads(seen.read_text())
        assert got["args"][0] == "exec" and got["cwd"] == str(tmp / "reviews" / "crosscheck-codex-tree"), got["cwd"]
        assert got["files"]["a.txt"] == "three\n" and json.loads(xc.read_text()) == {"verdicts": []}
        assert not (tmp / "reviews" / "crosscheck-codex-tree").exists()
        assert "codex-tree" not in git(repo, "worktree", "list")
        assert tree("state", "--repo", str(repo), "--compare", str(before), "--only", "head,changes,stash").returncode == 0

        # A tracked folder replaced by a symlink to a folder outside the checkout: the files under it count as deleted,
        # and making the snapshot neither deletes nor writes anything through the link.
        r2 = tmp / "repo2"
        r2.mkdir()
        git(r2, "init", "-q", "-b", "main")
        (r2 / "lib").mkdir()
        (r2 / "lib" / "a").write_text("tracked\n")
        git(r2, "add", "-A")
        git(r2, "commit", "-q", "-m", "one")
        outside = tmp / "outside"
        outside.mkdir()
        (outside / "a").write_text("not the repo's\n")
        import shutil
        shutil.rmtree(r2 / "lib")
        (r2 / "lib").symlink_to(outside)
        s2 = json.loads(tree("state", "--repo", str(r2)).stdout)
        assert s2["changes"]["lib/a"] == "deleted" and s2["changes"]["lib"].startswith("link:"), s2["changes"]
        snap2 = tmp / "review2" / "codex-tree"
        tree("snapshot", "--repo", str(r2), "--dest", str(snap2))
        assert (outside / "a").read_text() == "not the repo's\n", "a file outside the checkout was touched"
        assert os.path.islink(snap2 / "lib") and os.readlink(snap2 / "lib") == str(outside)
        tree("drop", "--repo", str(r2), "--dest", str(snap2))
        assert (outside / "a").exists() and not snap2.exists()

        # A staged edit whose working copy went back to HEAD's (status MM) snapshots fine, staging included; and a
        # change to what's staged with the working file left alone is noticed.
        r3 = tmp / "repo3"
        r3.mkdir()
        git(r3, "init", "-q", "-b", "main")
        (r3 / "f").write_text("one\n")
        (r3 / "g").write_text("1\n")
        git(r3, "add", "-A")
        git(r3, "commit", "-q", "-m", "one")
        (r3 / "f").write_text("two\n")
        git(r3, "add", "f")
        (r3 / "f").write_text("one\n")
        (r3 / "g").write_text("2\n")
        git(r3, "add", "g")
        (r3 / "g").write_text("3\n")
        assert git(r3, "status", "--porcelain").splitlines() == ["MM f", "MM g"]
        g_before = tmp / "g.json"
        tree("state", "--repo", str(r3), "--out", str(g_before))
        snap3 = tmp / "review3" / "codex-tree"
        tree("snapshot", "--repo", str(r3), "--dest", str(snap3))
        assert git(snap3, "diff", "--cached") == git(r3, "diff", "--cached") and (snap3 / "f").read_text() == "one\n"
        tree("drop", "--repo", str(r3), "--dest", str(snap3))
        (r3 / "g").write_text("4\n")
        git(r3, "add", "g")
        (r3 / "g").write_text("3\n")
        assert git(r3, "status", "--porcelain").splitlines() == ["MM f", "MM g"]
        p = tree("state", "--repo", str(r3), "--compare", str(g_before), ok=False)
        assert p.returncode == 1 and "staged" in p.stdout, p.stdout


if __name__ == "__main__":
    test_tree()
    print("test_tree: ok")
