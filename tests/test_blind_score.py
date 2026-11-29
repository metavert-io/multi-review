#!/usr/bin/env python3
"""blind-score.py: Codex's paths read whole, and a judge never chosen against the skip lists. No network: the judge
call is replaced. Run: python3 tests/test_blind_score.py, or pytest."""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "skills" / "multi-review"


def load_module(config):
    os.environ["MULTI_REVIEW_CONFIG"] = str(config)
    spec = importlib.util.spec_from_file_location("blind_score_under_test", HERE / "blind-score.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_paths_are_read_whole():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        bs = load_module(tmp / "none.json")
        folder, repo = tmp / "review", tmp / "repo"
        folder.mkdir()
        repo.mkdir()
        roots = [folder / "codex-tree", repo]
        assert bs.relative(f"{repo}/src/a.py", roots) == "src/a.py"
        assert bs.relative(f"{os.path.realpath(repo)}/src/a.py", roots) == "src/a.py", "a resolved root too"
        assert bs.relative(f"{folder}/codex-tree/lib/b.py", roots) == "lib/b.py"
        assert bs.relative("/elsewhere/x/codex-tree/c.py", roots) == "c.py"
        assert bs.relative("src/server/handler.go", roots) == "src/server/handler.go"
        (folder / "review.json").write_text(json.dumps({"repo": str(repo)}))
        (folder / "codex.md").write_text("\n".join([
            "Summary.",
            "",
            "- [P1] Off-by-one — src/server/handler.go:40",
            "  the count is short",
            f"- [P2] Absolute — {repo}/abs/x.py:10-12",
            f"- [P1] In the snapshot — {folder}/codex-tree/skills/y.py:3",
            "- [P2] A title — with a dash — lib/z.py:7",
            "- [P3] Trailing words — top.py:1 (and more)",
        ]) + "\n")
        items = bs.codex_items(folder)
        assert [i.split(" — ")[0] for i in items] == ["src/server/handler.go:40", "abs/x.py:10", "skills/y.py:3",
                                                      "lib/z.py:7", "top.py:1"], items
        assert items[0].endswith("the count is short") and str(tmp) not in " ".join(items)
        (folder / "codex.exit").write_text("1\n")
        assert bs.codex_items(folder) is None, "a failed run is left out"


def test_judge_respects_the_skip_lists():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        repo = tmp / "client" / "app"
        repo.mkdir(parents=True)
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps({"reviewers": ["claude", "codex", "gemini"],
                                   "codex_skip": [str(tmp / "client") + "/*"], "gemini_skip": []}))
        bs = load_module(cfg)
        every = lambda name: "/bin/" + name  # noqa: E731
        assert bs.pick_judge(None, str(repo), installed=every) == ("gemini", None), "the default judge is excluded"
        judge, why = bs.pick_judge("codex", str(repo), installed=every)
        assert judge is None and "codex_skip" in why, why
        assert bs.pick_judge("gemini", str(repo), installed=every) == ("gemini", None)
        assert bs.pick_judge(None, str(tmp / "other"), installed=every) == ("codex", None)
        judge, why = bs.pick_judge(None, str(repo), installed=lambda name: None if name == "agy" else "/bin/x")
        assert judge is None and "codex_skip" in why and "agy isn't installed" in why, why
        cfg.write_text(json.dumps({"reviewers": ["claude", "codex"], "codex_skip": [str(tmp / "client") + "/*"]}))
        judge, why = bs.pick_judge(None, str(repo), installed=every)
        assert judge is None and "gemini_skip" in why, "codex_skip covers Gemini when it has no list of its own"


def test_main_scores_with_the_allowed_judge():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        repo = tmp / "client" / "app"
        repo.mkdir(parents=True)
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps({"reviewers": ["claude", "codex", "gemini"],
                                   "gemini_skip": [str(tmp / "client") + "/*"]}))
        bs = load_module(cfg)
        real_which = bs.shutil.which
        bs.shutil.which = lambda name: "/bin/" + name  # no real codex or agy needed
        try:
            run_main_cases(bs, tmp, repo)
        finally:
            bs.shutil.which = real_which


def run_main_cases(bs, tmp, repo):
    folder = tmp / "review"
    folder.mkdir()
    (folder / "review.json").write_text(json.dumps({"repo": str(repo)}))
    (folder / "answer-key.md").write_text("the bug")
    (folder / "claude.json").write_text(json.dumps([{"file": "a.py", "line": 1, "detail": "the bug"}]))
    (folder / "codex.md").write_text("- [P1] Something else — b.py:2\n")
    calls = []

    def fake(judge):
        def run(prompt, tmpdir):
            calls.append(judge)
            assert str(repo) not in prompt
            return {"reviewers": [{"reviewer": "Reviewer A", "caught": "yes", "which_finding": "1", "note": "n"},
                                  {"reviewer": "Reviewer B", "caught": "no", "which_finding": "none",
                                   "note": "n"}]}
        return run
    bs.judge_with_codex, bs.judge_with_gemini = fake("codex"), fake("gemini")
    sys.argv = ["blind-score.py", str(folder)]
    bs.main()
    out = json.loads((folder / "blind-score.json").read_text())
    assert calls == ["codex"] and out["judge"] == "codex", (calls, out)
    assert sorted(out["verdicts"]) == ["claude", "codex"]
    sys.argv = ["blind-score.py", str(folder), "--judge", "gemini"]
    try:
        bs.main()
        raise AssertionError("an excluded --judge must be refused")
    except SystemExit as e:
        assert "gemini_skip" in str(e.code), e.code
    assert calls == ["codex"], "the refused judge was never called"
    (folder / "review.json").unlink()
    sys.argv = ["blind-score.py", str(folder)]
    try:
        bs.main()
        raise AssertionError("no repository, no judging")
    except SystemExit as e:
        assert "--repo" in str(e.code), e.code


if __name__ == "__main__":
    test_paths_are_read_whole()
    test_judge_respects_the_skip_lists()
    test_main_scores_with_the_allowed_judge()
    print("test_blind_score: ok")
