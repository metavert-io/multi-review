#!/usr/bin/env python3
"""gemini.py's copy and watch, with a fake `agy` (no network, no real agy). Run: python3 tests/test_gemini.py, or pytest."""
import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "skills" / "multi-review"

FAKE_AGY = r'''#!/usr/bin/env python3
import json, os, sys, time
if "--version" in sys.argv:
    print("9.9.9")
    sys.exit(0)
for e in json.load(open(os.environ["FAKE_EVENTS"])):
    if e == "SLEEP":
        time.sleep(30)
        continue
    print(json.dumps(e).replace("$CWD", os.getcwd()), flush=True)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
'''


def git(repo, *args, env=None):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, env=env).stdout.decode()


@contextlib.contextmanager
def environ(**kw):
    old = {k: os.environ.get(k) for k in kw}
    os.environ.update({k: str(v) for k, v in kw.items()})
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def load_gemini():
    """A fresh gemini module, so its settings-derived constants come from the current environment."""
    spec = importlib.util.spec_from_file_location("gemini_under_test", HERE / "gemini.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def fake_env(tmp, settings=None):
    """Settings, state, PATH with the fake agy first, and agy's data folder: all inside tmp."""
    cfg = tmp / "config" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"agy_data_dir": str(tmp / "agy-data"), **(settings or {})}))
    bin_ = tmp / "bin"
    bin_.mkdir(exist_ok=True)
    (bin_ / "agy").write_text(FAKE_AGY)
    (bin_ / "agy").chmod(0o755)
    return {"MULTI_REVIEW_CONFIG": str(cfg), "MULTI_REVIEW_DIR": str(tmp / "log"),
            "PATH": f"{bin_}:{os.environ['PATH']}", "FAKE_EVENTS": str(tmp / "events.json")}


def events(tmp, lines):
    (tmp / "events.json").write_text(json.dumps(lines))


def result(response):
    return {"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(response)}}


def tool(name, state, **params):
    return {"step_update": {"tool_name": name, "state": state, "tool_info": {"parameters": params}}}


def test_paths_in_and_inside():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(os.path.realpath(t))
        ws = tmp / "ws"
        ws.mkdir()
        g = load_gemini()
        got = g.paths_in({"Query": "/api/users", "SearchPath": str(ws), "Includes": ["/etc/*"], "IsRegex": False,
                          "MaxDepth": 3, "Note": "", "Flag": "true"}, ws)
        assert got == [(str(ws), str(ws))], got
        got = dict(g.paths_in({"Options": {"Path": "../../etc/passwd"}, "Paths": ["a.py", "file:///etc/hosts"]}, ws))
        assert set(got) == {"../../etc/passwd", "a.py", "file:///etc/hosts"}, got
        assert not g.inside(got["../../etc/passwd"], ws), "a relative path out of the copy is outside"
        assert g.inside(got["a.py"], ws) and not g.inside(got["file:///etc/hosts"], ws)
        assert g.inside("~/x", Path.home())


def test_strip_custom_removes_folders_files_and_links():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(os.path.realpath(t))
        root, elsewhere = tmp / "copy", tmp / "elsewhere"
        (root / "sub").mkdir(parents=True)
        elsewhere.mkdir()
        (elsewhere / "keep.txt").write_text("keep\n")
        (root / ".agents").symlink_to(elsewhere, target_is_directory=True)
        (root / ".gemini").write_text("a file\n")
        (root / "sub" / "_agent").mkdir()
        (root / "sub" / "_agent" / "hooks.json").write_text("{}")
        (root / "app.py").write_text("x = 1\n")
        gone = sorted(load_gemini().strip_custom(root))
        assert gone == [".agents", ".gemini", "sub/_agent"], gone
        assert not (root / ".agents").exists() and not (root / ".agents").is_symlink()
        assert (elsewhere / "keep.txt").exists(), "a link is removed, never followed"
        assert (root / "app.py").exists()


def make_repo(tmp):
    repo = tmp / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a.txt").write_text("one\n")
    (repo / ".review").mkdir()
    (repo / ".review" / "notes.md").write_text("the project's own folder\n")
    (repo / ".multi-review").mkdir()
    (repo / ".multi-review" / "x").write_text("clashes with ours\n")
    (repo / "shared").mkdir()
    (repo / "shared" / "h.json").write_text("{}")
    os.symlink("shared", repo / ".agents")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    return repo


def test_make_copy():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(os.path.realpath(t))
        repo = make_repo(tmp)
        marker = tmp / "hook-ran"
        hook = repo / ".git" / "hooks" / "post-index-change"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        ext = tmp / "ext.sh"
        ext.write_text("#!/bin/sh\necho EXTERNAL DIFF\n")
        ext.chmod(0o755)
        for k, v in (("diff.noprefix", "true"), ("diff.external", str(ext)), ("color.diff", "always"),
                     ("color.ui", "always")):
            git(repo, "config", k, v)
        (repo / "a.txt").write_text("two\n")
        (repo / "new.txt").write_text("untracked\n")
        nested = repo / "nested"
        nested.mkdir()
        git(nested, "init", "-q")
        (nested / "inner.txt").write_text("inside a nested repository\n")
        marker.unlink(missing_ok=True)
        with environ(**fake_env(tmp)), tempfile.TemporaryDirectory(dir=tmp) as tdir:
            g = load_gemini()
            old = tempfile.tempdir
            tempfile.tempdir = tdir
            try:
                ws, head, words, stripped, notes = g.make_copy(str(repo), "uncommitted")
                try:
                    assert not marker.exists(), "no repository hook runs while the copy is made"
                    assert (ws / "a.txt").read_text() == "two\n" and (ws / "new.txt").read_text() == "untracked\n"
                    assert not (ws / "nested").exists(), "a nested repository isn't part of the change"
                    assert ".agents" in stripped and not (ws / ".agents").is_symlink()
                    assert (ws / ".review" / "notes.md").exists(), "the project's own .review is kept"
                    assert not (ws / ".multi-review" / "x").exists() and notes, notes
                    patch = (ws / ".multi-review" / "change.patch").read_text()
                    assert "--- a/a.txt" in patch and "+++ b/a.txt" in patch and "+two" in patch, patch
                    assert "b/new.txt" in patch and "+untracked" in patch
                    assert "\x1b[" not in patch and "EXTERNAL DIFF" not in patch
                    assert head == git(repo, "rev-parse", "HEAD").strip()
                finally:
                    import shutil
                    shutil.rmtree(ws, ignore_errors=True)
                # the checkout changing while the copy is made fails it, and the copy is removed
                real = g.fingerprint
                calls = []

                def moving(r, full=True):
                    calls.append(r)
                    st = real(r, full)
                    if len(calls) == 2:
                        st = {**st, "diff": "something else"}
                    return st
                g.fingerprint = moving
                try:
                    g.make_copy(str(repo), "uncommitted")
                    raise AssertionError("a moving checkout must fail the copy")
                except g.CopyError as e:
                    assert "changed while Gemini's copy was made" in str(e), e
                assert not [p for p in os.listdir(tdir) if p.startswith("gemini-review-")], "no copy left behind"
            finally:
                tempfile.tempdir = old
        assert not marker.exists()


def test_run_agy_watch():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(os.path.realpath(t))
        ws = tmp / "ws"
        ws.mkdir()
        (ws / "a.py").write_text("x = 1\n")
        with environ(**fake_env(tmp)):
            g = load_gemini()
            cases = [
                ("search only reported DONE", [tool("search_web", "DONE", Query="x"), result({"verdicts": []})],
                 "failed", "outside the read-only set"),
                ("a query that starts with /", [tool("grep_search", "ACTIVE", Query="/api/x", SearchPath="$CWD"),
                                                tool("grep_search", "DONE", Query="/api/x", SearchPath="$CWD"),
                                                result({"verdicts": []})], "ok", None),
                ("a relative read out of the copy", [tool("read_file", "ACTIVE", Path="../../etc/passwd"),
                                                     result({"verdicts": []})], "failed", "outside the copy"),
                ("a nested path out of the copy", [tool("read_file", "ACTIVE", Options={"Path": "/etc/hosts"}),
                                                   result({"verdicts": []})], "failed", "outside the copy"),
                ("a denied tool that succeeded", [tool("run_command", "DONE", Command="ls"),
                                                  result({"verdicts": []})], "failed", "rules deny succeeded"),
            ]
            for name, lines, status, why in cases:
                events(tmp, lines)
                res = g.run_agy(ws, "p", g.CROSSCHECK_SCHEMA, tmp / "run.log", timeout=60)
                assert res["status"] == status, (name, res)
                assert why is None or why in res["reason"], (name, res["reason"])
            # agy keeps running after a violation: it is stopped at once, not waited for
            events(tmp, [tool("search_web", "ACTIVE", Query="x"), "SLEEP", result({"verdicts": []})])
            start = time.time()
            res = g.run_agy(ws, "p", g.CROSSCHECK_SCHEMA, tmp / "run.log", timeout=60)
            assert res["status"] == "failed" and time.time() - start < 15, (res, time.time() - start)
            # agy exits right after the violation: no hang, no traceback
            events(tmp, [tool("search_web", "DONE", Query="x")])
            start = time.time()
            res = g.run_agy(ws, "p", g.CROSSCHECK_SCHEMA, tmp / "run.log", timeout=60)
            assert res["status"] == "failed" and time.time() - start < 15
            g.kill(subprocess.Popen(["true"]), 15)  # signalling an ended process is harmless


def mark_canary(g):
    g.CANARY_MARK.parent.mkdir(parents=True, exist_ok=True)
    g.CANARY_MARK.write_text(json.dumps({"agy": "9.9.9", "model": g.model(), "runner": g.runner_hash()}))


def test_cmd_arm_end_to_end_and_exclusion():
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(os.path.realpath(t))
        repo = make_repo(tmp)
        (repo / "a.txt").write_text("two\n")
        env = fake_env(tmp)
        with environ(**env):
            mark_canary(load_gemini())
        events(tmp, [{"event": "init", "conversation_id": "c1"}, tool("read_file", "ACTIVE", Path="a.txt"),
                     result({"findings": [{"ref": "G1", "file": "a.txt", "line": 1, "title": "t", "detail": "d",
                                           "failure_scenario": "f", "priority": "P2"}]})])
        out = tmp / "review"
        p = subprocess.run([sys.executable, str(HERE / "gemini.py"), "arm", str(repo), "uncommitted", str(out)],
                           env={**os.environ, **env}, capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stderr
        assert json.loads((out / "gemini.json").read_text())[0]["ref"] == "G1"
        note = (out / "gemini.note").read_text()
        assert ".agents" in note and ".multi-review" in note, note
        # on the skip list: not run, and it says why
        cfg = Path(env["MULTI_REVIEW_CONFIG"])
        cfg.write_text(json.dumps({**json.loads(cfg.read_text()), "gemini_skip": [str(repo)]}))
        out2 = tmp / "review2"
        p = subprocess.run([sys.executable, str(HERE / "gemini.py"), "arm", str(repo), "uncommitted", str(out2)],
                           env={**os.environ, **env}, capture_output=True, text=True, timeout=60)
        assert p.returncode == 5, (p.returncode, p.stderr)
        assert (out2 / "gemini.note").read_text().startswith("not run: the repository is on gemini_skip")
        assert (out2 / "gemini.exit").read_text().strip() == "5"
        p = subprocess.run([sys.executable, str(HERE / "gemini.py"), "crosscheck", str(repo), "uncommitted",
                            str(tmp / "f.json"), str(tmp / "xc.json")], env={**os.environ, **env},
                           capture_output=True, text=True, timeout=60)
        assert p.returncode == 5 and "gemini_skip" in p.stderr, (p.returncode, p.stderr)
        # a linked worktree of the skipped repository elsewhere is skipped too
        wt = tmp / "elsewhere" / "pr-1"
        git(repo, "worktree", "add", "-q", "--detach", str(wt))
        out3 = tmp / "review3"
        p = subprocess.run([sys.executable, str(HERE / "gemini.py"), "arm", str(wt), "uncommitted", str(out3)],
                           env={**os.environ, **env}, capture_output=True, text=True, timeout=60)
        assert p.returncode == 5, (p.returncode, p.stderr)


if __name__ == "__main__":
    test_paths_in_and_inside()
    test_strip_custom_removes_folders_files_and_links()
    test_make_copy()
    test_run_agy_watch()
    test_cmd_arm_end_to_end_and_exclusion()
    print("test_gemini: ok")
