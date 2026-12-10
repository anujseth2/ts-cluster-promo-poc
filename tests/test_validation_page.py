"""Page tests: TML Validation's combined apply, run through the real app.py (tests/validation_page.py).
"""
import os
import re
import socket
from pathlib import Path

import pytest

from validation_page import REPO, Page


def _listing(root):
    root = Path(root)
    if not root.exists():
        return {}
    return {str(p.relative_to(root)): p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}


# ── 3. the harness itself ─────────────────────────────────────────────────────────────────────

def test_step_3_renders_the_dry_run_with_the_clean_up_tree_and_no_network(tmp_path, monkeypatch):
    p = Page(tmp_path, monkeypatch).run()
    assert p.checkbox("casc_pick_om") and p.checkbox("casc_pick_a1"), "both roots offered"
    assert p.button(label_starts="Apply all resolutions")
    assert ("find_objects_by_name", ("Other Model", "Their Answer")) in p.target.calls
    assert p.target.writes() == [] and p.socket_attempts == []


def test_opening_a_socket_fails_the_test(tmp_path, monkeypatch):
    Page(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="never open a socket"):
        socket.create_connection(("example.com", 443))


def test_nothing_is_written_to_the_real_config_or_logs(tmp_path, monkeypatch):
    before = (_listing(REPO / "config"), _listing(REPO / "logs"))
    p = Page(tmp_path, monkeypatch).run()
    p.checkbox("casc_pick_a1").check().run()
    after = (_listing(REPO / "config"), _listing(REPO / "logs"))
    assert before == after
    assert (p.dir / "config" / "teams.local.json").exists(), "the copy wrote its own config"
    assert not any(k.startswith(("TS_", "GITHUB_")) and v not in ("dummy", "owner/repo")
                   and "invalid" not in v for k, v in os.environ.items())


# ── Next follows the latest validation ────────────────────────────────────────────────────────

def test_next_stays_locked_after_a_dry_run_that_found_blocking_issues(tmp_path, monkeypatch):
    p = Page(tmp_path, monkeypatch).run()
    assert p.button("next_3").disabled


def test_next_opens_after_a_clean_dry_run(tmp_path, monkeypatch):
    from validation_page import dry_run_state
    s = dry_run_state()
    s.update(validation_errors=[], validation_ok=["(discovered clean)"], discovered_findings=[],
             discovered_meta={"clean": True, "passes": 1, "reason": "clean"})
    p = Page(tmp_path, monkeypatch, state=s).run()
    assert not p.button("next_3").disabled


def test_warnings_alone_do_not_lock_next(tmp_path, monkeypatch):
    from validation_page import dry_run_state
    s = dry_run_state()
    s.update(discovered_findings=[{"kind": "measure_to_attribute", "severity": "warning",
                                   "object": "fact_sales", "column": "amount"}],
             discovered_meta={"clean": True, "passes": 1, "reason": "clean"})
    p = Page(tmp_path, monkeypatch, state=s).run()
    assert not p.button("next_3").disabled


# ── 4. the single action in dry-run mode ──────────────────────────────────────────────────────
# Its DELETE box and join-key tick sit by the bottom button, keyed to the plan they confirm.
from validation_page import ERR_14544, ok_all  # noqa: E402
from services.target_cascade import join_key_signature, plan_signature  # noqa: E402

APPLY = "Apply all resolutions"
BOTH_KINDS = "covers what ThoughtSpot has reported so far"


def _page(tmp_path, monkeypatch, **extra):
    from validation_page import dry_run_state
    s = dry_run_state()
    s.update(extra)
    return Page(tmp_path, monkeypatch, state=s).run()


def _apply(p):
    return p.button(label_starts=APPLY)


def _delete_box(p, prefix="apply_all"):
    boxes = p.text_input_starting(f"{prefix}_del_confirm::")
    assert len(boxes) <= 1
    return boxes[0] if boxes else None


def _ack(p, prefix="apply_all"):
    ticks = [c for c in p.at.checkbox if (c.key or "").startswith(f"{prefix}_jk_ack::")]
    return ticks[0] if ticks else None


def _tick(p, *roots):
    for r in roots:
        p.checkbox(f"casc_pick_{r}").check()
    return p.run()


def _confirm(p, ack=True, prefix="apply_all"):
    _delete_box(p, prefix).input("DELETE")
    p.run()
    if ack and _ack(p, prefix):
        _ack(p, prefix).check()
        p.run()
    return p


def _columns(p, table):
    import json
    for it in p.state("transformed_items"):
        d = json.loads(it["edoc"])
        if (d.get("table") or {}).get("name") == table:
            return {c["name"] for c in d["table"]["columns"]}
    return None


# 4.1 what is shown

def test_the_clean_up_panel_has_no_apply_of_its_own_in_dry_run_mode(tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch), "a1")
    assert not [b for b in p.at.button if (b.key or "").startswith("blk_del_go")]
    assert not p.text_input_starting("blk_del_confirm")
    assert _apply(p) is not None


def test_the_label_counts_target_objects_and_bundle_changes(tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::week"}), "om")
    label = _apply(p).label
    assert "2 target object(s)" in label, label       # Other Model and the board hanging off it
    assert "1 column(s)" in label, label


def test_delete_is_asked_only_for_a_ticked_root_and_empties_when_the_plan_changes(
        tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::week"})
    assert _delete_box(p) is None and not _apply(p).disabled
    p = _tick(p, "a1")
    assert _delete_box(p).key == f"apply_all_del_confirm::{plan_signature(_acts(p, 'a1'))}"
    assert _apply(p).disabled
    _confirm(p)
    assert not _apply(p).disabled
    p = _tick(p, "om")
    assert _delete_box(p).value == "", "a DELETE typed for one plan must not carry to another"
    assert _apply(p).disabled


def _acts(p, *roots):
    from services.target_cascade import subtree_actions
    return subtree_actions(p.state("_casc_nodes"), list(roots))


def test_the_join_key_acknowledgement_is_required_and_keyed_to_the_join_keys(
        tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch), "om")
    _confirm(p, ack=False)
    assert _ack(p).key == f"apply_all_jk_ack::{join_key_signature(_acts(p, 'om'))}"
    assert _apply(p).disabled, "DELETE alone is not enough for a join key"
    _ack(p).check()
    p.run()
    assert not _apply(p).disabled
    p = _tick(p, "a1")                          # same join keys, larger plan
    assert _ack(p).value, "ticking an unrelated root keeps the acknowledgement"
    assert _delete_box(p).value == ""


def test_an_unplannable_object_disables_the_action_until_the_roots_are_unticked(
        tmp_path, monkeypatch):
    s = __import__("validation_page").dry_run_state()
    s["wh_drop_selected"] = {"fact_sales::week"}
    p = Page(tmp_path, monkeypatch, state=s)
    p.target.objects["lb"]["tml"] = "not tml"            # the board cannot be read, so not planned
    p.run()
    assert p.state("_casc_blocked"), "the walk should have found an unplannable object"
    p = _tick(p, "om")
    assert _apply(p).disabled
    assert "cannot be planned" in (_apply(p).help or "")
    p.checkbox("casc_pick_om").uncheck()
    p.run()
    assert not _apply(p).disabled, "the bundle part alone can still be applied"


def test_both_kinds_ticked_says_the_clean_up_covers_only_what_was_reported(tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch), "a1")
    assert BOTH_KINDS not in p.texts()
    p = _tick(_page(tmp_path / "2", monkeypatch, wh_drop_selected={"fact_sales::week"}), "a1")
    assert BOTH_KINDS in p.texts()


def test_a_ticked_join_key_drop_is_warned_about_above_the_action(tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::k"})
    assert any("dim_cust" in str(w.value) for w in p.at.warning)


# 4.2 what one click does

def _validates(p):
    """VALIDATE_ONLY calls carrying the whole bundle (2 tables + 1 model), not a plan's one file."""
    return [c for c in p.target.validations() if c[2] == 3]


def test_both_parts_run_target_first_then_bundle_then_one_validation(tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::week"}), "om")
    _confirm(p)
    start = len(p.target.calls)
    _apply(p).click()
    p.run()
    calls = p.target.calls[start:]
    kinds = [c[0] if c[0] != "import_tml" else f"validate{c[2]}" for c in calls]
    writes = [i for i, k in enumerate(kinds) if k in ("apply", "delete")]
    assert [calls[i] for i in writes] == [("apply", "lb"), ("apply", "om")], "leaves first"
    assert kinds.index("export_tml") < kinds.index("validate1") < writes[0]
    assert kinds.count("validate3") == 1 and kinds.index("validate3") > writes[-1]
    assert "week" not in _columns(p, "fact_sales")
    assert len(p.log("target_deletes.jsonl")) == 1 and p.log("target_deletes.jsonl")[0]["snapshot"]
    assert [r["tag"] for r in p.log("apply_detail.jsonl")] == ["combined_apply"]
    assert len(p.log("validate_runs.jsonl")) == 1
    assert "The validation passed." in p.texts()
    p.refresh()
    assert p.state("discovered_meta") is None
    assert not p.button("next_3").disabled, "a clean apply-and-revalidate opens Next"
    assert "Validation passed" in p.texts() and p.checkbox("casc_pick_om") is None


def test_a_failed_dry_run_of_the_plan_changes_nothing_anywhere(tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::week"}), "om")
    p.target.validate = lambda s, pol: (
        [{"name": "x", "status": "ERROR", "error": "nope"}] if len(s) == 1 else ok_all(s, pol))
    _confirm(p)
    before = p.state("discovered_findings")
    _apply(p).click()
    p.run()
    assert p.target.writes() == [] and _validates(p) == []
    assert "week" in _columns(p, "fact_sales")
    assert p.state("wh_drop_selected") == {"fact_sales::week"}
    assert p.state("discovered_findings") == before
    assert "nothing was changed" in p.texts().lower()


def test_a_write_failing_partway_leaves_the_bundle_and_offers_no_stale_plan(tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::week"}), "om")
    p.target.fail_write = {"om"}
    _confirm(p)
    _apply(p).click()
    p.run()
    assert p.target.writes() == [("apply", "lb"), ("apply", "om")]
    assert _validates(p) == []
    assert "week" in _columns(p, "fact_sales")
    assert re.search(r"logs[\\/]snapshots", p.texts()), \
        "the way back stays on screen after the refresh"
    p.refresh()
    assert p.checkbox("casc_pick_om") is None and "Validation passed" not in p.texts()
    assert p.button("next_3").disabled, "Next waits for Validate against target"


def test_a_snapshot_keeps_non_ascii_tml_as_utf8(tmp_path, monkeypatch):
    """The saved TML is the only way back, and a target object can hold any character. Saved
    in the machine's default instead (cp1252 on Windows), ✓ and 東京 fail and stop the clean-up."""
    from validation_page import dry_run_state
    label = "Région ✓ 東京"
    s = dry_run_state()
    s["wh_drop_selected"] = {"fact_sales::week"}
    p = Page(tmp_path, monkeypatch, state=s)
    p.target.objects["om"]["tml"] = p.target.objects["om"]["tml"].replace("Region Label", label)
    _tick(p.run(), "om")
    _confirm(p)
    _apply(p).click()
    p.run()
    assert ("apply", "om") in p.target.writes(), "the clean-up ran instead of stopping"
    saved = [f.read_bytes().decode("utf-8") for f in (p.dir / "logs" / "snapshots").rglob("*")
             if f.is_file()]
    assert any(label in t for t in saved), "the snapshot holds the label as UTF-8"


def test_a_target_still_catching_up_is_not_shown_as_passed(tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch), "a1")
    lag = ERR_14544.replace("<li>Other Model</li>", "")
    p.target.validate = lambda s, pol: (
        [{"name": "fact_sales", "status": "ERROR", "error": lag}] + ok_all(s[1:], pol)
        if len(s) == 3 else ok_all(s, pol))
    _confirm(p)
    _apply(p).click()
    p.run()
    assert p.target.writes() == [("delete", "a1")]
    assert "has not caught up" in p.texts()
    assert "Validation passed" not in p.refresh().texts()
    assert p.state("validation_errors") == [] and p.state("validation_ok") is None


def test_a_drop_that_blocks_on_another_target_object_is_reported_as_blocked(
        tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::week"}), "a1")
    new = ERR_14544.replace("region", "week").replace(
        "<li>Their Answer </li><li>Other Model</li>", "<li>Another Model</li>")
    p.target.validate = lambda s, pol: (
        [{"name": "fact_sales", "status": "ERROR", "error": new}] + ok_all(s[1:], pol)
        if len(s) == 3 else ok_all(s, pol))
    _confirm(p)
    _apply(p).click()
    p.run()
    assert "still reports 1 file(s)" in p.texts()
    assert len(p.state("validation_errors")) == 1
    p.refresh()
    assert "Another Model" in p.texts() and "Validation passed" not in p.texts()
    assert p.button("next_3").disabled, "a blocked re-validation keeps Next locked"


def test_drops_only_asks_no_delete_and_matches_apply_all(tmp_path, monkeypatch):
    p = _page(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::week"}, import_phase="leaves")
    assert _delete_box(p) is None
    _apply(p).click()
    p.run()
    # What today's "Apply all" leaves for the same ticks (captured against the unchanged page),
    # plus accepted_warnings, which now goes with the rest of the dry-run result.
    assert p.target.writes() == [] and len(_validates(p)) == 1
    assert p.state("validation_errors") == [] and len(p.state("validation_ok")) == 3
    for k in ("discovered_findings", "discovered_meta", "accepted_warnings", "wh_drop_selected",
              "import_phase", "silent_drops", "_source_col_map", "prune_tables"):
        assert p.state(k) is None, k
    assert p.state("skip_columns") == {"fact_sales::region", "fact_sales::week"}
    assert p.state("dropped_col_names") == {"fact_sales::region", "fact_sales::week"}
    assert p.state("dropped_cascade_names") == {"Region", "Week", "fact_sales.week",
                                                "fact_sales::region"}
    assert "week" not in _columns(p, "fact_sales")


def test_clean_up_only_leaves_an_import_in_progress_alone(tmp_path, monkeypatch):
    p = _tick(_page(tmp_path, monkeypatch, import_phase="leaves"), "a1")
    _confirm(p)
    _apply(p).click()
    p.run()
    assert p.target.writes() == [("delete", "a1")]
    assert p.state("import_phase") == "leaves"


def test_the_drops_are_remembered_for_the_team(tmp_path, monkeypatch):
    import json
    p = _page(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::week"},
              _choices_loaded_for="Example Team")
    _apply(p).click()
    p.run()
    saved = json.loads((p.dir / "config" / "choices.local.json").read_text())
    assert "fact_sales::week" in json.dumps(saved), saved


# ── 5. single-pass mode keeps the panel's own Apply, on the shared code ──────────────────────

def _single_pass(tmp_path, monkeypatch, **extra):
    """A single "Validate" reported the 14544 and the missing column; no dry-run result."""
    from validation_page import dry_run_state
    s = dry_run_state()
    for k in ("discovered_findings", "discovered_meta", "accepted_warnings"):
        s.pop(k)
    s.update(extra)
    return Page(tmp_path, monkeypatch, state=s).run()


def test_single_pass_mode_shows_the_panels_own_apply(tmp_path, monkeypatch):
    p = _tick(_single_pass(tmp_path, monkeypatch), "a1")
    assert p.button("blk_del_go") is not None
    assert _delete_box(p, "blk") is not None and _delete_box(p) is None


def test_single_pass_delete_and_acknowledgement_empty_when_the_plan_changes(tmp_path, monkeypatch):
    p = _tick(_single_pass(tmp_path, monkeypatch), "a1")
    assert _delete_box(p, "blk").key == f"blk_del_confirm::{plan_signature(_acts(p, 'a1'))}"
    _confirm(p, prefix="blk")
    assert not p.button("blk_del_go").disabled
    p = _tick(p, "om")
    assert _delete_box(p, "blk").value == "" and p.button("blk_del_go").disabled
    assert _ack(p, "blk").key == f"blk_jk_ack::{join_key_signature(_acts(p, 'a1', 'om'))}"


def test_single_pass_apply_runs_the_plan_in_order_then_checks_the_target(tmp_path, monkeypatch):
    p = _tick(_single_pass(tmp_path, monkeypatch), "om")
    _confirm(p, prefix="blk")
    start = len(p.target.calls)
    p.button("blk_del_go").click()
    p.run()
    calls = p.target.calls[start:]
    kinds = [c[0] if c[0] != "import_tml" else f"validate{c[2]}" for c in calls]
    writes = [i for i, k in enumerate(kinds) if k in ("apply", "delete")]
    assert [calls[i] for i in writes] == [("apply", "lb"), ("apply", "om")]
    assert kinds.index("export_tml") < kinds.index("validate1") < writes[0]
    assert kinds.count("validate3") == 1 and kinds.index("validate3") > writes[-1]
    assert "week" in _columns(p, "fact_sales"), "the clean-up alone leaves the bundle as it is"
    assert p.log("target_deletes.jsonl")[0]["snapshot"]


def test_single_pass_lagging_target_is_reported_not_passed(tmp_path, monkeypatch):
    p = _tick(_single_pass(tmp_path, monkeypatch), "a1")
    lag = ERR_14544.replace("<li>Other Model</li>", "")
    p.target.validate = lambda s, pol: (
        [{"name": "fact_sales", "status": "ERROR", "error": lag}] + ok_all(s[1:], pol)
        if len(s) == 3 else ok_all(s, pol))
    _confirm(p, prefix="blk")
    p.button("blk_del_go").click()
    p.run()
    assert "has not caught up" in p.texts()
    assert "Validation passed" not in p.refresh().texts()


def test_single_pass_clean_up_keeps_the_bundle_ticks(tmp_path, monkeypatch):
    p = _tick(_single_pass(tmp_path, monkeypatch, wh_drop_selected={"fact_sales::week"}), "a1")
    _confirm(p, prefix="blk")
    p.button("blk_del_go").click()
    p.run()
    assert p.target.writes() == [("delete", "a1")]
    assert p.state("wh_drop_selected") == {"fact_sales::week"}, "not this button's to consume"


def test_the_target_plan_sequence_has_one_home():
    src = (REPO / "app.py").read_text(encoding="utf-8")
    for name in ("snapshot_plan(", "dry_run_plan(", "apply_order(", "missing_capabilities("):
        assert name not in src, f"app.py calls {name} itself; run_plan owns the sequence"


# ── found in the live run: a join-only use of a column not yet dropped ──────────────────────

def test_a_target_model_using_the_column_only_in_a_join_is_planned_before_the_drop_is_applied(
        tmp_path, monkeypatch):
    """First dry run of a promotion: the target warehouse lacks the column, so it is found missing
    and ticked, not yet dropped from the bundle, and a target model uses it only in a join. The
    14544 names the table and the column, which is enough to plan that model's join removal."""
    import json
    from services.import_diagnostics import classify_import_errors
    from validation_page import ERR_WEEK, OTHER_MODEL, _bundle, dry_run_state
    s = dry_run_state()
    s["transformed_items"] = _bundle(with_region=True)
    for k in ("dropped_col_names", "skip_columns", "dropped_cascade_names"):
        s.pop(k)
    # As ThoughtSpot really answers (ps-internal 2026-12-08): the failed table file comes back
    # named "unknown", so the 14544 names the column but not its table. The dry run's own
    # missing-column finding is what ties the column to the table.
    rows = [{"name": "unknown", "type": "LOGICAL_TABLE", "status": "ERROR", "error": ERR_14544},
            {"name": "unknown", "type": "LOGICAL_TABLE", "status": "ERROR",
             "error": ERR_WEEK.replace("week", "region")},
            {"name": "unknown", "type": "LOGICAL_TABLE", "status": "ERROR", "error": ERR_WEEK}]
    s["validation_errors"] = rows
    s["discovered_findings"] = classify_import_errors(rows)
    s["wh_drop_selected"] = {"fact_sales::region"}
    p = Page(tmp_path, monkeypatch, state=s)
    om = json.loads(OTHER_MODEL)
    om["model"]["columns"] = [c for c in om["model"]["columns"] if c["name"] != "Region"]
    p.target.objects["om"]["tml"] = json.dumps(om)
    p.run()
    node = (p.state("_casc_nodes") or {}).get("om") or {}
    assert node.get("action") == "strip_columns" and node.get("join_key"), node
    assert "disagree" not in p.texts()
