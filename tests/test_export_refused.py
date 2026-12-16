"""An object the source refuses to export is named, with ThoughtSpot's reason, and blocks Next.

Seen on a customer cluster 2026-12-12: two models came back from the TML export as
status ERROR, "FORBIDDEN ... Cannot download TML due to lack of access to objects", with no edoc.
Read as TML that is an empty document, so Select Assets found nothing under them and obj_id Setup
showed each as "missing obj_id". Apply set an obj_id, the re-export was refused again, and the
row never cleared. The reason was never on screen.
"""
import json

from services.tml_transformer import export_failure, export_failures
from services.ts_client import TSClient

REFUSAL = ("Error Code: FORBIDDEN Incident Id: 0000-test\n"
           "com.thoughtspot.callosum.metadata.MetadataException: Error Code: FORBIDDEN "
           "Incident Id: 0000-test\nError Message: Cannot download TML due to lack of access to "
           "objects.")
REASON = "FORBIDDEN: Cannot download TML due to lack of access to objects."


def _refused(gid, name):
    return {"info": {"name": name, "id": gid, "type": "model",
                     "status": {"status_code": "ERROR", "error_message": REFUSAL}}}


MODEL = {"guid": "m-ok", "obj_id": "open_model",
         "model": {"name": "Open Model", "model_tables": [{"name": "fact_open", "fqn": "t-ok"}]}}
TABLE = {"guid": "t-ok", "obj_id": "fact_open",
         "table": {"name": "fact_open", "db": "d", "schema": "s", "db_table": "fact_open",
                   "connection": {"name": "conn"}, "columns": []}}


def _ok(doc, typ):
    return {"info": {"name": doc[typ]["name"], "id": doc["guid"], "type": typ,
                     "status": {"status_code": "OK"}},
            "edoc": json.dumps(doc)}


def test_the_reason_is_read_from_the_export():
    assert export_failure(_refused("m-x", "Closed Model")) == REASON
    assert export_failure(_ok(MODEL, "model")) is None
    assert export_failures([_ok(MODEL, "model"), _refused("m-x", "Closed Model")]) == [
        {"name": "Closed Model", "id": "m-x", "error": REASON}]


def test_an_object_with_no_tml_and_no_reason_still_counts_as_refused():
    assert export_failure({"info": {"name": "n", "id": "i", "status": {"status_code": "OK"}}}) \
        == "no TML came back"


class _Walk(TSClient):
    def __init__(self):
        pass

    def export_tml(self, ids):
        return [_refused(i, "Closed Model") if i == "m-x" else _ok(MODEL, "model") for i in ids]

    def _resolve_names(self, names, obj_type="LOGICAL_TABLE"):
        return {n: ("t-ok", "ONE_TO_ONE_LOGICAL") for n in names if n == "fact_open"}

    def _post(self, path, body):      # exact lookups by obj_id / GUID
        from fake_search import search
        return search({"t-ok": ("fact_open", "fact_open", "ONE_TO_ONE_LOGICAL")}, body)


def test_the_walk_names_what_the_source_refused():
    dep = _Walk().resolve_promotion(model_ids=["m-x", "m-ok"])
    assert dep["export_errors"] == [{"name": "Closed Model", "id": "m-x", "error": REASON}]
    assert dep["table_ids"] == ["t-ok"], "the readable model still walks to its table"


def _setup_page(tmp_path, monkeypatch, selected):
    from validation_page import Page
    p = Page(tmp_path, monkeypatch, state={"step": 1, "max_step": 1, "selected_ids": selected})
    p.source.export_tml = lambda ids: [_refused(i, "Closed Model") if i == "m-x"
                                       else _ok(MODEL if i == "m-ok" else TABLE,
                                                "model" if i == "m-ok" else "table")
                                       for i in ids]
    p.target._post = lambda path, body: [
        {"metadata_name": "Open Model", "metadata_id": "tm", "metadata_obj_id": "open_model"},
        {"metadata_name": "fact_open", "metadata_id": "tt", "metadata_obj_id": "fact_open"}]
    return p.run()


def test_obj_id_setup_names_the_refused_model_instead_of_asking_for_an_obj_id(tmp_path, monkeypatch):
    p = _setup_page(tmp_path, monkeypatch, ["m-x"])
    text = p.texts()
    assert "The source refused to export 1 object(s)" in text
    assert "Closed Model" in text and REASON in text
    assert "missing `obj_id`" not in text
    assert p.button(label_starts="Apply obj_id") is None, "nothing an obj_id could fix"
    assert p.button("next_1").disabled


def test_a_refused_model_keeps_next_locked_beside_a_clean_one(tmp_path, monkeypatch):
    p = _setup_page(tmp_path, monkeypatch, ["m-x", "m-ok", "t-ok"])
    assert [r["object"] for r in p.state("obj_id_status")] == ["Open Model", "fact_open"]
    assert {r["state"] for r in p.state("table_alignment")} == {"aligned"}
    assert "Closed Model" in p.texts()
    assert p.button("next_1").disabled


def test_select_assets_names_it_and_keeps_next_locked(tmp_path, monkeypatch):
    from validation_page import Page
    p = Page(tmp_path, monkeypatch, state={
        "step": 0, "max_step": 0,
        "assets": [{"id": "m-x", "name": "Closed Model", "type": "MODEL", "author": "someone",
                    "modified": "2026-12-01", "created": "2026-01-01", "tags": "",
                    "obj_id": "closed_model"}],
        "selected_asset_ids": {"m-x"}})
    p.source.resolve_promotion = lambda *a, **k: {
        "leaf_ids": [], "model_ids": ["m-x"], "table_ids": [], "model_map": {},
        "table_map": {}, "missing_models": [], "missing_tables": [],
        "model_items": [_refused("m-x", "Closed Model")], "leaf_items": [],
        "export_errors": [{"name": "Closed Model", "id": "m-x", "error": REASON}]}
    p.source.table_connections = lambda *a, **k: {}
    p.source.table_coords = lambda *a, **k: {}
    p.run()
    assert "The source refused to export 1 object(s)" in p.texts() and REASON in p.texts()
    assert p.button("next_0").disabled
