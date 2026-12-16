"""Git Operations after this run's own Merge & Import.

Run on a real cluster: Merge & Import merged the PR and imported. The page drawn after it compares
the bundle with main again, finds them identical, and said "Already on main, nothing left to
commit ... Normally this means an earlier run today already committed this exact content", which
read as if the run had done nothing. It was this run's merge.
"""
import hashlib

import services.git_client as gcm
from services.tml_transformer import items_to_files
from validation_page import FakeGit, Page, dry_run_state


def _sig(items):
    return hashlib.md5("\n".join(sorted(i.get("edoc", "") for i in items)).encode()).hexdigest()


def _after_import(tmp_path, monkeypatch, merged):
    """merged: "this" = this run merged this bundle, "other" = a merge of another bundle, None."""
    s = dry_run_state()
    sig = _sig(s["transformed_items"])
    s.update({"step": 4, "max_step": 5, "validation_errors": [],
              "validation_ok": [{"name": "fact_sales", "status": "OK"}],
              "import_phase": "complete", "import_results": [{"name": "fact_sales",
                                                              "status": "OK"}],
              "_import_bundle_sig": sig, "_pr_bundle_sig": sig,
              "pr_url": "https://github.com/owner/repo/pull/9"})
    if merged:
        s["_merged_bundle_sig"] = sig if merged == "this" else "sig-of-another-bundle"
    page = Page(tmp_path, monkeypatch, state=s)
    files = items_to_files(s["transformed_items"])

    class MainMatches(FakeGit):                              # main now holds exactly this bundle
        def get_tml_files(self, team, branch=None):
            return dict(files)
    monkeypatch.setattr(gcm, "GitClient", MainMatches)
    return page.run()


def _banner(p):
    return " ".join(e.value for e in p.at.success)


def test_after_this_runs_merge_it_says_this_run_merged(tmp_path, monkeypatch):
    p = _after_import(tmp_path, monkeypatch, merged="this")
    text = _banner(p)
    assert "Merged into `main` by this run." in text
    assert "https://github.com/owner/repo/pull/9" in text
    assert "nothing left to commit" not in text and "earlier run" not in text
    assert "Import complete." in text


def test_main_already_matching_without_a_merge_still_says_an_earlier_run(tmp_path, monkeypatch):
    p = _after_import(tmp_path, monkeypatch, merged=None)
    assert "nothing left to commit" in _banner(p)
    assert "by this run" not in _banner(p)


def test_a_merge_of_a_different_bundle_does_not_count(tmp_path, monkeypatch):
    p = _after_import(tmp_path, monkeypatch, merged="other")
    assert "nothing left to commit" in _banner(p)
