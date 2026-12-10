"""Changing the selection on Select Assets starts a new promotion, as a fresh fetch does.

Run on a real cluster: model A was promoted, then the operator cleared it and ticked model B
without fetching again. Source Audit still said "Read 29 source table(s)" (model A's read) for
B's five tables, and A's dropped and cascade names and share rows were still in the session.
"""
from validation_page import Page

from services import team_choices


def _asset(i, name):
    return {"id": i, "name": name, "type": "MODEL", "author": "someone", "modified": "2026-12-01",
            "created": "2026-01-01", "tags": "", "obj_id": name.lower().replace(" ", "_")}


def _left_from_model_a():
    return {
        "step": 0, "max_step": 0,
        "assets": [_asset("m_a", "Model A"), _asset("m_b", "Model B")],
        "selected_asset_ids": {"m_b"},          # A cleared, B ticked
        "_resolved_key": ("m_a",),              # what was resolved last: model A
        "_source_col_map": {f"a_table_{n}": {"c": "C"} for n in range(29)},
        "_source_type_map": {f"a_table_{n}": {"c": "STRING"} for n in range(29)},
        "dropped_col_names": {"a_fact::gone"}, "skip_columns": {"a_fact::gone"},
        "dropped_cascade_names": {"a_fact::gone", "Gone"},
        "_rs_rows": [{"object": "a_fact", "principal": "someone", "status": "add"}],
        "import_results": [{"name": "a_fact", "status": "OK"}],
        "_last_validate": {"ts": "2026-12-10T03:00:00", "files": [], "results": []},
    }


def _page(tmp_path, monkeypatch):
    p = Page(tmp_path, monkeypatch, state=_left_from_model_a())
    p.source.resolve_promotion = lambda *a, **k: {
        "leaf_ids": [], "model_ids": ["m_b"], "table_ids": [], "model_map": {"Model B": "m_b"},
        "table_map": {}, "missing_models": [], "missing_tables": [],
        "model_items": [], "leaf_items": []}
    p.source.table_connections = lambda *a, **k: {}
    p.source.table_coords = lambda *a, **k: {}
    return p


def test_a_new_selection_drops_what_the_last_promotion_left(tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch).run()
    assert p.state("_resolved_key") == ("m_b",), "model B was resolved"
    for k in ("_source_col_map", "_source_type_map", "dropped_cascade_names", "_rs_rows",
              "import_results", "_last_validate"):
        assert not p.state(k), f"{k} still holds model A's value"
    assert "a_fact::gone" not in (p.state("skip_columns") or set())
    assert "Read 29 source table(s)" not in p.texts()


def test_the_teams_remembered_choices_come_back_and_are_not_saved_over(tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch)
    path = p.dir / "config" / "choices.local.json"
    team_choices.save(path, "Example Team", {"drop_columns": ["b_fact::old"], "realign_types": {},
                                             "recase_source": {}, "recase_target": {}})
    p.at.session_state["_choices_loaded_for"] = "Example Team"
    p.run()
    assert p.state("skip_columns") == {"b_fact::old"}
    assert p.state("dropped_col_names") == {"b_fact::old"}
    assert team_choices.load(path, "Example Team")["drop_columns"] == ["b_fact::old"]


def test_the_same_selection_keeps_its_state(tmp_path, monkeypatch):
    s = _left_from_model_a()
    s["selected_asset_ids"], s["_resolved_key"] = {"m_a"}, ("m_a",)
    p = Page(tmp_path, monkeypatch, state=s)
    p.source.resolve_promotion = lambda *a, **k: (_ for _ in ()).throw(AssertionError("re-resolved"))
    p.run()
    assert len(p.state("_source_col_map")) == 29, "a rerun with the same picks clears nothing"


def test_reading_another_models_warehouse_keeps_the_teams_recasings(tmp_path, monkeypatch):
    """Run on a real cluster: the team had a remembered source recasing on model A's table. A
    warehouse read for model B replaced the casing map with B's tables only, and the end-of-run
    save wrote the team's choices back without A's recasing (15 remembered choices became 14)."""
    s = _left_from_model_a()
    s["selected_asset_ids"], s["_resolved_key"] = {"m_a"}, ("m_a",)
    p = Page(tmp_path, monkeypatch, state=s)
    path = p.dir / "config" / "choices.local.json"
    remembered = {"drop_columns": [], "realign_types": {}, "recase_target": {},
                  "recase_source": {"a_dim::location_id": "LOCATION_ID"}}
    team_choices.save(path, "Example Team", remembered)
    p.at.session_state["_choices_loaded_for"] = "Example Team"
    p.at.session_state["_choices_remembered"] = remembered
    p.at.session_state["recase_approved"] = {"a_dim::location_id"}
    p.at.session_state["_source_case_durable"] = {"b_fact": {"week": "WEEK"}}   # B's read only
    p.at.session_state["_source_col_map"] = {"b_fact": {"week": "WEEK"}}
    p.run()
    assert team_choices.load(path, "Example Team")["recase_source"] == {
        "a_dim::location_id": "LOCATION_ID"}
