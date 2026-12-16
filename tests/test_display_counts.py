"""Counts and times on Source Audit and TML Validation describe the promotion as it is now.

Seen on a real run: "removed in total" still counted a column that had been put back, the run
log on TML Validation kept the previous promotion's time after a fresh fetch, and Source Audit
said "Read 29 source table(s)" after the promotion set had changed under it.
"""
from validation_page import Page, dry_run_state


def _stop_at_export(p):
    def _export(ids):
        # Stop where the rebuild starts, the way a dropped connection does, so the test reads
        # the state the rebuild started from.
        raise ConnectionError("rebuild recorded")
    p.source.export_tml = _export
    return p


def test_a_rebuild_starts_the_drop_counters_and_the_run_log_again(tmp_path, monkeypatch):
    s = dry_run_state()
    s.update(_conn_dirty=True, dropped_cols_count=7, dropped_vizs_count=2,
             dropped_cascade_names={"fact_sales::region", "Region", "fact_sales::put_back"},
             _last_validate={"ts": "2026-12-10T03:00:00", "files": [], "results": []})
    p = _stop_at_export(Page(tmp_path, monkeypatch, state=s))
    p.run()
    for k in ("dropped_cascade_names", "dropped_cols_count", "dropped_vizs_count",
              "_last_validate"):
        assert p.state(k) is None, k
    assert p.state("skip_columns") == {"fact_sales::region"}, "the chosen drops stay chosen"


def test_no_rebuild_keeps_them(tmp_path, monkeypatch):
    s = dry_run_state()
    s.update(_last_validate={"ts": "2026-12-10T03:00:00", "files": [],
                             "results": [{"name": "fact_sales", "status": "OK", "error": ""}]})
    p = Page(tmp_path, monkeypatch, state=s).run()
    assert p.state("dropped_cascade_names") == {"fact_sales::region", "Region"}
    assert p.state("_last_validate")["ts"] == "2026-12-10T03:00:00"


def _source_audit(tmp_path, monkeypatch, read):
    s = dry_run_state()
    s.update(step=2, max_step=2, _source_col_map=read,
             _source_type_map={t: {} for t in read})
    return Page(tmp_path, monkeypatch, state=s).run()


def test_the_source_read_is_counted_against_this_promotions_tables(tmp_path, monkeypatch):
    p = _source_audit(tmp_path, monkeypatch,
                      {"fact_sales": {"k": "k"}, **{f"old_{n}": {"c": "c"} for n in range(29)}})
    assert "Read 1 of this promotion's 2 source table(s)." in p.texts()
    assert "Not in the last read: 1 table(s). Read again to check them." in p.texts()


def test_a_full_read_says_so_plainly(tmp_path, monkeypatch):
    p = _source_audit(tmp_path, monkeypatch, {"fact_sales": {"k": "k"}, "dim_cust": {"k": "k"}})
    assert "Read 2 of this promotion's 2 source table(s)." in p.texts()
    assert "Not in the last read" not in p.texts()
