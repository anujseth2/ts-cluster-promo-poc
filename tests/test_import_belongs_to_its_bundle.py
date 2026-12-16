"""Git Operations after the bundle changed since the last import.

Run on a real cluster: a model was promoted and imported, then a column was skipped on TML
Validation and the promotion re-validated clean. Git Operations committed the changed bundle and
opened a new pull request, but showed the earlier run's "Import complete." with no import button,
and its Next opened the earlier run's results, so the change could not be imported.
"""
import hashlib

from validation_page import Page, dry_run_state

OLD_RESULTS = [{"name": "fact_sales", "status": "OK"}]


def _sig(items):
    return hashlib.md5("\n".join(sorted(i.get("edoc", "") for i in items)).encode()).hexdigest()


def _git_ops(tmp_path, monkeypatch, imported_sig):
    s = dry_run_state()
    s.update({"step": 4, "max_step": 5, "validation_errors": [],
              "validation_ok": [{"name": "fact_sales", "status": "OK"}],
              "import_phase": "complete", "import_results": OLD_RESULTS,
              "recon_report": [{"object": "fact_sales"}]})
    if imported_sig is not None:
        s["_import_bundle_sig"] = s["_pr_bundle_sig"] = imported_sig
    return Page(tmp_path, monkeypatch, state=s).run()


def test_a_changed_bundle_is_offered_for_import_again(tmp_path, monkeypatch):
    p = _git_ops(tmp_path, monkeypatch, imported_sig="sig-of-the-bundle-imported-before")
    assert "Import complete." not in p.texts()
    assert p.state("import_phase") is None and p.state("import_results") is None
    assert p.state("recon_report") is None
    assert p.button(key="next_4").disabled, "Next must not open the earlier run's results"


def test_the_same_bundle_keeps_its_import(tmp_path, monkeypatch):
    p = _git_ops(tmp_path, monkeypatch, imported_sig=_sig(dry_run_state()["transformed_items"]))
    assert "Import complete." in p.texts()
    assert p.state("import_results") == OLD_RESULTS
    assert not p.button(key="next_4").disabled
