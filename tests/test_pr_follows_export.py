"""The reused dev → main PR takes the title and body of the export it now carries.

dev is force-pointed at every export, so when a second team exports before the first team's PR
is merged, the one open PR holds the second team's files. It kept the first team's title, and
the squash commit on main took that title too.
"""
from services.git_client import GitClient


class _PR:
    def __init__(self, title, body):
        self.title, self.body, self.html_url, self.edits = title, body, "https://pr/1", []

    def edit(self, **kw):
        self.edits.append(kw)
        self.title, self.body = kw.get("title", self.title), kw.get("body", self.body)


class _Repo:
    def __init__(self, open_prs):
        self.open_prs, self.created = open_prs, []

    def get_pulls(self, **_kw):
        return list(self.open_prs)

    def create_pull(self, **kw):
        self.created.append(kw)
        return _PR(kw["title"], kw["body"])


def _client(repo):
    c = GitClient.__new__(GitClient)
    c._repo = repo
    return c


def test_a_reused_pr_is_retitled_for_the_team_that_exported_last():
    old_title, old_body = GitClient.pr_text("Team A", "aaa111")
    pr = _PR(old_title, old_body)
    url = _client(_Repo([pr])).create_pr("Team B", "bbb222")
    assert url == "https://pr/1"
    assert pr.title.startswith("[Team B]") and "bbb222" in pr.body and "Team A" not in pr.body


def test_the_same_export_again_leaves_the_pr_alone():
    title, body = GitClient.pr_text("Team A", "aaa111")
    pr = _PR(title, body)
    _client(_Repo([pr])).create_pr("Team A", "aaa111")
    assert pr.edits == []


def test_with_no_open_pr_one_is_opened_with_this_exports_text():
    repo = _Repo([])
    _client(repo).create_pr("Team B", "bbb222")
    assert repo.created[0]["title"].startswith("[Team B]")
    assert "bbb222" in repo.created[0]["body"]
