"""A ThoughtSpot SQL View is flagged on Select Assets, where it can still be left out.

Seen on a customer cluster 2026-12-12: a model sat on a SQL View. The walk filed the view among
the tables, so Select Assets listed it as a "table" that would be "pruned out of the model" if
left out, and Next was open. Its TML is `sql_view`, which this tool cannot promote, so the run
only stopped at TML Validation, after obj_id Setup and Source Audit, with the view named as
"of a kind this tool can't promote".
"""
import json

from services.ts_client import TSClient

MODEL = {"guid": "m-1", "obj_id": "peer_model", "model": {
    "name": "Peer Model",
    "model_tables": [{"name": "fact_peer", "joins": [
        {"with": "Peer SQL View", "on": "[fact_peer::k] = [Peer SQL View::k]",
         "type": "INNER", "cardinality": "MANY_TO_ONE"}]},
        {"name": "Peer SQL View"}],
    "columns": [{"name": "Amount", "column_id": "fact_peer::amount"},
                {"name": "Peer Group", "column_id": "Peer SQL View::peer_group"}]}}

SUBTYPES = {"fact_peer": ("t-1", "ONE_TO_ONE_LOGICAL"), "Peer SQL View": ("v-1", "SQL_VIEW")}


def _item(doc, typ):
    return {"info": {"name": doc[typ]["name"], "id": doc["guid"], "type": typ,
                     "status": {"status_code": "OK"}}, "edoc": json.dumps(doc)}


class _Walk(TSClient):
    def __init__(self):
        self.searches = []

    def export_tml(self, ids):
        return [_item(MODEL, "model") for i in ids if i == "m-1"]

    def _resolve_names(self, names, obj_type="LOGICAL_TABLE"):
        return {n: SUBTYPES[n] for n in names if n in SUBTYPES}

    def _post(self, path, body):
        self.searches.append([m["identifier"] for m in body["metadata"]])
        return [{"metadata_id": gid, "metadata_header": {"type": sub}}
                for gid, sub in SUBTYPES.values() if gid in self.searches[-1]]


def test_the_walk_marks_a_sql_view_a_model_sits_on():
    dep = _Walk().resolve_promotion(model_ids=["m-1"])
    assert sorted(dep["table_ids"]) == ["t-1", "v-1"], "it stays in the set, so it can be left out"
    assert dep["sql_views"] == ["v-1"]


def test_a_sql_view_picked_directly_is_marked_too():
    w = _Walk()
    dep = w.resolve_promotion(table_ids=["v-1", "t-1"])
    assert dep["sql_views"] == ["v-1"]
    assert w.searches == [["v-1", "t-1"]], "one lookup for all the picked tables"


def _select_assets(tmp_path, monkeypatch, on_target):
    from validation_page import Page
    p = Page(tmp_path, monkeypatch, state={
        "step": 0, "max_step": 0,
        "assets": [{"id": "m-1", "name": "Peer Model", "type": "MODEL", "author": "someone",
                    "modified": "2026-12-01", "created": "2026-01-01", "tags": "",
                    "obj_id": "peer_model"}],
        "selected_asset_ids": {"m-1"}})
    p.source.resolve_promotion = lambda *a, **k: {
        "leaf_ids": [], "model_ids": ["m-1"], "table_ids": ["t-1", "v-1"],
        "model_map": {}, "table_map": {"fact_peer": "t-1", "Peer SQL View": "v-1"},
        "missing_models": [], "missing_tables": [], "leaf_items": [],
        "model_items": [_item(MODEL, "model")], "export_errors": [], "sql_views": ["v-1"]}
    p.source.table_connections = lambda *a, **k: {}
    p.source.table_coords = lambda *a, **k: {}
    p.target._resolve_names_to_ids = lambda names, t="LOGICAL_TABLE": {
        n: f"tgt-{n}" for n in names if n in on_target}
    return p.run()


def _kinds(p):
    for df in (e.value for e in p.at.dataframe):
        if "Kind" in getattr(df, "columns", []):
            return dict(zip(df["Object"], df["Kind"]))
    raise AssertionError("no promotion table on the page")


def test_select_assets_names_a_ticked_sql_view_and_keeps_next_locked(tmp_path, monkeypatch):
    p = _select_assets(tmp_path, monkeypatch, on_target=set())
    assert _kinds(p) == {"Peer Model": "model", "fact_peer": "table",
                         "Peer SQL View": "SQL view"}
    assert "1 SQL View(s) can't be promoted by this tool:** `Peer SQL View`" in p.texts()
    assert p.button("next_0").disabled


def test_left_out_and_already_on_the_target_it_binds_and_next_opens(tmp_path, monkeypatch):
    p = _select_assets(tmp_path, monkeypatch,
                       on_target={"Peer Model", "fact_peer", "Peer SQL View"})
    p.at.session_state["promo_selected"] = {"m-1", "t-1"}
    p.run()
    assert "SQL View(s) can't be promoted" not in p.texts()
    assert "binds to the target's copy, nothing is dropped: `Peer SQL View`" in p.texts()
    assert not p.button("next_0").disabled
    assert p.state("selected_ids") == ["m-1", "t-1"]


def test_left_out_and_not_on_the_target_it_goes_through_the_prune_gate(tmp_path, monkeypatch):
    p = _select_assets(tmp_path, monkeypatch, on_target={"fact_peer"})
    p.at.session_state["promo_selected"] = {"m-1", "t-1"}
    p.run()
    assert "SQL View(s) can't be promoted" not in p.texts()
    assert "Dropping 1 table(s) from the model" in p.texts()
    assert p.button("next_0").disabled, "not until the drop is acknowledged"
    p.button("ack_prune_all").click()
    p.run()
    assert not p.button("next_0").disabled
    assert p.state("prune_tables") == {"Peer SQL View"}
