"""The bundle follows the promotion set chosen on Select Assets.

Run on a test cluster: a model was taken to TML Validation with "Use existing target tables
only", then Select Assets was switched back to "Promote tables". The promotion set read
"Promoting 4 object(s): 0 leaf, 1 model(s), 3 table(s)", but TML Validation still validated the
old bundle, "0 table(s) + 1 model(s) OK", so the tables would not have been promoted. The same
held the other way round: a table taken out of the promotion set kept being promoted, over the
target's copy.
"""
from validation_page import Page, dry_run_state


def _tml_validation(tmp_path, monkeypatch, exported_for, now):
    s = dry_run_state()
    s.update({"selected_ids": list(now)})
    if exported_for is not None:
        s["_export_sel"] = tuple(exported_for)
    p = Page(tmp_path, monkeypatch, state=s)
    exported = []

    def _export(ids):
        # Record what would be exported, then fail the way a dropped connection does: the page
        # stops at "Retry export" instead of running the rest of the export on fake data.
        exported.append(list(ids))
        raise ConnectionError("export recorded")
    p.source.export_tml = _export
    p.run()
    return exported


def test_a_table_put_back_into_the_promotion_set_is_exported(tmp_path, monkeypatch):
    calls = _tml_validation(tmp_path, monkeypatch, exported_for=["m_sales"],
                            now=["m_sales", "t_fact_sales"])
    assert calls == [["m_sales", "t_fact_sales"]]


def test_a_table_taken_out_of_the_promotion_set_is_exported_without_it(tmp_path, monkeypatch):
    calls = _tml_validation(tmp_path, monkeypatch, exported_for=["m_sales", "t_fact_sales"],
                            now=["m_sales"])
    assert calls == [["m_sales"]]


def test_the_same_promotion_set_keeps_its_bundle(tmp_path, monkeypatch):
    assert _tml_validation(tmp_path, monkeypatch, exported_for=["m_sales"], now=["m_sales"]) == []


def test_a_bundle_from_before_the_set_was_recorded_is_kept(tmp_path, monkeypatch):
    assert _tml_validation(tmp_path, monkeypatch, exported_for=None, now=["m_sales"]) == []
