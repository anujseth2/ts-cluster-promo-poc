"""L1: a column drop that cuts every join of the fact must never drop the fact.

Dropping a join key splits a model in two. Before this, every table left with no join was called
"disconnected", so when all of the fact's joins used the dropped key, the fact was flagged with the
dim, pre-ticked, and pruned with it: the model lost everything. The part to keep is the one holding
the fact, read from join cardinality, which ThoughtSpot writes on every join it exports from
whichever end declares it (ps-internal 2026-12-07: the fact declaring MANY_TO_ONE to its dims, and
The customer's Bookings Model, where each dim declares ONE_TO_MANY to the fact).
"""
import json

from services.import_diagnostics import (
    confirmed_table_drops, drop_columns, fact_entries, table_cleanup_findings)
from services.joins import join_key_impact


def _table(name, *cols):
    return {"edoc": json.dumps({"table": {"name": name, "columns": [
        {"name": c, "db_column_name": c} for c in cols]}})}


def _model(model_tables, columns):
    return {"edoc": json.dumps({"model": {"name": "JK", "model_tables": model_tables,
                                          "columns": columns}})}


def _m2o(on, with_):
    return {"with": with_, "on": on, "type": "INNER", "cardinality": "MANY_TO_ONE"}


def _o2m(on, with_):
    return {"with": with_, "on": on, "type": "INNER", "cardinality": "ONE_TO_MANY"}


CUST_ON = "[jk_sales::customerID] = [jk_customers::customerID]"
COLS = [{"name": "Total Price", "column_id": "jk_sales::totalPrice"},
        {"name": "Customer State", "column_id": "jk_customers::state"}]
TABLES = [_table("jk_sales", "customerID", "franchiseID", "totalPrice"),
          _table("jk_customers", "customerID", "state")]

# The fact declares the join (the shape the cluster exported for "JK Fact-side Model").
FACT_SIDE = [_model([{"name": "jk_sales", "joins": [_m2o(CUST_ON, "jk_customers")]},
                     {"name": "jk_customers"}], COLS)] + TABLES
# The dim declares it (the customer's Bookings Model).
DIM_SIDE = [_model([{"name": "jk_sales"},
                    {"name": "jk_customers", "joins": [_o2m(CUST_ON, "jk_sales")]}], COLS)] + TABLES

FR_ON = "[jk_sales::franchiseID] = [jk_franchise::franchiseID]"
# The fact's only joins are to two aliases of one dim, both on franchiseID.
ALIASES_ONLY = [_model([
    {"name": "jk_sales", "joins": [_m2o(FR_ON, "jk_franchise (east)"),
                                   _m2o(FR_ON, "jk_franchise (west)")]},
    {"name": "jk_franchise", "alias": "jk_franchise (east)"},
    {"name": "jk_franchise", "alias": "jk_franchise (west)"}],
    [{"name": "Total Price", "column_id": "jk_sales::totalPrice"},
     {"name": "East", "column_id": "jk_franchise (east)::name"}])] + [
    _table("jk_sales", "customerID", "franchiseID", "totalPrice"),
    _table("jk_franchise", "franchiseID", "name")]


def _node(items):
    return json.loads(items[0]["edoc"])["model"]


def test_the_fact_is_read_from_either_join_shape():
    assert fact_entries(_node(FACT_SIDE)) == {"jk_sales"}
    assert fact_entries(_node(DIM_SIDE)) == {"jk_sales"}
    assert fact_entries(_node(ALIASES_ONLY)) == {"jk_sales"}


def test_dropping_the_only_join_key_cuts_off_the_dim_not_the_fact():
    for items in (FACT_SIDE, DIM_SIDE):
        for key in ("jk_customers::customerID", "jk_sales::customerID"):
            fixed, _ = drop_columns(items, {key})
            assert {f["table"] for f in table_cleanup_findings(fixed, items)} == {"jk_customers"}
            assert set(confirmed_table_drops(items, items, {key})) == {"jk_customers"}
            assert join_key_impact(items, {key})[0]["cut_off_tables"] == ["jk_customers"]


def test_a_fact_whose_every_join_used_the_key_is_kept():
    fixed, _ = drop_columns(ALIASES_ONLY, {"jk_sales::franchiseID"})
    assert {f["table"] for f in table_cleanup_findings(fixed, ALIASES_ONLY)} == {"jk_franchise"}
    assert set(confirmed_table_drops(ALIASES_ONLY, ALIASES_ONLY, {"jk_sales::franchiseID"})) \
        == {"jk_franchise"}


def test_emptying_the_only_dim_keeps_the_fact():
    got = confirmed_table_drops(FACT_SIDE, FACT_SIDE,
                                {"jk_customers::customerID", "jk_customers::state"})
    assert {k: f["reason"] for k, f in got.items()} == {"jk_customers": "empty"}


def test_a_snowflake_branch_cut_from_the_fact_goes_together_and_the_fact_stays():
    # fact -> dim -> subdim. Dropping the fact's key to dim leaves the fact on its own and dim
    # still joined to subdim. The branch is what the drop cut off, not the fact.
    mts = [{"name": "f", "joins": [_m2o("[f::d] = [dim::d]", "dim")]},
           {"name": "dim", "joins": [_m2o("[dim::s] = [sub::s]", "sub")]},
           {"name": "sub"}]
    items = [_model(mts, [{"name": "V", "column_id": "f::v"}, {"name": "S", "column_id": "sub::n"}]),
             _table("f", "d", "v"), _table("dim", "d", "s"), _table("sub", "s", "n")]
    fixed, _ = drop_columns(items, {"f::d"})
    assert {f["table"] for f in table_cleanup_findings(fixed, items)} == {"dim", "sub"}
    assert set(confirmed_table_drops(items, items, {"f::d"})) == {"dim", "sub"}
    assert join_key_impact(items, {"f::d"})[0]["cut_off_tables"] == ["dim", "sub"]
