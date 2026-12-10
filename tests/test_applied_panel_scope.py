"""The "Applied from this team's earlier runs" panel shows only this promotion's tables.

The team remembers choices for every model it has promoted. The panel listed all of them, so a
3-table promotion said "2 choice(s)" when one applied, and its "Forget these and start fresh"
wiped the team's choices for models this run never showed.
"""
import json

from validation_page import Page, dry_run_state

HERE, ELSEWHERE = "fact_sales::region", "elsewhere_table::gone_col"


def _page(tmp_path, monkeypatch):
    s = dry_run_state()
    s["skip_columns"] = {HERE, ELSEWHERE}
    s["dropped_col_names"] = {HERE, ELSEWHERE}
    s["realign_types"] = {"elsewhere_table::amount": "INT64"}
    s["_choices_remembered"] = {"drop_columns": [ELSEWHERE, HERE],
                                "realign_types": {"elsewhere_table::amount": "INT64"},
                                "recase_source": {}, "recase_target": {}}
    s["_choices_loaded_for"] = "Example Team"
    p = Page(tmp_path, monkeypatch, state=s)

    def _export(ids):
        # A forget rebuilds the bundle from the source. Stop there, the way a dropped
        # connection does, so the test reads the choices the click left behind.
        raise ConnectionError("rebuild recorded")
    p.source.export_tml = _export
    return p.run()


def _panel(p):
    labels = [e.label for e in p.at.expander if "Applied from this team" in (e.label or "")]
    return labels[0] if labels else None


def test_the_panel_counts_only_this_promotions_choices(tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch)
    assert _panel(p) == "Applied from this team's earlier runs: 1 choice(s)"
    assert "Drop `fact_sales.region`" in p.texts()
    assert "elsewhere_table" not in p.texts()


def test_forget_keeps_the_choices_for_other_tables(tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch)
    p.button("forget_choices_validate").click()
    p.run()
    assert p.state("skip_columns") == {ELSEWHERE}
    assert p.state("realign_types") == {"elsewhere_table::amount": "INT64"}
    assert p.state("_choices_remembered")["drop_columns"] == [ELSEWHERE]
    p.run()   # the next run finishes the page and saves the team's choices
    saved = json.loads((p.dir / "config" / "choices.local.json").read_text())
    team = saved["Example Team"]
    assert team["drop_columns"] == [ELSEWHERE]
    assert team["realign_types"] == {"elsewhere_table::amount": "INT64"}
