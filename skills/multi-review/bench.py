#!/usr/bin/env python3
"""The known-bug benchmark: list its cases, make a blind copy of one to review, export your scores, compare them.

Usage:
  bench.py list [--json]                         the cases (benchmark/cases.json beside this file)
  bench.py answer-key CASE [--out FILE]          a case's answer key, for scoring once the reviews are done
  bench.py prep CASE DEST                        fetch the case's repository into the cache, then make a blind copy
  bench.py prep --repo PATH --commit SHA DEST    the same for a commit in a repository of your own
  bench.py export --label NAME [--out FILE]      your scores on the benchmark cases, from your review log
  bench.py compare A.json B.json [...]           results side by side, case by case, with totals

A blind copy holds the history only up to the commit's parent (300 commits deep, counted along each path: with merges that is more than 300 commits), with the commit's changes staged
as uncommitted work, so no reviewer can find the later fix in git history. It refuses if the commit is visible.
`--cases FILE` (before the command) uses another cases file.

Repositories are fetched into cache_dir() (see mr_config.py), each only as deep as a case needs.
An export holds only scores, times, token counts and the reviewers' set-up (engine, model, CLI version): no
repository paths, no findings' text and no notes.
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mr_config  # noqa: E402

CASES = HERE / "benchmark" / "cases.json"
ARMS = mr_config.ARMS
CAUGHT = ("yes", "partial", "no", "failed")
DEPTH = 300  # how much history a blind copy keeps
ARM_FIELDS = ("engine", "model", "cli", "level", "model_reasoning_effort")
RESULTS_FORMAT = "multi-review-results/1"


def die(msg, code=1):
    print(f"bench.py: {msg}", file=sys.stderr)
    sys.exit(code)


def git(*args, cwd=None, check=True, input=None, quiet=False):
    p = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, input=input,
                       capture_output=True, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    if check and p.returncode != 0:
        die(f"git {' '.join(args)}: {p.stderr.decode(errors='replace').strip()}")
    return p


def load_cases(path):
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        die(f"can't read the cases file {path}: {e}")
    return {c["id"]: c for c in d.get("cases", [])}


def find_case(cases, cid):
    if cid not in cases:
        die(f"no case {cid!r}; `bench.py list` shows them")
    return cases[cid]


# ---------- list, answer-key ----------

def cmd_list(a, cases):
    if a.json:
        print(json.dumps(list(cases.values()), indent=2))
        return
    for c in cases.values():
        print(f"{c['id']:22} {c['language']:11} {c['written_by']:6} {c['severity']:7} {c['category']:15} {c['repo']}")


def answer_key_text(c):
    return (f"## {c['id']} (fixed by {c['fix'][:10]}) — {c['category']}, {c['severity']}\n"
            f"{c['answer_key']}\n")


def cmd_answer_key(a, cases):
    text = answer_key_text(find_case(cases, a.case))
    if a.out:
        Path(a.out).write_text(text)
    else:
        sys.stdout.write(text)


# ---------- prep ----------

def blind_copy(repo, sha, dest, origin):
    """A copy of repo at sha's parent (history DEPTH deep) with sha's changes staged. Returns (parent, full, files).

    The copy's git folder records where it came from (mr_config.ORIGIN_FILE), so the skip lists that cover the
    original repository cover the copy too."""
    dest = Path(dest)
    if dest.exists():
        die(f"{dest} already exists", 2)
    full = git("-C", str(repo), "rev-parse", "--verify", f"{sha}^{{commit}}").stdout.decode().strip()
    parent = git("-C", str(repo), "rev-parse", "--verify", f"{full}^").stdout.decode().strip()
    git("init", "-q", str(dest))
    gitdir = git("-C", str(dest), "rev-parse", "--absolute-git-dir").stdout.decode().strip()
    (Path(gitdir) / mr_config.ORIGIN_FILE).write_text(f"{origin}\n")
    # Fetch only the parent's history (a commit that no ref names needs allowAnySHA1InWant on our own upload-pack).
    git("-C", str(dest), "fetch", "-q", f"--depth={DEPTH}",
        "--upload-pack=git -c uploadpack.allowAnySHA1InWant=true upload-pack",
        "file://" + str(Path(repo).resolve()), parent)
    git("-C", str(dest), "checkout", "-q", "-B", "main", "FETCH_HEAD")
    # Plain diff whatever the user's git config says (prefixes, external diff tools, colour, textconv).
    patch = git("-C", str(repo), "diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv",
                "--src-prefix=a/", "--dst-prefix=b/", "--ignore-submodules=all", parent, full).stdout
    if patch.strip():
        git("-C", str(dest), "apply", "--index", "--whitespace=nowarn", "-", input=patch)
    if git("-C", str(dest), "cat-file", "-e", f"{full}^{{commit}}", check=False).returncode == 0:
        die(f"the copy can see {full}: refusing", 3)
    files = [n for n in git("-C", str(dest), "diff", "--cached", "--name-only").stdout.decode().splitlines() if n]
    return parent, full, files


def cache_for(url):
    m = re.search(r"([^/:]+)/([^/]+?)(?:\.git)?/?$", url)
    name = f"{m.group(1)}-{m.group(2)}" if m else re.sub(r"[^A-Za-z0-9._-]+", "-", url)
    return mr_config.cache_dir() / "repos" / name


def fetched(repo, sha):
    """True if repo holds sha and its parent (all a blind copy needs)."""
    for rev in (f"{sha}^{{commit}}", f"{sha}^^{{commit}}"):
        if git("-C", str(repo), "cat-file", "-e", rev, check=False).returncode != 0:
            return False
    return True


def fetch_case(c):
    """The cache's copy of the case's repository, holding the commit with DEPTH commits of history below it.

    The commits fetched at full depth are listed in <cache>/fetched.json: a shallow fetch of another case's commit can
    leave a commit present but with less history beneath it, so presence alone isn't enough."""
    repo = cache_for(c["repo"])
    if not (repo / "HEAD").exists():
        repo.mkdir(parents=True, exist_ok=True)
        git("init", "-q", "--bare", str(repo))
    marks = repo / "fetched.json"
    done = json.loads(marks.read_text()) if marks.exists() else []
    if c["commit"] not in done or not fetched(repo, c["commit"]):
        print(f"fetching {c['repo']} at {c['commit'][:10]} into {repo} ...", file=sys.stderr)
        git("-C", str(repo), "fetch", "-q", f"--depth={DEPTH + 1}", c["repo"], c["commit"])
        if not fetched(repo, c["commit"]):
            die(f"{c['repo']} didn't give {c['commit']} and its parent")
        marks.write_text(json.dumps(sorted(set(done) | {c["commit"]}), indent=1) + "\n")
    return repo


def cmd_prep(a, cases):
    if a.repo:
        if not a.commit or len(a.args) != 1:
            die("usage: bench.py prep --repo PATH --commit SHA DEST", 2)
        repo, sha, dest, label = Path(a.repo).expanduser(), a.commit, a.args[0], None
        origin = "\n".join(mr_config.repo_identities(Path(a.repo).expanduser()))
    else:
        if a.commit or len(a.args) != 2:
            die("usage: bench.py prep CASE DEST", 2)
        c = find_case(cases, a.args[0])
        repo, sha, dest, label = fetch_case(c), c["commit"], a.args[1], c["id"]
        origin = c["repo"]
    parent, full, files = blind_copy(repo, sha, dest, origin)
    print(f"parent={parent} commit={full} files={len(files)}" + (f" case={label}" if label else ""))


# ---------- export ----------

def tokens_of(arm):
    t = arm.get("tokens") or {}
    new = t["new_input"] + t["output"] if isinstance(t.get("new_input"), int) and isinstance(t.get("output"), int) \
        else None
    return new, t.get("processed")


def export(cases, label):
    latest = {}
    for p in sorted((mr_config.data_dir() / "reviews").glob("*/review.json")):
        try:
            r = json.loads(p.read_text())
        except ValueError:
            continue
        if r.get("mode") != "backfill" or r.get("case") not in cases or not r.get("backfill"):
            continue
        if r["case"] not in latest or r.get("created", "") >= latest[r["case"]].get("created", ""):
            latest[r["case"]] = r
    out = []
    for cid in sorted(latest):
        r = latest[cid]
        caught = (r.get("backfill") or {}).get("caught") or {}
        arms = {}
        for name in ARMS:
            arm = (r.get("arms") or {}).get(name) or {}
            if name not in caught and arm.get("status") not in ("ok", "failed"):
                continue  # not scored, and never ran (not configured, or skipped)
            new, processed = tokens_of(arm)
            row = {"caught": caught.get(name), "status": arm.get("status"), "secs": arm.get("secs"),
                   "new_tokens": new, "processed_tokens": processed}
            row.update({k: arm[k] for k in ARM_FIELDS if isinstance(arm.get(k), (str, int, float))})
            arms[name] = row
        out.append({"case": cid, "reviewed": (r.get("created") or "")[:10], "arms": arms})
    return {"format": RESULTS_FORMAT, "label": label, "exported": dt.date.today().isoformat(), "cases": out}


def cmd_export(a, cases):
    if not re.fullmatch(r"[A-Za-z0-9._-]+", a.label):
        die("--label: letters, digits, '.', '_' and '-' only (it becomes the file name)", 2)
    res = export(cases, a.label)
    text = json.dumps(res, indent=2) + "\n"
    if a.out:
        Path(a.out).write_text(text)
        print(f"{len(res['cases'])} cases written to {a.out}", file=sys.stderr)
    else:
        sys.stdout.write(text)


# ---------- compare ----------

def load_results(path):
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        die(f"can't read {path}: {e}")
    if d.get("format") != RESULTS_FORMAT:
        die(f"{path} isn't a {RESULTS_FORMAT} file")
    return d


def compare(results):
    """(header, rows, totals): rows are [case, cells...]; totals {label: {arm: Counter}}. Two files with one label
    are told apart as label, label#2, ..."""
    seen = Counter()
    for d in results:
        seen[d["label"]] += 1
        if seen[d["label"]] > 1:
            d["label"] = f"{d['label']}#{seen[d['label']]}"
    cols = []
    for d in results:
        arms = [arm for arm in ARMS if any(arm in c["arms"] for c in d["cases"])]
        cols += [(d, arm) for arm in arms]
    header = ["case"] + [f"{d['label']}:{arm}" for d, arm in cols]
    ids = sorted({c["case"] for d in results for c in d["cases"]})
    rows = []
    for cid in ids:
        row = [cid]
        for d, arm in cols:
            c = next((c for c in d["cases"] if c["case"] == cid), None)
            row.append(((c or {}).get("arms", {}).get(arm) or {}).get("caught") or "-")
        rows.append(row)
    totals = {}
    for d, arm in cols:
        totals.setdefault(d["label"], {})[arm] = Counter(
            (c["arms"].get(arm) or {}).get("caught") or "-" for c in d["cases"] if arm in c["arms"])
    return header, rows, totals


def cmd_compare(a, cases):
    if len(a.files) < 1:
        die("compare: give one or more results files", 2)
    header, rows, totals = compare([load_results(f) for f in a.files])
    widths = [max(len(str(r[i])) for r in [header] + rows) for i in range(len(header))]
    for r in [header] + rows:
        print("  ".join(str(x).ljust(w) for x, w in zip(r, widths)))
    print()
    for label, arms in totals.items():
        for arm, c in arms.items():
            names = {**{k: k for k in CAUGHT}, "-": "not scored"}
            print(f"{label}:{arm}  " + "  ".join(f"{names[k]} {c[k]}" for k in names if c[k])
                  + f"  (of {sum(c.values())})")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cases", default=str(CASES), help="the cases file (default: benchmark/cases.json here)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("answer-key"); s.add_argument("case"); s.add_argument("--out")
    s = sub.add_parser("prep"); s.add_argument("--repo"); s.add_argument("--commit"); s.add_argument("args", nargs="+")
    s = sub.add_parser("export"); s.add_argument("--label", required=True); s.add_argument("--out")
    s = sub.add_parser("compare"); s.add_argument("files", nargs="+")
    a = p.parse_args()
    try:
        cases = load_cases(a.cases)
        globals()["cmd_" + a.cmd.replace("-", "_")](a, cases)
    except mr_config.ConfigError as e:
        die(str(e))


if __name__ == "__main__":
    main()
