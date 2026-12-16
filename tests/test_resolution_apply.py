"""L1: the bundle side of the combined apply on TML Validation, and the page state it leaves.

These are plain functions over a mapping, so the page's behaviour after each outcome of the single
action (applied, still blocked, target catching up, refused, stopped partway, request failed) is
tested here with a dict in place of st.session_state.
"""
import copy
import json
import pytest

from services import resolution_apply as ra
from services import team_choices as tc
from services.import_diagnostics import drop_columns, drop_tables, prune_tables_whole


def _table(name, *cols, dtype="VARCHAR"):
    return {"edoc": json.dumps({"table": {"name": name, "columns": [
        {"name": c, "db_column_name": c,
         "db_column_properties": {"data_type": dtype}} for c in cols]}}),
        "info": {"name": name}}


def _model():
    return {"edoc": json.dumps({"model": {"name": "Sales", "model_tables": [
        {"name": "fact_sales", "joins": [{"with": "dim_old", "on": "[fact_sales::k] = [dim_old::k]",
                                          "type": "INNER", "cardinality": "MANY_TO_ONE"}]},
        {"name": "dim_old"}],
        "columns": [{"name": "Region", "column_id": "fact_sales::region"},
                    {"name": "Amount", "column_id": "fact_sales::amount"},
                    {"name": "Old", "column_id": "dim_old::label"}]}}),
        "info": {"name": "Sales"}}


ITEMS = [_model(), _table("fact_sales", "k", "region", "amount", "week"),
         _table("dim_old", "k", "label")]


def _cols(items, table):
    for it in items:
        t = json.loads(it["edoc"]).get("table")
        if t and t["name"] == table:
            return {c["db_column_name"]: c for c in t["columns"]}
    return None


# ── 2.1 collect_ticks ─────────────────────────────────────────────────────────────────────────

def test_collect_ticks_folds_in_every_section_and_realign_or_recase_beats_drop():
    state = {"wh_drop_selected": {"fact_sales::region"},
             "src_drop_selected": {"fact_sales::week"},
             "src_type_drop_selected": {"dim_old::label"},
             "tm_drop_selected": {"fact_sales::amount"},
             "tm_realign_selected": {"fact_sales::amount"},
             "_tm_realign_to": {"fact_sales::amount": "DOUBLE"},
             "tc_recase_selected": {"fact_sales::region"},
             "tc_drop_selected": {"fact_sales::k"},
             "_tc_case_to": {"fact_sales::region": "REGION"}}
    t = ra.collect_ticks(state, {"Margin %"}, {"Old Ref"}, {"dim_old"})
    assert t["realign"] == {"fact_sales::amount": "DOUBLE"}
    assert t["recase"] == {"fact_sales::region": "REGION"}
    assert t["drops"] == {"fact_sales::week", "dim_old::label", "fact_sales::k", "Margin %",
                          "Old Ref"}, "realigned and recased columns are never also dropped"
    assert t["tables"] == {"dim_old"}


def test_collect_ticks_with_nothing_ticked_is_empty():
    assert ra.collect_ticks({}, set(), set(), set()) == {
        "realign": {}, "recase": {}, "drops": set(), "tables": set()}
    assert ra.is_empty(ra.collect_ticks({}, set(), set(), set()))


# ── 2.2 bundle_part ───────────────────────────────────────────────────────────────────────────

def test_bundle_part_realigns_recases_drops_then_prunes_without_touching_its_input():
    before = copy.deepcopy(ITEMS)
    ticks = {"realign": {"fact_sales::amount": "DOUBLE"}, "recase": {"fact_sales::week": "WEEK"},
             "drops": {"fact_sales::region"}, "tables": {"dim_old"}}
    out, s = ra.bundle_part(ITEMS, ticks)
    assert ITEMS == before, "the input bundle is not changed"
    cols = _cols(out, "fact_sales")
    assert "region" not in cols
    assert cols["amount"]["db_column_properties"]["data_type"] == "DOUBLE"
    assert "WEEK" in cols, "recased to the target's casing"
    assert _cols(out, "dim_old") is None, "the pruned table's own TML is gone"
    model = json.loads(out[0]["edoc"])["model"]
    assert [c["column_id"] for c in model["columns"]] == ["fact_sales::amount"]
    assert s["dropped"] == {"fact_sales::region"} and s["pruned"] == {"dim_old"}
    assert s["realigned"] == ticks["realign"] and s["recased"] == ticks["recase"]
    assert s["manifest"]["columns"] >= 1
    again, s2 = ra.bundle_part(out, ticks)
    assert again == out, "applying the same ticks again changes nothing further"


def test_bundle_part_with_nothing_ticked_returns_the_bundle_as_it_was():
    out, s = ra.bundle_part(ITEMS, ra.collect_ticks({}, set(), set(), set()))
    assert out == ITEMS and not s["changed"]


# ── 2.3 remember ──────────────────────────────────────────────────────────────────────────────

def test_remember_records_what_a_rebuild_must_reapply():
    state = {}
    _, s = ra.bundle_part(ITEMS, {"realign": {"fact_sales::amount": "DOUBLE"},
                                  "recase": {"fact_sales::week": "WEEK"},
                                  "drops": {"fact_sales::region", "Margin %"},
                                  "tables": {"dim_old"}})
    ra.remember(state, s)
    assert state["skip_columns"] == {"fact_sales::region"}, "a bare name is never remembered"
    assert state["dropped_col_names"] == {"fact_sales::region", "Margin %"}
    assert state["prune_tables"] == {"dim_old"}
    assert state["realign_types"] == {"fact_sales::amount": "DOUBLE"}
    assert state["recase_target_approved"] == {"fact_sales::week": "WEEK"}
    # What the team's saved choices hold: the scoped drop, never a prune (D7).
    saved = tc.empty()
    saved["drop_columns"] = sorted(state["skip_columns"])
    assert "fact_sales::region" in saved["drop_columns"] and "prune_tables" not in saved
    # Rebuild from the pre-action bundle the way _prepare_bundle does: prunes, then skips.
    rebuilt, _ = drop_tables(ITEMS, state["prune_tables"])
    rebuilt, _ = drop_columns(rebuilt, state["skip_columns"])
    model = json.loads(rebuilt[0]["edoc"])["model"]
    assert "fact_sales::region" not in json.dumps(model) and "dim_old" not in json.dumps(model)


def test_record_drop_accumulates_the_counters_the_results_page_reads():
    state = {}
    ra.record_drop(state, {"columns": 2, "vizzes": 1, "joins": 1, "column_names": ["a", "b"],
                           "formulas": ["F"]})
    ra.record_drop(state, {"columns": 1, "column_names": ["a"]})
    assert state["dropped_cols_count"] == 3 and state["dropped_vizs_count"] == 1
    assert state["dropped_cascade_names"] == {"a", "b"} and state["dropped_formula_names"] == ["F"]


# ── 2.4 settle: the page after each outcome ───────────────────────────────────────────────────

ERR_14544 = ("Deleted columns have dependents.<br/>- <b>region</b></br><ul>"
             "<li>{}</li></ul><br/>")
ACTS = [{"id": "a1", "name": "Their Answer", "type": "ANSWER", "action": "delete"}]


def _page():
    """A TML Validation page with a dry-run result, ticks in every section, a typed DELETE and
    acknowledgement, a cached walk, an import half done and Git Operations' dependents list."""
    return {
        "transformed_items": ITEMS,
        "discovered_findings": [{"kind": "missing_column"}], "discovered_meta": {"clean": False},
        "accepted_warnings": [{"x": 1}],
        "validation_errors": [{"name": "Sales", "error": "old"}], "validation_ok": [{"name": "t"}],
        "wh_drop_selected": {"fact_sales::region"}, "tm_drop_selected": set(),
        "tm_realign_selected": set(), "tc_recase_selected": set(), "tc_drop_selected": set(),
        "src_drop_selected": set(), "src_type_drop_selected": set(),
        "casc_pick_m1": True, "apply_all_del_confirm::abc": "DELETE",
        "apply_all_jk_ack::def": True, "blk_del_confirm::abc": "DELETE",
        "_casc_key": ("k",), "_casc_nodes": {"m1": {}}, "_casc_roots": ["m1"],
        "_casc_blocked": [], "_casc_res_err": None,
        "import_phase": "leaves", "import_core_results": [1], "silent_drops": [1],
        "_tgt_dep_rows": [1], "tgt_dep_selected": {1},
        "_source_col_map": {"t": {}}, "skip_columns": {"x::y"},
    }


def _applied(n=1):
    return {"status": "applied", "reason": f"Applied {n} of {n}", "problems": [],
            "results": {"a1": "deleted"}, "applied": n, "snapshot_dir": "/snaps/1"}


def test_refused_leaves_the_page_exactly_as_it_was_plus_the_report():
    st = _page()
    before = copy.deepcopy(st)
    ra.settle(st, target={"status": "refused", "reason": "The plan does not validate",
                          "problems": [{"id": "m", "name": "M", "error": "bad"}], "results": {},
                          "applied": 0, "snapshot_dir": "/snaps/1"},
              actions=ACTS, bundle_changed=False, validation=None)
    rep = st.pop("_apply_report")
    assert st == before
    assert rep["kind"] == "refused" and any("nothing was changed" in ln for ln in rep["lines"])


def test_stopped_partway_drops_everything_that_describes_the_old_target_and_keeps_bundle_ticks():
    st = _page()
    ra.settle(st, target={"status": "stopped", "reason": "Applied 1 of 3, then M failed",
                          "problems": [], "results": {"a1": "deleted", "m": "rejected"},
                          "applied": 1, "snapshot_dir": "/snaps/1"},
              actions=ACTS, bundle_changed=False, validation=None)
    for k in (ra.DRYRUN_KEYS + ra.CLEANUP_CACHE_KEYS + ra.GITOPS_DEP_KEYS
              + ("validation_errors", "validation_ok", "casc_pick_m1",
                 "apply_all_del_confirm::abc", "apply_all_jk_ack::def", "blk_del_confirm::abc")):
        assert k not in st, k
    assert st["wh_drop_selected"] == {"fact_sales::region"}, "the bundle ticks are kept"
    assert st["import_phase"] == "leaves"
    assert st["_apply_report"]["kind"] == "stopped"
    assert any("/snaps/1" in ln for ln in st["_apply_report"]["lines"])


def test_applied_and_passed_replaces_the_result_and_clears_what_the_action_consumed():
    st = _page()
    ra.settle(st, target=_applied(), actions=ACTS, bundle_changed=True,
              validation={"errors": [], "ok": [{"name": "Sales"}]})
    assert st["validation_errors"] == [] and st["validation_ok"] == [{"name": "Sales"}]
    gone = (ra.DRYRUN_KEYS + ra.TICK_KEYS + ra.CLEANUP_CACHE_KEYS + ra.GITOPS_DEP_KEYS
            + ra.IMPORT_KEYS + ("silent_drops", "_source_col_map", "casc_pick_m1",
                                "apply_all_del_confirm::abc", "apply_all_jk_ack::def"))
    for k in gone:
        assert k not in st, k
    assert st["skip_columns"] == {"x::y"}, "remembered choices are not settle's to touch"
    assert st["_apply_report"]["kind"] == "applied"


def test_applied_but_still_blocked_stores_the_errors():
    st = _page()
    err = [{"name": "Sales", "status": "ERROR", "error": "DataType mismatch"}]
    ra.settle(st, target=None, actions=(), bundle_changed=True,
              validation={"errors": err, "ok": []})
    assert st["validation_errors"] == err and st["_apply_report"]["kind"] == "blocked"


def test_a_target_still_catching_up_is_not_reported_as_passed():
    st = _page()
    ra.settle(st, target=_applied(), actions=ACTS, bundle_changed=True,
              validation={"errors": [{"name": "Sales", "status": "ERROR",
                                      "error": ERR_14544.format("Their Answer ")}], "ok": []})
    assert st["validation_errors"] == [] and "validation_ok" not in st
    assert st["_apply_report"]["kind"] == "lagging"


def test_a_14544_naming_something_outside_the_plan_is_a_real_block():
    st = _page()
    ra.settle(st, target=_applied(), actions=ACTS, bundle_changed=True,
              validation={"errors": [{"name": "Sales", "status": "ERROR",
                                      "error": ERR_14544.format("Somebody Elses Model")}],
                          "ok": []})
    assert st["validation_errors"] and st["_apply_report"]["kind"] == "blocked"


def test_a_lagging_complaint_without_a_target_part_is_a_real_block():
    st = _page()
    ra.settle(st, target=None, actions=(), bundle_changed=True,
              validation={"errors": [{"name": "Sales", "status": "ERROR",
                                      "error": ERR_14544.format("Their Answer ")}], "ok": []})
    assert st["_apply_report"]["kind"] == "blocked"


def test_a_failed_request_after_a_target_write_leaves_no_stale_result():
    st = _page()
    ra.settle(st, target=_applied(), actions=ACTS, bundle_changed=True,
              validation={"failed": "connection reset"})
    for k in ra.DRYRUN_KEYS + ra.CLEANUP_CACHE_KEYS + ("validation_errors", "validation_ok"):
        assert k not in st, k
    assert st["_apply_report"]["kind"] == "request_failed"


def test_a_failed_request_after_bundle_only_changes_keeps_the_dry_run_and_ticks():
    st = _page()
    ra.settle(st, target=None, actions=(), bundle_changed=True,
              validation={"failed": "connection reset"})
    assert st["discovered_findings"] and st["wh_drop_selected"] == {"fact_sales::region"}
    assert st["validation_errors"] == [{"name": "Sales", "error": "old"}]
    assert st["_apply_report"]["kind"] == "request_failed"


def test_a_target_only_action_leaves_the_import_in_progress_alone():
    st = _page()
    ra.settle(st, target=_applied(), actions=ACTS, bundle_changed=False,
              validation={"errors": [], "ok": []})
    assert st["import_phase"] == "leaves" and st["silent_drops"] == [1]
    assert "_source_col_map" in st


def test_nothing_ticked_still_resets_the_import():
    st = _page()
    ra.settle(st, target=None, actions=(), bundle_changed=False,
              validation={"errors": [], "ok": []})
    for k in ra.IMPORT_KEYS + ("silent_drops",):
        assert k not in st, k
    assert "_casc_nodes" in st, "no target write, so the cached walk stays"


def test_settle_keeps_the_bundle_ticks_for_an_action_that_did_not_apply_them():
    """The clean-up panel's own Apply in single-pass mode changes only the target, so the
    missing-column ticks on the same page are not its to clear."""
    state = {"wh_drop_selected": {"fact_sales::week"}, "tm_drop_selected": {"t::c"},
             "discovered_findings": [1], "discovered_meta": {}}
    target = {"status": "applied", "reason": "Applied 1 of 1", "problems": [], "results": {},
              "applied": 1, "snapshot_dir": "/s"}
    ra.settle(state, target=target, actions=[{"id": "a1", "name": "A", "action": "delete"}],
           validation={"errors": [], "ok": []}, keep_ticks=True)
    assert state["wh_drop_selected"] == {"fact_sales::week"}
    assert state["tm_drop_selected"] == {"t::c"}
    assert "discovered_findings" not in state and "discovered_meta" not in state


# ── next_unlocked: Next follows the latest validation, whichever action ran it ──────────────

from services.resolution_apply import next_unlocked  # noqa: E402

BLOCK = {"kind": "missing_in_target_warehouse"}
WARN = {"kind": "type_mismatch", "severity": "warning"}


@pytest.mark.parametrize("state, opened", [
    ({}, False),                                                              # nothing ran yet
    ({"discovered_meta": {"reason": "clean"}, "discovered_findings": []}, True),
    ({"discovered_meta": {"reason": "clean"}, "discovered_findings": [BLOCK]}, False),
    ({"discovered_meta": {"reason": "no_progress"}, "discovered_findings": [BLOCK]}, False),
    ({"discovered_meta": {"reason": "clean"}, "discovered_findings": [WARN]}, True),
    ({"discovered_meta": {"reason": "request_failed"}, "discovered_findings": []}, False),
    ({"validation_ok": ["a"], "validation_errors": []}, True),                # clean apply
    ({"validation_ok": ["a"], "validation_errors": [{"name": "t"}]}, False),  # blocked apply
    ({"validation_errors": []}, False),                                       # lagging target
])
def test_next_unlocked(state, opened):
    assert next_unlocked(state) is opened
