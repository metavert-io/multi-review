#!/usr/bin/env python3
"""Token counts for each reviewer's run, in one shape, read from what each tool already records.

  usage.py fill [--review ID ...] [--force]   add arms.<arm>.tokens to every review that lacks them
  usage.py show --review ID                   print what fill would record, without saving

Where the numbers come from:
  claude  the review agent's transcript and every agent it started (the built-in code-review starts its own),
          under ~/.claude/projects/*/<session>/subagents/. The review agent is the one whose prompt names
          <review folder>/claude.json and the code-review skill. Each API message counted once.
  codex   Codex's session files (~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl): the review sub-session that
          `codex review` starts, matched by working folder (codex.cwd, the snapshot it reviewed; the repository for
          older reviews) and by time (codex.md's last write minus codex.secs).
  gemini  gemini.usage.json, which gemini.py writes from agy's stream (already in arms.gemini.usage).

The shape (all integers): fresh_input (input not read from a cache), cached_input (read from a cache),
cache_write (written to a cache, Claude only), output (including reasoning), reasoning, new_input (fresh_input +
cache_write: input the model hadn't seen before in that run; Claude Code caches nearly everything, so its new
input shows up as cache writes) and processed (fresh + cached + cache_write + output). The providers count and
cache differently, so compare `processed` and `new_input + output`, and say which. Gemini: agy reports output and thinking separately, and its total equals input + output, so thinking is
taken to be part of output (not confirmed by Google's documentation). Cross-checks are not counted here.
"""
import argparse
import datetime as dt
import glob
from collections import Counter
import importlib.util
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("multi_review_log", HERE / "log.py")
log = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(log)

CLAUDE_PROJECTS = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "projects"
CODEX_SESSIONS = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "sessions"


def shape(fresh=0, cached=0, write=0, output=0, reasoning=0, **extra):
    out = {"fresh_input": fresh, "cached_input": cached, "cache_write": write, "output": output,
           "reasoning": reasoning, "new_input": fresh + write, "processed": fresh + cached + write + output}
    out.update(extra)
    return out


def _jsonl(path, want=None):
    """The JSON objects in a JSONL file, as (line, object). A line that doesn't parse (a file still being written, a
    truncated one) is skipped, and a file that can't be read gives nothing: one bad transcript never stops a batch.
    With `want`, only lines containing that text are parsed."""
    try:
        fh = open(path, errors="replace")
    except OSError:
        return
    with fh:
        try:
            for line in fh:
                if want is not None and want not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    yield line, d
        except OSError:
            return


# ---- Claude -------------------------------------------------------------------------------------------------

def _first_prompt(path):
    for _, d in _jsonl(path):
        if d.get("type") == "user":
            c = (d.get("message") or {}).get("content")
            if isinstance(c, str):
                return c
            return " ".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
    return ""


def _message_usage(path):
    """{message id: (usage, model)} for one transcript, the last entry per message (a message's blocks repeat it)."""
    seen = {}
    for _, d in _jsonl(path, want='"usage"'):
        m = d.get("message") or {}
        if d.get("type") == "assistant" and isinstance(m, dict) and isinstance(m.get("usage"), dict):
            seen[m.get("id") or d.get("requestId") or d.get("uuid")] = (m["usage"], m.get("model"))
    return seen


def claude_tokens(folder):
    needle = f"{folder.name}/claude.json"
    hits = []
    for path in glob.glob(str(CLAUDE_PROJECTS / "*" / "*" / "subagents" / "agent-*.jsonl")):
        try:
            with open(path) as fh:
                head = fh.read(200_000)
        except OSError:
            continue
        if needle in head and "code-review" in head:
            p = _first_prompt(path)
            if needle in p and "code-review" in p:
                hits.append(Path(path))
    if not hits:
        return None
    total, agents = {}, 0
    for top in hits:
        d = top.parent
        metas = {}
        for m in d.glob("agent-*.meta.json"):
            try:
                metas[m.name[len("agent-"):-len(".meta.json")]] = json.loads(m.read_text())
            except (OSError, json.JSONDecodeError):
                pass
        todo, tree = [top.name[len("agent-"):-len(".jsonl")]], []
        while todo:
            a = todo.pop()
            tree.append(a)
            todo += [k for k, m in metas.items() if m.get("parentAgentId") == a]
        for a in tree:
            f = d / f"agent-{a}.jsonl"
            if f.exists():
                agents += 1
                total.update({(a, k): v for k, v in _message_usage(f).items()})
    s = dict(fresh=0, cached=0, write=0, output=0, reasoning=0)
    models = Counter(m for _, m in total.values() if m and not m.startswith("<"))
    for u, _ in total.values():
        s["fresh"] += u.get("input_tokens") or 0
        s["cached"] += u.get("cache_read_input_tokens") or 0
        s["write"] += u.get("cache_creation_input_tokens") or 0
        s["output"] += u.get("output_tokens") or 0
        s["reasoning"] += (u.get("output_tokens_details") or {}).get("thinking_tokens") or 0
    return shape(**s, models=dict(models),
                 source=f"claude transcripts: {len(hits)} review agent(s), {agents} agents, {len(total)} messages")


# ---- Codex --------------------------------------------------------------------------------------------------

def _codex_session(path):
    rows = list(_jsonl(path))
    if not rows:
        return None
    meta = rows[0][1].get("payload") or {}
    if not isinstance(meta, dict):
        return None
    total, last = None, None
    for line, d in rows:
        last = d.get("timestamp") or last
        if '"token_count"' in line:
            payload = d.get("payload") or {}
            info = payload.get("info") if isinstance(payload, dict) else None
            if isinstance(info, dict):
                total = info.get("total_token_usage")
    if total is not None:
        total = dict(total, _ended=last)
    return meta, total


def _when(ts):
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def codex_tokens(folder, review):
    md = folder / "codex.md"
    secs = (review.get("arms") or {}).get("codex", {}).get("secs")
    if not md.exists() or not secs:
        return None
    end = md.stat().st_mtime
    start = end - secs
    days = {dt.datetime.fromtimestamp(t) for t in (start - 86400, start, start + 86400)}
    files = [f for day in days for f in glob.glob(str(CODEX_SESSIONS / day.strftime("%Y/%m/%d") / "rollout-*.jsonl"))]
    # Since codex.py reviews a snapshot, codex.cwd names the folder Codex ran in; older reviews ran in the repo.
    where = folder / "codex.cwd"
    repo = (where.read_text().strip() if where.exists() else "") or review.get("repo") or ""
    cwds = {repo, os.path.realpath(repo)} | ({repo[len("/private"):]} if repo.startswith("/private/") else set())
    found = {"cwd": [], "any": []}
    for f in sorted(set(files)):
        got = _codex_session(f)
        if not got:
            continue
        meta, total = got
        if (meta.get("source") or {}) != {"subagent": "review"} or not total:
            continue
        try:
            t = _when(meta["timestamp"])
        except (KeyError, ValueError):
            continue
        if start - 90 <= t <= min(start + 180, end):
            found["cwd" if meta.get("cwd") in cwds else "any"].append((abs(t - start), total))
    pool = found["cwd"] or found["any"]
    if not pool:
        return None
    pool.sort(key=lambda x: x[0])
    # One run is one review session. Two that started within 30 s of each other are told apart by when they ended
    # (codex.md is written as the run exits); if that doesn't separate them by 10 s or more, record nothing.
    if len(pool) > 1 and pool[1][0] - pool[0][0] < 30:
        def end_gap(u):
            try:
                return abs(_when(u["_ended"]) - end)
            except (KeyError, TypeError, ValueError):
                return float("inf")
        pool = sorted(((end_gap(u), u) for _, u in pool), key=lambda x: x[0])
        if pool[0][0] > 15 or pool[1][0] - pool[0][0] < 10:
            return None
    if not found["cwd"] and len(pool) > 1:
        return None
    u = pool[0][1]
    cached = u.get("cached_input_tokens") or 0
    s = dict(fresh=(u.get("input_tokens") or 0) - cached, cached=cached, output=u.get("output_tokens") or 0,
             reasoning=u.get("reasoning_output_tokens") or 0)
    how = "working folder" if found["cwd"] else "time only (folder differs, one candidate)"
    return shape(**s, source=f"codex session: the review session closest to the run's start, matched by {how}")


# ---- Gemini -------------------------------------------------------------------------------------------------

def gemini_tokens(folder, review):
    u = (review.get("arms") or {}).get("gemini", {}).get("usage")
    if not u and (folder / "gemini.usage.json").exists():
        try:
            u = json.loads((folder / "gemini.usage.json").read_text())
        except (OSError, ValueError):
            u = None
    if not isinstance(u, dict) or not u:
        return None
    return shape(fresh=u.get("input_tokens") or 0, cached=u.get("cache_read_tokens") or 0,
                 output=u.get("output_tokens") or 0, reasoning=u.get("thinking_tokens") or 0,
                 source="gemini.usage.json (agy stream)")


FINDERS = {"claude": lambda folder, r: claude_tokens(folder), "codex": codex_tokens, "gemini": gemini_tokens}


def compute(rid, force=False):
    r = log.load(rid)
    folder = log.review_dir(rid)
    out = {}
    for arm, info in (r.get("arms") or {}).items():
        if arm not in FINDERS or info.get("status") == "skipped":
            continue
        if info.get("tokens") and not force and (arm != "claude" or info.get("model")):
            continue
        t = FINDERS[arm](folder, r)
        if t:
            out[arm] = t
    return out


def cmd_fill(a):
    ids = a.review or [r["id"] for r in log.all_reviews()]
    for rid in ids:
        got = compute(rid, a.force)
        if not got:
            continue
        with log.editing(rid) as r:  # reload under the review's lock, so a parallel log.py change isn't lost
            for arm, t in got.items():
                info = r["arms"].setdefault(arm, {})
                models = t.pop("models", None)
                if arm == "claude" and models and not info.get("model"):
                    # the model that wrote most of the review agents' messages
                    info["model"] = max(models.items(), key=lambda kv: kv[1])[0]
                if not info.get("tokens") or a.force:
                    info["tokens"] = t
        print(rid, " ".join(f"{arm}={t['processed']:,}" for arm, t in got.items()))


def cmd_show(a):
    print(json.dumps(compute(a.review[0], force=True), indent=2))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("fill"); s.add_argument("--review", nargs="+"); s.add_argument("--force", action="store_true")
    s = sub.add_parser("show"); s.add_argument("--review", nargs=1, required=True)
    a = p.parse_args()
    {"fill": cmd_fill, "show": cmd_show}[a.cmd](a)


if __name__ == "__main__":
    main()
