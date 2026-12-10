"""Put back on TML Validation lists only columns on this promotion's tables.

The team remembers drops for every model it has promoted. Listing all of them offered a Put back
for tables this promotion doesn't include, which changes nothing here and quietly changed the
team's choice for another model. A column is put back for the whole team, because every model
the team promotes on that table shares it.
"""
from validation_page import Page, dry_run_state


def _page(tmp_path, monkeypatch):
    s = dry_run_state()
    s["skip_columns"] = {"fact_sales::region", "elsewhere_table::gone_col"}
    s["dropped_col_names"] = set(s["skip_columns"])
    return Page(tmp_path, monkeypatch, state=s).run()


def test_only_this_promotions_columns_are_offered(tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch)
    assert p.button("putback::fact_sales::region") is not None
    assert p.button("putback::elsewhere_table::gone_col") is None
    assert "Left out of this promotion:** 1 column(s)" in p.texts() or \
        "Left out of this promotion: 1 column(s)" in p.texts()


def test_the_page_says_a_put_back_is_for_the_whole_team(tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch)
    assert "brings it back for the whole team" in p.texts()


def test_putting_back_keeps_the_other_tables_remembered_drop(tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch)

    def _export(ids):
        # The put back rebuilds the bundle from the source. Stop there, the way a dropped
        # connection does, so the test reads the choice the click left behind.
        raise ConnectionError("rebuild recorded")
    p.source.export_tml = _export
    p.button("putback::fact_sales::region").click()
    p.run()
    assert p.state("skip_columns") == {"elsewhere_table::gone_col"}
