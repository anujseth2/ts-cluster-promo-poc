"""ThoughtSpot Views (TML key `view`) promote like models.

Seen on a customer cluster 2026-12-11: every view selected for promotion came back from TML
Validation as "Validation passed, 0 table(s) + 0 model(s)". The transformer did not know the
`view` key, so it skipped the view, the file writer dropped it, and nothing was validated. A
model built on a view failed instead, with "Tables do not exist ... No table with object_id",
because the walk had filed the view among the physical tables.

Reproduced on ps-internal: a model on a view validates alone as that same error, and validates
clean when the view is in the same batch, in either order.
"""
import json

from services.resolution_apply import next_unlocked
from services.tml_transformer import (
    UNPROMOTABLE, extract_table_refs, files_to_tml_strings, items_to_files, transform_items,
    unpromotable_objects,
)
from services.ts_client import TSClient

VIEW = {"guid": "v-guid", "obj_id": "sales_by_state_view",
        "view": {"name": "Sales by state view",
                 "tables": [{"id": "Sales Model", "name": "Sales Model", "fqn": "m-guid",
                             "obj_id": "sales_model"}],
                 "search_query": "[State] [Amount]",
                 "view_columns": [{"name": "State", "search_output_column": "State"}]}}
MODEL = {"guid": "m-guid", "obj_id": "sales_model",
         "model": {"name": "Sales Model",
                   "model_tables": [{"name": "fact_sales", "fqn": "t-guid"}]}}
ON_VIEW = {"guid": "mv-guid", "obj_id": "model_on_view",
           "model": {"name": "Model on view",
                     "model_tables": [{"name": "Sales by state view",
                                       "obj_id": "sales_by_state_view"}]}}
TABLE = {"guid": "t-guid", "obj_id": "fact_sales",
         "table": {"name": "fact_sales", "db": "d", "schema": "s", "db_table": "fact_sales",
                   "connection": {"name": "conn"}, "columns": []}}


def _item(doc, typ):
    return {"info": {"name": doc[typ]["name"], "id": doc["guid"], "type": typ},
            "edoc": json.dumps(doc)}


def test_a_view_is_transformed_not_skipped():
    out, warns = transform_items([_item(VIEW, "view")])
    assert warns == []
    ref = json.loads(out[0]["edoc"])["view"]["tables"][0]
    assert "fqn" not in ref, "the source GUID is stripped"
    assert ref["obj_id"] == "sales_model", "the obj_id the target resolves by is kept"


def test_a_view_lists_what_it_sits_on():
    assert extract_table_refs(VIEW) == ["Sales Model"]


def test_a_view_is_written_beside_the_models_after_what_it_sits_on():
    items = [_item(ON_VIEW, "model"), _item(VIEW, "view"), _item(MODEL, "model"),
             _item(TABLE, "table")]
    paths = list(items_to_files(items))
    assert "models/Sales_by_state_view.view.tml" in paths
    assert paths[0].startswith("tables/")
    order = [p for p in paths if p.startswith("models/")]
    assert order.index("models/Sales_Model.model.tml") \
        < order.index("models/Sales_by_state_view.view.tml") \
        < order.index("models/Model_on_view.model.tml")


def test_import_order_holds_whatever_order_git_returns_the_files_in():
    files = items_to_files([_item(MODEL, "model"), _item(VIEW, "view"), _item(ON_VIEW, "model")])
    shuffled = dict(reversed(list(files.items())))
    names = [next(iter(v for k, v in json.loads(s).items() if k in ("model", "view")))["name"]
             for s in files_to_tml_strings(shuffled)]
    assert names == ["Sales Model", "Sales by state view", "Model on view"]


def test_an_unknown_kind_is_named_and_keeps_next_locked():
    odd = {"info": {"name": "Some cohort"}, "edoc": json.dumps({"guid": "c", "cohort": {}})}
    out, warns = transform_items([odd])
    assert warns == [{"object": "Some cohort", "issue": UNPROMOTABLE}]
    assert unpromotable_objects(warns) == ["Some cohort"]
    assert items_to_files(out) == {}, "it is not written, so it is never validated or imported"
    clean = {"validation_ok": ["ok"], "validation_errors": []}
    assert next_unlocked(clean)
    assert not next_unlocked({**clean, "unpromotable_objects": ["Some cohort"]})


class _Walk(TSClient):
    """Source with: table fact_sales; model Sales Model on it; view on the model; model on the
    view. Resolves names with their real LOGICAL_TABLE subtypes."""
    DOCS = {"t-guid": TABLE, "m-guid": MODEL, "v-guid": VIEW, "mv-guid": ON_VIEW}
    KIND = {"fact_sales": ("t-guid", "ONE_TO_ONE_LOGICAL"),
            "Sales Model": ("m-guid", "WORKSHEET"),
            "Sales by state view": ("v-guid", "AGGR_WORKSHEET"),
            "Model on view": ("mv-guid", "WORKSHEET")}

    def __init__(self):
        pass

    def export_tml(self, ids):
        return [{"edoc": json.dumps(self.DOCS[i]), "info": {"id": i}} for i in ids]

    def _resolve_names(self, names, obj_type="LOGICAL_TABLE"):
        return {n: self.KIND[n] for n in names if n in self.KIND}

    OBJ_IDS = {"t-guid": "fact_sales", "m-guid": "sales_model", "v-guid": "sales_by_state_view",
               "mv-guid": "model_on_view"}

    def _post(self, path, body):      # exact lookups by obj_id / GUID
        from fake_search import search
        return search({g: (n, self.OBJ_IDS[g], sub) for n, (g, sub) in self.KIND.items()}, body)


def test_a_selected_view_brings_its_model_and_tables():
    dep = _Walk().resolve_promotion(model_ids=["v-guid"])
    assert dep["model_ids"] == ["v-guid", "m-guid"]
    assert dep["table_ids"] == ["t-guid"]
    assert dep["missing_tables"] == []


def test_a_model_on_a_view_files_the_view_as_a_model_not_a_table():
    dep = _Walk().resolve_promotion(model_ids=["mv-guid"])
    assert dep["model_ids"] == ["mv-guid", "v-guid", "m-guid"]
    assert dep["table_ids"] == ["t-guid"], "only the physical table is a table"
    assert dep["missing_tables"] == []


def test_a_plain_model_walks_as_before():
    dep = _Walk().resolve_promotion(model_ids=["m-guid"])
    assert dep["model_ids"] == ["m-guid"] and dep["table_ids"] == ["t-guid"]


def test_the_page_never_calls_a_run_with_unpromotable_objects_passed(tmp_path, monkeypatch):
    from validation_page import Page, dry_run_state
    s = dry_run_state()
    s.update(validation_errors=[], validation_ok=["ok"], discovered_findings=[],
             discovered_meta={"clean": True, "passes": 1, "reason": "clean"},
             unpromotable_objects=["Some cohort"],
             warnings=[{"object": "Some cohort", "issue": UNPROMOTABLE}])
    p = Page(tmp_path, monkeypatch, state=s).run()
    text = p.texts()
    assert "Validation passed" not in text
    assert "Some cohort" in text and "can't promote" in text
    assert p.button("next_3").disabled


# ── after validation: obj_id Setup and Import Results know views too ─────────────────────────

def _target_rows(view_obj_id):
    return [{"metadata_name": "fact_sales", "metadata_id": "tgt-t", "metadata_obj_id": "fact_sales"},
            {"metadata_name": "Sales Model", "metadata_id": "tgt-m",
             "metadata_obj_id": "sales_model"},
            {"metadata_name": "Sales by state view", "metadata_id": "tgt-v",
             "metadata_obj_id": view_obj_id}]


def _setup_page(tmp_path, monkeypatch, view_obj_id):
    from validation_page import Page
    p = Page(tmp_path, monkeypatch, state={"step": 1, "max_step": 1,
                                           "selected_ids": ["t-guid", "m-guid", "v-guid"]})
    p.source.export_tml = lambda ids: [_item(TABLE, "table"), _item(MODEL, "model"),
                                       _item(VIEW, "view")]
    p.target._post = lambda path, body: _target_rows(view_obj_id)
    return p.run()


def _alignment(p):
    return {r["object"]: r for r in p.state("table_alignment")}


def test_setup_flags_a_view_the_target_holds_under_another_obj_id(tmp_path, monkeypatch):
    p = _setup_page(tmp_path, monkeypatch, view_obj_id="SalesByStateView-1a2b3c4d")
    row = _alignment(p)["Sales by state view"]
    assert (row["kind"], row["state"]) == ("view", "mismatch")
    assert "importing would create DUPLICATES" in p.texts()
    assert p.button("next_1").disabled


def test_fixing_target_obj_ids_renames_the_targets_view(tmp_path, monkeypatch):
    p = _setup_page(tmp_path, monkeypatch, view_obj_id="SalesByStateView-1a2b3c4d")
    p.button(label_starts="Fix target obj_ids").click()
    p.at.run()
    sent = [c for c in p.target.calls if c[0] == "update_obj_ids"]
    assert sent == [("update_obj_ids",
                     [{"identifier": "tgt-v", "new_obj_id": "sales_by_state_view"}])]


def test_setup_passes_a_view_already_aligned_on_the_target(tmp_path, monkeypatch):
    p = _setup_page(tmp_path, monkeypatch, view_obj_id="sales_by_state_view")
    assert {r["state"] for r in p.state("table_alignment")} == {"aligned"}
    assert not p.button("next_1").disabled


def test_import_results_lists_and_checks_the_view(tmp_path, monkeypatch):
    from validation_page import Page
    items = [_item(TABLE, "table"), _item(MODEL, "model"), _item(VIEW, "view")]
    names = ["fact_sales", "Sales Model", "Sales by state view"]
    p = Page(tmp_path, monkeypatch, state={
        "step": 5, "max_step": 5, "transformed_items": items,
        "import_results": [{"name": n, "type": "LOGICAL_TABLE", "status": "OK", "error": "",
                            "new_id": f"new-{i}"} for i, n in enumerate(names)],
        "pre_import_index": {}})
    p.target._post = lambda path, body: _target_rows("sales_by_state_view")
    p.run()
    recon = {r["object"]: r for r in p.state("recon_report")}
    assert recon["Sales by state view"]["type"] == "View"
    assert recon["Sales by state view"]["verified"] == "present in place (obj_id matches)"
    shown = [d for d in (e.value for e in p.at.dataframe) if "Object" in getattr(d, "columns", [])]
    row = shown[0].set_index("Object").loc["Sales by state view"]
    assert (row["Type"], row["obj_id (shared identity)"],
            row["Columns (promoted vs target model)"]) == ("View", "sales_by_state_view", "1 cols")


def test_the_import_log_names_a_view():
    kinds = [d["kind"] for d in TSClient._describe_tmls([json.dumps(VIEW), json.dumps(MODEL)])]
    assert kinds == ["view", "model"]
