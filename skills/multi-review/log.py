#!/usr/bin/env python3
"""Review log: one folder per review (review.json + raw reviewer output), report computed from them.

Two or three blind reviewers ("arms"): claude, codex, gemini, as "reviewers" in the settings chooses (mr_config.py).
Every number below is computed over the reviews where the arm ran, so reviews with two arms and with three mix.

The log lives outside the skill: $MULTI_REVIEW_DIR, else "log_dir" in the settings, else
$XDG_DATA_HOME/multi-review (~/.local/share/multi-review).

Commands:
  plan       --repo PATH [--json]               which reviewers run for this repository: run / skip (why) / off;
                                                exit 1 if fewer than two can run
  provider-ok --provider codex|gemini --repo PATH  (exit 1 + "skip (why)" if that reviewer can't or mustn't run)
  new        --repo PATH --target uncommitted|base:<branch>|commit:<sha> --mode live|backfill
             [--author claude|codex|gemini|human|mixed|unknown] [--pr N] [--case ID] [--claude-level LEVEL]
             [--reviewers claude,codex,...]    (default: the configured reviewers)
             -> prints the review id and its folder (put raw outputs there: claude.json, codex.md, gemini.json, ...)
  arm        --review ID --arm claude|codex|gemini [--secs N] [--status ok|failed|skipped] [--note TEXT]
             [--usage FILE] [--model NAME] [--engine TEXT]
             (only the fields given change; an arm recorded the first time without --status is ok)
  findings   --review ID --file merged.json     (list of merged findings; ids F1.. assigned if missing)
             found_by = the arms that found it, joined by "+" (claude, codex+gemini, claude+codex+gemini, ...);
             "both" is the old spelling of claude+codex.
  crosscheck --review ID --file verdicts.json   ([{finding, checker, verdict, note}]; the checker is an arm that
             didn't find it; a finding one arm found gets a verdict from each of the others)
  outcome    --review ID --finding F1 [F2 ...] --outcome fixed|later|wont-fix|not-a-bug|taste [--note TEXT]
  score      --review ID [--answer-key FILE] [--claude yes|partial|no|failed] [--codex ...] [--gemini ...]
             [--claude-ref F2] [--codex-ref F1] [--gemini-ref F3] [--note TEXT]
             (backfill: did each catch the known bug? arms not given keep their earlier score; the refs of arms
             scored yes or partial are marked as the known bug, and a finding no longer named loses that mark)
  mattered   --review ID --finding F1 --value yes|no --evidence TEXT  (a skipped finding later had to be fixed?)
  show       --review ID
  list       [--mode live|backfill]
  pending                                    (live findings still waiting for the owner's decision)
  report     [--mode live|backfill|all] [--json]
  share      --for codex|gemini --out DIR          (a copy of the log for that provider's analysis: review.json
                                                files only, without the reviews whose repository is on its skip list)

Statuses. A finding's outcome (the owner's decision) wins: fixed/later/wont-fix = real, not-a-bug = false,
taste = taste. Without one: found by two or more arms = real; else the other arms' verdicts: all real = real,
real and not = split, otherwise not-a-bug = false, taste = taste, only unsure = open.
"Confirmed" ignores fixed/later/wont-fix (a fix can be a standing instruction, not a ruling): found by two or more
arms, or every other arm that ran in that review said real (strict: a checker whose verdict is missing counts as not
confirming) / at least one checker did (lenient), or a backfill case's known bug (the later fix proves it); never one
ruled not-a-bug or taste.

Every command that changes a review holds that review's lock (reviews/<id>/.lock) from reading it to saving it, so
parallel calls don't lose each other's changes.
"""
import argparse
import datetime as dt
import fcntl
import itertools
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mr_config  # noqa: E402

ARMS = mr_config.ARMS
SEVERITIES = ("high", "medium", "low")
CATEGORIES = ("correctness", "security", "concurrency", "error-handling", "data-handling",
              "resource", "performance", "tests", "api-contract", "style")
OUTCOMES = ("fixed", "later", "wont-fix", "not-a-bug", "taste")
REAL_OUTCOMES = ("fixed", "later", "wont-fix")
VERDICTS = ("real", "not-a-bug", "taste", "unsure")
PRIORITY = {"p0": "high", "p1": "high", "p2": "medium", "p3": "low"}
LEGACY_FOUND_BY = {"both": ("claude", "codex")}
LANG = {".go": "go", ".py": "python", ".ts": "typescript", ".tsx": "typescript", ".js": "javascript",
        ".jsx": "javascript", ".rs": "rust", ".swift": "swift", ".kt": "kotlin", ".java": "java",
        ".cs": "csharp", ".rb": "ruby", ".sh": "shell", ".zsh": "shell", ".sql": "sql", ".css": "css",
        ".html": "html", ".md": "markdown", ".yaml": "yaml", ".yml": "yaml", ".json": "json", ".toml": "toml"}


def die(msg):
    print(f"log.py: {msg}", file=sys.stderr)
    sys.exit(1)


def data_dir():
    return mr_config.data_dir()


def review_dir(rid):
    p = data_dir() / "reviews" / rid
    if not (p / "review.json").exists():
        die(f"no review {rid}")
    return p


def load(rid):
    return json.loads((review_dir(rid) / "review.json").read_text())


def save(r):
    """Write review.json whole: to a temporary file of its own in the same folder, then moved into place."""
    p = data_dir() / "reviews" / r["id"]
    p.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".review.json.", suffix=".tmp", dir=p)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(r, indent=2) + "\n")
        os.replace(tmp, p / "review.json")
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@contextmanager
def editing(rid):
    """Read, change and save one review under its lock: `with editing(rid) as r: ...` saves r on leaving, and an
    error (die included) leaves the review as it was."""
    d = review_dir(rid)
    with open(d / ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            r = json.loads((d / "review.json").read_text())
            yield r
            save(r)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


def diff_stats(repo, target):
    if target == "uncommitted":
        numstat = git(repo, "diff", "HEAD", "--numstat")
        untracked = [f for f in git(repo, "ls-files", "--others", "--exclude-standard").splitlines() if f]
    elif target.startswith("base:"):
        numstat, untracked = git(repo, "diff", f"{target[5:]}...HEAD", "--numstat"), []
    elif target.startswith("commit:"):
        numstat, untracked = git(repo, "show", "--numstat", "--format=", target[7:]), []
    else:
        die("target must be uncommitted, base:<branch> or commit:<sha>")
    files, added, deleted, langs = 0, 0, 0, Counter()
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        a, d_, name = parts
        files += 1
        added += int(a) if a.isdigit() else 0
        deleted += int(d_) if d_.isdigit() else 0
        langs[LANG.get(Path(name).suffix.lower(), "other")] += 1
    for name in untracked:
        files += 1
        try:
            added += sum(1 for _ in open(Path(repo) / name, errors="ignore"))
        except OSError:
            pass
        langs[LANG.get(Path(name).suffix.lower(), "other")] += 1
    return {"files": files, "added": added, "deleted": deleted, "untracked": len(untracked),
            "languages": dict(langs)}


def version_of(cmd):
    try:
        return subprocess.run([cmd, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def codex_settings():
    cfg = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    out = {}
    if cfg.exists():
        text = cfg.read_text()
        for key in ("model", "model_reasoning_effort"):
            m = re.search(rf'^\s*{key}\s*=\s*"([^"]*)"', text, re.M)
            if m:
                out[key] = m.group(1)
    v = version_of("codex")
    if v:
        out["cli"] = v
    return out


def gemini_settings():
    out = {"model": mr_config.get("gemini_model")}
    v = version_of("agy")
    if v:
        out["cli"] = f"agy {v}"
    return out


def norm_severity(s):
    s = (s or "").strip().lower()
    s = PRIORITY.get(s, s)
    if s not in SEVERITIES:
        die(f"severity must be one of {SEVERITIES} (or P0-P3), got {s!r}")
    return s


def finders(f):
    """The arms that found a finding, as a set."""
    fb = f.get("found_by") or ""
    if fb in LEGACY_FOUND_BY:
        return set(LEGACY_FOUND_BY[fb])
    return set(fb.split("+")) - {""}


def label(arms):
    return "+".join(a for a in ARMS if a in arms)


def verdicts(f):
    """Every cross-check verdict on a finding (older reviews keep one, under "crosscheck")."""
    out = list(f.get("crosschecks") or [])
    old = f.get("crosscheck")
    if old and not any(v.get("checker") == old.get("checker") for v in out):
        out.insert(0, old)
    return out


def ran(r, arm):
    return (r.get("arms") or {}).get(arm, {}).get("status") == "ok"


ENGINES = {"claude": "built-in code-review", "codex": "codex review (snapshot)",
           "gemini": "agy prompted review (read-only copy)"}


def arms_for(a):
    chosen = [x.strip() for x in a.reviewers.split(",")] if a.reviewers else mr_config.reviewers()
    bad = sorted(set(chosen) - set(ARMS))
    if bad or len(set(chosen)) < 2:
        die(f"--reviewers must name two or three of {ARMS}, got {a.reviewers!r}")
    out = {}
    for arm in ARMS:
        if arm not in chosen:
            continue
        out[arm] = {"engine": ENGINES[arm]}
        if arm == "claude":
            out[arm]["level"] = a.claude_level or mr_config.get("claude_level")
        elif arm == "codex":
            out[arm].update(codex_settings())
        else:
            out[arm].update(gemini_settings())
    return out


def cmd_new(a):
    repo = git(a.repo, "rev-parse", "--show-toplevel").strip()
    name = Path(repo).name
    arms = arms_for(a)
    base = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + re.sub(r"[^a-z0-9-]+", "-", name.lower())
    reviews = data_dir() / "reviews"
    for n in itertools.count(1):  # never reuse an id: a folder is claimed by making it, so parallel calls differ
        rid = base if n == 1 else f"{base}-{n}"
        try:
            (reviews / rid).mkdir()
            break
        except FileExistsError:
            continue
    r = {
        "id": rid, "created": dt.datetime.now().isoformat(timespec="seconds"), "mode": a.mode,
        "repo": repo, "repo_ids": mr_config.repo_identities(repo), "repo_name": name, "target": a.target,
        "pr": a.pr, "case": a.case,
        "author": a.author, "head": git(repo, "rev-parse", "HEAD").strip(),
        "diff": diff_stats(repo, a.target),
        "arms": arms,
        "findings": [],
    }
    save(r)
    print(rid)
    print(data_dir() / "reviews" / rid)


def cmd_plan(a):
    try:
        plan = mr_config.plan(a.repo)
    except mr_config.ConfigError as e:
        die(str(e))
    runs = [arm for arm, (what, _) in plan.items() if what == "run"]
    if a.json:
        print(json.dumps({arm: {"do": what, "why": why} for arm, (what, why) in plan.items()}, indent=2))
    else:
        for arm, (what, why) in plan.items():
            print(f"{arm:7} {what}" + (f" ({why})" if why else ""))
    if len(runs) < 2:
        if not a.json:
            print(f"only {len(runs)} reviewer can run here; a multi-review needs two")
        sys.exit(1)


def cmd_provider_ok(a):
    try:
        what, why = mr_config.plan(a.repo)[a.provider]
    except mr_config.ConfigError as e:
        die(str(e))
    if what != "run":
        print(f"skip ({why})")
        sys.exit(1)
    print("ok")


def cmd_arm(a):
    if a.arm not in ARMS:
        die(f"arm must be one of {ARMS}")
    usage = json.loads(Path(a.usage).read_text()) if a.usage else None
    with editing(a.review) as r:
        arm = r["arms"].setdefault(a.arm, {})
        # only what was given changes: a later call that adds a note keeps the time and status recorded before
        if a.secs is not None:
            arm["secs"] = a.secs
        if a.status is not None:
            arm["status"] = a.status
        elif "status" not in arm:
            arm["status"] = "ok"
        if a.note is not None:
            arm["note"] = a.note
        arm.setdefault("secs", None)
        arm.setdefault("note", None)
        if usage is not None:
            arm["usage"] = usage
        if a.model:
            arm["model"] = a.model
        if a.engine:
            arm["engine"] = a.engine


def cmd_findings(a):
    items = json.loads(Path(a.file).read_text())
    out = []
    for i, f in enumerate(items, 1):
        who = finders(f)
        if not who or who - set(ARMS):
            die(f"finding {i}: found_by must name arms from {ARMS} joined by '+' (or 'both'), got {f.get('found_by')!r}")
        f["found_by"] = label(who)
        if f.get("category") not in CATEGORIES:
            die(f"finding {i}: category must be one of {CATEGORIES}")
        f["severity"] = norm_severity(f.get("severity"))
        f.setdefault("id", f"F{i}")
        for k in ("title", "file", "line", "detail", "claude_ref", "codex_ref", "codex_priority"):
            f.setdefault(k, None)
        out.append(f)
    with editing(a.review) as r:
        r["findings"] = out
    print(f"{len(out)} findings: " + ", ".join(f"{k} {v}" for k, v in Counter(f['found_by'] for f in out).items()))


def find(r, fid):
    for f in r["findings"]:
        if f["id"] == fid:
            return f
    die(f"no finding {fid} in {r['id']}")


def cmd_crosscheck(a):
    given = json.loads(Path(a.file).read_text())
    with editing(a.review) as r:
        for v in given:
            if v.get("verdict") not in VERDICTS:
                die(f"verdict must be one of {VERDICTS}")
            if v.get("checker") not in ARMS:
                die(f"checker must be one of {ARMS}")
            f = find(r, v["finding"])
            if v["checker"] in finders(f):
                die(f"{f['id']} was found by {f['found_by']}; {v['checker']} can't cross-check its own finding")
            vs = [x for x in verdicts(f) if x.get("checker") != v["checker"]]
            vs.append({"checker": v["checker"], "verdict": v["verdict"], "note": v.get("note")})
            f["crosschecks"] = vs
            f.pop("crosscheck", None)


def cmd_outcome(a):
    with editing(a.review) as r:
        for fid in a.finding:
            f = find(r, fid)
            f["outcome"], f["outcome_note"] = a.outcome, a.note
            f["outcome_at"] = dt.date.today().isoformat()
            f.pop("outcome_before_known_bug", None)


def cmd_score(a):
    given = {arm: getattr(a, arm) for arm in ARMS if getattr(a, arm)}
    if not given:
        die("score: give at least one of --claude/--codex/--gemini")
    key = Path(a.answer_key).read_text().strip() if a.answer_key else None
    with editing(a.review) as r:
        bf = r.get("backfill")
        if bf is None:
            if key is None:
                die("score: --answer-key is needed the first time a case is scored")
            bf = r["backfill"] = {"answer_key": None, "caught": {}, "refs": {}, "note": None}
        if key is not None:
            bf["answer_key"] = key
        for arm, v in given.items():
            bf["caught"][arm] = v
            bf["refs"][arm] = getattr(a, f"{arm}_ref")
        if a.note:
            bf["note"] = f"{bf['note']}\n{a.note}" if bf.get("note") else a.note
        mark_known_bug(r, set(given))


def mark_known_bug(r, scored):
    """The later fix proves the known bug real: the refs of the arms just scored (`scored`) that caught it (yes or
    partial) are marked as it, and a finding marked before that no arm names any more goes back to the outcome it had
    (the owner's, or none). Refs of arms not scored now are left as they are, so an owner's later decision on one
    stands."""
    bf = r.get("backfill") or {}
    caught, refs = bf.get("caught") or {}, bf.get("refs") or {}
    named = {refs.get(arm) for arm, v in caught.items() if v in ("yes", "partial")} - {None}
    fresh = {refs.get(arm) for arm in scored if caught.get(arm) in ("yes", "partial")} - {None}
    for fid in sorted(fresh):
        find(r, fid)  # an unknown ref is an error before anything changes
    for f in r["findings"]:
        if f.get("outcome_note") == KNOWN_BUG and f["id"] not in named:
            before = f.pop("outcome_before_known_bug", None) or {}
            f["outcome"], f["outcome_note"] = before.get("outcome"), before.get("outcome_note")
            f["outcome_at"] = before.get("outcome_at")
    for fid in sorted(fresh):
        f = find(r, fid)
        if f.get("outcome_note") == KNOWN_BUG:
            continue
        if f.get("outcome"):  # the owner's decision, kept so it comes back if the ref changes
            f["outcome_before_known_bug"] = {k: f.get(k) for k in ("outcome", "outcome_note", "outcome_at")}
        f["outcome"], f["outcome_note"] = "fixed", KNOWN_BUG
        f["outcome_at"] = dt.date.today().isoformat()


def cmd_mattered(a):
    with editing(a.review) as r:
        f = find(r, a.finding)
        f["mattered"], f["mattered_evidence"] = a.value, a.evidence


def all_reviews(mode=None):
    out = []
    for p in sorted((data_dir() / "reviews").glob("*/review.json")):
        r = json.loads(p.read_text())
        if mode in (None, "all") or r["mode"] == mode:
            out.append(r)
    return out


def verdict_summary(f):
    decided = [v["verdict"] for v in verdicts(f) if v.get("verdict") != "unsure"]
    if not verdicts(f):
        return None
    if decided and all(v == "real" for v in decided):
        return "real"
    if "real" in decided:
        return "split"
    if "not-a-bug" in decided:
        return "false"
    if "taste" in decided:
        return "taste"
    return "open"


def status(f):
    """(status, confirmed_by_owner): real / false / taste / split / open."""
    o = f.get("outcome")
    if o:
        return ("real" if o in REAL_OUTCOMES else "false" if o == "not-a-bug" else "taste"), True
    if len(finders(f)) >= 2:  # two blind reviewers agreeing counts as real
        return "real", False
    return (verdict_summary(f) or "open"), False


KNOWN_BUG = "the known bug: fixed later in the project's history"


def expected_checkers(r, f):
    """The arms that should have checked a finding: every arm that ran in the review, minus its finders."""
    return {arm for arm in ARMS if ran(r, arm)} - finders(f)


def confirmed(f, strict=True, expected=None):
    """expected: the checkers the finding should have (expected_checkers). Strictly, each must have said real, so a
    missing verdict (a failed or pending check) doesn't confirm; without it, every verdict given must be real."""
    if f.get("outcome") in ("not-a-bug", "taste"):
        return False
    if f.get("outcome_note") == KNOWN_BUG:  # a backfill case's bug: the later fix commit proves it
        return True
    if len(finders(f)) >= 2:
        return True
    vs = {v.get("checker"): v.get("verdict") for v in verdicts(f)}
    if not vs:
        return False
    if not strict:
        return "real" in vs.values()
    if expected is None:
        expected = f.get("_expected")  # set by build_report for every finding it reads
    if expected and any(vs.get(c) != "real" for c in expected):
        return False
    return all(v == "real" for v in vs.values())


def cmd_show(a):
    print(json.dumps(load(a.review), indent=2))


def cmd_list(a):
    for r in all_reviews(a.mode):
        c = Counter(label(finders(f)) for f in r["findings"])
        arms = "+".join(arm for arm in ARMS if ran(r, arm)) or "-"
        counts = "  ".join(f"{k} {v}" for k, v in sorted(c.items(), key=lambda kv: (kv[0].count("+"), kv[0])))
        print(f"{r['id']}  {r['mode']:8}  {r['target']:24}  ran {arms:20}  {counts}")


def cmd_pending(a):
    n = 0
    for r in all_reviews("live"):
        for f in r["findings"]:
            if not f.get("outcome"):
                n += 1
                print(f"{r['id']} {f['id']} [{label(finders(f))}, {f['severity']}] {f['title']}")
    if not n:
        print("nothing waiting")


def median(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    return round(statistics.median(xs)) if xs else None


def tokens(r, arm, kind="processed"):
    """From arms.<arm>.tokens (usage.py fill). kind: processed, or new (new input + output)."""
    t = (r.get("arms") or {}).get(arm, {}).get("tokens") or {}
    if kind == "new":
        return t["new_input"] + t["output"] if "new_input" in t else None
    return t.get("processed")


def arm_stats(reviews, arm):
    findings = [f for r in reviews for f in r["findings"]]
    mine = [f for f in findings if arm in finders(f)]
    st = Counter(status(f)[0] for f in mine)
    real = [f for f in mine if status(f)[0] == "real"]
    conf = [f for f in mine if confirmed(f)]
    uconf = [f for f in conf if finders(f) == {arm}]
    return {
        "reviews_run": sum(1 for r in reviews if ran(r, arm)),
        "reported": len(mine),
        "real": st["real"], "false": st["false"], "taste": st["taste"], "split": st["split"], "open": st["open"],
        "real_confirmed_by_owner": sum(1 for f in real if status(f)[1]),
        "unique_real": sum(1 for f in real if finders(f) == {arm}),
        "confirmed": len(conf),
        "confirmed_lenient": sum(1 for f in mine if confirmed(f, strict=False)),
        "unique_confirmed": len(uconf),
        "real_by_severity": dict(Counter(f["severity"] for f in real)),
        "confirmed_by_severity": dict(Counter(f["severity"] for f in conf)),
        "unique_confirmed_by_severity": dict(Counter(f["severity"] for f in uconf)),
        "unique_real_by_category": dict(Counter(f["category"] for f in real if finders(f) == {arm})),
        "false_rate": round(st["false"] / len(mine), 2) if mine else None,
        "disputed_unique_share": (round(sum(1 for f in mine if finders(f) == {arm} and not confirmed(f))
                                        / sum(1 for f in mine if finders(f) == {arm}), 2)
                                  if any(finders(f) == {arm} for f in mine) else None),
        "median_secs": median(r["arms"].get(arm, {}).get("secs") for r in reviews if ran(r, arm)),
        "median_tokens": median(tokens(r, arm) for r in reviews if ran(r, arm)),
        "median_new_tokens": median(tokens(r, arm, "new") for r in reviews if ran(r, arm)),
        "token_runs": sum(1 for r in reviews if ran(r, arm) and tokens(r, arm) is not None),
        "failed_runs": sum(1 for r in reviews if r["arms"].get(arm, {}).get("status") == "failed"),
    }


def build_report(mode):
    reviews = all_reviews(mode)
    for r in reviews:  # fresh copies, never saved: each finding learns which checkers its review had
        for f in r["findings"]:
            f["_expected"] = sorted(expected_checkers(r, f))
    rep = {"mode": mode, "reviews": len(reviews), "arms": {}, "overlap": {}, "pairs": {}, "three_way": None,
           "checkers": {}, "backfill": {}, "mattered": []}
    findings = [(r, f) for r in reviews for f in r["findings"]]
    for arm in ARMS:
        rep["arms"][arm] = arm_stats(reviews, arm)
    # Claude vs Codex, over the reviews where both ran (one without Codex would count every Claude find as "only").
    both_ran = [r for r in reviews if ran(r, "claude") and ran(r, "codex")]
    real_all = [f for r in both_ran for f in r["findings"]
                if status(f)[0] == "real" and finders(f) & {"claude", "codex"}]
    pair = Counter(label(finders(f) & {"claude", "codex"}) for f in real_all)
    rep["overlap"] = {"reviews": len(both_ran), "real_total": len(real_all), "both": pair["claude+codex"],
                      "claude_only": pair["claude"],
                      "codex_only": pair["codex"],
                      "both_share": round(pair["claude+codex"] / len(real_all), 2) if real_all else None,
                      "real_both_by_category": dict(Counter(f["category"] for f in real_all
                                                            if {"claude", "codex"} <= finders(f)))}
    # Every pair, over the reviews where both arms ran: confirmed findings either found.
    for a1, a2 in itertools.combinations(ARMS, 2):
        rs = [r for r in reviews if ran(r, a1) and ran(r, a2)]
        if not rs:
            continue
        conf = [f for r in rs for f in r["findings"] if confirmed(f) and finders(f) & {a1, a2}]
        c = Counter(label(finders(f) & {a1, a2}) for f in conf)
        rep["pairs"][f"{a1}+{a2}"] = {"reviews": len(rs), "confirmed": len(conf), "both": c[f"{a1}+{a2}"],
                                      f"{a1}_only": c[a1], f"{a2}_only": c[a2]}
    # All three arms: who found the confirmed findings, and who alone found a confirmed high.
    rs = [r for r in reviews if all(ran(r, arm) for arm in ARMS)]
    if rs:
        conf = [(r, f) for r in rs for f in r["findings"] if confirmed(f)]
        alone_high = {arm: sum(1 for r in rs if any(confirmed(f) and finders(f) == {arm} and f["severity"] == "high"
                                                    for f in r["findings"])) for arm in ARMS}
        rep["three_way"] = {
            "reviews": len(rs),
            "confirmed_by_finders": dict(Counter(label(finders(f)) for _, f in conf)),
            "confirmed_high_by_finders": dict(Counter(label(finders(f)) for _, f in conf if f["severity"] == "high")),
            "reviews_where_alone_found_a_high": alone_high,
            "reviews_where_any_alone_found_a_high": sum(
                1 for r in rs if any(confirmed(f) and len(finders(f)) == 1 and f["severity"] == "high"
                                     for f in r["findings"])),
        }
    # How strict each arm was as a checker of the others' findings.
    for arm in ARMS:
        c = Counter(v["verdict"] for _, f in findings for v in verdicts(f) if v.get("checker") == arm)
        if c:
            rep["checkers"][arm] = {**dict(c), "real_share": round(c["real"] / sum(c.values()), 2)}
    bf = [r for r in reviews if r.get("backfill")]
    for arm in ARMS:
        rep["backfill"][arm] = dict(Counter(r["backfill"]["caught"][arm] for r in bf
                                            if r["backfill"]["caught"].get(arm)))
    rep["backfill"]["cases"] = len(bf)
    rep["mattered"] = [{"review": r["id"], "finding": f["id"], "found_by": label(finders(f)), "title": f["title"],
                        "value": f["mattered"], "evidence": f.get("mattered_evidence")}
                       for r, f in findings if f.get("mattered")]
    return rep


def cmd_share(a):
    """A copy of the log for one provider to analyse: each review's review.json only (never the reviewers' raw
    output), without the reviews whose repository is on that provider's skip list. A review that names no
    repository can't be judged, so it is left out too."""
    out = Path(a.out).expanduser()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        die(f"{out} already exists and isn't an empty folder")
    (out / "reviews").mkdir(parents=True, exist_ok=True)
    kept, left = 0, 0
    for p in sorted((data_dir() / "reviews").glob("*/review.json")):
        try:
            r = json.loads(p.read_text())
        except (OSError, ValueError):
            r = {}
        repo, known = r.get("repo"), r.get("repo_ids") or []
        # A repository that's gone (a scratch copy, a removed worktree) can be judged only by the identities
        # recorded when it was logged; without them, the review stays out.
        unknown = not repo or (not known and not Path(repo).exists())
        if unknown or mr_config.excluded(a.for_, repo, known) is not None:
            left += 1
            continue
        dest = out / "reviews" / p.parent.name
        dest.mkdir()
        shutil.copyfile(p, dest / "review.json")
        kept += 1
    print(f"{kept} reviews copied to {out}; {left} left out (on {a.for_}'s skip list, or their repository can't be "
          "told)")


def cmd_report(a):
    modes = ["live", "backfill"] if a.mode == "all" else [a.mode]
    reps = [build_report(m) for m in modes]
    if a.json:
        print(json.dumps(reps, indent=2))
        return
    for rep in reps:
        print(f"== {rep['mode']}: {rep['reviews']} reviews")
        arms = [arm for arm in ARMS if rep["arms"][arm]["reviews_run"] or rep["arms"][arm]["reported"]]
        rows = ["reviews_run", "reported", "real", "real_confirmed_by_owner", "unique_real", "confirmed",
                "confirmed_lenient", "unique_confirmed", "false", "taste", "split", "open", "false_rate",
                "disputed_unique_share", "median_secs", "median_tokens", "median_new_tokens", "token_runs",
                "failed_runs"]
        print(f"{'':26}" + "".join(f"{arm:>12}" for arm in arms))
        for k in rows:
            print(f"{k:26}" + "".join(f"{str(rep['arms'][arm][k]):>12}" for arm in arms))
        for k in ("real_by_severity", "confirmed_by_severity", "unique_confirmed_by_severity",
                  "unique_real_by_category"):
            for arm in arms:
                print(f"{k} [{arm}]: {rep['arms'][arm][k]}")
        print(f"overlap of real findings (claude vs codex): {rep['overlap']}")
        for k, v in rep["pairs"].items():
            print(f"pair {k}: {v}")
        if rep["three_way"]:
            print(f"three-way: {rep['three_way']}")
        for arm, c in rep["checkers"].items():
            print(f"as checker [{arm}]: {c}")
        if rep["backfill"]["cases"]:
            print(f"backfill, known bug caught ({rep['backfill']['cases']} cases): "
                  + "  ".join(f"{arm} {rep['backfill'][arm]}" for arm in ARMS if rep["backfill"][arm]))
        for m in rep["mattered"]:
            print(f"mattered later: {m}")
        print()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("new"); s.add_argument("--repo", required=True); s.add_argument("--target", required=True)
    s.add_argument("--mode", choices=("live", "backfill"), required=True)
    s.add_argument("--author", default="unknown", choices=("claude", "codex", "gemini", "human", "mixed", "unknown"))
    s.add_argument("--pr"); s.add_argument("--case"); s.add_argument("--claude-level")
    s.add_argument("--reviewers", help="comma-separated, e.g. claude,codex (default: the configured reviewers)")
    s = sub.add_parser("plan"); s.add_argument("--repo", required=True); s.add_argument("--json", action="store_true")
    s = sub.add_parser("provider-ok"); s.add_argument("--provider", choices=("codex", "gemini"), required=True)
    s.add_argument("--repo", required=True)
    s = sub.add_parser("arm"); s.add_argument("--review", required=True); s.add_argument("--arm", required=True)
    s.add_argument("--secs", type=float); s.add_argument("--status", choices=("ok", "failed", "skipped"))
    s.add_argument("--note"); s.add_argument("--usage"); s.add_argument("--model"); s.add_argument("--engine")
    for name in ("findings", "crosscheck"):
        s = sub.add_parser(name); s.add_argument("--review", required=True); s.add_argument("--file", required=True)
    s = sub.add_parser("outcome"); s.add_argument("--review", required=True)
    s.add_argument("--finding", nargs="+", required=True); s.add_argument("--outcome", choices=OUTCOMES, required=True)
    s.add_argument("--note")
    s = sub.add_parser("score"); s.add_argument("--review", required=True); s.add_argument("--answer-key")
    for arm in ARMS:
        s.add_argument(f"--{arm}", choices=("yes", "partial", "no", "failed")); s.add_argument(f"--{arm}-ref")
    s.add_argument("--note")
    s = sub.add_parser("mattered"); s.add_argument("--review", required=True); s.add_argument("--finding", required=True)
    s.add_argument("--value", choices=("yes", "no"), required=True); s.add_argument("--evidence", required=True)
    s = sub.add_parser("show"); s.add_argument("--review", required=True)
    s = sub.add_parser("list"); s.add_argument("--mode", choices=("live", "backfill"))
    sub.add_parser("pending")
    s = sub.add_parser("report"); s.add_argument("--mode", choices=("live", "backfill", "all"), default="all")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("share"); s.add_argument("--for", dest="for_", choices=("codex", "gemini"), required=True)
    s.add_argument("--out", required=True)
    a = p.parse_args()
    try:
        globals()["cmd_" + a.cmd.replace("-", "_")](a)
    except mr_config.ConfigError as e:
        die(str(e))


if __name__ == "__main__":
    main()
