"""Small wrappers around git and gh. Nothing here checks out or changes a working tree.

Everything read from a PR is the PR author's: file names can hold newlines or bytes that are not UTF-8,
and refs can start with "-". So files are read by blob id, git output is decoded without failing,
refs go after --end-of-options, and every call has a time limit."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


class GitError(RuntimeError):
    pass


NETWORK_TIMEOUT = 900  # seconds for a clone or fetch; a big repo can take minutes
GH_TIMEOUT = 60        # seconds for a GitHub API question
SLUG = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/(?!\.\.?$)[A-Za-z0-9._-]{1,100}$")


def _decode(b: bytes) -> str:
    # Not UTF-8 (a file name in Latin-1): keep the bytes, as lone surrogates, rather than fail.
    return b.decode("utf-8", "surrogateescape")


def unusual(path: str) -> bool:
    """A file name prmap will not read: it holds a newline or carriage return, or bytes that are not UTF-8."""
    return any(ch in path for ch in "\n\r") or any("\udc80" <= ch <= "\udcff" for ch in path)


def run(args: list[str], cwd: Path | None = None, check: bool = True, timeout: float | None = None) -> str:
    try:
        proc = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise GitError(f"{' '.join(args[:3])} … gave no answer in {int(timeout or 0)}s. "
                       "Check your connection or GitHub's status, then try again.") from None
    if check and proc.returncode != 0:
        raise _failed(" ".join(args), proc.stderr.decode("utf-8", "replace").strip())
    return _decode(proc.stdout)


def git_cmd(repo: Path) -> list[str]:
    """git in `repo`, signed in to GitHub as gh is. `gh repo clone` lends git gh's login for the clone only,
    so without this a private repo clones and then fails at the first fetch wherever git has no GitHub
    credentials of its own. Only https://github.com URLs are affected; ssh remotes use the person's keys."""
    gh = shutil.which("gh")
    auth = ["-c", "credential.https://github.com.helper=",
            "-c", f"credential.https://github.com.helper=!{shlex.quote(gh)} auth git-credential"] if gh else []
    return ["git", *auth, "-C", str(repo)]


def git_env() -> dict:
    # No username prompt: a missing login fails at once (prmap serve has nobody to type one).
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


# What git and gh say when the login cannot see a repository (or it does not exist).
NO_ACCESS = ("could not read Username", "Authentication failed", "Repository not found", "returned error: 403",
             "Could not resolve to a Repository", "SAML enforcement")


def _failed(command: str, stderr: str) -> GitError:
    msg = f"{command} failed:\n{stderr}"
    if any(s in stderr for s in NO_ACCESS):
        msg += ("\nYour gh login cannot see this repository, or it does not exist. Run `gh auth status`; for an "
                "organisation with single sign-on, the login also has to be authorised for that organisation.")
    return GitError(msg)


def git(repo: Path, *args: str, check: bool = True, timeout: float | None = None, stdin: bytes | None = None,
        fine: tuple[int, ...] = (0,)) -> str:
    # In a blobless clone even a diff downloads blobs, so every call gets the network time limit.
    limit = NETWORK_TIMEOUT if timeout is None else timeout  # 0 is no time left, not no limit
    try:
        proc = subprocess.run([*git_cmd(repo), *args], input=stdin, capture_output=True, env=git_env(),
                              timeout=limit)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} … gave no answer in {int(limit)}s. "
                       "Check your connection or GitHub's status, then try again.") from None
    if check and proc.returncode not in fine:
        raise _failed("git " + " ".join(args), proc.stderr.decode("utf-8", "replace").strip())
    return _decode(proc.stdout)


def repo_root(path: Path) -> Path | None:
    proc = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip())


def rev_parse(repo: Path, rev: str) -> str:
    return git(repo, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}").strip()


def ref_exists(repo: Path, rev: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}"],
        capture_output=True, timeout=60,
    )
    return proc.returncode == 0


def default_base(repo: Path) -> str:
    sym = git(repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", check=False).strip()
    if sym:
        return sym.replace("refs/remotes/", "")
    for cand in ("origin/main", "origin/master", "main", "master"):
        if ref_exists(repo, cand):
            return cand
    raise GitError("Could not guess the base branch. Pass --base.")


def remote_slug(repo: Path) -> str | None:
    """owner/repo of the origin remote, if it is on GitHub."""
    url = git(repo, "remote", "get-url", "origin", check=False).strip()
    m = re.search(r"github\.com[:/]([^/]+)/(.+?)(?:\.git)?/?$", url)
    return f"{m.group(1)}/{m.group(2)}" if m else None


# ---------------------------------------------------------------- diff


@dataclass
class FileChange:
    old_path: str | None  # None when the file is new
    new_path: str | None  # None when the file is deleted
    added: int = 0
    deleted: int = 0
    binary: bool = False

    @property
    def path(self) -> str:
        return self.new_path or self.old_path or ""


def changed_files(repo: Path, base: str, head: str) -> list[FileChange]:
    out = git(repo, "diff", "-M", "--numstat", "-z", "--end-of-options", base, head)
    # -z numstat: "add\tdel\tpath\0" or, for renames, "add\tdel\t\0old\0new\0"
    parts = out.split("\0")
    changes: list[FileChange] = []
    i = 0
    while i < len(parts):
        rec = parts[i]
        if not rec:
            i += 1
            continue
        add, dele, path = rec.split("\t", 2)
        binary = add == "-"
        if path == "":
            old, new = parts[i + 1], parts[i + 2]
            i += 3
        else:
            old = new = path
            i += 1
        changes.append(
            FileChange(old, new, 0 if binary else int(add), 0 if binary else int(dele), binary)
        )
    # Mark created / removed files.
    status = git(repo, "diff", "-M", "--name-status", "-z", "--end-of-options", base, head).split("\0")
    created, removed = set(), set()
    j = 0
    while j < len(status):
        code = status[j]
        if not code:
            j += 1
            continue
        if code.startswith(("R", "C")):
            j += 3
            continue
        path = status[j + 1]
        if code == "A":
            created.add(path)
        elif code == "D":
            removed.add(path)
        j += 2
    for c in changes:
        if c.new_path in created:
            c.old_path = None
        if c.old_path in removed:
            c.new_path = None
    return changes


# ---------------------------------------------------------------- blobs


def tree_blobs(repo: Path, rev: str) -> dict[str, str]:
    """Path -> blob id of the regular files at rev, symlinks and unusual names left out.
    (No --long: in a blobless clone that would fetch every blob.)"""
    out = git(repo, "ls-tree", "-r", "-z", "--end-of-options", rev)
    blobs = {}
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, path = rec.split("\t", 1)
        mode, kind, sha = meta.split()
        if kind == "blob" and mode != "120000" and not unusual(path):  # skip symlinks
            blobs[path] = sha
    return blobs


def list_tree(repo: Path, rev: str) -> list[str]:
    return list(tree_blobs(repo, rev))


@dataclass
class BlobReader:
    """Reads many blobs through one `git cat-file --batch` process, by blob id: a request is a 40-character
    hex line, so no file name (newlines included) can split it into two."""

    repo: Path
    _proc: subprocess.Popen | None = field(default=None, init=False)
    _trees: dict = field(default_factory=dict, init=False)

    def __enter__(self):
        self._proc = subprocess.Popen(
            [*git_cmd(self.repo), "cat-file", "--batch"],  # may fetch a missing blob, so it signs in too
            env=git_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        return self

    def __exit__(self, *exc):
        if self._proc:
            with contextlib.suppress(OSError):
                self._proc.stdin.close()
            try:
                self._proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    def read(self, rev: str, path: str) -> bytes | None:
        assert self._proc and self._proc.stdin and self._proc.stdout
        if rev not in self._trees:
            self._trees[rev] = tree_blobs(self.repo, rev)
        sha = self._trees[rev].get(path)
        if sha is None or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            return None
        self._proc.stdin.write(f"{sha}\n".encode())
        self._proc.stdin.flush()
        header = self._proc.stdout.readline().decode("ascii", "replace").strip()
        if header.endswith("missing") or header.endswith("ambiguous") or not header:
            return None
        size = int(header.split()[-1])
        data = self._proc.stdout.read(size)
        self._proc.stdout.read(1)  # trailing newline
        return data


# ---------------------------------------------------------------- GitHub


PR_URL = re.compile(r"github\.com/([^/]+)/([^/]+)/pull/(\d+)")


@dataclass
class PullRequest:
    number: int
    title: str
    url: str
    author: str
    base_ref: str
    head_ref: str
    slug: str
    base_oid: str = ""
    merge_oid: str = ""


def have_gh() -> bool:
    return shutil.which("gh") is not None


def pr_info(number: int, slug: str | None, repo: Path | None) -> PullRequest:
    if not have_gh():
        raise GitError("The GitHub CLI (gh) is needed to read a pull request. Install it, or pass --base/--head.")
    args = ["gh", "pr", "view", str(number), "--json", "number,title,url,author,baseRefName,headRefName,baseRefOid,mergeCommit"]
    if slug:
        args += ["-R", slug]
    data = json.loads(run(args, cwd=repo, timeout=GH_TIMEOUT))
    url = data["url"]
    m = PR_URL.search(url)
    return PullRequest(
        number=data["number"],
        title=data["title"],
        url=url,
        author=(data.get("author") or {}).get("login", ""),
        base_ref=data["baseRefName"],
        head_ref=data["headRefName"],
        slug=f"{m.group(1)}/{m.group(2)}" if m else (slug or ""),
        base_oid=data.get("baseRefOid") or "",
        merge_oid=(data.get("mergeCommit") or {}).get("oid", ""),
    )


def ensure_clone(slug: str, cache: Path) -> Path:
    if not SLUG.match(slug):
        raise GitError(f"{slug!r} does not look like a GitHub owner/repo.")
    dest = cache / slug
    if (dest / ".git").exists() or (dest / "HEAD").exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Blobless clone: history and trees now, file contents on demand.
    run(["gh", "repo", "clone", slug, str(dest), "--", "--filter=blob:none", "--quiet", "--no-checkout"],
        timeout=NETWORK_TIMEOUT)
    return dest


def prefetch(repo: Path, rev: str) -> None:
    """In the blobless cache clone, download rev's missing blobs in one batch, by id. Nothing is checked
    out, so no file of the PR's is written to disk and no checkout filter (git-lfs) runs."""
    listing = git(repo, "rev-list", "--objects", "--missing=print", "--end-of-options", rev)
    missing = [line[1:].strip() for line in listing.splitlines() if line.startswith("?")]
    if missing:
        git(repo, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
            "--filter=blob:none", "--stdin", "origin", stdin="\n".join(missing).encode(), check=False)


def fetch_pr_refs(repo: Path, pr: PullRequest) -> tuple[str, str]:
    """Fetch the PR head and its base branch into refs/prmap/ (never touches branches)."""
    ns = f"refs/prmap/pr-{pr.number}"
    git(repo, "fetch", "--quiet", "--no-tags", "origin", f"+refs/pull/{pr.number}/head:{ns}/head")
    try:
        git(repo, "fetch", "--quiet", "--no-tags", "origin", f"+refs/heads/{pr.base_ref}:{ns}/base")
    except GitError:
        # The base branch is gone (deleted after merge): use the base commit GitHub recorded.
        if not pr.base_oid:
            raise
        if not ref_exists(repo, pr.base_oid):
            git(repo, "fetch", "--quiet", "--no-tags", "origin", pr.base_oid)
        git(repo, "update-ref", f"{ns}/base", pr.base_oid)
    # A PR merged with a merge commit is already inside today's base, which would show an
    # empty diff. Fall back to the base as it was when the PR was merged.
    for fallback in (pr.base_oid, f"{pr.merge_oid}^1" if pr.merge_oid else ""):
        if not fallback or not is_ancestor(repo, f"{ns}/head", f"{ns}/base"):
            break
        oid = fallback.removesuffix("^1")
        if not ref_exists(repo, oid):
            git(repo, "fetch", "--quiet", "--no-tags", "origin", oid, check=False)
        if ref_exists(repo, fallback):
            git(repo, "update-ref", f"{ns}/base", rev_parse(repo, fallback))
    return f"{ns}/base", f"{ns}/head"


def drop_pr_refs(repo: Path, pr: PullRequest) -> None:
    """Remove refs/prmap/pr-N/* so a repo of the user's own does not keep them (and their objects)."""
    for side in ("head", "base"):
        git(repo, "update-ref", "-d", f"refs/prmap/pr-{pr.number}/{side}", check=False)


def is_ancestor(repo: Path, a: str, b: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", "--end-of-options", a, b],
                          capture_output=True, timeout=NETWORK_TIMEOUT).returncode == 0
