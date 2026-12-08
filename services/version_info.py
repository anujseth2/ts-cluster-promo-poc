"""Which version of the tool is running: branch, commit and commit date.

Shown in the app so a screenshot answers "is this machine on the latest?". Asks git first; if git
isn't on the PATH, reads the checkout's .git folder directly (branch and commit only).
"""
import subprocess
from pathlib import Path


def _git(repo: Path, *args) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                         timeout=5, check=True)
    return out.stdout.strip()


def _git_dir(repo: Path):
    """(git dir, common dir) for a checkout or a worktree, or (None, None)."""
    dot = repo / ".git"
    if dot.is_dir():
        return dot, dot
    if dot.is_file():
        line = dot.read_text(encoding="utf-8").strip()
        if line.startswith("gitdir:"):
            gd = (repo / line.split(":", 1)[1].strip()).resolve()
            common = gd
            cf = gd / "commondir"
            if cf.is_file():
                common = (gd / cf.read_text(encoding="utf-8").strip()).resolve()
            return gd, common
    return None, None


def _read_ref(common: Path, ref: str) -> str:
    loose = common / ref
    if loose.is_file():
        return loose.read_text(encoding="utf-8").strip()
    packed = common / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref:
                return parts[0]
    return ""


def _tags_at(common: Path, sha: str) -> list:
    """Tags pointing at commit `sha`, read from the .git folder: loose refs/tags/* holding the
    commit itself (a lightweight tag, which is what a GitHub release makes), and packed-refs,
    where an annotated tag's commit is on the "^" line after it."""
    found = []
    tags_dir = common / "refs" / "tags"
    if tags_dir.is_dir():
        for p in tags_dir.rglob("*"):
            if p.is_file() and p.read_text(encoding="utf-8").strip() == sha:
                found.append(p.relative_to(tags_dir).as_posix())
    packed = common / "packed-refs"
    if packed.is_file():
        last = None
        for line in packed.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if line.startswith("^"):
                if last and line[1:].strip() == sha:
                    found.append(last)
                continue
            last = None
            if len(parts) == 2 and parts[1].startswith("refs/tags/"):
                last = parts[1][len("refs/tags/"):]
                if parts[0] == sha:
                    found.append(last)
    return sorted(set(found))


def version_info(repo) -> dict:
    """{"tag", "branch", "sha", "date", "error"}. Values are "" when unknown; `error` says why.
    `tag` is the release tag on the running commit, "" between releases."""
    repo = Path(repo)
    try:
        sha = _git(repo, "rev-parse", "--short", "HEAD")
        branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        date = _git(repo, "log", "-1", "--format=%cd", "--date=format:%d %b %Y %H:%M")
        try:
            tag = _git(repo, "describe", "--tags", "--exact-match", "HEAD")
        except Exception:
            tag = ""
        return {"tag": tag, "branch": branch, "sha": sha, "date": date, "error": ""}
    except Exception:
        pass
    gd, common = _git_dir(repo)
    if not gd:
        return {"tag": "", "branch": "", "sha": "", "date": "",
                "error": "not a git checkout (a downloaded copy has no version to read)"}
    try:
        head = (gd / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref:"):
            ref = head.split(":", 1)[1].strip()
            branch = ref.rsplit("refs/heads/", 1)[-1]
            sha = _read_ref(common, ref)
        else:
            branch, sha = "(detached)", head
        tags = _tags_at(common, sha) if sha else []
        return {"tag": tags[-1] if tags else "", "branch": branch, "sha": sha[:7], "date": "",
                "error": ""}
    except Exception as e:
        return {"tag": "", "branch": "", "sha": "", "date": "",
                "error": f"couldn't read .git: {e}"}


def version_label(info: dict) -> str:
    if not info.get("sha"):
        return f"Version unknown: {info.get('error') or 'no commit found'}"
    return " · ".join(x for x in (info.get("tag"), info.get("branch"), info.get("sha"),
                                  info.get("date")) if x)
