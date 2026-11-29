"""multi-review's settings, and where its data lives. Every other tool reads them through this module.

Settings file: $MULTI_REVIEW_CONFIG, else $XDG_CONFIG_HOME/multi-review/config.json (~/.config/multi-review/config.json).
Every key is optional:

  reviewers       which reviewers run: any two or three of "claude", "codex", "gemini" (default ["claude", "codex"])
  log_dir         where reviews are logged ($MULTI_REVIEW_DIR overrides; default $XDG_DATA_HOME/multi-review,
                  ~/.local/share/multi-review)
  claude_level    the level Claude Code's built-in code-review runs at (default "high")
  codex_skip      repository paths (globs) whose code must not go to OpenAI; those reviews run without Codex
  gemini_skip     the same for Google (without it, codex_skip applies to Gemini too)
  gemini_model    the model agy runs (default "gemini-4-neon-high")
  gemini_timeout  seconds one Gemini run may take (default 2700)
  agy_data_dir    agy's own data folder (default ~/.gemini/antigravity-cli)
  blind_judge     who scores benchmark cases blind: "codex" or "gemini" (default: the first of them in reviewers)
  cache_dir       where benchmark repositories are fetched to ($XDG_CACHE_HOME/multi-review, ~/.cache/multi-review)

Machine-local state (the Gemini canary's mark) is kept beside the settings file.
"""
import fnmatch
import json
import os
import shutil
from pathlib import Path

ARMS = ("claude", "codex", "gemini")
DEFAULT_REVIEWERS = ("claude", "codex")
CLI = {"codex": "codex", "gemini": "agy"}
DEFAULTS = {
    "claude_level": "high",
    "gemini_model": "gemini-4-neon-high",
    "gemini_timeout": 2700,
    "agy_data_dir": "~/.gemini/antigravity-cli",
}


class ConfigError(Exception):
    pass


def _xdg(var, fallback):
    return Path(os.environ.get(var) or Path.home() / fallback)


def config_path():
    if os.environ.get("MULTI_REVIEW_CONFIG"):
        return Path(os.environ["MULTI_REVIEW_CONFIG"]).expanduser()
    return _xdg("XDG_CONFIG_HOME", ".config") / "multi-review" / "config.json"


def state_dir():
    """Machine-local state beside the settings file."""
    return config_path().parent


def config():
    p = config_path()
    if not p.exists():
        return {}
    try:
        cfg = json.loads(p.read_text())
    except ValueError as e:
        raise ConfigError(f"{p} isn't valid JSON: {e}") from e
    if not isinstance(cfg, dict):
        raise ConfigError(f"{p} must hold a JSON object")
    return cfg


def get(key):
    return config().get(key, DEFAULTS.get(key))


def data_dir():
    if os.environ.get("MULTI_REVIEW_DIR"):
        d = Path(os.environ["MULTI_REVIEW_DIR"]).expanduser()
    elif config().get("log_dir"):
        d = Path(config()["log_dir"]).expanduser()
    else:
        d = _xdg("XDG_DATA_HOME", ".local/share") / "multi-review"
    (d / "reviews").mkdir(parents=True, exist_ok=True)
    return d


def cache_dir():
    if config().get("cache_dir"):
        return Path(config()["cache_dir"]).expanduser()
    return _xdg("XDG_CACHE_HOME", ".cache") / "multi-review"


def agy_data_dir():
    return Path(get("agy_data_dir")).expanduser()


def reviewers():
    """The configured reviewers, in the fixed order claude, codex, gemini."""
    want = config().get("reviewers", list(DEFAULT_REVIEWERS))
    if not isinstance(want, list) or not all(isinstance(x, str) for x in want):
        raise ConfigError('"reviewers" must be a list such as ["claude", "codex"]')
    unknown = sorted(set(want) - set(ARMS))
    if unknown:
        raise ConfigError(f'"reviewers" names {unknown}; the reviewers are {list(ARMS)}')
    if len(set(want)) < 2:
        raise ConfigError('"reviewers" needs at least two of claude, codex, gemini')
    return [a for a in ARMS if a in want]


ORIGIN_FILE = "multi-review-origin"  # in a blind copy's git folder: the repository bench.py prep made it from


def _git(repo, *args):
    import subprocess
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30,
                           env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def repo_identities(repo, _seen=None, _depth=0):
    """Every path a repository goes by, for the skip lists: as given and with links resolved; for a linked worktree
    (a PR checked out elsewhere), the repository it belongs to; for a blind copy that bench.py prep made from a
    local repository, every identity of that repository (recorded in the copy, and followed again, a few levels at
    most, so a copy of a copy or of a worktree still leads back)."""
    out = _seen if _seen is not None else []

    def add(path):
        p = Path(path).expanduser()
        for form in (str(p.absolute()), str(p.resolve())):
            if form not in out:
                out.append(form)

    add(repo)
    common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common:
        add(Path(common).parent if Path(common).name == ".git" else common)
    gitdir = _git(repo, "rev-parse", "--absolute-git-dir")
    for d in {gitdir, common} - {None}:
        marker = Path(d) / ORIGIN_FILE
        if not marker.is_file():
            continue
        for line in marker.read_text().splitlines():
            line = line.strip()
            if not line.startswith(("/", "~")) or line in out:
                continue
            if _depth < 4 and Path(line).expanduser().exists():
                repo_identities(line, out, _depth + 1)
            else:
                add(line)
    return out


def _pattern_forms(pattern):
    """A skip pattern as written and with the folder before its first wildcard resolved."""
    p = os.path.expanduser(pattern)
    cut = min([p.index(c) for c in "*?[" if c in p], default=None)
    if cut is None:
        return {p, os.path.realpath(p)}
    slash = p.rfind("/", 0, cut)
    if slash <= 0:
        return {p}
    return {p, os.path.realpath(p[:slash]) + p[slash:]}


def _covers(pattern, repo):
    stem = pattern.rstrip("*").rstrip("/")
    return (fnmatch.fnmatch(repo, pattern) or fnmatch.fnmatch(repo + "/", pattern) or repo == stem
            or repo.startswith(stem + "/"))


def skip_list(arm):
    """The configured skip patterns for a reviewer's provider (claude has none)."""
    if arm == "claude":
        return []
    cfg = config()
    key = f"{arm}_skip"
    pats = cfg.get(key)
    if pats is None and arm == "gemini":
        key, pats = "codex_skip", cfg.get("codex_skip")
    if pats is None:
        return []
    if not isinstance(pats, list) or not all(isinstance(x, str) for x in pats):
        raise ConfigError(f'"{key}" must be a list of paths or globs')
    if any(not x.strip() for x in pats):
        raise ConfigError(f'"{key}" has an empty entry; remove it (use "/" to keep every repository from it)')
    return pats


def skip_hit(arm, repo, known=()):
    """The skip-list entry that keeps this repository's code from this reviewer's provider, if any (None if none).
    `known`: identities recorded earlier (a review's repo_ids), checked as well, for copies that are gone since."""
    pats = skip_list(arm)
    if not pats:
        return None
    ids = repo_identities(repo) + [i for i in known if isinstance(i, str)]
    for pat in pats:
        if any(_covers(form, r) for form in _pattern_forms(pat) for r in ids):
            return pat
    return None


def excluded(arm, repo, known=()):
    """Why this repository's code must not go to this reviewer's provider, or None. Every tool that sends code or
    findings to a provider checks this itself, whatever the caller checked before."""
    hit = skip_hit(arm, repo, known)
    if hit is None:
        return None
    key = f"{arm}_skip"
    if arm == "gemini" and config().get("gemini_skip") is None:
        key = "codex_skip, which applies to Gemini too without a gemini_skip"
    return f"the repository is on {key} ({hit})"


def plan(repo):
    """What each reviewer will do for this repository: {arm: ("run", None) | ("off", why) | ("skip", why)}.

    "off": not among the configured reviewers (not logged). "skip": configured, but it can't or mustn't run here
    (logged as skipped, with the reason)."""
    chosen = reviewers()
    out = {}
    for arm in ARMS:
        if arm not in chosen:
            out[arm] = ("off", 'not in "reviewers"')
            continue
        why = excluded(arm, repo)
        if why is not None:
            out[arm] = ("skip", why)
        elif arm != "claude" and not shutil.which(CLI[arm]):  # Claude's reviewer is an agent of this session
            out[arm] = ("skip", f"{CLI[arm]} isn't installed on this machine")
        else:
            out[arm] = ("run", None)
    return out


def blind_judge():
    j = config().get("blind_judge")
    if j is not None:
        if j not in ("codex", "gemini"):
            raise ConfigError('"blind_judge" must be "codex" or "gemini"')
        return j
    for arm in reviewers():
        if arm in ("codex", "gemini"):
            return arm
    return None
