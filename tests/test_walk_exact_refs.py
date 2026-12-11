"""The walk resolves what a model or liveboard is built on by obj_id or GUID, not by name.

Seen on a test cluster 2026-12-12: a model sat on a SQL View named `bojv_shop__FDF94E5`, and a
regular table plus eight other SQL Views carried that same name. The walk looked the name up and
took the first match, the table, so the promotion set held an object the model does not use. The
exported TML names the exact object (model_tables[].obj_id with include_obj_id_ref), so that is
what is looked up now; the name is the fallback only when the TML gives neither obj_id nor GUID.
"""
import json

import requests

from services.ts_client import TSClient

# Source cluster: GUID -> (name, obj_id, subtype). Two objects share each of two names.
OBJECTS = {
    "tbl-dup":  ("shop", "shop-table",    "ONE_TO_ONE_LOGICAL"),
    "sv-real":  ("shop", "shop-view-f4d1", "SQL_VIEW"),
    "tbl-art":  ("article", "article-bo", "ONE_TO_ONE_LOGICAL"),
    "m-old":    ("Sales", "sales-old", "WORKSHEET"),
    "m-new":    ("Sales", "sales-new", "WORKSHEET"),
}


def _tml(guid, typ, name, tables):
    key = "model_tables" if typ == "model" else "tables"
    return {"info": {"name": name, "id": guid, "type": typ, "status": {"status_code": "OK"}},
            "edoc": json.dumps({"guid": guid, typ: {"name": name, key: tables}})}


class _Source(TSClient):
    """Answers metadata search the way the cluster does: `identifier` matches a GUID or a name
    (first match wins for a name), `obj_identifier` matches an obj_id."""
    def __init__(self, tml, reject_obj_identifier=False):
        self.tml, self.reject, self.calls = tml, reject_obj_identifier, []

    def export_tml(self, ids):
        return [self.tml[i] for i in ids if i in self.tml]

    def _post(self, path, body):
        self.calls.append(body)
        out = []
        for m in body["metadata"]:
            if "obj_identifier" in m:
                if self.reject:
                    resp = requests.Response(); resp.status_code = 400
                    raise requests.HTTPError("bad field", response=resp)
                hits = [g for g, o in OBJECTS.items() if o[1] == m["obj_identifier"]]
            else:
                ident = m.get("identifier")
                hits = [ident] if ident in OBJECTS else [g for g, o in OBJECTS.items() if o[0] == ident]
            out += [{"metadata_id": g, "metadata_name": OBJECTS[g][0],
                     "metadata_obj_id": OBJECTS[g][1],
                     "metadata_header": {"type": OBJECTS[g][2]}} for g in hits]
        return out


MODEL_ON_VIEW = _tml("m-1", "model", "Join check", [
    {"name": "article", "obj_id": "article-bo"},
    {"name": "shop", "obj_id": "shop-view-f4d1"}])


def test_a_shared_name_resolves_to_the_object_the_model_uses():
    dep = _Source({"m-1": MODEL_ON_VIEW}).resolve_promotion(model_ids=["m-1"])
    assert sorted(dep["table_ids"]) == ["sv-real", "tbl-art"], "not the same-named table"
    assert dep["sql_views"] == ["sv-real"]
    assert dep["names_by_id"]["sv-real"] == "shop"
    assert dep["missing_tables"] == []


def test_a_guid_reference_resolves_by_guid():
    tml = {"m-1": _tml("m-1", "model", "Join check", [{"name": "shop", "fqn": "sv-real"}])}
    assert _Source(tml).resolve_promotion(model_ids=["m-1"])["table_ids"] == ["sv-real"]


def test_without_an_obj_id_or_guid_the_name_is_still_used():
    tml = {"m-1": _tml("m-1", "model", "Join check", [{"name": "article"}])}
    assert _Source(tml).resolve_promotion(model_ids=["m-1"])["table_ids"] == ["tbl-art"]


def test_an_obj_id_that_finds_nothing_falls_back_to_the_name():
    tml = {"m-1": _tml("m-1", "model", "Join check", [{"name": "article", "obj_id": "gone"}])}
    dep = _Source(tml).resolve_promotion(model_ids=["m-1"])
    assert dep["table_ids"] == ["tbl-art"] and dep["missing_tables"] == []


def test_a_cluster_that_rejects_obj_identifier_falls_back_to_names():
    dep = _Source({"m-1": MODEL_ON_VIEW}, reject_obj_identifier=True).resolve_promotion(
        model_ids=["m-1"])
    assert sorted(dep["table_ids"]) == ["tbl-art", "tbl-dup"], "the old behaviour, not a crash"


def test_a_liveboard_reaches_the_model_it_uses_when_two_share_its_name():
    lb = {"info": {"name": "Board", "id": "lb-1", "type": "liveboard",
                   "status": {"status_code": "OK"}},
          "edoc": json.dumps({"guid": "lb-1", "liveboard": {"name": "Board", "visualizations": [
              {"answer": {"tables": [{"name": "Sales", "obj_id": "sales-new"}]}}]}})}
    tml = {"lb-1": lb,
           "m-new": _tml("m-new", "model", "Sales", [{"name": "article", "obj_id": "article-bo"}]),
           "m-old": _tml("m-old", "model", "Sales", [{"name": "shop", "obj_id": "shop-table"}])}
    dep = _Source(tml).resolve_promotion(leaf_ids=["lb-1"])
    assert dep["model_ids"] == ["m-new"]
    assert dep["table_ids"] == ["tbl-art"]


def test_two_models_on_two_tables_of_one_name_bring_both():
    tml = {"m-a": _tml("m-a", "model", "A", [{"name": "shop", "obj_id": "shop-table"}]),
           "m-b": _tml("m-b", "model", "B", [{"name": "shop", "obj_id": "shop-view-f4d1"}])}
    dep = _Source(tml).resolve_promotion(model_ids=["m-a", "m-b"])
    assert sorted(dep["table_ids"]) == ["sv-real", "tbl-dup"]
    assert dep["names_by_id"] == {"tbl-dup": "shop", "sv-real": "shop"}
