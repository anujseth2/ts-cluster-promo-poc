"""L1: planning the cascade a dropped column forces on the TARGET.

Verified on ps-internal 2026-09-23: dropping a shared column blocks the import and ThoughtSpot
names EVERY dependent, including a model belonging to another team. Deleting that model to
unblock an import would take all of its own answers and liveboards with it, so each kind is
handled the way that costs least — strip a model, take only the impacted tiles off a liveboard,
and delete an answer because an answer is a single visualisation.
"""
import json
import pathlib

from services.target_cascade import (
    apply_order, dry_run_plan, plan_cascade, plan_summary, planned_names,
)


def _model(name, cols):
    return json.dumps({"model": {"name": name, "model_tables": [{"name": "t"}],
                                 "columns": [{"name": c, "column_id": f"t::{c}"} for c in cols]}})


def _board(name, tiles):
    return json.dumps({"liveboard": {"name": name, "visualizations": [
        {"id": vid, "answer": {"name": vid, "answer_columns": [{"name": c}]}}
        for vid, c in tiles], "layout": {"tiles": [{"visualization_id": v} for v, _ in tiles]}}})


def _answer(name, col):
    return json.dumps({"answer": {"name": name, "answer_columns": [{"name": col}]}})


def test_the_whole_tree_is_walked_and_each_kind_handled_differently():
    tml = {
        "m_other": _model("Other Team Model", ["gender", "city"]),
        "lb1":     _board("Their Board", [("Viz_1", "gender"), ("Viz_2", "city")]),
        "a1":      _answer("Their Answer", "gender"),
    }
    deps = {"m_other": [{"id": "lb1", "name": "Their Board", "type": "PINBOARD_ANSWER_BOOK"},
                        {"id": "a1", "name": "Their Answer", "type": "QUESTION_ANSWER_BOOK"}]}
    actions, blocked = plan_cascade(
        [{"id": "m_other", "name": "Other Team Model", "type": "LOGICAL_TABLE"}],
        {"gender"}, tml.get, lambda i: deps.get(i, []))
    assert blocked == []
    by = {a["id"]: a for a in actions}
    assert by["m_other"]["action"] == "strip_columns", "a model is edited, never deleted"
    assert by["lb1"]["action"] == "remove_tiles" and "Viz_1" in by["lb1"]["detail"]
    assert "1 left on the board" in by["lb1"]["detail"], "the other tile survives"
    assert by["a1"]["action"] == "delete"
    # the model really loses the column, and keeps the one nobody asked about
    left = [c["name"] for c in json.loads(by["m_other"]["new_edoc"])["model"]["columns"]]
    assert left == ["city"]


def test_an_object_that_cannot_be_read_blocks_the_whole_cascade():
    # The customer has no RBAC/OMS, so part of the tree is routinely invisible. A half-applied cascade
    # leaves the target inconsistent AND the import still blocked.
    actions, blocked = plan_cascade(
        [{"id": "hidden", "name": "Someone Else's Model", "type": "LOGICAL_TABLE"}],
        {"gender"}, lambda i: None, lambda i: [])
    assert actions == []
    assert blocked and "could not be read" in blocked[0]["reason"]


def test_a_board_whose_every_tile_uses_the_column_is_deleted_whole():
    # One rule for both leaf kinds: delete when EVERY visualisation is impacted, trim when only
    # some are. Trimming this board would leave an empty page, and the platform does not even
    # keep a gap to mark why, so there is nothing left worth being proportionate about.
    tml = {"lb": _board("All Affected", [("Viz_1", "gender"), ("Viz_2", "gender")])}
    actions, blocked = plan_cascade(
        [{"id": "lb", "name": "All Affected", "type": "LIVEBOARD"}],
        {"gender"}, tml.get, lambda i: [])
    assert blocked == []
    assert [(a["action"], a["type"]) for a in actions] == [("delete", "LIVEBOARD")]
    assert "WHOLE BOARD" in actions[0]["detail"], "deleting a board must not read like a trim"


def test_a_board_with_one_untouched_tile_is_trimmed_not_deleted():
    # The boundary of the same rule: one survivor is enough to keep the board.
    tml = {"lb": _board("Mostly Affected", [("Viz_1", "gender"), ("Viz_2", "gender"),
                                            ("Viz_3", "city")])}
    actions, _b = plan_cascade(
        [{"id": "lb", "name": "Mostly Affected", "type": "LIVEBOARD"}],
        {"gender"}, tml.get, lambda i: [])
    assert [a["action"] for a in actions] == ["remove_tiles"]
    assert actions[0]["verify"]["viz_count"] == 1


def test_objects_the_promotion_is_updating_are_never_touched():
    tml = {"mine": _model("Sales Customers Model", ["gender"])}
    actions, blocked = plan_cascade(
        [{"id": "mine", "name": "Sales Customers Model", "type": "LOGICAL_TABLE"}],
        {"gender"}, tml.get, lambda i: [], skip_ids=["mine"])
    assert (actions, blocked) == ([], [])


def test_a_cycle_or_repeat_does_not_loop_forever():
    tml = {"m1": _model("M1", ["gender"]), "m2": _model("M2", ["gender"])}
    deps = {"m1": [{"id": "m2", "name": "M2"}], "m2": [{"id": "m1", "name": "M1"}]}
    actions, blocked = plan_cascade([{"id": "m1", "name": "M1"}], {"gender"},
                                    tml.get, lambda i: deps.get(i, []))
    assert sorted(a["id"] for a in actions) == ["m1", "m2"] and blocked == []


def test_an_object_that_does_not_use_the_column_produces_no_action():
    tml = {"m": _model("Unrelated", ["city"])}
    actions, blocked = plan_cascade([{"id": "m", "name": "Unrelated"}], {"gender"},
                                    tml.get, lambda i: [])
    assert (actions, blocked) == ([], [])


def test_summary_reads_as_a_plan():
    lines = plan_summary(
        [{"id": "m", "name": "M", "type": "LOGICAL_TABLE", "action": "strip_columns",
          "detail": "remove t::gender"}],
        [{"id": "x", "name": "X", "reason": "cannot see it"}])
    assert "**M** (logical_table) — remove t::gender" in lines[0]
    assert "CANNOT PROCEED" in lines[1]


def test_the_plan_is_dry_run_before_anything_is_written():
    from services.target_cascade import dry_run_plan
    actions = [{"id": "a", "name": "Good", "new_edoc": "{}"},
               {"id": "b", "name": "Bad", "new_edoc": "{}"},
               {"id": "c", "name": "Deleted", "new_edoc": None}]
    seen = []

    def _validate(edoc):
        seen.append(edoc)
        return (len(seen) != 2), "the target rejected it"

    problems = dry_run_plan(actions, _validate)
    assert [p["name"] for p in problems] == ["Bad"]
    assert len(seen) == 2, "a delete has no TML to validate"


def test_a_validator_that_raises_is_a_problem_not_a_crash():
    from services.target_cascade import dry_run_plan
    def _boom(_e):
        raise RuntimeError("connection reset")
    out = dry_run_plan([{"id": "a", "name": "A", "new_edoc": "{}"}], _boom)
    assert out[0]["error"] == "connection reset"


def test_every_object_is_snapshotted_before_it_changes():
    from services.target_cascade import snapshot_plan
    saved = {}
    paths = snapshot_plan(
        [{"id": "g1", "name": "Their Board"}, {"id": "g2", "name": "M/odd:name"}],
        lambda i: f"tml-for-{i}",
        lambda name, text: (saved.__setitem__(name, text), name)[1])
    assert len(paths) == 2
    assert saved["g1__Their_Board.tml"] == "tml-for-g1"
    assert any(k.startswith("g2__M_odd_name") for k in saved), "unsafe chars are made filename-safe"


def test_a_snapshot_that_cannot_be_taken_stops_everything():
    from services.target_cascade import snapshot_plan
    try:
        snapshot_plan([{"id": "g", "name": "X"}], lambda i: None, lambda n, t: n)
        assert False, "must raise"
    except RuntimeError as e:
        assert "nothing has been changed" in str(e)


# ── order, and the one failure the dry run is right to forgive ───────────────────────────────

def test_leaves_are_written_before_the_model_they_hang_off():
    # plan_cascade walks DOWN; writing in that order would strip the model while its own answers
    # still reference the column, which is the exact 14544 block the cascade exists to clear.
    tml = {"m": _model("M", ["gender"]), "a1": _answer("A", "gender")}
    deps = {"m": [{"id": "a1", "name": "A", "type": "QUESTION_ANSWER_BOOK"}]}
    actions, _ = plan_cascade([{"id": "m", "name": "M", "type": "LOGICAL_TABLE"}],
                              {"gender"}, tml.get, lambda i: deps.get(i, []))
    assert [a["id"] for a in actions] == ["m", "a1"]
    assert [a["id"] for a in apply_order(actions)] == ["a1", "m"]


def test_a_model_blocked_only_by_objects_this_plan_removes_still_validates():
    # The real 14544 shape, names and trailing space included (tests/corpus/validate_errors.jsonl).
    err = ("Deleted columns have dependents.<br/>- <b>gender</b></br><ul>"
           "<li>Their Answer </li></ul><br/><b>SOLUTION:</b><br/>Either replace the deleted "
           "columns, or remove the dependencies.<br/>")
    actions = [{"id": "m", "name": "Other Team Model", "new_edoc": "x"},
               {"id": "a1", "name": "Their Answer", "new_edoc": None}]
    problems = dry_run_plan(actions, lambda e: (False, err), planned_names(actions))
    assert problems == [], "the plan removes the only blocker, so this is the plan working"


def test_a_model_blocked_by_something_outside_the_plan_stops_everything():
    err = ("Deleted columns have dependents.<br/>- <b>gender</b></br><ul>"
           "<li>Their Answer </li><li>Somebody Elses Board</li></ul><br/>")
    actions = [{"id": "m", "name": "Other Team Model", "new_edoc": "x"},
               {"id": "a1", "name": "Their Answer", "new_edoc": None}]
    problems = dry_run_plan(actions, lambda e: (False, err), planned_names(actions))
    assert [p["id"] for p in problems] == ["m"]


def test_a_different_failure_is_never_forgiven():
    # Only the dependents block is expected. Anything else is a genuine reason not to start.
    err = "Unable to import tml: <b>PATIENT_AGE</b>: DataType mismatch for column."
    actions = [{"id": "m", "name": "M", "new_edoc": "x"}]
    assert dry_run_plan(actions, lambda e: (False, err), planned_names(actions))


def test_a_dependents_block_that_names_nobody_is_not_forgiven():
    # The table-only shape tells us WHICH table, never who is holding it. With no names to check
    # against the plan there is no evidence the plan clears it, so it stops the cascade.
    err = ("Unable to import tml due to following errors:<br/>- <b>sales_customers</b>: "
           "Deleted columns have dependents.<br/>")
    actions = [{"id": "m", "name": "M", "new_edoc": "x"}]
    assert dry_run_plan(actions, lambda e: (False, err), planned_names(actions))


def test_the_promoted_model_is_skipped_even_when_found_mid_walk():
    # It is discovered as a dependent, not selected, so its guid is not known up front — only
    # its name is. Stripping it would undo the very update being promoted.
    tml = {"m": _model("Other Team Model", ["gender"]),
           "promoted": _model("Sales Customers Model", ["gender"])}
    deps = {"m": [{"id": "promoted", "name": "Sales Customers Model", "type": "LOGICAL_TABLE"}]}
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "Other Team Model", "type": "LOGICAL_TABLE"}],
        {"gender"}, tml.get, lambda i: deps.get(i, []),
        skip_names={"sales customers model"})
    assert blocked == []
    assert [a["id"] for a in actions] == ["m"]


def test_each_action_records_what_must_be_gone_afterwards():
    # The write half re-reads the object and checks for these; without them a 200 would pass
    # as proof, which is how the tool once reported success while the target never changed.
    tml = {"m": _model("M", ["gender", "city"]),
           "lb": _board("B", [("Viz_1", "gender"), ("Viz_2", "city")]),
           "a1": _answer("A", "gender")}
    deps = {"m": [{"id": "lb", "name": "B", "type": "PINBOARD_ANSWER_BOOK"},
                  {"id": "a1", "name": "A", "type": "QUESTION_ANSWER_BOOK"}]}
    by_id = {a["id"]: a for a in plan_cascade(
        [{"id": "m", "name": "M", "type": "LOGICAL_TABLE"}],
        {"gender"}, tml.get, lambda i: deps.get(i, []))[0]}
    assert by_id["m"]["removed"] == ["t::gender"]
    assert by_id["lb"]["removed"] == ["Viz_1"]
    assert by_id["a1"]["removed"] == []


# ── the sequence the UI actually runs ────────────────────────────────────────────────────────

def test_plan_then_snapshot_then_dry_run_then_apply_leaves_first(tmp_path):
    """End to end over the real functions, in the order the blocked-dependents panel calls them.

    The shape is the one verified on ps-internal 2026-09-23: another team's model on the shared
    table, that model's own board and answer, and the model being promoted turning up as a
    dependent of its own drop.
    """
    tml = {
        "m_other": _model("ZZ Other Team Model", ["gender", "city"]),
        "lb1":     _board("Their Board", [("Viz_1", "gender"), ("Viz_2", "city")]),
        "a1":      _answer("Their Answer", "gender"),
        "promoted": _model("Sales Customers Model", ["gender"]),
    }
    deps = {"m_other": [{"id": "lb1", "name": "Their Board", "type": "PINBOARD_ANSWER_BOOK"},
                        {"id": "a1", "name": "Their Answer", "type": "QUESTION_ANSWER_BOOK"},
                        {"id": "promoted", "name": "Sales Customers Model",
                         "type": "LOGICAL_TABLE"}]}
    actions, blocked = plan_cascade(
        [{"id": "m_other", "name": "ZZ Other Team Model", "type": "LOGICAL_TABLE"}],
        {"gender"}, tml.get, lambda i: deps.get(i, []),
        skip_names={"sales customers model"})

    # Nothing unplannable, and the promotion's own model is left alone.
    assert blocked == []
    assert sorted(a["id"] for a in actions) == ["a1", "lb1", "m_other"]

    # Every object's current TML is on disk before a single write.
    from services.target_cascade import snapshot_plan
    def _write(name, text):
        (tmp_path / name).write_text(text)
        return str(tmp_path / name)

    written = snapshot_plan(actions, tml.get, _write)
    assert len(written) == 3
    assert all(pathlib.Path(w).read_text() for w in written)

    # The model cannot validate while its own answer still uses the column; that is the plan
    # working. Everything else validates outright.
    err = ("Deleted columns have dependents.<br/>- <b>gender</b></br><ul>"
           "<li>Their Answer </li></ul><br/>")
    seen_validate = []

    def _validate(edoc):
        seen_validate.append(edoc)
        return (False, err) if "ZZ Other Team Model" in edoc else (True, "")

    assert dry_run_plan(actions, _validate, planned_names(actions)) == []
    assert len(seen_validate) == 2, "the answer is a delete, so there is nothing to validate"

    # Written children-first, so the model loses the column only once nothing below it uses it.
    assert [a["id"] for a in apply_order(actions)] == ["a1", "lb1", "m_other"]


# ── the forest: roots are the only sensible unit of selection ────────────────────────────────

from services.target_cascade import plan_tree, subtree_actions, tree_lines   # noqa: E402


def _scenario():
    """The shape on prod: another team's model, its board and answer, plus two independents."""
    tml = {"m":   _model("Regional Ops Model", ["gender", "city"]),
           "lb":  _board("Regional Ops Board", [("Viz_1", "gender"), ("Viz_2", "city")]),
           "a1":  _answer("Regional Ops Gender Split", "gender"),
           "a2":  _answer("Customer Gender Mix", "gender"),
           "lb2": _board("Test dev", [("Viz_1", "gender")])}
    deps = {"m": [{"id": "lb", "name": "Regional Ops Board", "type": "PINBOARD_ANSWER_BOOK"},
                  {"id": "a1", "name": "Regional Ops Gender Split",
                   "type": "QUESTION_ANSWER_BOOK"}]}
    return tml, deps


def test_a_child_of_another_blocker_is_not_offered_as_its_own_row():
    # The platform lists all five flat. Only three are decisions.
    tml, deps = _scenario()
    cands = [{"id": i, "name": n, "type": t} for i, n, t in [
        ("a2", "Customer Gender Mix", "ANSWER"),
        ("m", "Regional Ops Model", "LOGICAL_TABLE"),
        ("lb", "Regional Ops Board", "LIVEBOARD"),
        ("a1", "Regional Ops Gender Split", "ANSWER"),
        ("lb2", "Test dev", "LIVEBOARD")]]
    roots, nodes, blocked, disputed = plan_tree(cands, {"gender"}, tml.get,
                                               lambda i: deps.get(i, []))
    assert blocked == []
    assert roots == ["a2", "m", "lb2"], "the board and answer hang off the model"
    assert sorted(nodes["m"]["children"]) == ["a1", "lb"]
    assert nodes["a2"]["children"] == [] and nodes["lb2"]["children"] == []


def test_a_child_ticked_before_its_parent_is_still_a_child():
    # Order-dependence would be a real bug: the walk records the edge even when it reaches a
    # child it has already processed, so a child listed first does not become its own root.
    tml, deps = _scenario()
    cands = [{"id": i, "name": i, "type": "x"} for i in ("lb", "a1", "m")]
    roots, nodes, _b, _d = plan_tree(cands, {"gender"}, tml.get, lambda i: deps.get(i, []))
    assert roots == ["m"]
    assert sorted(nodes["m"]["children"]) == ["a1", "lb"]


def test_selecting_a_root_takes_its_whole_subtree():
    tml, deps = _scenario()
    cands = [{"id": i, "name": i, "type": "x"} for i in ("m", "a2", "lb2")]
    _r, nodes, _b, _d = plan_tree(cands, {"gender"}, tml.get, lambda i: deps.get(i, []))
    picked = subtree_actions(nodes, ["m"])
    assert [a["id"] for a in picked] == ["m", "lb", "a1"], "parents before children"
    assert all("children" not in a for a in picked), "actions stay plain action dicts"
    assert [a["id"] for a in subtree_actions(nodes, ["a2"])] == ["a2"]


def test_selecting_nothing_plans_nothing():
    tml, deps = _scenario()
    _r, nodes, _b, _d = plan_tree([{"id": "m", "name": "m", "type": "x"}], {"gender"},
                                  tml.get, lambda i: deps.get(i, []))
    assert subtree_actions(nodes, []) == []


def test_the_forest_renders_children_indented_and_untickable():
    tml, deps = _scenario()
    cands = [{"id": "m", "name": "Regional Ops Model", "type": "LOGICAL_TABLE"},
             {"id": "lb2", "name": "Test dev", "type": "LIVEBOARD"}]
    roots, nodes, _b, _d = plan_tree(cands, {"gender"}, tml.get, lambda i: deps.get(i, []))
    lines = tree_lines(roots, nodes)
    assert [(l["id"], l["depth"], l["tickable"]) for l in lines] == [
        ("m", 0, True), ("lb", 1, False), ("a1", 1, False), ("lb2", 0, True)]
    assert "Regional Ops Model" in lines[0]["text"]


def test_a_cycle_still_offers_something_to_tick():
    # Every node having a parent would otherwise leave the operator an empty list and no way in.
    tml = {"m1": _model("M1", ["gender"]), "m2": _model("M2", ["gender"])}
    deps = {"m1": [{"id": "m2", "name": "M2", "type": "LOGICAL_TABLE"}],
            "m2": [{"id": "m1", "name": "M1", "type": "LOGICAL_TABLE"}]}
    roots, nodes, _b, _d = plan_tree([{"id": "m1", "name": "M1", "type": "LOGICAL_TABLE"}],
                                     {"gender"}, tml.get, lambda i: deps.get(i, []))
    assert roots and set(roots) <= set(nodes)
    assert len(subtree_actions(nodes, roots)) == len(nodes)


def test_the_order_children_are_listed_in_is_stable():
    # A set here made the rendered plan reorder itself between runs, so the confirmation an
    # operator reads would not match the one they read a moment before. Platform order, kept.
    tml, deps = _scenario()
    cands = [{"id": "m", "name": "Regional Ops Model", "type": "LOGICAL_TABLE"}]
    runs = {tuple(a["id"] for a in subtree_actions(
        plan_tree(cands, {"gender"}, tml.get, lambda i: deps.get(i, []))[1], ["m"]))
        for _ in range(5)}
    assert runs == {("m", "lb", "a1")}, f"unstable ordering: {runs}"


# ── an answer has to EARN its deletion, and a disagreement has to be said out loud ───────────

def test_an_answer_reached_by_the_walk_is_not_deleted_unless_it_uses_the_column():
    # The bug this pins: the answer branch deleted anything the walk reached, so stripping a
    # model took out every answer hanging off it, including ones built on other columns
    # entirely. The other two branches always checked; this one did not.
    tml = {"m":  _model("Regional Ops Model", ["gender", "city"]),
           "a1": _answer("Gender Split", "gender"),
           "a2": _answer("City Report", "city")}
    deps = {"m": [{"id": "a1", "name": "Gender Split", "type": "QUESTION_ANSWER_BOOK"},
                  {"id": "a2", "name": "City Report", "type": "QUESTION_ANSWER_BOOK"}]}
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "Regional Ops Model", "type": "LOGICAL_TABLE"}],
        {"gender"}, tml.get, lambda i: deps.get(i, []))
    assert blocked == []
    assert [a["id"] for a in actions] == ["m", "a1"], "City Report never mentions gender"


def test_an_answer_the_platform_named_is_still_deleted():
    # The check must not swing the other way: a named answer that does use the column goes.
    tml = {"a1": _answer("Gender Split", "gender")}
    actions, _b = plan_cascade([{"id": "a1", "name": "Gender Split", "type": "ANSWER"}],
                               {"gender"}, tml.get, lambda i: [])
    assert [(a["id"], a["action"]) for a in actions] == [("a1", "delete")]


def test_a_named_blocker_we_find_no_reference_in_is_reported_not_dropped():
    # ThoughtSpot says it blocks; our scan of its TML disagrees. One of us is wrong and it is
    # likelier to be us, so it must not silently vanish from the plan.
    tml = {"a2": _answer("City Report", "city")}
    roots, nodes, blocked, disputed = plan_tree(
        [{"id": "a2", "name": "City Report", "type": "ANSWER"}],
        {"gender"}, tml.get, lambda i: [])
    assert roots == [] and nodes == {} and blocked == []
    assert [(d["id"], d["kind"]) for d in disputed] == [("a2", "answer")]


def test_an_object_found_by_recursion_with_no_reference_is_not_a_disagreement():
    # Nobody claimed it was blocking, so leaving it alone is the correct, silent outcome.
    tml = {"m":  _model("Regional Ops Model", ["gender"]),
           "a2": _answer("City Report", "city")}
    deps = {"m": [{"id": "a2", "name": "City Report", "type": "QUESTION_ANSWER_BOOK"}]}
    _r, _n, _b, disputed = plan_tree(
        [{"id": "m", "name": "Regional Ops Model", "type": "LOGICAL_TABLE"}],
        {"gender"}, tml.get, lambda i: deps.get(i, []))
    assert disputed == []


def test_a_named_board_with_no_matching_tile_is_disputed_too():
    tml = {"lb": _board("Untouched Board", [("Viz_1", "city"), ("Viz_2", "state")])}
    _r, _n, _b, disputed = plan_tree([{"id": "lb", "name": "Untouched Board", "type": "LIVEBOARD"}],
                                     {"gender"}, tml.get, lambda i: [])
    assert [(d["id"], d["kind"]) for d in disputed] == [("lb", "liveboard")]


# ── the gate that was missing: check the machinery, not just the data ────────────────────────

from services.target_cascade import missing_capabilities        # noqa: E402


class _OldClient:
    """A client from before apply_tml_verified existed — what @st.cache_resource kept holding."""
    def delete_metadata_verified(self, *_a, **_k):
        return True, 204, "deleted"


class _CurrentClient(_OldClient):
    def apply_tml_verified(self, *_a, **_k):
        return True, "applied and verified on the target"


def test_a_stale_client_is_caught_before_the_first_write():
    # Live 2026-09-24: snapshots taken, plan validated clean, first delete done, then the second
    # action died on a missing method and left the target half applied. Every gate had passed,
    # because every gate was pointed at the data rather than at the code.
    actions = [{"action": "delete"}, {"action": "remove_tiles"}, {"action": "strip_columns"}]
    assert missing_capabilities(actions, _OldClient()) == ["apply_tml_verified"]
    assert missing_capabilities(actions, _CurrentClient()) == []


def test_only_the_capabilities_this_plan_actually_needs_are_required():
    # A plan of pure deletes must not be refused by a client that cannot edit TML.
    assert missing_capabilities([{"action": "delete"}], _OldClient()) == []


def test_an_empty_plan_needs_nothing():
    assert missing_capabilities([], object()) == []
    assert missing_capabilities(None, object()) == []


def test_an_attribute_that_is_not_callable_does_not_count_as_the_method():
    class _Decoy:
        delete_metadata_verified = "not a method"
    assert missing_capabilities([{"action": "delete"}], _Decoy()) == ["delete_metadata_verified"]


# ── the platform lags a write, and that is not a failed cascade ──────────────────────────────
#
# Customer run 2026-10-08: the cascade stripped a column from a blocking model at 22:43:40. The validate at
# 22:44 still failed, naming a dependent that was already gone. The validate at 22:45 passed, with
# a byte-identical bundle and nothing changed in between. Reporting the 22:44 result as "still
# blocked" tells the operator their cascade failed when it worked.

from services.target_cascade import stale_after_apply      # noqa: E402

_ERR = ("Deleted columns have dependents.<br/>- <b>CITY</b></br><ul>"
        "<li>Alpha Subnational Performance with Vendor </li></ul><br/>")


def test_a_complaint_naming_only_what_we_removed_is_the_target_lagging():
    actions = [{"name": "Alpha Subnational Performance with Vendor"}]
    assert stale_after_apply([{"error": _ERR}], planned_names(actions)) is True


def test_a_complaint_naming_something_else_is_a_real_block():
    actions = [{"name": "Some Other Model"}]
    assert stale_after_apply([{"error": _ERR}], planned_names(actions)) is False


def test_a_mix_is_a_real_block_not_lag():
    # One stale, one genuine. The genuine one decides it.
    other = ("Deleted columns have dependents.<br/>- <b>CITY</b></br><ul>"
             "<li>Somebody Elses Board</li></ul><br/>")
    actions = [{"name": "Alpha Subnational Performance with Vendor"}]
    assert stale_after_apply([{"error": _ERR}, {"error": other}],
                             planned_names(actions)) is False


def test_no_problems_at_all_is_success_not_lag():
    # Must not report "the target is lagging" when the target is simply happy.
    assert stale_after_apply([], planned_names([{"name": "Anything"}])) is False


def test_a_different_kind_of_error_is_never_lag():
    actions = [{"name": "Alpha Subnational Performance with Vendor"}]
    assert stale_after_apply(
        [{"error": "DataType mismatch for column <b>PATIENT_AGE</b>."}],
        planned_names(actions)) is False


# ── two things the customer run of 2026-10-09 got wrong ───────────────────────────────────────────

def test_an_unreadable_bystander_does_not_refuse_the_whole_cascade():
    """ThoughtSpot's 14544 list is authoritative about what blocks.

    Walking a model's dependents returns everything hanging off it, most of which has nothing to
    do with the dropped column. One of those was unreadable and refused the entire cascade, while
    the platform had never named it as blocking anything.
    """
    tml = {"m":  _model("Regional Ops Model", ["gender"]),
           "a1": _answer("Gender Split", "gender")}
    deps = {"m": [{"id": "a1", "name": "Gender Split", "type": "QUESTION_ANSWER_BOOK"},
                  {"id": "x", "name": "Unique Count by Something Else",
                   "type": "QUESTION_ANSWER_BOOK"}]}          # unreadable, never named
    roots, nodes, blocked, _d = plan_tree(
        [{"id": "m", "name": "Regional Ops Model", "type": "LOGICAL_TABLE"},
         {"id": "a1", "name": "Gender Split", "type": "ANSWER"}],
        {"gender"}, tml.get, lambda i: deps.get(i, []))
    assert blocked == [], f"a bystander stopped the cascade: {blocked}"
    assert sorted(nodes) == ["a1", "m"]


def test_an_unreadable_object_the_platform_DID_name_still_blocks():
    # The gate has to keep working for the case it was built for.
    roots, nodes, blocked, _d = plan_tree(
        [{"id": "hidden", "name": "Someone Else's Model", "type": "LOGICAL_TABLE"}],
        {"gender"}, lambda i: None, lambda i: [])
    assert nodes == {} and blocked
    assert "named it as blocking" in blocked[0]["reason"]


def test_a_same_named_column_on_another_table_is_not_stripped():
    """Customer run 2026-10-09: dropping dim_customer_guidance::SEGMENT planned a strip of
    dim_air_customer_guidance::SEGMENT, a different table the operator never touched."""
    doc = {"model": {"name": "M", "model_tables": [{"name": "t"}], "columns": [
        {"name": "Segment",     "column_id": "dim_customer_guidance_alpha_br::SEGMENT"},
        {"name": "Air Segment", "column_id": "dim_air_customer_guidance_alpha_br::SEGMENT"},
        {"name": "Brand",       "column_id": "fact_subnational_alpha_br::ddd_brand_status"}]}}
    import json as _j
    actions, _b = plan_cascade(
        [{"id": "m", "name": "M", "type": "LOGICAL_TABLE"}],
        # the bare spellings scan_names_for_drops produces, plus the qualified truth
        {"segment", "dim_customer_guidance_alpha_br::segment", "ddd_brand_status"},
        lambda i: _j.dumps(doc), lambda i: [],
        qualified={"dim_customer_guidance_alpha_br::SEGMENT"})
    assert actions[0]["removed"] == ["dim_customer_guidance_alpha_br::SEGMENT",
                                     "fact_subnational_alpha_br::ddd_brand_status"], \
        "the AIR table's SEGMENT must not be touched"


def test_a_bare_column_with_no_table_known_still_matches():
    # ThoughtSpot's error names a column without its table, and that must still work.
    doc = {"model": {"name": "M", "model_tables": [{"name": "t"}], "columns": [
        {"name": "Brand", "column_id": "fact_subnational_alpha_br::ddd_brand_status"}]}}
    import json as _j
    actions, _b = plan_cascade([{"id": "m", "name": "M", "type": "LOGICAL_TABLE"}],
                               {"ddd_brand_status"}, lambda i: _j.dumps(doc), lambda i: [],
                               qualified=set())
    assert actions[0]["removed"] == ["fact_subnational_alpha_br::ddd_brand_status"]


# A join key on the target (the customer's Bookings Model, 2026-11-06): the fact joins one dim on its
# own key and two aliases of another dim on a composite key that includes DIAGNOSIS_CATEGORY.
_F, _D = "fact_bkg", "dim_launch"
_ON = "[" + _D + "::M] = [" + _F + "::M] AND [" + _D + "::DIAGNOSIS] = [" + _F + "::DIAGNOSIS_CATEGORY]"


def _bkg(all_joins_use_key=False):
    sob_on = ("[dim_bkg::D] = [" + _F + "::DIAGNOSIS_CATEGORY]" if all_joins_use_key
              else "[dim_bkg::D] = [" + _F + "::Week_ID]")
    return json.dumps({"model": {"name": "Bookings Model", "model_tables": [
        {"name": _F},
        {"name": "dim_bkg", "joins": [{"with": _F, "on": sob_on}]},
        {"name": _D, "alias": _D + " (Monthly)", "joins": [{"with": _F, "on": _ON}]},
        {"name": _D, "alias": _D + " (weekly)", "joins": [{"with": _F, "on": _ON}]}],
        "columns": [
            {"name": "Diagnosis Category", "column_id": _F + "::DIAGNOSIS_CATEGORY"},
            {"name": "Week", "column_id": "dim_bkg::D"},
            {"name": "Launch Month Number", "column_id": _D + " (Monthly)::LAUNCH_MONTH_NUMBER"},
            {"name": "Launch Week Number", "column_id": _D + " (weekly)::LAUNCH_WEEK_NUMBER"}]}})


def test_a_join_key_can_be_swept_and_the_plan_says_what_goes_with_it():
    tml = {"m": _bkg(), "a1": _answer("Launch Curve", "Launch Month Number"),
           "a2": _answer("Weekly", "Week")}
    deps = {"m": [{"id": "a1", "name": "Launch Curve", "type": "QUESTION_ANSWER_BOOK"},
                  {"id": "a2", "name": "Weekly", "type": "QUESTION_ANSWER_BOOK"}]}
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "Bookings Model", "type": "LOGICAL_TABLE"}],
        {"diagnosis_category"}, tml.get, lambda i: deps.get(i, []),
        qualified={_F + "::diagnosis_category"})
    assert blocked == []
    by = {a["id"]: a for a in actions}
    jk = by["m"]["join_key"]
    assert len(jk["joins"]) == 2 and jk["tables"] == [_D]
    assert jk["lost_columns"] == ["Launch Month Number", "Launch Week Number"]
    assert "JOIN KEY" in by["m"]["detail"]
    model = json.loads(by["m"]["new_edoc"])["model"]
    assert _D not in json.dumps(model), "the cut-off dim and everything on it is gone"
    assert [c["name"] for c in model["columns"]] == ["Week"]
    assert by["a1"]["action"] == "delete", "an answer on a lost launch column goes too"
    assert "a2" not in by, "an answer on a column that stays is left alone"


def test_a_join_key_whose_removal_leaves_no_join_at_all_is_refused():
    tml = {"m": _bkg(all_joins_use_key=True)}
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "Bookings Model", "type": "LOGICAL_TABLE"}],
        {"diagnosis_category"}, tml.get, lambda i: [],
        qualified={_F + "::diagnosis_category"})
    assert actions == [] and blocked and "every join" in blocked[0]["reason"]


def test_a_dims_own_key_dropped_prunes_the_dim_and_keeps_what_does_not_use_it():
    """Customer run 2026-12-09 (location_id): the dropped column is the dim's OWN join key. The dim has
    nothing left to join on, so it is pruned, as the source drop screen does, with its columns;
    an answer on those columns goes and an answer on the fact is kept. This used to be refused."""
    tml = {"m": _join_only(), "a": _answer("By state", "Customer State"),
           "k": _answer("Total", "Total Price")}
    deps = {"m": [{"id": "a", "name": "By state", "type": "QUESTION_ANSWER_BOOK"},
                  {"id": "k", "name": "Total", "type": "QUESTION_ANSWER_BOOK"}]}
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "JK D6 Target Model", "type": "LOGICAL_TABLE"}],
        {"customerid"}, tml.get, lambda i: deps.get(i, []),
        qualified={"jk_customers::customerID"})
    assert blocked == []
    by = {a["id"]: a for a in actions}
    jk = by["m"]["join_key"]
    assert jk["tables"] == ["jk_customers"] and jk["lost_columns"] == ["Customer State"]
    model = json.loads(by["m"]["new_edoc"])["model"]
    assert [t["name"] for t in model["model_tables"]] == ["jk_sales_d6"]
    assert "joins" not in model["model_tables"][0] or not model["model_tables"][0]["joins"]
    assert [c["name"] for c in model["columns"]] == ["Total Price"]
    assert by["a"]["action"] == "delete", "an answer on the pruned dim's column goes"
    assert "k" not in by, "an answer that uses neither the column nor the dim is kept"


# ── Git Operations: deleting whole dependents on the target ───────────────────────────────────
# Before 2026-11-26 the "Delete N object(s) on the target" button deleted straight away, with no
# copy kept. The clean-up already saved each object first; this path now does the same.

def test_every_object_is_saved_before_the_first_delete():
    from services.target_cascade import delete_after_snapshot
    events = []
    rows = [{"id": "a1", "name": "Answer One", "type": "ANSWER"},
            {"id": "b2", "name": "Board Two", "type": "LIVEBOARD"}]

    def _tml(i):
        events.append(("read", i))
        return f"tml of {i}"

    def _write(n, t):
        events.append(("save", n))
        return f"/snap/{n}"

    def _delete(kind, i):
        events.append(("delete", kind, i))
        return True, 204, ""

    res, paths = delete_after_snapshot(rows, _tml, _write, _delete)
    assert res == {"a1": "deleted", "b2": "deleted"}
    assert paths == ["/snap/a1__Answer_One.tml", "/snap/b2__Board_Two.tml"]
    first_delete = next(i for i, e in enumerate(events) if e[0] == "delete")
    assert all(e[0] != "save" for e in events[first_delete:]), "a save came after a delete"
    assert ("delete", "LIVEBOARD", "b2") in events


def test_an_object_that_cannot_be_saved_means_nothing_is_deleted():
    import pytest
    from services.target_cascade import delete_after_snapshot
    deleted = []
    rows = [{"id": "a1", "name": "Readable"}, {"id": "b2", "name": "Unreadable"}]
    with pytest.raises(RuntimeError, match="Unreadable"):
        delete_after_snapshot(rows, {"a1": "tml"}.get, lambda n, t: n,
                              lambda k, i: deleted.append(i) or (True, 204, ""))
    assert deleted == []


def test_a_delete_that_did_not_happen_is_reported_with_its_reason():
    from services.target_cascade import delete_after_snapshot
    seen = []

    def _delete(kind, i):
        if i == "b2":
            return False, 204, "still there after delete (no rights on it?)"
        if i == "c3":
            raise ConnectionError("timed out")
        return True, 204, ""

    rows = [{"id": "a1", "name": "A"}, {"id": "b2", "name": "B"}, {"id": "c3", "name": "C"}]
    res, _ = delete_after_snapshot(rows, lambda i: "tml", lambda n, t: n, _delete,
                                   on_result=lambda r, ok, s: seen.append((r["id"], ok)))
    assert res["a1"] == "deleted"
    assert res["b2"].startswith("still there")
    assert "timed out" in res["c3"]
    assert seen == [("a1", True), ("b2", False), ("c3", False)]


# ── run_plan: the clean-up's whole gate sequence in one place (combined apply, task 1) ─────────
# The panel ran these gates inline in app.py, where no test could reach them. run_plan holds the
# same sequence so the single action and the single-pass Apply share one copy of it.

_ERR_14544 = ("Deleted columns have dependents.<br/>- <b>gender</b></br><ul>"
              "<li>{}</li></ul><br/>")


class _Client(_CurrentClient):
    """Records every write; `fail` names the ids whose write fails, `unverified` the deletes that
    answer 204 but are still there."""
    def __init__(self, fail=(), unverified=()):
        self.calls, self.fail, self.unverified = [], set(fail), set(unverified)

    def delete_metadata_verified(self, mtype, oid):
        self.calls.append(("delete", oid))
        if oid in self.fail:
            raise RuntimeError("HTTP 500")
        if oid in self.unverified:
            return False, 204, "still on the target after delete"
        return True, 204, "deleted"

    def apply_tml_verified(self, oid, edoc, **_k):
        self.calls.append(("apply", oid))
        if oid in self.fail:
            return False, "the target rejected it"
        return True, "applied and verified on the target"


def _plan():
    # Walk order: model first, then what hangs off it. apply_order reverses it.
    return [{"id": "m", "name": "Other Model", "type": "LOGICAL_TABLE", "action": "strip_columns",
             "new_edoc": "model-tml"},
            {"id": "lb", "name": "Their Board", "type": "LIVEBOARD", "action": "remove_tiles",
             "new_edoc": "board-tml"},
            {"id": "a1", "name": "Their Answer", "type": "ANSWER", "action": "delete"}]


def _run(actions, client, validate=lambda e: (True, ""), fetch=lambda i: f"tml-{i}",
         snap_fail=False, tmp=None):
    from services.target_cascade import run_plan
    lines, snaps = [], []

    def _write(name, text):
        if snap_fail:
            raise OSError("disk full")
        snaps.append(name)
        return f"/snap/dir/{name}"
    out = run_plan(actions, client, fetch, validate, _write, lines.append)
    return out, lines, snaps


def test_run_plan_applies_leaves_first_after_snapshots_and_a_clean_dry_run():
    cl = _Client()
    out, lines, snaps = _run(_plan(), cl)
    assert out["status"] == "applied" and out["applied"] == 3
    assert cl.calls == [("delete", "a1"), ("apply", "lb"), ("apply", "m")]
    assert len(snaps) == 3 and out["snapshot_dir"] == "/snap/dir"
    assert set(out["results"]) == {"a1", "lb", "m"}
    assert any("saved 3 file(s)" in ln for ln in lines)
    assert any("the whole plan validates" in ln for ln in lines)


def test_run_plan_refuses_a_stale_client_before_any_snapshot_or_write():
    cl = _OldClient()
    cl.calls = []
    out, _, snaps = _run(_plan(), cl)
    assert out["status"] == "refused" and "apply_tml_verified" in out["reason"]
    assert snaps == [] and out["applied"] == 0 and out["results"] == {}


def test_run_plan_refuses_when_any_snapshot_cannot_be_taken():
    cl = _Client()
    out, _, _ = _run(_plan(), cl, fetch=lambda i: None if i == "lb" else f"tml-{i}")
    assert out["status"] == "refused" and "nothing has been changed" in out["reason"]
    assert cl.calls == []
    out, _, _ = _run(_plan(), _Client(), snap_fail=True)
    assert out["status"] == "refused" and "disk full" in out["reason"]


def test_run_plan_refuses_when_the_dry_run_finds_a_real_problem():
    cl = _Client()
    out, lines, _ = _run(_plan(), cl,
                         validate=lambda e: (False, "DataType mismatch") if e == "board-tml"
                         else (True, ""))
    assert out["status"] == "refused" and cl.calls == []
    assert [p["id"] for p in out["problems"]] == ["lb"]
    assert any("Their Board" in ln and "DataType mismatch" in ln for ln in lines)


def test_run_plan_forgives_a_14544_that_names_only_planned_objects():
    cl = _Client()
    out, _, _ = _run(_plan(), cl, validate=lambda e: (False, _ERR_14544.format("Their Answer "))
                     if e == "model-tml" else (True, ""))
    assert out["status"] == "applied"
    out, _, _ = _run(_plan(), _Client(), validate=lambda e: (
        False, _ERR_14544.format("Somebody Elses Board")) if e == "model-tml" else (True, ""))
    assert out["status"] == "refused"


def test_run_plan_stops_at_the_first_failed_write():
    cl = _Client(fail={"lb"})
    out, lines, _ = _run(_plan(), cl)
    assert out["status"] == "stopped" and out["applied"] == 1
    assert cl.calls == [("delete", "a1"), ("apply", "lb")], "the model is never written"
    assert "m" not in out["results"] and out["results"]["lb"] == "the target rejected it"
    assert "/snap/dir" in out["reason"] and any("Stopping here" in ln for ln in lines)


def test_run_plan_counts_a_delete_that_did_not_take_as_a_failure():
    cl = _Client(unverified={"a1"})
    out, _, _ = _run(_plan(), cl)
    assert out["status"] == "stopped" and out["applied"] == 0
    assert cl.calls == [("delete", "a1")]
    assert out["results"]["a1"] == "still on the target after delete"


def test_run_plan_with_nothing_to_do_changes_nothing():
    cl = _Client()
    out, _, snaps = _run([], cl)
    assert out["status"] == "applied" and out["applied"] == 0 and cl.calls == [] and snaps == []


def test_the_plan_signature_follows_the_plan_not_the_order_it_was_ticked_in():
    from services.target_cascade import plan_signature
    p = _plan()
    assert plan_signature(p) == plan_signature(list(reversed(p)))
    assert plan_signature(p) != plan_signature(p[:2])
    assert plan_signature(p) != plan_signature(p + [{"id": "x", "action": "delete"}])
    assert len(plan_signature(p)) == 10


def test_the_join_key_signature_changes_only_with_the_join_keys():
    from services.target_cascade import join_key_signature
    jk = {"joins": [{"from": "dim", "with": "fact", "on": "[dim::k] = [fact::k]"}],
          "tables": ["dim"], "cut_off": ["dim"], "lost_columns": []}
    p = _plan()
    p[0]["join_key"] = jk
    base = join_key_signature(p)
    assert base == join_key_signature(list(reversed(p)))
    assert base == join_key_signature(p + [{"id": "x", "action": "delete"}]), \
        "a root with no join key does not reset the acknowledgement"
    q = _plan()
    q[0]["join_key"] = {**jk, "joins": jk["joins"] + [{"from": "d2", "with": "fact", "on": "x"}]}
    assert join_key_signature(q) != base
    assert join_key_signature(_plan()) == ""


# ── A target model that uses the column only in a join (D6 live run, ps-internal 2026-12-08) ──
# "JK D6 Target Model" joined jk_sales_d6 to jk_customers on customerID and surfaced neither
# column, so the walk found no reference, ThoughtSpot still named it as blocking, and the page
# said the two disagreed instead of planning the join's removal.

def _join_only(fact="jk_sales_d6", fact_alias=None):
    ref = fact_alias or fact
    return json.dumps({"model": {"name": "JK D6 Target Model", "model_tables": [
        dict({"name": fact, "joins": [
            {"with": "jk_customers", "on": f"[{ref}::customerID] = [jk_customers::customerID]",
             "type": "INNER", "cardinality": "MANY_TO_ONE"}]},
             **({"alias": fact_alias} if fact_alias else {})),
        {"name": "jk_customers"}],
        "columns": [{"name": "Total Price", "column_id": f"{ref}::totalPrice"},
                    {"name": "Customer State", "column_id": "jk_customers::state"}]}})


def test_a_model_using_the_column_only_in_a_join_is_planned_and_keeps_its_fact():
    tml = {"m": _join_only(), "a": _answer("By state", "Customer State")}
    deps = {"m": [{"id": "a", "name": "By state", "type": "QUESTION_ANSWER_BOOK"}]}
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "JK D6 Target Model", "type": "LOGICAL_TABLE"}],
        {"customerid"}, tml.get, lambda i: deps.get(i, []),
        qualified={"jk_sales_d6::customerID"})
    assert blocked == []
    by = {a["id"]: a for a in actions}
    assert by["m"]["action"] == "strip_columns"
    jk = by["m"]["join_key"]
    assert jk["tables"] == ["jk_customers"], "the fact stays; the dim it joined is cut off"
    assert jk["lost_columns"] == ["Customer State"]
    model = json.loads(by["m"]["new_edoc"])["model"]
    assert [t["name"] for t in model["model_tables"]] == ["jk_sales_d6"]
    assert [c["name"] for c in model["columns"]] == ["Total Price"]
    assert by["a"]["action"] == "delete", "an answer on the lost dim column goes too"


def test_a_join_written_with_an_alias_is_matched_to_its_table():
    tml = {"m": _join_only(fact="jk_sales_d6", fact_alias="Sales")}
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "JK D6 Target Model", "type": "LOGICAL_TABLE"}],
        {"customerid"}, tml.get, lambda i: [], qualified={"jk_sales_d6::customerID"})
    assert blocked == [] and actions[0]["join_key"]["tables"] == ["jk_customers"]
    assert actions[0]["removed"] == ["Sales::customerID"], "scoped as the join writes it"


def test_a_bare_column_name_never_plans_a_join():
    """Only ThoughtSpot's table-qualified statement may take a join out: the same bare name on
    another table is a different column (customer run 2026-10-09)."""
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "JK D6 Target Model", "type": "LOGICAL_TABLE"}],
        {"customerid"}, {"m": _join_only()}.get, lambda i: [], qualified=set())
    assert actions == [] and blocked == []


def test_without_cardinality_a_join_only_column_whose_table_is_cut_off_is_still_refused():
    """No direction in the joins, so nothing says which table is the fact: both ends lose their
    only join, every table would go, and the guard refuses."""
    doc = json.loads(_join_only())
    for mt in doc["model"]["model_tables"]:
        for j in mt.get("joins") or []:
            j.pop("cardinality")
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "JK D6 Target Model", "type": "LOGICAL_TABLE"}],
        {"customerid"}, {"m": json.dumps(doc)}.get, lambda i: [],
        qualified={"jk_sales_d6::customerID"})
    assert actions == [] and blocked and "every join" in blocked[0]["reason"]


def _dims_declared_many_to_one():
    """The customer's shape (2026-12-10): several tables declare MANY_TO_ONE INTO the
    bridge from their own end, so by cardinality each of them looks like a fact, the location
    dim included. Its only join is on its own key."""
    j = lambda w, on: {"with": w, "on": on, "type": "INNER", "cardinality": "MANY_TO_ONE"}
    return json.dumps({"model": {"name": "Bridge Target Model", "model_tables": [
        {"name": "fact_bridge"},
        {"name": "dim_ddd", "joins": [j("fact_bridge", "[dim_ddd::ACCOUNT_ID] = [fact_bridge::ACCOUNT_ID]")]},
        {"name": "fact_sales", "joins": [j("fact_bridge", "[fact_sales::CID] = [fact_bridge::CID]"),
                                         j("dim_product", "[fact_sales::PRODUCT_KEY] = [dim_product::PRODUCT_KEY]")]},
        {"name": "dim_product"},
        {"name": "dim_location", "joins": [j("fact_bridge", "[dim_location::LOCATION_ID] = [fact_bridge::LOCATION_ID]")]}],
        "columns": [{"name": "Sales", "column_id": "fact_sales::SALES"},
                    {"name": "Product", "column_id": "dim_product::NAME"},
                    {"name": "City", "column_id": "dim_location::CITY"}]}})


def test_a_dim_that_declares_its_only_join_many_to_one_is_still_cut_off():
    """Customer run 2026-12-10: the plan said "1 join goes" and pruned nothing, because the location dim,
    on the many side of the join it declares, counted as a fact and its lone part was kept as
    well as the main one. A split model keeps ONE part: the one with the most facts, then the
    most tables. Two parts can never both stay (ThoughtSpot refuses it)."""
    tml = {"m": _dims_declared_many_to_one(), "a": _answer("By city", "City"),
           "k": _answer("Sales", "Sales")}
    deps = {"m": [{"id": "a", "name": "By city", "type": "QUESTION_ANSWER_BOOK"},
                  {"id": "k", "name": "Sales", "type": "QUESTION_ANSWER_BOOK"}]}
    actions, blocked = plan_cascade(
        [{"id": "m", "name": "Bridge Target Model", "type": "LOGICAL_TABLE"}],
        {"location_id"}, tml.get, lambda i: deps.get(i, []),
        qualified={"dim_location::location_id"})
    assert blocked == []
    by = {a["id"]: a for a in actions}
    jk = by["m"]["join_key"]
    assert jk["tables"] == ["dim_location"] and jk["cut_off"] == ["dim_location"]
    assert jk["lost_columns"] == ["City"]
    model = json.loads(by["m"]["new_edoc"])["model"]
    assert "dim_location" not in [t["name"] for t in model["model_tables"]]
    assert by["a"]["action"] == "delete" and "k" not in by


def test_a_lone_fact_still_wins_over_a_part_with_no_fact():
    """The rule the fact test was built for (2026-12-07) still holds: every join of the fact used
    the dropped key, so the fact is alone and the dims are what is cut off."""
    from services.import_diagnostics import table_cleanup_findings
    from services.import_diagnostics import drop_columns
    src = [{"edoc": _join_only()}]
    new, _ = drop_columns(src, {"jk_sales_d6::customerID"})
    assert [f["table"] for f in table_cleanup_findings(new, src)] == ["jk_customers"]
