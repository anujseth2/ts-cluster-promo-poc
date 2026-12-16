"""The team's remembered drops cover every model it has promoted; only this promotion's are used.

Run on a real cluster: a team had 12 remembered drops on another model's tables. Promoting a
5-table model that drops nothing, TML Validation said "12 column(s) dropped", and Git Operations'
"Check the target for dependents" resolved the OTHER model's tables on the target and scanned
their objects, so it could have offered to clean up content this promotion never touches.
"""
from validation_page import Page, dry_run_state, _bundle

OTHER = "other_model_tbl::segment"     # a remembered drop on a table this promotion doesn't have


def _git_ops(tmp_path, monkeypatch, **extra):
    s = dry_run_state()
    s.update({"step": 4, "max_step": 4, "validation_ok": [{"name": "fact_sales", "status": "OK"}],
              "dropped_col_names": {"fact_sales::region", OTHER},
              "skip_columns": {"fact_sales::region", OTHER}})
    s.update(extra)
    p = Page(tmp_path, monkeypatch, state=s)
    asked = []

    def _resolve(names, kind=None):
        asked.append(sorted(names))
        return {}
    p.target._resolve_names_to_ids = _resolve
    return p, asked


def _check(p, asked):
    """The tables the dependents check asked the target to resolve (calls made by the click)."""
    p.run()
    b = p.button(key="chk_tgt_deps")
    assert b is not None, "the dependents check is offered"
    before = len(asked)
    b.click().run()
    calls = asked[before:]
    assert calls, "the check asked the target nothing"
    return calls[0]


def test_the_dependents_check_only_looks_at_this_promotions_tables(tmp_path, monkeypatch):
    p, asked = _git_ops(tmp_path, monkeypatch)
    assert _check(p, asked) == ["fact_sales"]


def test_a_table_pruned_out_of_the_bundle_is_still_checked(tmp_path, monkeypatch):
    # dim_cust left the bundle (pruned) but is in the raw export, so its drop is still this
    # promotion's and its dependents on the target are still looked at.
    p, asked = _git_ops(tmp_path, monkeypatch,
                        transformed_items=[i for i in _bundle(with_region=False)
                                           if i["info"]["name"] != "dim_cust"],
                        prune_tables={"dim_cust"},
                        dropped_col_names={"fact_sales::region", "dim_cust::name", OTHER})
    assert _check(p, asked) == ["dim_cust", "fact_sales"]


def test_without_an_export_to_scope_by_everything_is_checked(tmp_path, monkeypatch):
    p, asked = _git_ops(tmp_path, monkeypatch, _source_raw_items=[])
    assert _check(p, asked) == ["fact_sales", "other_model_tbl"]
