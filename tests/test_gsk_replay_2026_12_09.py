"""GSK 2026-12-09, Source Of Business on gsk-dev to gsk-test.

The operator left out dim_launch_date_alignment_sob.week_id. The model uses that table twice, as
`(Monthly)` and `(weekly)`, and only the `(weekly)` alias joins the fact on Week_ID. The drop removed
that join, but the table stayed joined through `(Monthly)`, so the table-level checks found nothing
to prune and `(weekly)` sat in the model with no join. ThoughtSpot refused the model with an unnamed
"Schema validation failed", every file validated on its own, and the refused model could not replace
the target's copy, which kept blocking the column (14544).

The model shape is the one captured from GSK's logs on 2026-11-06 (test_gsk_replay_2026_11_06).
"""
import json

from services.import_diagnostics import (
    _reachable_entries, confirmed_table_drops, cut_off_aliases, drop_columns, fact_entries,
    prune_tables_whole, table_cleanup_findings,
)
from services.joins import join_key_impact
from tests.test_gsk_replay_2026_11_06 import DIM, FACT, MODEL

WEEKLY = DIM + " (weekly)"
MONTHLY = DIM + " (Monthly)"
DROP = DIM + "::week_id"
DIM_TABLE = {"guid": "d1", "obj_id": DIM + "_tbl", "table": {
    "name": DIM, "db": "hive_metastore", "schema": "us_speciality_analytics", "db_table": DIM,
    "columns": [{"name": n, "db_column_name": n, "properties": {"column_type": "ATTRIBUTE"}}
                for n in ("445_MONTH_ID", "Week_ID", "DIAGNOSIS", "LAUNCH_MONTH_NUMBER",
                          "LAUNCH_WEEK_NUMBER")]}}


def _items():
    return [{"edoc": json.dumps(MODEL)}, {"edoc": json.dumps(DIM_TABLE)}]


def _model(items):
    return next(json.loads(i["edoc"])["model"] for i in items if "model" in json.loads(i["edoc"]))


def test_the_drop_leaves_the_weekly_alias_with_no_join():
    fixed, man = drop_columns(_items(), {DROP})
    assert man["joins"] == 1
    model = _model(fixed)
    weekly = next(mt for mt in model["model_tables"] if mt.get("alias") == WEEKLY)
    assert not weekly.get("joins")
    assert cut_off_aliases(model, {FACT}) == {WEEKLY.lower(): DIM}


def test_the_cut_off_alias_is_reported_on_its_own_and_the_table_is_not():
    fixed, _ = drop_columns(_items(), {DROP})
    found = table_cleanup_findings(fixed, _items())
    assert [(f["table"], f.get("alias_of"), f["reason"]) for f in found] == \
        [(WEEKLY, DIM, "disconnected")]


def test_without_the_source_the_alias_is_still_found():
    fixed, _ = drop_columns(_items(), {DROP})
    assert [f["table"] for f in table_cleanup_findings(fixed)] == [WEEKLY]


def test_the_drop_is_confirmed_to_cut_off_the_alias_so_it_is_pre_ticked():
    assert set(confirmed_table_drops(_items(), _items(), {DROP})) == {WEEKLY.lower()}


def test_pruning_the_alias_keeps_the_table_and_its_other_alias():
    fixed, _ = drop_columns(_items(), {DROP})
    cut = {f["table"] for f in table_cleanup_findings(fixed, _items())}
    pruned, summary = prune_tables_whole(fixed, cut)
    model = _model(pruned)
    left = json.dumps(model)
    assert WEEKLY not in left, left                       # no entry, column or formula refers to it
    assert [mt.get("alias") or mt["name"] for mt in model["model_tables"]] == \
        [FACT, "dim_sob_weekly_monthly (weekly)", MONTHLY]
    monthly = next(mt for mt in model["model_tables"] if mt.get("alias") == MONTHLY)
    assert len(monthly["joins"]) == 1                     # the Monthly join is untouched
    assert {c["name"] for c in model["columns"]} == \
        {"Diagnosis Category", "Total Rx Weekly", "Week", "Launch Month Number"}
    assert not model.get("formulas")                      # Launch Gap was built on the weekly alias
    assert summary["tables"] == 1
    # The table's own TML stays: the Monthly alias still uses it, with Week_ID left out.
    tables = [json.loads(i["edoc"])["table"] for i in pruned if "table" in json.loads(i["edoc"])]
    assert [t["name"] for t in tables] == [DIM]
    assert "Week_ID" not in {c["name"] for c in tables[0]["columns"]}


def test_after_the_prune_every_entry_reaches_the_fact():
    fixed, _ = drop_columns(_items(), {DROP})
    pruned, _ = prune_tables_whole(fixed, {f["table"] for f in table_cleanup_findings(fixed, _items())})
    model = _model(pruned)
    ids = {(mt.get("alias") or mt["name"]).lower() for mt in model["model_tables"]}
    assert _reachable_entries(model, fact_entries(MODEL["model"])) == ids
    assert table_cleanup_findings(pruned, _items()) == []


def test_put_back_finds_the_alias_it_cut_off():
    (impact,) = join_key_impact(_items(), {DROP})
    assert WEEKLY in impact["cut_off"]


def test_a_key_in_both_alias_joins_still_prunes_the_whole_table():
    """The 2026-11-06 case is unchanged: both aliases lose their joins, so the table goes whole."""
    fixed, _ = drop_columns(_items(), {FACT + "::diagnosis_category"})
    found = table_cleanup_findings(fixed, _items())
    assert [(f["table"], f.get("alias_of")) for f in found] == [(DIM, None)]
    assert set(confirmed_table_drops(_items(), _items(), {FACT + "::diagnosis_category"})) == {DIM}
