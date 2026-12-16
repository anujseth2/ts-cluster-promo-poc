"""L1: which tables a promotion may drop whole, and which it pre-ticks (customer decision D7).

FACT_SIDE is the model ThoughtSpot exported on ps-internal 2026-12-07 (dev org, "JK Fact-side
Model"): the fact declares its joins, and names the two aliases of the franchise dim in `with`.
ALIAS_SIDE is the other shape it exports, the one the customer's Bookings Model uses: each alias
declares its own join to the fact.
"""
import json

from services.import_diagnostics import (
    confirmed_table_drops, cut_off_by_drops, joined_tables, prune_tables_whole,
    table_cleanup_findings)


def _table(name, *cols):
    return {"edoc": json.dumps({"table": {"name": name, "columns": [
        {"name": c, "db_column_name": c} for c in cols]}})}


def _model(model_tables, columns):
    return {"edoc": json.dumps({"model": {"name": "JK", "model_tables": model_tables,
                                          "columns": columns}})}


COLS = [{"name": "Total Price", "column_id": "jk_sales::totalPrice"},
        {"name": "Customer State", "column_id": "jk_customers::state"},
        {"name": "Franchise East", "column_id": "jk_franchise (east)::name"},
        {"name": "City West", "column_id": "jk_franchise (west)::city"}]
TABLES = [_table("jk_sales", "customerID", "franchiseID", "totalPrice"),
          _table("jk_customers", "customerID", "state"),
          _table("jk_franchise", "franchiseID", "name", "city")]

FACT_SIDE = [_model([
    {"name": "jk_sales", "joins": [
        {"with": "jk_customers", "on": "[jk_sales::customerID] = [jk_customers::customerID]"},
        {"with": "jk_franchise (east)", "on": "[jk_sales::franchiseID] = [jk_franchise::franchiseID]"},
        {"with": "jk_franchise (west)", "on": "[jk_sales::franchiseID] = [jk_franchise::franchiseID]"}]},
    {"name": "jk_customers"},
    {"name": "jk_franchise", "alias": "jk_franchise (east)"},
    {"name": "jk_franchise", "alias": "jk_franchise (west)"}], COLS)] + TABLES

ON = "[jk_franchise::franchiseID] = [jk_sales::franchiseID]"
ALIAS_SIDE = [_model([
    {"name": "jk_sales"},
    {"name": "jk_customers", "joins": [
        {"with": "jk_sales", "on": "[jk_customers::customerID] = [jk_sales::customerID]"}]},
    {"name": "jk_franchise", "alias": "jk_franchise (east)", "joins": [{"with": "jk_sales", "on": ON}]},
    {"name": "jk_franchise", "alias": "jk_franchise (west)", "joins": [{"with": "jk_sales", "on": ON}]},
], COLS)] + TABLES


def _model_node(items):
    return json.loads(items[0]["edoc"])["model"]


def test_a_dim_the_fact_joins_by_alias_is_not_called_disconnected():
    # Before the fix this returned jk_franchise as "disconnected" with nothing dropped, and every
    # automatic prune would have removed it, both aliases and their columns.
    assert table_cleanup_findings(FACT_SIDE) == []
    assert joined_tables(_model_node(FACT_SIDE)) == {"jk_sales", "jk_customers", "jk_franchise"}


def test_both_join_shapes_lose_the_dim_when_its_key_is_dropped():
    for items in (FACT_SIDE, ALIAS_SIDE):
        assert set(confirmed_table_drops(items, items, {"jk_sales::franchiseID"})) == {"jk_franchise"}


def test_a_table_still_joined_through_one_alias_is_not_dropped_whole():
    # Only the east alias loses its join. Dropping the TABLE would take the still-joined west alias
    # with it, so the table is never flagged; the east alias is, on its own (customer run 2026-12-09).
    mts = json.loads(ALIAS_SIDE[0]["edoc"])["model"]["model_tables"]
    mts[2]["joins"] = []
    items = [{"edoc": json.dumps({"model": {"name": "JK", "model_tables": mts,
                                            "columns": COLS}})}] + TABLES
    found = table_cleanup_findings(items)
    assert [(f["table"], f.get("alias_of")) for f in found] == \
        [("jk_franchise (east)", "jk_franchise")]
    pruned, _ = prune_tables_whole(items, {"jk_franchise (east)"})
    left = [mt.get("alias") or mt["name"] for mt in _model_node(pruned)["model_tables"]]
    assert left == ["jk_sales", "jk_customers", "jk_franchise (west)"]
    assert any(json.loads(i["edoc"]).get("table", {}).get("name") == "jk_franchise" for i in pruned)


def test_a_finding_the_planned_drops_do_not_cause_starts_unticked():
    # Validation's copy dropped the key, but on this page the operator realigned it instead, so
    # nothing planned cuts the dim off and it must not be pre-ticked.
    assert confirmed_table_drops(FACT_SIDE, FACT_SIDE, set()) == {}
    assert confirmed_table_drops(FACT_SIDE, FACT_SIDE, {"jk_sales::totalPrice"}) == {}


def test_emptying_a_table_also_confirms_what_only_it_joined():
    # bridge is joined only to jk_customers. Dropping every customer column empties jk_customers,
    # and once that goes, bridge is cut off too. The fact keeps its join to the franchise dim.
    mts = [{"name": "jk_sales", "joins": [{"with": "jk_franchise", "on": ON}]},
           {"name": "jk_franchise"},
           {"name": "jk_customers", "joins": [{"with": "jk_sales",
                                               "on": "[jk_customers::customerID] = [jk_sales::customerID]"}]},
           {"name": "bridge", "joins": [{"with": "jk_customers",
                                         "on": "[bridge::cid] = [jk_customers::customerID]"}]}]
    items = [_model(mts, [{"name": "B", "column_id": "bridge::cid"}]),
             _table("jk_sales", "customerID", "franchiseID"), _table("jk_franchise", "franchiseID"),
             _table("jk_customers", "customerID", "state"),
             _table("bridge", "cid")]
    got = confirmed_table_drops(items, items, {"jk_customers::customerID", "jk_customers::state"})
    assert {k: f["reason"] for k, f in got.items()} == {"jk_customers": "empty", "bridge": "disconnected"}


def test_a_table_never_joined_in_the_source_is_not_counted_as_cut_off():
    mts = [{"name": "a", "joins": [{"with": "b", "on": "[a::k] = [b::k]"}]}, {"name": "b"},
           {"name": "loose"}]
    items = [_model(mts, [])]
    assert cut_off_by_drops(items, items) == set()


def test_a_table_flagged_for_another_reason_is_not_confirmed_by_the_drops():
    # `loose` has no join in the source either, so the cleanup flags it whatever is dropped. The
    # rebuild prunes only what the drops cause, so it stays for the operator to decide.
    mts = [{"name": "a", "joins": [{"with": "b", "on": "[a::k] = [b::k]"}]}, {"name": "b"},
           {"name": "loose"}]
    items = [_model(mts, [{"name": "L", "column_id": "loose::x"}]),
             _table("a", "k", "v"), _table("b", "k"), _table("loose", "x")]
    assert {f["table"] for f in table_cleanup_findings(items)} == {"loose"}
    assert confirmed_table_drops(items, items, {"a::v"}) == {}
