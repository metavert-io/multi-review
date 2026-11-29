#!/usr/bin/env python3
"""bench.py: blind copies (own repository and a case fetched into the cache), export, compare. No network."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BENCH = Path(__file__).resolve().parent.parent / "skills" / "multi-review" / "bench.py"
ALLOWED_CASE_KEYS = {"case", "reviewed", "arms"}
ALLOWED_ARM_KEYS = {"caught", "status", "secs", "new_tokens", "processed_tokens", "engine", "model", "cli", "level",
                    "model_reasoning_effort"}


class Bench(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bench-test-"))
        gitconfig = self.tmp / "gitconfig"
        gitconfig.write_text("[init]\n\tdefaultBranch = main\n[user]\n\tname = t\n\temail = t@example.com\n")
        self.env = {**os.environ,
                    "GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_CONFIG_NOSYSTEM": "1",
                    "MULTI_REVIEW_CONFIG": str(self.tmp / "config" / "config.json"),
                    "MULTI_REVIEW_DIR": str(self.tmp / "log"),
                    "XDG_CACHE_HOME": str(self.tmp / "cache")}

    def tearDown(self):
        subprocess.run(["rm", "-rf", str(self.tmp)])

    def git(self, repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args], env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def bench(self, *args, ok=True):
        p = subprocess.run([sys.executable, str(BENCH), *args], env=self.env, capture_output=True, text=True)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def fixture_repo(self, name="proj"):
        """Three commits; the last one is the 'buggy' one. Returns (repo, parent, buggy)."""
        repo = self.tmp / name
        repo.mkdir()
        self.git(repo, "init", "-q")
        (repo / "a.txt").write_text("one\n")
        self.git(repo, "add", "-A"); self.git(repo, "commit", "-qm", "first")
        (repo / "a.txt").write_text("one\ntwo\n")
        self.git(repo, "commit", "-qam", "second")
        parent = self.git(repo, "rev-parse", "HEAD")
        (repo / "a.txt").write_text("one\ntwo\nthree\n")
        (repo / "b.txt").write_text("new file\n")
        self.git(repo, "add", "-A"); self.git(repo, "commit", "-qm", "the buggy one")
        return repo, parent, self.git(repo, "rev-parse", "HEAD")

    def assert_blind(self, dest, parent, buggy):
        self.assertEqual(self.git(dest, "rev-parse", "HEAD"), parent)
        seen = subprocess.run(["git", "-C", str(dest), "cat-file", "-e", f"{buggy}^{{commit}}"], env=self.env,
                              stderr=subprocess.DEVNULL)
        self.assertNotEqual(seen.returncode, 0, "the buggy commit must not be visible in the copy")
        self.assertEqual(self.git(dest, "diff", "--cached", "--name-only").split(), ["a.txt", "b.txt"])
        self.assertEqual((dest / "a.txt").read_text(), "one\ntwo\nthree\n")

    def test_prep_own_repository(self):
        repo, parent, buggy = self.fixture_repo()
        dest = self.tmp / "copy"
        out = self.bench("prep", "--repo", str(repo), "--commit", buggy[:8], str(dest)).stdout
        self.assertIn(f"parent={parent}", out)
        self.assert_blind(dest, parent, buggy)
        # an existing destination is refused
        self.assertEqual(self.bench("prep", "--repo", str(repo), "--commit", buggy, str(dest), ok=False).returncode, 2)

    def test_prep_case_through_the_cache(self):
        remote, parent, buggy = self.fixture_repo("upstream")
        self.git(remote, "config", "uploadpack.allowReachableSHA1InWant", "true")  # as GitHub allows
        cases = self.tmp / "cases.json"
        cases.write_text(json.dumps({"cases": [{
            "id": "upstream:" + buggy[:7], "repo": "file://" + str(remote), "commit": buggy, "fix": "0" * 40,
            "language": "Text", "written_by": "human", "category": "correctness", "severity": "low",
            "added": "2026-01-01", "answer_key": "B adds three."}]}))
        cid = "upstream:" + buggy[:7]
        out = self.bench("--cases", str(cases), "prep", cid, str(self.tmp / "c1")).stdout
        self.assertIn(f"case={cid}", out)
        self.assert_blind(self.tmp / "c1", parent, buggy)
        cache = self.tmp / "cache" / "multi-review" / "repos"
        self.assertEqual(len(list(cache.iterdir())), 1)
        self.assertIn(buggy, json.loads(next(cache.iterdir()).joinpath("fetched.json").read_text()))
        # a second copy reuses the cache, even with the upstream gone
        subprocess.run(["rm", "-rf", str(remote)])
        self.bench("--cases", str(cases), "prep", cid, str(self.tmp / "c2"))
        self.assert_blind(self.tmp / "c2", parent, buggy)
        key = self.bench("--cases", str(cases), "answer-key", cid).stdout
        self.assertIn("B adds three.", key)
        self.assertEqual(self.bench("--cases", str(cases), "prep", "nope:1", str(self.tmp / "c3"),
                                    ok=False).returncode, 1)

    def write_review(self, rid, **r):
        d = self.tmp / "log" / "reviews" / rid
        d.mkdir(parents=True)
        (d / "review.json").write_text(json.dumps({"id": rid, **r}))

    def test_export_holds_scores_only(self):
        secret = "/home/someone/secret-project"
        arms = lambda: {  # noqa: E731
            "claude": {"engine": "built-in code-review", "level": "high", "secs": 100.0, "status": "ok",
                       "note": "SECRET-NOTE", "tokens": {"new_input": 10, "output": 5, "processed": 99,
                                                         "source": secret}},
            "codex": {"engine": "codex review", "model": "m", "cli": "codex 1", "secs": 50.0, "status": "ok",
                      "tokens": {"new_input": 7, "output": 3, "processed": 40}},
            "gemini": {"engine": "agy prompted review (read-only copy)", "model": "g"}}  # never ran
        finding = [{"id": "F1", "title": "SECRET-FINDING", "file": secret + "/x.go"}]
        common = dict(mode="backfill", repo=secret, repo_name="secret-project", case="django:1a9fba7",
                      target="uncommitted", findings=finding, arms=arms())
        self.write_review("old", created="2026-11-01T10:00:00", **common,
                          backfill={"answer_key": "SECRET-KEY", "caught": {"claude": "no", "codex": "no"},
                                    "note": "SECRET-NOTE"})
        self.write_review("new", created="2026-11-02T10:00:00", **common,
                          backfill={"answer_key": "SECRET-KEY", "caught": {"claude": "yes", "codex": "partial"},
                                    "refs": {"claude": "F1"}, "note": "SECRET-NOTE"})
        self.write_review("other", created="2026-11-03T10:00:00", **{**common, "case": "private:abc"},
                          backfill={"answer_key": "k", "caught": {"claude": "yes"}})
        self.write_review("live", created="2026-11-03T10:00:00", **{**common, "mode": "live", "case": None})
        out = self.tmp / "res.json"
        self.bench("export", "--label", "test-1", "--out", str(out))
        text = out.read_text()
        for s in (secret, "secret-project", "SECRET", "private:abc"):
            self.assertNotIn(s, text)
        d = json.loads(text)
        self.assertEqual((d["format"], d["label"]), ("multi-review-results/1", "test-1"))
        self.assertEqual([c["case"] for c in d["cases"]], ["django:1a9fba7"])
        c = d["cases"][0]
        self.assertEqual(set(c), ALLOWED_CASE_KEYS)
        self.assertEqual(c["reviewed"], "2026-11-02")
        self.assertEqual(set(c["arms"]), {"claude", "codex"})  # gemini never ran or was scored
        for arm in c["arms"].values():
            self.assertLessEqual(set(arm), ALLOWED_ARM_KEYS)
        self.assertEqual(c["arms"]["claude"]["caught"], "yes")
        self.assertEqual(c["arms"]["claude"]["new_tokens"], 15)
        self.assertEqual(c["arms"]["codex"]["processed_tokens"], 40)
        self.assertEqual(self.bench("export", "--label", "../x", ok=False).returncode, 2)

    def test_compare(self):
        def res(label, cases):
            p = self.tmp / f"{label}.json"
            p.write_text(json.dumps({"format": "multi-review-results/1", "label": label, "exported": "2026-11-29",
                                     "cases": [{"case": cid, "reviewed": "2026-11-29",
                                                "arms": {arm: {"caught": v} for arm, v in arms.items()}}
                                               for cid, arms in cases.items()]}))
            return str(p)
        a = res("a", {"x:1": {"claude": "yes", "codex": "no"}, "y:2": {"claude": "partial", "codex": "yes"}})
        b = res("b", {"x:1": {"claude": "yes", "gemini": "yes"}})
        out = self.bench("compare", a, b).stdout
        lines = out.splitlines()
        self.assertTrue(lines[0].split() == ["case", "a:claude", "a:codex", "b:claude", "b:gemini"], lines[0])
        self.assertIn("y:2", out)
        self.assertIn("a:claude  yes 1  partial 1  (of 2)", out)
        self.assertIn("b:gemini  yes 1  (of 1)", out)
        bad = self.tmp / "bad.json"
        bad.write_text("{}")
        self.assertEqual(self.bench("compare", str(bad), ok=False).returncode, 1)

    def test_shipped_cases_are_well_formed(self):
        d = json.loads((BENCH.parent / "benchmark" / "cases.json").read_text())
        ids = [c["id"] for c in d["cases"]]
        self.assertEqual(len(ids), len(set(ids)))
        for c in d["cases"]:
            self.assertRegex(c["commit"], r"^[0-9a-f]{40}$")
            self.assertRegex(c["fix"], r"^[0-9a-f]{40}$")
            self.assertTrue(c["repo"].startswith("https://github.com/"), c["id"])
            self.assertTrue(c["commit"].startswith(c["id"].split(":")[1]), c["id"])
            self.assertIn(c["severity"], ("high", "medium", "low"))
            self.assertIn(c["written_by"], ("human", "ai"))
            self.assertTrue(c["answer_key"].strip())


if __name__ == "__main__":
    unittest.main()
