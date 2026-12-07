"""L1: services/version_info — reading the running version without git on the PATH."""
import services.version_info as vi


def _no_git(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(vi, "_git", boom)


def test_reads_a_loose_branch_ref(tmp_path, monkeypatch):
    _no_git(monkeypatch)
    g = tmp_path / ".git"
    (g / "refs" / "heads").mkdir(parents=True)
    (g / "HEAD").write_text("ref: refs/heads/main\n")
    (g / "refs" / "heads" / "main").write_text("82bf6e1aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n")
    info = vi.version_info(tmp_path)
    assert (info["branch"], info["sha"]) == ("main", "82bf6e1")
    assert vi.version_label(info) == "main · 82bf6e1"


def test_reads_a_packed_ref(tmp_path, monkeypatch):
    _no_git(monkeypatch)
    g = tmp_path / ".git"
    g.mkdir()
    (g / "HEAD").write_text("ref: refs/heads/main\n")
    (g / "packed-refs").write_text("# pack-refs with: peeled\n"
                                   "5768a95bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb refs/heads/main\n")
    assert vi.version_info(tmp_path)["sha"] == "5768a95"


def test_reads_a_worktree_through_its_gitdir_file(tmp_path, monkeypatch):
    _no_git(monkeypatch)
    common = tmp_path / "repo" / ".git"
    wt_dir = common / "worktrees" / "wt"
    wt_dir.mkdir(parents=True)
    (common / "refs" / "heads" / "feat").mkdir(parents=True)
    (common / "refs" / "heads" / "feat" / "x").write_text("53524c1ccccccccccccccccccccccccccccccccc\n")
    (wt_dir / "HEAD").write_text("ref: refs/heads/feat/x\n")
    (wt_dir / "commondir").write_text("../..\n")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {wt_dir}\n")
    info = vi.version_info(wt)
    assert (info["branch"], info["sha"]) == ("feat/x", "53524c1")


def test_a_downloaded_copy_says_why_it_has_no_version(tmp_path, monkeypatch):
    _no_git(monkeypatch)
    label = vi.version_label(vi.version_info(tmp_path))
    assert label.startswith("Version unknown") and "not a git checkout" in label


# ── The release tag on the running commit ─────────────────────────────────────────────────────

def _repo_with_commit(tmp_path):
    import subprocess
    run = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], check=True,
                                    capture_output=True, text=True)
    run("init", "-q", "-b", "main")
    run("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
        "--allow-empty", "-m", "first")
    return run


def test_git_shows_the_release_tag_first(tmp_path):
    run = _repo_with_commit(tmp_path)
    run("tag", "v1.0.0")
    info = vi.version_info(tmp_path)
    assert info["tag"] == "v1.0.0"
    assert vi.version_label(info).startswith("v1.0.0 · main · ")


def test_git_reads_an_annotated_tag_too(tmp_path):
    run = _repo_with_commit(tmp_path)
    run("-c", "user.name=t", "-c", "user.email=t@example.invalid", "tag", "-a", "v1.0.0",
        "-m", "release")
    assert vi.version_info(tmp_path)["tag"] == "v1.0.0"


def test_git_between_releases_shows_no_tag(tmp_path):
    run = _repo_with_commit(tmp_path)
    run("tag", "v1.0.0")
    run("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
        "--allow-empty", "-m", "after the release")
    info = vi.version_info(tmp_path)
    assert info["tag"] == ""
    assert vi.version_label(info).startswith("main · ")


HEAD_SHA = "f929280aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def _bare_git(tmp_path):
    g = tmp_path / ".git"
    (g / "refs" / "heads").mkdir(parents=True)
    (g / "HEAD").write_text("ref: refs/heads/main\n")
    (g / "refs" / "heads" / "main").write_text(HEAD_SHA + "\n")
    return g


def test_without_git_reads_a_loose_lightweight_tag(tmp_path, monkeypatch):
    _no_git(monkeypatch)
    g = _bare_git(tmp_path)
    (g / "refs" / "tags").mkdir()
    (g / "refs" / "tags" / "v1.0.0").write_text(HEAD_SHA + "\n")
    assert vi.version_label(vi.version_info(tmp_path)) == "v1.0.0 · main · f929280"


def test_without_git_reads_a_packed_annotated_tag(tmp_path, monkeypatch):
    _no_git(monkeypatch)
    g = _bare_git(tmp_path)
    (g / "packed-refs").write_text("# pack-refs with: peeled fully-peeled sorted\n"
                                   "1111111bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb refs/tags/v0.9.0\n"
                                   "2222222ccccccccccccccccccccccccccccccccc refs/tags/v1.0.0\n"
                                   f"^{HEAD_SHA}\n")
    assert vi.version_info(tmp_path)["tag"] == "v1.0.0"


def test_without_git_a_tag_on_another_commit_is_not_shown(tmp_path, monkeypatch):
    _no_git(monkeypatch)
    g = _bare_git(tmp_path)
    (g / "refs" / "tags").mkdir()
    (g / "refs" / "tags" / "v0.9.0").write_text("1111111bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n")
    assert vi.version_info(tmp_path)["tag"] == ""
