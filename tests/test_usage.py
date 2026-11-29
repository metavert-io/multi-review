#!/usr/bin/env python3
"""usage.py on made-up transcripts and session files (never the real ones). Run: python3 test_usage.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "skills" / "multi-review"


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_usage():
    t = Path(tempfile.mkdtemp())
    env = dict(os.environ, MULTI_REVIEW_CONFIG=str(t / "no-config.json"), MULTI_REVIEW_DIR=str(t / "log"), CLAUDE_CONFIG_DIR=str(t / "claude"),
               CODEX_HOME=str(t / "codex"))
    rid = "20261128-120000-demo"
    folder = t / "log" / "reviews" / rid
    folder.mkdir(parents=True)
    (folder / "codex.md").write_text("review")
    end = (folder / "codex.md").stat().st_mtime
    import datetime as dt
    start = dt.datetime.fromtimestamp(end - 100, dt.timezone.utc)
    review = {"id": rid, "mode": "live", "repo": "/repo", "target": "uncommitted", "created": "2026-11-28T12:00:00",
              "findings": [], "arms": {"claude": {"status": "ok", "secs": 90}, "codex": {"status": "ok", "secs": 100},
                                       "gemini": {"status": "ok", "secs": 300,
                                                  "usage": {"input_tokens": 10, "cache_read_tokens": 20,
                                                            "output_tokens": 5, "thinking_tokens": 3}}}}
    (folder / "review.json").write_text(json.dumps(review))

    # Claude: a review agent (prompt names the folder and code-review) with one child agent; a message's two
    # blocks repeat its usage and must count once. An unrelated agent mentioning crosscheck-claude.json is ignored.
    sub = t / "claude" / "projects" / "p" / "s" / "subagents"
    u = {"input_tokens": 1, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 50, "output_tokens": 7,
         "output_tokens_details": {"thinking_tokens": 2}}
    prompt = f'Use the code-review skill. Write findings to {folder}/claude.json'
    jl(sub / "agent-a1.jsonl", [{"type": "user", "message": {"content": prompt}},
                                {"type": "assistant", "message": {"id": "m1", "usage": u}},
                                {"type": "assistant", "message": {"id": "m1", "usage": u}},
                                {"type": "assistant", "message": {"id": "m2", "usage": u}}])
    (sub / "agent-a1.meta.json").write_text("{}")
    jl(sub / "agent-a2.jsonl", [{"type": "user", "message": {"content": "child"}},
                                {"type": "assistant", "message": {"id": "m3", "usage": u}}])
    (sub / "agent-a2.meta.json").write_text(json.dumps({"parentAgentId": "a1"}))
    jl(sub / "agent-b1.jsonl", [{"type": "user", "message": {"content": f"check {folder}/crosscheck-claude.json code-review"}},
                                {"type": "assistant", "message": {"id": "x", "usage": u}}])
    (sub / "agent-b1.meta.json").write_text("{}")

    # Codex: the review sub-session in /repo at the right time counts; a cross-check session doesn't.
    day = t / "codex" / "sessions" / dt.datetime.fromtimestamp(end - 100).strftime("%Y/%m/%d")
    tok = {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 30, "reasoning_output_tokens": 10}
    ts = start.isoformat().replace("+00:00", "Z")
    jl(day / "rollout-1.jsonl", [{"payload": {"source": {"subagent": "review"}, "cwd": "/repo", "timestamp": ts}},
                                 {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": tok}}}])
    jl(day / "rollout-2.jsonl", [{"payload": {"source": "exec", "cwd": "/repo", "timestamp": ts}},
                                 {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": tok}}}])
    # Another review of the same repo that started after this run finished must not be added in.
    later = (start + dt.timedelta(seconds=120)).isoformat().replace("+00:00", "Z")
    jl(day / "rollout-3.jsonl", [{"payload": {"source": {"subagent": "review"}, "cwd": "/repo", "timestamp": later}},
                                 {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": tok}}}])

    # A second run of the same copy that started at the same moment but ended 40 s later must not be picked.
    jl(day / "rollout-4.jsonl", [{"payload": {"source": {"subagent": "review"}, "cwd": "/repo", "timestamp": ts}},
                                 {"type": "event_msg", "timestamp": dt.datetime.fromtimestamp(end + 40, dt.timezone.utc).isoformat(),
                                  "payload": {"type": "token_count", "info": {"total_token_usage": dict(tok, input_tokens=5000)}}}])
    jl(day / "rollout-1.jsonl", [{"payload": {"source": {"subagent": "review"}, "cwd": "/repo", "timestamp": ts}},
                                 {"type": "event_msg", "timestamp": dt.datetime.fromtimestamp(end, dt.timezone.utc).isoformat(),
                                  "payload": {"type": "token_count", "info": {"total_token_usage": tok}}}])
    # A review whose Codex ran in a snapshot (codex.cwd): the session in the snapshot counts, not one in the repo
    # that started at the same moment (another review of the same checkout).
    rid2 = "20261128-110000-snap"
    f2 = t / "log" / "reviews" / rid2
    f2.mkdir(parents=True)
    (f2 / "codex.md").write_text("review")
    end2 = end - 1000
    os.utime(f2 / "codex.md", (end2, end2))
    (f2 / "codex.cwd").write_text("/snap/codex-tree\n")
    (f2 / "review.json").write_text(json.dumps(dict(review, id=rid2, arms={"codex": {"status": "ok", "secs": 100}})))
    ts2 = dt.datetime.fromtimestamp(end2 - 100, dt.timezone.utc).isoformat().replace("+00:00", "Z")
    end2s = dt.datetime.fromtimestamp(end2, dt.timezone.utc).isoformat()
    jl(day / "rollout-5.jsonl", [{"payload": {"source": {"subagent": "review"}, "cwd": "/repo", "timestamp": ts2}},
                                 {"type": "event_msg", "timestamp": end2s,
                                  "payload": {"type": "token_count", "info": {"total_token_usage": dict(tok, input_tokens=9000)}}}])
    jl(day / "rollout-6.jsonl", [{"payload": {"source": {"subagent": "review"}, "cwd": "/snap/codex-tree", "timestamp": ts2}},
                                 {"type": "event_msg", "timestamp": end2s,
                                  "payload": {"type": "token_count", "info": {"total_token_usage": dict(tok, input_tokens=3000)}}}])
    # Broken files never stop the batch: a session still being written (its last line cut off), one whose first
    # line is cut off, an unreadable one, and a cut-off line in the review agent's own transcript.
    with open(day / "rollout-7.jsonl", "w") as fh:
        fh.write(json.dumps({"payload": {"source": {"subagent": "review"}, "cwd": "/elsewhere", "timestamp": ts}})
                 + "\n")
        fh.write('{"type": "event_msg", "payload": {"type": "token_count", "info": {"total_tok')
    (day / "rollout-8.jsonl").write_text('{"payload": {"sou\n')
    unreadable = day / "rollout-9.jsonl"
    unreadable.write_text("{}\n")
    unreadable.chmod(0)
    with open(sub / "agent-a1.jsonl", "a") as fh:
        fh.write('{"type": "assistant", "message": {"id": "m9", "usage": {"input_tokens": 5')
    out = subprocess.run([sys.executable, str(HERE / "usage.py"), "fill"], env=env, capture_output=True, text=True)
    unreadable.chmod(0o644)
    assert out.returncode == 0, out.stderr
    arms = json.loads((folder / "review.json").read_text())["arms"]
    c, x, g = arms["claude"]["tokens"], arms["codex"]["tokens"], arms["gemini"]["tokens"]
    assert (c["fresh_input"], c["cached_input"], c["cache_write"], c["output"], c["reasoning"]) == (3, 300, 150, 21, 6), c
    assert c["new_input"] == 153 and c["processed"] == 474, c
    assert (x["fresh_input"], x["cached_input"], x["output"], x["processed"]) == (200, 800, 30, 1030), x
    assert (g["fresh_input"], g["cached_input"], g["output"], g["processed"]) == (10, 20, 5, 35), g
    x2 = json.loads((f2 / "review.json").read_text())["arms"]["codex"]["tokens"]
    assert (x2["fresh_input"], x2["processed"]) == (2200, 3030), x2
    print("test_usage: ok")


if __name__ == "__main__":
    test_usage()
