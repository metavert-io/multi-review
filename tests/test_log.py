#!/usr/bin/env python3
"""Checks log.py's rules on a scratch log: three reviewers, two (dual mode), the plan, the settings.

Run: python3 tests/test_log.py, or pytest (stdlib only otherwise)."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "skills" / "multi-review"


def run(env, *args, ok=True):
    p = subprocess.run([sys.executable, str(HERE / "log.py"), *args], capture_output=True, text=True, env=env)
    if ok and p.returncode:
        raise AssertionError(f"log.py {' '.join(args)} failed: {p.stderr}")
    return p


def make_repo(tmp):
    repo = tmp / "repo"
    repo.mkdir()
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True)
    (repo / "a.py").write_text("x = 1\n")
    return repo


def setup(tmp, settings, tools=("codex", "agy")):
    """An environment with its own settings, log and PATH: fake codex/agy only where named."""
    cfg = tmp / "config.json"
    cfg.write_text(json.dumps(settings))
    bin_ = tmp / "bin"
    bin_.mkdir(exist_ok=True)
    for name in tools:
        (bin_ / name).write_text("#!/bin/sh\necho 1.0\n")
        (bin_ / name).chmod(0o755)
    git_dir = os.path.dirname(subprocess.run(["sh", "-c", "command -v git"], capture_output=True,
                                             text=True).stdout.strip())
    return dict(os.environ, MULTI_REVIEW_CONFIG=str(cfg), MULTI_REVIEW_DIR=str(tmp / "log"),
                PATH=f"{bin_}:{git_dir}:/usr/bin:/bin", CODEX_HOME=str(tmp / "codex-home"))


def test_three_reviewers():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = setup(tmp, {"reviewers": ["claude", "codex", "gemini"]})
        repo = make_repo(tmp)
        rid = run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "live").stdout.split()[0]
        r = json.loads((tmp / "log" / "reviews" / rid / "review.json").read_text())
        assert set(r["arms"]) == {"claude", "codex", "gemini"}, r["arms"]
        for arm in ("claude", "codex", "gemini"):
            run(env, "arm", "--review", rid, "--arm", arm, "--secs", "10")
        merged = [
            {"title": "all three", "found_by": "claude+codex+gemini", "severity": "high", "category": "security"},
            {"title": "two of three", "found_by": "codex+gemini", "severity": "medium", "category": "correctness"},
            {"title": "old spelling", "found_by": "both", "severity": "low", "category": "style"},
            {"title": "claude alone, both agree", "found_by": "claude", "severity": "high", "category": "security"},
            {"title": "codex alone, split", "found_by": "codex", "severity": "medium", "category": "correctness"},
            {"title": "gemini alone, rejected", "found_by": "gemini", "severity": "P3", "category": "style"},
        ]
        mf = tmp / "merged.json"
        mf.write_text(json.dumps(merged))
        run(env, "findings", "--review", rid, "--file", str(mf))
        vf = tmp / "v.json"
        vf.write_text(json.dumps([
            {"finding": "F4", "checker": "codex", "verdict": "real"},
            {"finding": "F4", "checker": "gemini", "verdict": "real"},
            {"finding": "F5", "checker": "claude", "verdict": "real"},
            {"finding": "F5", "checker": "gemini", "verdict": "not-a-bug"},
            {"finding": "F6", "checker": "claude", "verdict": "taste"},
            {"finding": "F6", "checker": "codex", "verdict": "not-a-bug"},
        ]))
        run(env, "crosscheck", "--review", rid, "--file", str(vf))
        bad = tmp / "bad.json"
        bad.write_text(json.dumps([{"finding": "F4", "checker": "claude", "verdict": "real"}]))
        assert run(env, "crosscheck", "--review", rid, "--file", str(bad), ok=False).returncode == 1, \
            "a finder can't check itself"
        r = json.loads((tmp / "log" / "reviews" / rid / "review.json").read_text())
        assert r["findings"][2]["found_by"] == "claude+codex", "old 'both' is stored as claude+codex"
        assert r["findings"][5]["severity"] == "low", "P3 maps to low"
        rep = json.loads(run(env, "report", "--mode", "live", "--json").stdout)[0]
        c, x, g = rep["arms"]["claude"], rep["arms"]["codex"], rep["arms"]["gemini"]
        assert (c["reported"], x["reported"], g["reported"]) == (3, 4, 3)
        assert c["unique_confirmed"] == 1 and x["unique_confirmed"] == 0 and g["unique_confirmed"] == 0
        assert x["split"] == 1 and x["confirmed_lenient"] == x["confirmed"] + 1, "the split counts leniently only"
        assert g["false"] == 1, "rejected by both checkers"
        assert rep["three_way"]["reviews_where_alone_found_a_high"] == {"claude": 1, "codex": 0, "gemini": 0}
        assert rep["checkers"]["gemini"]["real_share"] == 0.5
        assert rep["pairs"]["codex+gemini"]["both"] == 2
        # scoring one arm later keeps the others
        key = tmp / "key.md"
        key.write_text("the bug")
        r2 = run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "backfill",
                 "--case", "t:1").stdout.split()[0]
        run(env, "score", "--review", r2, "--answer-key", str(key), "--claude", "yes", "--codex", "no")
        run(env, "score", "--review", r2, "--gemini", "partial")
        bf = json.loads((tmp / "log" / "reviews" / r2 / "review.json").read_text())["backfill"]
        assert bf["caught"] == {"claude": "yes", "codex": "no", "gemini": "partial"}, bf["caught"]
        assert run(env, "provider-ok", "--provider", "gemini", "--repo", str(repo)).stdout.strip() == "ok"


def test_dual_mode():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = setup(tmp, {}, tools=("codex",))  # no settings: claude + codex
        repo = make_repo(tmp)
        plan = json.loads(run(env, "plan", "--repo", str(repo), "--json").stdout)
        assert plan == {"claude": {"do": "run", "why": None}, "codex": {"do": "run", "why": None},
                        "gemini": {"do": "off", "why": 'not in "reviewers"'}}, plan
        rid = run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "live").stdout.split()[0]
        r = json.loads((tmp / "log" / "reviews" / rid / "review.json").read_text())
        assert set(r["arms"]) == {"claude", "codex"}, "only the configured reviewers are logged"
        assert r["arms"]["claude"]["level"] == "high"
        for arm in ("claude", "codex"):
            run(env, "arm", "--review", rid, "--arm", arm, "--secs", "5")
        mf = tmp / "merged.json"
        mf.write_text(json.dumps([
            {"title": "both", "found_by": "claude+codex", "severity": "high", "category": "security"},
            {"title": "claude alone", "found_by": "claude", "severity": "medium", "category": "correctness"},
            {"title": "codex alone", "found_by": "codex", "severity": "low", "category": "style"},
        ]))
        run(env, "findings", "--review", rid, "--file", str(mf))
        vf = tmp / "v.json"
        vf.write_text(json.dumps([{"finding": "F2", "checker": "codex", "verdict": "real"},
                                  {"finding": "F3", "checker": "claude", "verdict": "not-a-bug"}]))
        run(env, "crosscheck", "--review", rid, "--file", str(vf))
        rep = json.loads(run(env, "report", "--mode", "live", "--json").stdout)[0]
        assert rep["three_way"] is None, "no three-way line without three reviewers"
        assert list(rep["pairs"]) == ["claude+codex"], rep["pairs"]
        c, x = rep["arms"]["claude"], rep["arms"]["codex"]
        assert c["confirmed"] == 2 and c["unique_confirmed"] == 1 and x["false"] == 1
        assert rep["arms"]["gemini"]["reviews_run"] == 0
        text = run(env, "report", "--mode", "live").stdout
        assert "gemini" not in text.split("overlap")[0], "the table shows only reviewers that ran"
        assert run(env, "provider-ok", "--provider", "gemini", "--repo", str(repo), ok=False).returncode == 1
        # claude + gemini, but agy isn't installed: only one reviewer can run
        Path(env["MULTI_REVIEW_CONFIG"]).write_text(json.dumps({"reviewers": ["claude", "gemini"]}))
        p = run(env, "plan", "--repo", str(repo), ok=False)
        assert p.returncode == 1 and "agy isn't installed" in p.stdout and "needs two" in p.stdout, p.stdout
        # a skip list keeps a repository's code from a provider
        Path(env["MULTI_REVIEW_CONFIG"]).write_text(json.dumps({"codex_skip": [str(repo.parent) + "/*"]}))
        p = run(env, "plan", "--repo", str(repo), ok=False)
        assert "codex   skip (the repository is on codex_skip" in p.stdout, p.stdout
        # reviewers must name two or more known ones
        for bad in (["claude"], ["claude", "fable"], "claude,codex"):
            Path(env["MULTI_REVIEW_CONFIG"]).write_text(json.dumps({"reviewers": bad}))
            p = run(env, "plan", "--repo", str(repo), ok=False)
            assert p.returncode == 1 and "reviewers" in p.stderr, (bad, p.stderr)
        # --reviewers overrides the settings for one review
        Path(env["MULTI_REVIEW_CONFIG"]).write_text("{}")
        rid = run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "live",
                  "--reviewers", "codex,gemini").stdout.split()[0]
        r = json.loads((tmp / "log" / "reviews" / rid / "review.json").read_text())
        assert set(r["arms"]) == {"codex", "gemini"}
        assert run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "live",
                   "--reviewers", "codex", ok=False).returncode == 1


def test_settings_paths():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = dict(os.environ, HOME=str(tmp), XDG_CONFIG_HOME="", XDG_DATA_HOME="")
        env.pop("MULTI_REVIEW_CONFIG", None)
        env.pop("MULTI_REVIEW_DIR", None)
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import mr_config as m; "
                "print(m.config_path()); print(m.data_dir()); print(m.cache_dir())")
        out = subprocess.run([sys.executable, "-c", code, str(HERE)], env=env, capture_output=True,
                             text=True, check=True).stdout.split()
        assert out == [str(tmp / ".config/multi-review/config.json"), str(tmp / ".local/share/multi-review"),
                       str(tmp / ".cache/multi-review")], out
        cfg = tmp / ".config/multi-review/config.json"
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({"log_dir": str(tmp / "mylog")}))
        out = subprocess.run([sys.executable, "-c", code, str(HERE)], env=env, capture_output=True,
                             text=True, check=True).stdout.split()
        assert out[1] == str(tmp / "mylog")
        cfg.write_text("{not json")
        p = subprocess.run([sys.executable, str(HERE / "log.py"), "plan", "--repo", str(tmp)], env=env,
                           capture_output=True, text=True)
        assert p.returncode == 1 and "isn't valid JSON" in p.stderr, p.stderr


def review_json(tmp, rid):
    return json.loads((tmp / "log" / "reviews" / rid / "review.json").read_text())


def test_arm_updates_only_what_is_given():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = setup(tmp, {})
        repo = make_repo(tmp)
        rid = run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "live").stdout.split()[0]
        run(env, "arm", "--review", rid, "--arm", "claude", "--secs", "200", "--status", "failed", "--note", "x")
        run(env, "arm", "--review", rid, "--arm", "claude", "--note", "checkout changed during the review")
        c = review_json(tmp, rid)["arms"]["claude"]
        assert (c["secs"], c["status"], c["note"]) == (200, "failed", "checkout changed during the review"), c
        run(env, "arm", "--review", rid, "--arm", "codex", "--secs", "5")
        assert review_json(tmp, rid)["arms"]["codex"]["status"] == "ok", "first record without --status is ok"
        run(env, "arm", "--review", rid, "--arm", "codex", "--model", "m1")
        x = review_json(tmp, rid)["arms"]["codex"]
        assert (x["secs"], x["status"], x["model"]) == (5, "ok", "m1"), x


def test_known_bug_follows_the_refs():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = setup(tmp, {"reviewers": ["claude", "codex", "gemini"]})
        repo = make_repo(tmp)
        rid = run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "backfill",
                  "--case", "t:1").stdout.split()[0]
        mf = tmp / "m.json"
        mf.write_text(json.dumps([{"title": f"t{i}", "found_by": "codex", "severity": "low", "category": "style"}
                                  for i in range(1, 5)]))
        run(env, "findings", "--review", rid, "--file", str(mf))
        run(env, "outcome", "--review", rid, "--finding", "F3", "--outcome", "not-a-bug", "--note", "owner")
        key = tmp / "key.md"
        key.write_text("the bug")
        run(env, "score", "--review", rid, "--answer-key", str(key), "--codex", "yes", "--codex-ref", "F1")
        fs = {f["id"]: f for f in review_json(tmp, rid)["findings"]}
        assert fs["F1"]["outcome"] == "fixed"
        # corrected to another finding: F1 is no longer the known bug
        run(env, "score", "--review", rid, "--codex", "yes", "--codex-ref", "F2")
        fs = {f["id"]: f for f in review_json(tmp, rid)["findings"]}
        assert fs["F1"]["outcome"] is None and fs["F2"]["outcome"] == "fixed", (fs["F1"], fs["F2"])
        # a ref with a 'no' score isn't the known bug
        run(env, "score", "--review", rid, "--gemini", "no", "--gemini-ref", "F4")
        fs = {f["id"]: f for f in review_json(tmp, rid)["findings"]}
        assert fs["F4"].get("outcome") is None
        # the owner's own outcome survives being marked and unmarked
        run(env, "score", "--review", rid, "--codex", "partial", "--codex-ref", "F3")
        assert {f["id"]: f for f in review_json(tmp, rid)["findings"]}["F3"]["outcome"] == "fixed"
        run(env, "score", "--review", rid, "--codex", "no")
        f3 = {f["id"]: f for f in review_json(tmp, rid)["findings"]}["F3"]
        assert (f3["outcome"], f3["outcome_note"]) == ("not-a-bug", "owner"), f3
        assert run(env, "score", "--review", rid, "--codex", "yes", "--codex-ref", "F9", ok=False).returncode == 1


def test_ids_never_collide_and_parallel_changes_are_kept():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = setup(tmp, {"reviewers": ["claude", "codex", "gemini"]})
        repo = make_repo(tmp)
        args = [sys.executable, str(HERE / "log.py"), "new", "--repo", str(repo), "--target", "uncommitted",
                "--mode", "live"]
        procs = [subprocess.Popen(args, env=env, stdout=subprocess.PIPE, text=True) for _ in range(4)]
        ids = [p.communicate()[0].split()[0] for p in procs]
        assert len(set(ids)) == 4, ids
        rid = ids[0]
        for _ in range(3):
            procs = [subprocess.Popen([sys.executable, str(HERE / "log.py"), "arm", "--review", rid, "--arm", arm,
                                       "--secs", str(i + 1)], env=env)
                     for i, arm in enumerate(("claude", "codex", "gemini"))]
            assert all(p.wait() == 0 for p in procs)
            arms = review_json(tmp, rid)["arms"]
            assert [arms[a].get("secs") for a in ("claude", "codex", "gemini")] == [1, 2, 3], arms
        leftovers = [p.name for p in (tmp / "log" / "reviews" / rid).iterdir() if p.name.endswith(".tmp")]
        assert not leftovers, leftovers


def test_strict_needs_every_expected_checker():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = setup(tmp, {"reviewers": ["claude", "codex", "gemini"]})
        repo = make_repo(tmp)
        rid = run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "live").stdout.split()[0]
        for arm in ("claude", "codex", "gemini"):
            run(env, "arm", "--review", rid, "--arm", arm, "--secs", "1")
        mf = tmp / "m.json"
        mf.write_text(json.dumps([
            {"title": "one check missing", "found_by": "claude", "severity": "high", "category": "security"},
            {"title": "both checked", "found_by": "claude", "severity": "high", "category": "security"},
        ]))
        run(env, "findings", "--review", rid, "--file", str(mf))
        vf = tmp / "v.json"
        vf.write_text(json.dumps([{"finding": "F1", "checker": "codex", "verdict": "real"},
                                  {"finding": "F2", "checker": "codex", "verdict": "real"},
                                  {"finding": "F2", "checker": "gemini", "verdict": "real"}]))
        run(env, "crosscheck", "--review", rid, "--file", str(vf))
        c = json.loads(run(env, "report", "--mode", "live", "--json").stdout)[0]["arms"]["claude"]
        assert (c["confirmed"], c["confirmed_lenient"]) == (1, 2), c
        # a review where gemini didn't run expects only codex's verdict
        r2 = run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "live").stdout.split()[0]
        run(env, "arm", "--review", r2, "--arm", "claude", "--secs", "1")
        run(env, "arm", "--review", r2, "--arm", "codex", "--secs", "1")
        run(env, "arm", "--review", r2, "--arm", "gemini", "--status", "failed")
        mf.write_text(json.dumps([{"title": "x", "found_by": "claude", "severity": "low", "category": "style"}]))
        run(env, "findings", "--review", r2, "--file", str(mf))
        vf.write_text(json.dumps([{"finding": "F1", "checker": "codex", "verdict": "real"}]))
        run(env, "crosscheck", "--review", r2, "--file", str(vf))
        c = json.loads(run(env, "report", "--mode", "live", "--json").stdout)[0]["arms"]["claude"]
        assert c["confirmed"] == 2, c


def test_overlap_and_share():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        env = setup(tmp, {"reviewers": ["claude", "gemini"]})
        repo = make_repo(tmp)
        rid = run(env, "new", "--repo", str(repo), "--target", "uncommitted", "--mode", "live").stdout.split()[0]
        for arm in ("claude", "gemini"):
            run(env, "arm", "--review", rid, "--arm", arm, "--secs", "1")
        mf = tmp / "m.json"
        mf.write_text(json.dumps([{"title": "x", "found_by": "claude+gemini", "severity": "low",
                                   "category": "style"}]))
        run(env, "findings", "--review", rid, "--file", str(mf))
        (tmp / "log" / "reviews" / rid / "claude.json").write_text("[]")
        ov = json.loads(run(env, "report", "--mode", "live", "--json").stdout)[0]["overlap"]
        assert (ov["reviews"], ov["real_total"], ov["claude_only"]) == (0, 0, 0), ov
        # a second repository, kept from Google
        other = tmp / "secret" / "app"
        other.mkdir(parents=True)
        subprocess.run(["git", "-C", str(other), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(other), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", "x"], check=True)
        r2 = run(env, "new", "--repo", str(other), "--target", "uncommitted", "--mode", "live").stdout.split()[0]
        Path(env["MULTI_REVIEW_CONFIG"]).write_text(json.dumps({"reviewers": ["claude", "gemini"],
                                                                "gemini_skip": [str(tmp / "secret") + "/*"]}))
        out = tmp / "share"
        p = run(env, "share", "--for", "gemini", "--out", str(out))
        assert "1 reviews copied" in p.stdout and "1 left out" in p.stdout, p.stdout
        assert sorted(x.name for x in (out / "reviews").iterdir()) == [rid]
        assert [x.name for x in (out / "reviews" / rid).iterdir()] == ["review.json"], "raw outputs never copied"
        assert not (out / "reviews" / r2).exists()
        assert len(list((out / "reviews").iterdir())) == 1
        p = run(env, "share", "--for", "codex", "--out", str(tmp / "share2"))
        assert "2 reviews copied" in p.stdout, p.stdout
        assert run(env, "share", "--for", "codex", "--out", str(out), ok=False).returncode == 1, "not over a copy"


if __name__ == "__main__":
    test_three_reviewers()
    test_dual_mode()
    test_settings_paths()
    test_arm_updates_only_what_is_given()
    test_known_bug_follows_the_refs()
    test_ids_never_collide_and_parallel_changes_are_kept()
    test_strict_needs_every_expected_checker()
    test_overlap_and_share()
    print("test_log: ok")
