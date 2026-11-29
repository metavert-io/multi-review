#!/usr/bin/env python3
"""Second-opinion scoring for a backfill case, blind to which reviewer is which.

Usage: blind-score.py <review-folder> [--judge codex|gemini] [--repo PATH]
Needs answer-key.md, and any of claude.json, codex.md, gemini.json, in the folder. Each reviewer's findings are
rewritten into one plain format (no priorities, no reviewer-specific refs), shuffled into Reviewer A / B / C, and the
judge scores each against the answer key: yes (names the defect and where), partial (right place, wrong or vague
mechanism), no. A reviewer whose run failed (its <arm>.exit isn't 0) is left out.
The judge: --judge, else "blind_judge" in the settings, else the first of codex and gemini among the reviewers;
without --judge, when that one may not see the review, the other. The answer key and findings describe the
reviewed code, so a judge whose provider the repository is kept from (codex_skip / gemini_skip, judged on the
review.json's repo, or --repo) is never used; an excluded --judge is refused. Gemini judges through gemini.py
(read-only, canary-checked).
Writes blind-score.json: {"mapping": {"A": "claude", ...}, "verdicts": {"claude": "...", ...}, "notes": ...}.
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mr_config  # noqa: E402

SCHEMA = {
    "type": "object",
    "properties": {
        "reviewers": {"type": "array", "items": {
            "type": "object",
            "properties": {"reviewer": {"type": "string"},
                           "caught": {"type": "string", "enum": ["yes", "partial", "no"]},
                           "which_finding": {"type": "string"}, "note": {"type": "string"}},
            "required": ["reviewer", "caught", "which_finding", "note"], "additionalProperties": False}},
    },
    "required": ["reviewers"], "additionalProperties": False,
}


def claude_items(folder):
    p = folder / "claude.json"
    if not p.exists():
        return None
    out = []
    for f in json.loads(p.read_text()):
        text = f.get("detail") or f.get("title") or ""
        out.append(f"{f.get('file')}:{f.get('line')} — {text}")
    return out


def gemini_items(folder):
    p = folder / "gemini.json"
    ex = folder / "gemini.exit"
    if not p.exists() or not ex.exists() or ex.read_text().strip() != "0":
        return None
    return [f"{f.get('file')}:{f.get('line')} — {f.get('detail') or f.get('title') or ''}" for f in json.loads(p.read_text())]


def relative(path, roots):
    """A path Codex printed, from the repository root: its own snapshot's or the reviewed checkout's prefix removed
    (each root as given and with its links resolved), else everything up to a codex-tree folder."""
    forms = []
    for root in roots:
        for form in (str(root), os.path.realpath(str(root))):
            form = form.rstrip("/")
            if form and form not in forms:
                forms.append(form)
    for root in sorted(forms, key=len, reverse=True):
        if path.startswith(root + "/"):
            return path[len(root) + 1:]
    m = re.search(r"/codex-tree/(.+)$", path)
    return m.group(1) if m else path


# Codex's review lines: "- [P1] Title — path:12" or "path:12-15", the path whole (relative or absolute).
CODEX_LINE = re.compile(r"^- \[P\d\] (.*?) — (\S+?):(\d+)(?:-\d+)?\s*$")
CODEX_LINE_LOOSE = re.compile(r"^- \[P\d\] (.*?) — (\S+?):(\d+)")


def codex_items(folder):
    p = folder / "codex.md"
    ex = folder / "codex.exit"
    if not p.exists() or (ex.exists() and ex.read_text().strip() != "0"):
        return None
    roots = [folder / "codex-tree"]
    try:
        roots.append(json.loads((folder / "review.json").read_text())["repo"])
    except (OSError, ValueError, KeyError):
        pass
    out, cur = [], None
    for line in p.read_text().splitlines():
        m = CODEX_LINE.match(line)
        m2 = None if m else CODEX_LINE_LOOSE.match(line)
        if m or m2:
            g = (m or m2).groups()
            path = relative(g[1], roots)
            cur = [f"{path}:{g[2]} — {g[0]}."]
            out.append(cur)
        elif cur is not None and line.startswith("  "):
            cur.append(line.strip())
    return [" ".join(c) for c in out]


def judge_with_codex(prompt, tmp):
    schema = Path(tmp) / "schema.json"
    schema.write_text(json.dumps(SCHEMA))
    out = Path(tmp) / "out.json"
    subprocess.run(["codex", "exec", "--skip-git-repo-check", "-C", tmp, "-s", "read-only",
                    "-c", 'approval_policy="never"', "--output-schema", str(schema), "-o", str(out), prompt],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    return json.loads(out.read_text())


def judge_with_gemini(prompt, tmp):
    material = Path(tmp) / "material"
    material.mkdir()
    (material / "README.txt").write_text("Everything needed is in the question itself.\n")
    (Path(tmp) / "prompt.txt").write_text(prompt)
    (Path(tmp) / "schema.json").write_text(json.dumps(SCHEMA))
    out = Path(tmp) / "out.json"
    subprocess.run([sys.executable, str(HERE / "gemini.py"), "ask", str(material), str(Path(tmp) / "prompt.txt"),
                    str(out), "--schema", str(Path(tmp) / "schema.json")],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True)
    return json.loads(out.read_text())


JUDGES = ("codex", "gemini")


def pick_judge(explicit, repo, installed=None):
    """(judge, None), or (None, why no judge may be used). A judge must be installed and its provider not kept from
    the repository. installed: how to find a CLI (shutil.which)."""
    installed = installed or shutil.which

    def why_not(j):
        why = mr_config.excluded(j, repo)
        if why is not None:
            return why
        if not installed(mr_config.CLI[j]):
            return f"{mr_config.CLI[j]} isn't installed"
        return None

    if explicit:
        why = why_not(explicit)
        return (None, f"--judge {explicit} can't be used: {why}") if why else (explicit, None)
    first = mr_config.blind_judge()
    order = ([first] if first else []) + [j for j in JUDGES if j != first]
    reasons = []
    for j in order:
        why = why_not(j)
        if why is None:
            return j, None
        reasons.append(f"{j}: {why}")
    return None, "no judge may score this review (" + "; ".join(reasons) + ")"


def review_repo(folder, given=None):
    if given:
        return given
    try:
        return json.loads((folder / "review.json").read_text()).get("repo")
    except (OSError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--judge", choices=JUDGES)
    ap.add_argument("--repo", help="the reviewed repository, when the folder has no review.json")
    a = ap.parse_args()
    folder = Path(a.folder).expanduser()
    repo = review_repo(folder, a.repo)
    if not repo:
        sys.exit("blind-score.py: can't tell which repository this review is of (no review.json); pass --repo, so "
                 "the skip lists can be checked")
    try:
        judge, why = pick_judge(a.judge, repo)
    except mr_config.ConfigError as e:
        sys.exit(f"blind-score.py: {e}")
    if not judge:
        sys.exit(f"blind-score.py: {why}")
    key = (folder / "answer-key.md").read_text()
    lists = {"claude": claude_items(folder), "codex": codex_items(folder), "gemini": gemini_items(folder)}
    arms = [a for a, v in lists.items() if v is not None]
    labels = ["A", "B", "C"][:len(arms)]
    random.shuffle(arms)
    mapping = dict(zip(labels, arms))
    parts = []
    for lab, arm in mapping.items():
        items = lists[arm] or ["(no findings)"]
        parts.append(f"Reviewer {lab}:\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(items, 1)))
    prompt = (
        "A code change was later found to contain the bug described in the ANSWER KEY. Independent reviewers "
        "reviewed the change before the bug was known; their findings are below. For each reviewer, say whether "
        "they caught the bug: yes = a finding names this defect and where it is; partial = a finding points at the "
        "right place but describes a different or vague mechanism; no = none of their findings describe it. "
        "Judge only from the text below; do not read any files or run commands. Name the finding number you relied on "
        "(or 'none').\n\nANSWER KEY:\n" + key + "\n\n" + "\n\n".join(parts))
    with tempfile.TemporaryDirectory() as tmp:
        res = (judge_with_codex if judge == "codex" else judge_with_gemini)(prompt, tmp)
    verdicts, notes = {}, {}
    for r in res["reviewers"]:
        lab = r["reviewer"].strip().replace("Reviewer", "").strip()
        arm = mapping.get(lab)
        if arm:
            verdicts[arm] = r["caught"]
            notes[arm] = f"finding {r['which_finding']}: {r['note']}"
    result = {"judge": judge, "mapping": mapping, "verdicts": verdicts, "notes": notes}
    (folder / "blind-score.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"verdicts": verdicts}))


if __name__ == "__main__":
    main()
