"""The bundle side of the combined apply on TML Validation, and the page state it leaves behind.

On TML Validation, once a dry run has found what stands in the way, one action applies everything
the operator ticked: the target clean-up ("What the target holds", run by
target_cascade.run_plan), then the bundle changes (realign, recase, drop, prune), then one
VALIDATE_ONLY of the resulting bundle. Customer decision D6 (2026-11-26): one validation after the
combined apply, the plain validate both earlier apply paths ran, not the multi-pass dry run.
Next follows whichever of the two ran last (next_unlocked).

Everything here works on a plain mapping, so the page passes st.session_state and the tests pass
a dict. No Streamlit import.
"""
from services.import_diagnostics import (
    blocking, drop_columns, prune_tables_whole, realign_column_types, recase_columns)
from services.target_cascade import planned_names, stale_after_apply

# The dry run's result. Cleared together: an accepted warning from an old dry run must not sit
# beside a new result.
DRYRUN_KEYS = ("discovered_findings", "discovered_meta", "accepted_warnings")
# The tick sets the action consumes. The default-ticked checkboxes (dropfml_, dropdang_,
# droptbl_) are widgets and are left alone, as "Apply all" always has.
TICK_KEYS = ("wh_drop_selected", "src_drop_selected", "src_type_drop_selected",
             "tm_drop_selected", "tm_realign_selected", "tc_recase_selected", "tc_drop_selected")
# The clean-up panel's cached walk of the target.
CLEANUP_CACHE_KEYS = ("_casc_key", "_casc_nodes", "_casc_roots", "_casc_blocked", "_casc_disp",
                      "_casc_authors", "_casc_unres", "_casc_joins", "_casc_inpromo",
                      "_casc_res_err")
# An import partly run on Git Operations.
IMPORT_KEYS = ("import_phase", "import_core_results", "import_leaf_files", "import_leaf_errors",
               "import_core_failed", "merge_failed")
# Git Operations' reading of target dependents.
GITOPS_DEP_KEYS = ("_tgt_dep_rows", "tgt_dep_selected")
# Confirmations of a target plan. Keyed "<prefix>::<plan signature>", so a changed plan gets an
# empty box.
CONFIRM_PREFIXES = ("apply_all_del_confirm", "apply_all_jk_ack", "blk_del_confirm", "blk_jk_ack")


def next_unlocked(state):
    """Whether Next on TML Validation is open: the latest validation, whichever action ran it,
    has nothing blocking. Any blocking result, a failed request, or no validation yet keeps it
    locked, so a promotion never moves on past something the target refused.

    "Validate against target" leaves discovered_meta; the combined apply removes it and leaves
    validation_ok / validation_errors, as the single-pass applies do."""
    if state.get("unpromotable_objects"):
        # Selected objects of a kind the tool can't promote were left out of the validation,
        # so a clean result says nothing about them, and import would silently skip them.
        return False
    meta = state.get("discovered_meta")
    if meta is not None:
        if meta.get("reason") == "request_failed":
            return False
        return not blocking(state.get("discovered_findings") or [])
    return "validation_ok" in state and not state.get("validation_errors")


def collect_ticks(state, fml_drop, dang_drop, tbl_drop):
    """What the operator has ticked across the page: {"realign": {table::col: type},
    "recase": {table::col: casing}, "drops": {table::col or bare name}, "tables": {name}}.

    Invalid-formula and dangling-reference drops are bare names, the rest are scoped. A column
    ticked to realign or recase is kept, never also dropped."""
    drops = set(fml_drop or ()) | set(dang_drop or ())
    for k in ("wh_drop_selected", "src_drop_selected", "src_type_drop_selected",
              "tm_drop_selected", "tc_drop_selected"):
        drops |= set(state.get(k) or ())
    to = state.get("_tm_realign_to") or {}
    realign = {k: to[k] for k in (state.get("tm_realign_selected") or ()) if to.get(k)}
    cto = state.get("_tc_case_to") or {}
    recase = {k: cto[k] for k in (state.get("tc_recase_selected") or ()) if cto.get(k)}
    drops -= set(realign) | set(recase)
    return {"realign": realign, "recase": recase, "drops": drops, "tables": set(tbl_drop or ())}


def is_empty(ticks):
    return not any(ticks.get(k) for k in ("realign", "recase", "drops", "tables"))


def recase_map(scoped_to_case):
    """{"Table::col": casing} -> the {table_lower: {col_lower: casing}} shape recasing takes."""
    out = {}
    for sk, case in (scoped_to_case or {}).items():
        t, _, c = sk.partition("::")
        if t and c and case:
            out.setdefault(t.strip().lower(), {})[c.strip().lower()] = case
    return out


def bundle_part(items, ticks):
    """Apply the ticks to a copy of the bundle: realign, then recase, then drop, then prune whole
    tables. Returns (new_items, summary); `items` is not changed. summary holds the drop
    manifest, the prune summary, and what was realigned, recased, dropped and pruned."""
    out = list(items or [])
    s = {"realigned": dict(ticks.get("realign") or {}), "recased": dict(ticks.get("recase") or {}),
         "dropped": set(ticks.get("drops") or ()), "pruned": set(ticks.get("tables") or ()),
         "manifest": {}, "prune_summary": {}}
    if s["realigned"]:
        out, _ = realign_column_types(out, s["realigned"])
    if s["recased"]:
        out, _ = recase_columns(out, recase_map(s["recased"]))
    if s["dropped"]:
        out, s["manifest"] = drop_columns(out, s["dropped"])
    if s["pruned"]:
        out, s["prune_summary"] = prune_tables_whole(out, s["pruned"])
    s["changed"] = bool(s["realigned"] or s["recased"] or s["dropped"] or s["pruned"])
    return out, s


def record_drop(state, man):
    """Add a drop_columns manifest to the counters Import Results reports."""
    man = man or {}
    for k, m in (("dropped_cols_count", "columns"), ("dropped_vizs_count", "vizzes"),
                 ("dropped_joins_count", "joins")):
        state[k] = state.get(k, 0) + man.get(m, 0)
    if man.get("column_names"):
        state.setdefault("dropped_cascade_names", set()).update(man["column_names"])
    if man.get("formulas"):
        state.setdefault("dropped_formula_names", []).extend(man["formulas"])


def remember(state, summary):
    """Record the bundle changes so a rebuild re-applies them and the team's saved choices (read
    from these keys after the page refreshes) include them. Bare-name drops are applied by name
    and never remembered; pruned tables last for the session only (D7)."""
    if summary.get("realigned"):
        state.setdefault("realign_types", {}).update(summary["realigned"])
    if summary.get("recased"):
        state.setdefault("recase_target_approved", {}).update(summary["recased"])
    if summary.get("dropped"):
        state.setdefault("dropped_col_names", set()).update(summary["dropped"])
        scoped = {k for k in summary["dropped"] if "::" in k}
        if scoped:
            state.setdefault("skip_columns", set()).update(scoped)
    if summary.get("pruned"):
        state.setdefault("prune_tables", set()).update(summary["pruned"])


def _pop(state, keys):
    for k in keys:
        state.pop(k, None)


def _pop_prefixed(state, prefixes):
    for k in [k for k in list(state.keys()) if isinstance(k, str) and k.startswith(prefixes)]:
        state.pop(k, None)


def _forget_target(state):
    """Everything that describes the target as it was before a write."""
    _pop(state, CLEANUP_CACHE_KEYS + GITOPS_DEP_KEYS)
    _pop_prefixed(state, ("casc_pick_",) + CONFIRM_PREFIXES)


def settle(state, *, target=None, actions=(), bundle_changed=False, validation=None, notes=(),
           keep_ticks=False):
    """Leave the page in the right state after the action, and the one-shot report
    (`_apply_report`, {"kind", "lines"}) that the page shows once after it refreshes.

    target: run_plan's outcome, or None when nothing on the target was ticked.
    actions: the target plan run_plan was given, to recognise a target still catching up.
    bundle_changed: whether the bundle part changed anything.
    validation: None when none ran, {"failed": message} when the request failed, else
    {"errors": [...], "ok": [...]}.
    notes: lines about the bundle part to add to the report.
    keep_ticks: the action did not apply the page's bundle ticks (the clean-up panel's own Apply
    in single-pass mode), so they stay ticked.
    """
    lines = list(notes or ())
    status = (target or {}).get("status")
    wrote = bool(target) and (target.get("applied") or 0) > 0
    snap = (target or {}).get("snapshot_dir")
    if target:
        lines.insert(0, target.get("reason") or "")
        lines[1:1] = [f"{p.get('name') or p.get('id')}: {p.get('error')}"
                      for p in target.get("problems") or []]
        if snap and status != "refused":
            lines.append(f"Each object's TML before the change is saved in `{snap}`.")

    if status == "refused":
        lines.append("So nothing was changed on the target or in the promotion, no validation "
                     "ran, and every tick is as it was.")
        state["_apply_report"] = {"kind": "refused", "lines": lines}
        return state["_apply_report"]

    if status == "stopped":
        _pop(state, DRYRUN_KEYS + ("validation_errors", "validation_ok"))
        _forget_target(state)
        lines.append("The promotion was not changed and no validation ran. Run Validate against "
                     "target to see where things stand.")
        state["_apply_report"] = {"kind": "stopped", "lines": lines}
        return state["_apply_report"]

    if wrote:
        _forget_target(state)

    if validation is None or "failed" in validation:
        msg = (validation or {}).get("failed") or "no validation ran"
        if wrote:
            _pop(state, DRYRUN_KEYS + ("validation_errors", "validation_ok"))
            lines.append(f"The changes were applied, but the validation request failed ({msg}). "
                         "Run Validate against target again.")
        else:
            lines.append(f"The validation request failed ({msg}). Nothing else was cleared, so "
                         "applying again gives the same result.")
        state["_apply_report"] = {"kind": "request_failed", "lines": lines}
        return state["_apply_report"]

    errors = list(validation.get("errors") or [])
    ok = list(validation.get("ok") or [])
    lagging = (wrote and bool(errors)
               and stale_after_apply([{"error": e.get("error")} for e in errors],
                                     planned_names(actions)))
    if lagging:
        state["validation_errors"] = []
        state.pop("validation_ok", None)
        kind = "lagging"
        lines.append("Clean-up applied. The target still names objects that were just removed: "
                     "its dependency state has not caught up yet. Wait a minute and run Validate "
                     "against target again.")
    else:
        state["validation_errors"] = errors
        state["validation_ok"] = ok
        kind = "blocked" if errors else "applied"
        lines.append(f"The validation still reports {len(errors)} file(s)." if errors
                     else "The validation passed.")
    _pop(state, DRYRUN_KEYS + (() if keep_ticks else TICK_KEYS))
    target_only = bool(target) and bool(actions) and not bundle_changed
    if not target_only:
        _pop(state, IMPORT_KEYS + ("silent_drops", "_source_col_map"))
    state["_apply_report"] = {"kind": kind, "lines": lines}
    return state["_apply_report"]
