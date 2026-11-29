#!/usr/bin/env python3
"""A checkout's working-tree state, and throwaway snapshots of it for a reviewer to read.

  tree.py state --repo PATH [--out FILE]             the tree's fingerprint as JSON (printed, or saved to FILE)
  tree.py state --repo PATH --compare FILE [--only KEYS]
                                                     the tree now against a saved fingerprint: prints "unchanged"
                                                     (exit 0) or "changed: <what>" (exit 1)
  tree.py compare OLD NEW [--only KEYS]              two saved fingerprints, the same way
  tree.py snapshot --repo PATH --dest DIR [--state FILE]
                                                     a linked worktree at HEAD with the checkout's uncommitted and
                                                     untracked files and its staging copied in, checked against
                                                     the checkout;
                                                     FILE gets the checkout's fingerprint at that moment
  tree.py drop --repo PATH --dest DIR                remove a snapshot (git worktree remove, then prune)

The fingerprint: head (HEAD's commit), status (a hash of `git status --porcelain -z`), index (a hash of `git ls-files
-s`: what's staged, by content), diff (a hash of `git diff HEAD --binary`), changes (every path that differs from HEAD, staged or not, plus untracked ones, each
with a hash of what's on disk: "deleted", "dir" for a submodule or nested repository, "link:<hash>" for a symlink,
":x" added when executable), untracked (the untracked part of changes) and stash (the stash list). KEYS is a
comma-separated subset of head,status,index,diff,changes,stash.

Why: Claude Code's built-in code review can stash and restore the tree while it runs, so a reviewer reading the live
checkout at the same time may see a clean tree. Codex reviews a snapshot (codex.py arm, codex.py crosscheck), and
the skill compares the live tree before and after Claude's run.

A snapshot holds what git tracks or would track: ignored files (build output, dependencies, .env) are left out,
except CLAUDE.md and AGENTS.md at the root. The repository's own hooks don't run while it's made, and Git LFS files
stay as pointers (no download). Submodules aren't checked out.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

KEYS = ("head", "status", "index", "diff", "changes", "stash")
ROOT_NOTES = ("CLAUDE.md", "AGENTS.md")


def die(msg, code=2):
    print(f"tree.py: {msg}", file=sys.stderr)
    sys.exit(code)


# Every git command here runs with the repository's hooks off (post-checkout, post-index-change, …): making or
# reading a snapshot must never run the repository's own code.
NO_HOOKS = ("-c", "core.hooksPath=/dev/null")


def git(repo, *args, check=True, env=None):
    # --no-optional-locks: reading the state must not take the index lock from a git command running alongside.
    p = subprocess.run(["git", "--no-optional-locks", *NO_HOOKS, "-C", repo, *args], capture_output=True,
                       env={**os.environ, **(env or {})})
    if check and p.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout


def sha(data):
    return hashlib.sha256(data).hexdigest()


def beneath_link(root, rel):
    """Is any folder on the way from root to rel a symlink? (git doesn't follow them, so neither do we.)"""
    at = root
    for part in rel.split("/")[:-1]:
        at = os.path.join(at, part)
        if os.path.islink(at):
            return True
    return False


def on_disk(root, rel):
    """What a path holds right now, as one string."""
    path = os.path.join(root, rel)
    if beneath_link(root, rel):
        return "deleted"
    if os.path.islink(path):
        return "link:" + sha(os.fsencode(os.readlink(path)))
    if os.path.isdir(path):
        return "dir"
    if not os.path.exists(path):
        return "deleted"
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest() + (":x" if os.stat(path).st_mode & 0o111 else "")


def held(repo, code, rel):
    """What a listed path holds, as on_disk says, except that a tracked file or link a plain folder replaced counts as
    deleted: git lists the folder's files on their own."""
    h = on_disk(repo, rel)
    return "deleted" if h == "dir" and "D" in code else h


def entries(repo):
    """(code, path) for every path `git status` lists, renames split into a delete and an add."""
    raw = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    out = []
    for e in raw.split(b"\0"):
        if len(e) > 3:
            out.append((e[:2].decode(), os.fsdecode(e[3:])))
    return raw, out


def toplevel(repo):
    return git(repo, "rev-parse", "--show-toplevel").decode().strip()


def state(repo):
    repo = toplevel(os.path.abspath(repo))
    head = git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).decode().strip() or None
    raw, listed = entries(repo)
    diff = git(repo, "diff", "HEAD", "--binary", "--no-color", "--no-ext-diff", "--no-textconv") if head else b""
    changes = {p: held(repo, code, p) for code, p in listed}
    stash = git(repo, "stash", "list", "--format=%H %gs", check=False).decode().splitlines()
    index = git(repo, "ls-files", "-s", "-z")
    return {"repo": repo, "head": head, "status": sha(raw), "index": sha(index), "diff": sha(diff), "changes": changes,
            "untracked": {p: changes[p] for code, p in listed if code == "??"}, "stash": stash}


def differences(old, new, keys):
    said = []
    if "head" in keys and old.get("head") != new.get("head"):
        said.append(f"HEAD moved from {(old.get('head') or 'none')[:10]} to {(new.get('head') or 'none')[:10]}")
    if "changes" in keys and old.get("changes") != new.get("changes"):
        a, b = old.get("changes") or {}, new.get("changes") or {}
        gone = sorted(set(a) - set(b))
        added = sorted(set(b) - set(a))
        edited = sorted(p for p in set(a) & set(b) if a[p] != b[p])
        for words, paths in (("no longer differ from HEAD", gone), ("now differ from HEAD", added),
                             ("changed on disk", edited)):
            if paths:
                more = f" and {len(paths) - 5} more" if len(paths) > 5 else ""
                said.append(f"{len(paths)} file(s) {words}: {', '.join(paths[:5])}{more}")
    elif "diff" in keys and old.get("diff") != new.get("diff"):
        said.append("the uncommitted diff changed")
    restaged = "index" in keys and "index" in old and "index" in new and old["index"] != new["index"]
    if restaged or ("status" in keys and old.get("status") != new.get("status") and not said):
        said.append("what's staged changed" + ("" if said else " (the files themselves are the same)"))
    if "stash" in keys and old.get("stash") != new.get("stash"):
        o, n = old.get("stash") or [], new.get("stash") or []
        said.append(f"the stash list changed ({len(o)} entries before, {len(n)} now)")
    return said


def report(old, new, only):
    keys = [k.strip() for k in only.split(",")] if only else list(KEYS)
    bad = [k for k in keys if k not in KEYS]
    if bad:
        die(f"unknown key(s) {bad}; use {','.join(KEYS)}")
    said = differences(old, new, keys)
    if said:
        print("changed: " + "; ".join(said))
        sys.exit(1)
    print("unchanged")


def load(path):
    with open(path) as fh:
        return json.load(fh)


def cmd_state(a):
    now = state(a.repo)
    if a.compare:
        report(load(a.compare), now, a.only)
    elif a.out:
        with open(a.out, "w") as fh:
            json.dump(now, fh, indent=1, sort_keys=True)
        print(f"saved {a.out}")
    else:
        print(json.dumps(now, indent=1, sort_keys=True))


def cmd_compare(a):
    report(load(a.old), load(a.new), a.only)


def remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def drop(repo, dest):
    if os.path.lexists(dest):
        p = subprocess.run(["git", *NO_HOOKS, "-C", repo, "worktree", "remove", "--force", "--force", dest],
                           capture_output=True, text=True)
        if p.returncode:
            print(f"tree.py: couldn't remove {dest}: {p.stderr.strip()}", file=sys.stderr)
    subprocess.run(["git", *NO_HOOKS, "-C", repo, "worktree", "prune"], capture_output=True)
    return not os.path.lexists(dest)


def snapshot(repo, dest, state_file=None, skip_untracked=False):
    repo = toplevel(os.path.abspath(repo))
    dest = os.path.abspath(dest)
    if os.path.lexists(dest):
        die(f"{dest} already exists (a leftover snapshot? tree.py drop --repo {repo} --dest {dest} removes one)")
    live = state(repo)
    if not live["head"]:
        die("the repository has no commit yet, so there's nothing to snapshot from")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        # No hooks (see NO_HOOKS), and LFS files stay pointers instead of downloading.
        git(repo, "worktree", "add", "--detach", "--quiet", dest, live["head"],
            env={"GIT_LFS_SKIP_SMUDGE": "1"})
        skipped = []
        # Deletions first, so a folder the checkout replaced with a symlink is emptied while it's still a folder;
        # nothing is ever written or removed through a symlinked folder (it could point outside the snapshot).
        left_out = set(live["untracked"]) if skip_untracked else set()
        order = sorted(((p, h) for p, h in live["changes"].items() if p not in left_out),
                       key=lambda kv: kv[1] != "deleted")
        for path, held in order:
            src, dst = os.path.join(repo, path), os.path.join(dest, path)
            if held == "dir":
                skipped.append(path)
                continue
            if beneath_link(dest, path):
                raise RuntimeError(f"{path} lies beneath a symlinked folder in the snapshot")
            remove(dst)
            if held == "deleted":
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.islink(src):
                os.symlink(os.readlink(src), dst)
            else:
                shutil.copy2(src, dst)
        for name in ROOT_NOTES:
            src, dst = os.path.join(repo, name), os.path.join(dest, name)
            if os.path.isfile(src) and not os.path.lexists(dst):
                shutil.copy2(src, dst)
        # The checkout's staging as well: its index entries (mode, object, stage) replace the snapshot's, so staged
        # and unstaged work are the same as in the checkout. The objects are already in the shared object store.
        listing = git(repo, "ls-files", "-s", "-z")
        git(dest, "read-tree", "--empty")
        p = subprocess.run(["git", *NO_HOOKS, "-C", dest, "update-index", "-z", "--index-info"], input=listing,
                           capture_output=True)
        if p.returncode:
            raise RuntimeError("couldn't copy the staging: " + p.stderr.decode(errors="replace").strip())
        git(dest, "update-index", "-q", "--refresh", check=False)
        copy = state(dest)
        files = lambda s: {"head": s["head"], "index": s["index"],
                           "changes": {p: h for p, h in s["changes"].items()
                                       if h != "dir" and not (skip_untracked and p in s["untracked"])}}
        said = differences(files(live), files(copy), ("head", "index", "changes"))
        if said:
            raise RuntimeError("the snapshot doesn't match the checkout (it may have changed while it was copied): "
                               + "; ".join(said))
    except Exception as e:
        drop(repo, dest)
        die(str(e), 1)
    live["snapshot"] = dest
    live["snapshot_skipped"] = skipped
    live["snapshot_untracked_left_out"] = len(left_out)
    if state_file:
        with open(state_file, "w") as fh:
            json.dump(live, fh, indent=1, sort_keys=True)
    note = f" (left out {len(skipped)} submodule or nested repository folder(s))" if skipped else ""
    if left_out:
        note += f" (left out {len(left_out)} untracked file(s))"
    print(f"snapshot {dest} at {live['head'][:10]} with {len(order) - len(skipped)} changed path(s){note}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("state"); s.add_argument("--repo", required=True); s.add_argument("--out")
    s.add_argument("--compare"); s.add_argument("--only")
    s = sub.add_parser("compare"); s.add_argument("old"); s.add_argument("new"); s.add_argument("--only")
    s = sub.add_parser("snapshot"); s.add_argument("--repo", required=True); s.add_argument("--dest", required=True)
    s.add_argument("--state")
    s.add_argument("--skip-untracked", action="store_true",
                   help="leave untracked files out (for reviews of commits, which don't include them)")
    s = sub.add_parser("drop"); s.add_argument("--repo", required=True); s.add_argument("--dest", required=True)
    a = p.parse_args()
    try:
        if a.cmd == "state":
            cmd_state(a)
        elif a.cmd == "compare":
            cmd_compare(a)
        elif a.cmd == "snapshot":
            snapshot(a.repo, a.dest, a.state, a.skip_untracked)
        else:
            sys.exit(0 if drop(toplevel(os.path.abspath(a.repo)), os.path.abspath(a.dest)) else 1)
    except RuntimeError as e:
        die(str(e))


if __name__ == "__main__":
    main()
