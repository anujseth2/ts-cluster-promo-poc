"""Plan the full cascade of changes a dropped column forces on the TARGET.

A column does not go quietly. Anything on the target that references it blocks the import, and
"anything" is a tree: a model uses the column, that model has answers and liveboards, and those
may feed further objects. Deleting the top of the tree to unblock an import is the blunt answer
and takes work nobody asked to lose, so each kind is handled the way that costs least:

    model      strip the column out of it, then walk ITS dependents
    liveboard  remove only the tiles that use the column, leaving the rest of the board,
               OR delete it outright when every tile on it uses the column
    answer     delete it, because an answer IS a single visualisation

One rule sits under the last two: delete the object when EVERY visualisation in it is impacted,
trim it when only some are. An answer is simply the case that always has exactly one.

Planning is separated from doing on purpose. The plan is built first, in full, with no writes:
it can be shown to the operator, dry-run against the cluster, and refused as a whole. A cascade
applied halfway leaves the target inconsistent AND the import still blocked, which is worse than
not starting.

IO is injected (fetch_tml, fetch_deps) so the walk is testable without a cluster.
"""

import re

from services.import_diagnostics import (
    _parse_edoc, classify_import_errors, dependents_using_columns, drop_columns, drop_tables,
    strip_vizzes_from_tml, table_cleanup_findings,
)
from services.joins import join_key_impact

MODEL_KINDS = ("model", "worksheet")
# A column reference in a join's ON clause: [table or alias::column].
_JOIN_REF = re.compile(r"\[([^\[\]:]+)::([^\[\]]+)\]")


def _model_columns(items):
    doc = _parse_edoc(items[0]) if items else {}
    for k in MODEL_KINDS:
        if doc.get(k):
            return doc[k].get("columns") or []
    return []


def _kind_of(doc):
    if not isinstance(doc, dict):
        return "?"
    for k in ("liveboard", "answer", "model", "worksheet", "table"):
        if k in doc:
            return k
    return "?"


def plan_cascade(seeds, column_names, fetch_tml, fetch_deps, skip_ids=(), skip_names=(),
                 named=(), qualified=()):
    """Walk the dependency tree and decide what happens to each object.

    seeds:        [{"id", "name", "type"}] objects already known to reference the column
    column_names: every spelling of the dropped column(s) (see scan_names_for_drops)
    fetch_tml:    id -> edoc string, or None when it cannot be read
    fetch_deps:   id -> [{"id", "name", "type"}] dependents of that object
    skip_ids:     objects the promotion itself is updating — never touched here
    skip_names:   the same exclusion by NAME, for objects the walk discovers mid-flight and
                  whose target guid the caller therefore does not know up front. The model
                  being promoted depends on its own table, so it turns up as a dependent of
                  its own drop; stripping or deleting it would undo the promotion itself.

    Returns (actions, blocked).

    actions: [{"id","name","type","action","detail","removed","verify","new_edoc"}] where action
             is one of "strip_columns" | "remove_tiles" | "delete". new_edoc is None for a delete,
             "removed" is the audit record of what the edit took out, and "verify" is what must be
             true on a fresh re-read for the write to count — pass it straight to
             TSClient.apply_tml_verified as keyword arguments.
    blocked: [{"id","name","reason"}] anything that cannot be planned — unreadable, or a
             liveboard where EVERY tile uses the column so there is nothing surgical to do.
             Any entry here means the cascade must not be applied.

    Actions come back in walk order, parents before children. Applying runs the other way —
    see apply_order(). Use plan_tree() when the caller needs the SHAPE of the result rather than
    a flat list.
    """
    return _walk(seeds, column_names, fetch_tml, fetch_deps, skip_ids, skip_names,
                 named, qualified)[:2]


def _walk(seeds, column_names, fetch_tml, fetch_deps, skip_ids=(), skip_names=(),
          named=(), qualified=()):
    """The single walk behind plan_cascade and plan_tree.

    Returns (actions, blocked, reached, no_ref). `reached` is {parent_id: [child_id, ...]} for every
    dependency edge the walk OBSERVED, whether or not the child was new. Recording an edge to an
    already-seen child matters: a child that the operator happened to tick before its parent
    would otherwise look parentless and be offered as a root of its own.

    Children keep the order the platform listed them in. A set here was wrong twice over: the
    plan rendered in a different order on every run, and the confirmation the operator reads
    would not match the one they read a moment earlier.

    `no_ref` holds everything read cleanly whose TML shows NO reference to the column. For an
    object found by recursion that is ordinary and means leave it alone. For one ThoughtSpot
    NAMED as blocking it is a disagreement with the platform, and the caller should say so
    rather than let it vanish from the plan.
    """
    want = {str(c).strip().lower() for c in (column_names or ()) if str(c).strip()}
    skip = {str(i) for i in (skip_ids or ())}
    skipn = {str(n).strip().lower() for n in (skip_names or ()) if str(n).strip()}
    # The names ThoughtSpot itself called out as blocking. Walking a model's dependents returns
    # EVERYTHING hanging off it, most of which has nothing to do with the dropped column, so this
    # is how an unreadable BLOCKER is told apart from an unreadable bystander.
    namedn = {str(n).strip().lower() for n in (named or ()) if str(n).strip()}
    # Columns dropped with their table, as `table::COL`. A model column carries a qualified
    # column_id, so matching it against a BARE name hits every same-named column on every other
    # table. Customer run 2026-10-09: dropping dim_customer_guidance_alpha_br::SEGMENT planned a strip of
    # dim_air_customer_guidance_alpha_br::SEGMENT, which the operator never asked to touch.
    qual = {str(q).strip().lower() for q in (qualified or ()) if str(q).strip() and "::" in str(q)}
    # A bare name is only safe to match unqualified when nothing told us which table it came from
    # — e.g. ThoughtSpot's own error text, which names the column but not its table.
    bare_only = {w for w in want
                 if "::" not in w and not any(q.split("::")[-1] == w for q in qual)}
    actions, blocked, seen, reached, no_ref = [], [], set(), {}, []
    bystanders = []
    queue = list(seeds or [])

    while queue:
        obj = queue.pop(0)
        oid = str(obj.get("id") or "")
        if not oid or oid in seen or oid in skip:
            continue
        seen.add(oid)
        if (obj.get("name") or "").strip().lower() in skipn:
            continue

        edoc = fetch_tml(oid)
        if not edoc:
            # Customer run 2026-10-09: an answer the walk found hanging off the model, which ThoughtSpot
            # never named as blocking, could not be read — and that refused the whole cascade.
            # The platform's own 14544 list is authoritative about what blocks, so an unreadable
            # object it did NOT name is a bystander: leave it alone rather than stopping over it.
            if namedn and (obj.get("name") or "").strip().lower() not in namedn:
                bystanders.append({"id": oid, "name": obj.get("name")})
                continue
            blocked.append({"id": oid, "name": obj.get("name"),
                            "reason": "its TML could not be read from the target, and ThoughtSpot "
                                      "named it as blocking the drop, so it cannot be left alone"})
            continue
        try:
            doc = _parse_edoc({"edoc": edoc})
        except Exception:
            blocked.append({"id": oid, "name": obj.get("name"),
                            "reason": "its TML could not be parsed"})
            continue

        kind = _kind_of(doc)

        if kind == "answer":
            # Check FIRST, like the other two branches do. This used to delete any answer the
            # walk reached, so stripping a model took out every answer hanging off it including
            # ones built on completely different columns. "An answer is a single visualisation"
            # justifies deleting it WHOLE once it is implicated; it never justified implicating
            # it in the first place.
            if not dependents_using_columns(
                    [{"id": oid, "name": obj.get("name"), "type": "ANSWER", "tml": edoc}], want):
                no_ref.append({"id": oid, "name": obj.get("name"), "kind": "answer"})
                continue
            actions.append({"id": oid, "name": obj.get("name"), "type": "ANSWER",
                            "action": "delete", "new_edoc": None, "removed": [], "verify": {},
                            "detail": "deleted — an answer is a single visualisation, so every "
                                      "part of it uses the column"})
            continue

        if kind == "liveboard":
            hits = dependents_using_columns(
                [{"id": oid, "name": obj.get("name"), "type": "LIVEBOARD", "tml": edoc}], want)
            vz = (hits[0].get("vizzes") if hits else []) or []
            total = (hits[0].get("viz_total") if hits else 0) or 0
            if not vz:
                no_ref.append({"id": oid, "name": obj.get("name"), "kind": "liveboard"})
                continue                      # nothing on this board uses the column after all
            if len(vz) >= total:
                # One rule, not two: delete the object when EVERY visualisation in it is
                # impacted, trim it when only some are. Trimming here would leave an empty page
                # rather than a board, and the platform will not even keep a gap to mark why
                # (ps-internal 2026-09-23), so there is nothing left to be proportionate about.
                # An answer is the degenerate case of the same rule, never more than one viz.
                actions.append({"id": oid, "name": obj.get("name"), "type": "LIVEBOARD",
                                "action": "delete", "new_edoc": None, "removed": [], "verify": {},
                                "detail": f"DELETE THE WHOLE BOARD — all {total} tile(s) use the "
                                          "column, so there is nothing left to keep"})
                continue
            ids = [v["id"] for v in vz]
            new_edoc, removed, remaining = strip_vizzes_from_tml(edoc, ids)
            actions.append({"id": oid, "name": obj.get("name"), "type": "LIVEBOARD",
                            "action": "remove_tiles", "new_edoc": new_edoc, "removed": list(ids),
                            # NOT the tile ids: ThoughtSpot renumbers them on import, so the
                            # survivor of a two-tile board comes back wearing the removed one's
                            # id. What is checked is what actually matters and survives that.
                            "verify": {"columns": sorted(want), "viz_count": remaining},
                            "detail": f"remove {removed} tile(s) ({', '.join(ids)}); "
                                      f"{remaining} left on the board"})
            continue

        if kind in MODEL_KINDS:
            node = doc.get(kind) or {}
            tname = (node.get("model_tables") or [{}])
            scoped = set()
            for c in node.get("columns") or []:
                cid = (c.get("column_id") or "").strip()
                nm = (c.get("name") or "").strip()
                cid_l = cid.lower()
                if "::" in cid:
                    hit = cid_l in qual or cid_l.split("::")[-1] in bare_only
                else:
                    hit = cid_l in want or nm.lower() in want
                if hit:
                    scoped.add(cid or nm)
            # A join can use the column with no model column surfacing it (D6 live run,
            # ps-internal 2026-12-08: a target model joined on customerID and listed neither end).
            # Table-qualified names only, matched through aliases, and scoped as the join writes
            # the column, which is the form drop_columns removes the join by.
            tbl_of = {}
            for mt in node.get("model_tables") or []:
                tn = (mt.get("name") or "").strip()
                for k in {tn, (mt.get("alias") or "").strip()} - {""}:
                    tbl_of[k.lower()] = tn.lower()
            for mt in node.get("model_tables") or []:
                for j in mt.get("joins") or []:
                    for t, c in _JOIN_REF.findall(j.get("on") or ""):
                        t, c = t.strip(), c.strip()
                        if f"{tbl_of.get(t.lower(), t.lower())}::{c.lower()}" in qual:
                            scoped.add(f"{t}::{c}")
            if not scoped:
                no_ref.append({"id": oid, "name": obj.get("name"), "kind": "model"})
                continue                      # this model does not surface the column
            new_items, man = drop_columns([{"edoc": edoc}], scoped)
            # A join key. Its joins went with it, and a table that only they connected is now cut
            # off from the model, which the platform refuses. The owner may still want the column
            # gone, so the edit prunes those tables too and the plan says exactly what goes; the
            # app asks for an explicit acknowledgement before applying it.
            jk = join_key_impact([{"edoc": edoc}], scoped)
            # The model's own joins say which table is the fact (the many side), so the part that
            # stays is the fact's and a dim that loses its only join is what is cut off. Without
            # cardinality this is the old rule: a table no join touches is cut off.
            cut = {f["table"] for f in table_cleanup_findings(new_items, [{"edoc": edoc}])}
            # A table left dangling is pruned, the column's own table included: that is what the
            # source drop screen does (confirmed_table_drops), and a dim whose own key is dropped
            # has nothing left to join on (it was refused here from 2026-11-06 to 2026-12-10).
            # Refused only when every table would go: with no join left, nothing says which table
            # the model keeps.
            if cut and len(cut) >= len(
                    {(mt.get("name") or "").lower() for mt in node.get("model_tables") or []}):
                blocked.append({"id": oid, "name": obj.get("name"),
                                "reason": "removing it takes out every join in the model, so "
                                          "there is no way to tell which table the model should "
                                          "keep. Change the model's joins by hand first."})
                continue
            lost = []
            if cut:
                _before = {c.get("name") for c in _model_columns(new_items)}
                new_items, _ = drop_tables(new_items, cut)
                lost = sorted(n for n in _before - {c.get("name") for c in _model_columns(new_items)}
                              if n)
                # Answers and boards built on those columns depend on this edit too, so the walk
                # below has to find them as well as the ones using the column itself.
                want |= {x.strip().lower() for x in lost}
            detail = "remove " + ", ".join(sorted(scoped))
            if man.get("formulas"):
                detail += f"; cascades {len(man.get('formulas') or [])} formula(s)"
            action = {"id": oid, "name": obj.get("name"), "type": "LOGICAL_TABLE",
                      "action": "strip_columns", "new_edoc": new_items[0]["edoc"],
                      "removed": sorted(scoped), "verify": {"columns": sorted(scoped)},
                      "detail": detail}
            if jk:
                joins = [j for m in jk for j in m["joins"]]
                cut_off = sorted({a for m in jk for a in m["cut_off"]})
                action["join_key"] = {"joins": joins, "cut_off": cut_off,
                                      "tables": sorted(cut), "lost_columns": lost}
                action["detail"] += (
                    f"; JOIN KEY: removes {len(joins)} join(s) ("
                    + ", ".join(f"{j['from']} → {j['with']}" for j in joins) + ")"
                    + (f" and cuts {', '.join(cut_off)} off the model" if cut_off else "")
                    + (f", taking {', '.join(lost)} with them" if lost else ""))
            actions.append(action)
            # its own dependents now have to be walked too
            for d in (fetch_deps(oid) or []):
                did = str(d.get("id") or "")
                if not did:
                    continue
                kids = reached.setdefault(oid, [])
                if did not in kids:
                    kids.append(did)
                if did not in seen:
                    queue.append(d)
            continue

        blocked.append({"id": oid, "name": obj.get("name"),
                        "reason": f"unsupported object kind \'{kind}\' — resolve it by hand"})

    return actions, blocked, reached, no_ref, bystanders


def plan_summary(actions, blocked):
    """One line per object, for the confirmation screen."""
    lines = [f"**{a['name'] or a['id']}** ({a['type'].lower()}) — {a['detail']}" for a in actions]
    lines += [f"**{b['name'] or b['id']}** — CANNOT PROCEED: {b['reason']}" for b in blocked]
    return lines


def plan_tree(candidates, column_names, fetch_tml, fetch_deps, skip_ids=(), skip_names=(),
              qualified=()):
    """The same walk, kept in its TREE shape so the operator picks roots rather than rows.

    ThoughtSpot's 14544 message lists every dependent flat, at every level, which reads as a set
    of peers and is not one. A board and an answer hanging off a model are reached BY that model:
    they are its consequences, not separate decisions. Offering all three as independent ticks
    invites a selection that cannot work — tick the model but not its board and stripping the
    model is blocked by the board it left behind — so the subtree is the only granularity that
    can actually succeed, and the list should say so.

    Returns (roots, nodes, blocked, disputed):
      nodes    {id: <action dict> + "children": [id, ...]} for everything the walk decided on
      roots    the node ids that NOTHING else in the walk reached, in candidate order — the rows
               worth ticking. Everything else is shown underneath the root that reaches it.
      blocked  as plan_cascade
      disputed candidates ThoughtSpot NAMED as blocking whose TML shows no reference to the
               column. One side is wrong and it is likelier to be our scan than the platform,
               so these are reported rather than quietly dropped from the plan. An object found
               by RECURSION with no reference is not disputed, just untouched — nobody claimed
               it was blocking.

    A dependency cycle would leave every node with a parent and so produce no roots at all; the
    seeded candidates are used as roots in that case rather than showing an empty list.
    """
    # The candidate names ARE what ThoughtSpot called out as blocking, so they decide
    # whether an unreadable object found by recursion is a real blocker or a bystander.
    actions, blocked, reached, no_ref, _bys = _walk(
        candidates, column_names, fetch_tml, fetch_deps, skip_ids, skip_names,
        named=[c.get("name") for c in (candidates or [])], qualified=qualified)
    named = {str(c.get("id")) for c in (candidates or [])}
    disputed = [n for n in no_ref if n["id"] in named]
    nodes = {a["id"]: dict(a, children=[]) for a in actions}
    for parent, kids in reached.items():
        if parent in nodes:
            nodes[parent]["children"] = [k for k in kids if k in nodes]
    has_parent = {k for p, kids in reached.items() if p in nodes
                  for k in kids if k in nodes}
    order = [str(c.get("id")) for c in (candidates or [])]
    rank = {oid: i for i, oid in enumerate(order)}
    roots = sorted((i for i in nodes if i not in has_parent),
                   key=lambda i: rank.get(i, len(rank)))
    if not roots and nodes:
        roots = [i for i in order if i in nodes]
    return roots, nodes, blocked, disputed


def subtree_actions(nodes, selected_ids):
    """Every action under the selected roots, parents before children, deduped.

    Selecting a root means taking everything it reaches, because that is the only selection the
    platform will accept: the parent cannot lose the column while a child still references it.
    """
    out, seen = [], set()
    queue = [str(i) for i in (selected_ids or [])]
    while queue:
        oid = queue.pop(0)
        if oid in seen or oid not in nodes:
            continue
        seen.add(oid)
        node = nodes[oid]
        out.append({k: v for k, v in node.items() if k != "children"})
        queue.extend(node.get("children") or [])
    return out


def tree_lines(roots, nodes, indent="    "):
    """The forest as display lines, each {"id", "depth", "text", "tickable"}.

    Only a root is tickable. A child is shown so the blast radius is visible BEFORE anything is
    ticked, rather than appearing for the first time in the confirmation.
    """
    lines, seen = [], set()

    def _walk_out(oid, depth):
        if oid in seen or oid not in nodes:
            return
        seen.add(oid)
        n = nodes[oid]
        lines.append({"id": oid, "depth": depth, "tickable": depth == 0,
                      "text": f"**{n.get('name') or oid}** ({n['type'].lower()}) — {n['detail']}"})
        for kid in n.get("children") or []:
            _walk_out(kid, depth + 1)

    for r in roots:
        _walk_out(r, 0)
    return lines


def apply_order(actions):
    """Leaves first.

    plan_cascade walks DOWN the tree, so a model appears before the answers and boards hanging
    off it. Writing in that order fails: stripping a column from a model while its own dependents
    still reference that column is exactly the 14544 block this cascade exists to clear. So the
    walk order is reversed to apply — children go first, and each parent is edited only once
    nothing below it still points at the column.
    """
    return list(reversed(list(actions or [])))


def planned_names(actions):
    """Lowercased names of every object the plan changes — what dry_run_plan forgives."""
    return {(a.get("name") or "").strip().lower() for a in (actions or [])
            if (a.get("name") or "").strip()}


def _only_blocked_by(msg, planned):
    """True when the ONLY thing standing in this object's way is something the plan removes."""
    findings = classify_import_errors(
        [{"name": "?", "type": "", "status": "ERROR", "error": msg or ""}])
    named = set()
    for f in findings:
        if f.get("kind") != "drop_blocked_by_dependents":
            return False                  # a different problem entirely; that is a real blocker
        for d in f.get("dependents") or []:
            if str(d).strip():
                named.add(str(d).strip().lower())
    return bool(named) and named <= planned


# Which client method each action needs to reach the target.
CAPABILITY_FOR = {"delete":        "delete_metadata_verified",
                  "remove_tiles":  "apply_tml_verified",
                  "strip_columns": "apply_tml_verified"}


def missing_capabilities(actions, client):
    """Methods this plan needs that the client does not have. Checked BEFORE the first write.

    The dry run proves the TARGET will accept the TML. It says nothing about the machinery that
    sends it, and that gap is not theoretical: Streamlit caches the client with
    @st.cache_resource, so a long-running session holds an instance built from whatever the
    module looked like when it started. Deploy a new method, and the cached client still does not
    have it however many times the script re-runs.

    Found live 2026-09-24. Snapshots taken, whole plan validated clean, first delete succeeded,
    and the second action died on "'TSClient' object has no attribute 'apply_tml_verified'" —
    leaving exactly the half-applied target the all-or-nothing gates exist to prevent. Every gate
    had passed, because every gate was pointed at the data rather than at the code.

    Returns the sorted method names that are missing; empty means the plan can be carried out.
    """
    need = {CAPABILITY_FOR[a["action"]] for a in (actions or [])
            if a.get("action") in CAPABILITY_FOR}
    return sorted(n for n in need if not callable(getattr(client, n, None)))


def stale_after_apply(problems, planned):
    """True when every remaining complaint names only objects this plan already removed.

    ThoughtSpot's dependency state lags a write. Customer run 2026-10-08: a cascade stripped a column from
    a blocking model at 22:43:40, the validate at 22:44 still failed naming a dependent that was
    already gone, and the validate at 22:45 passed — byte-identical bundle, nothing changed in
    between. So a re-check fired immediately after an apply can report a blocker that no longer
    exists, and reporting that as "still blocked" tells the operator their cascade failed when it
    worked.

    `problems` are {"error": ...} entries; `planned` is planned_names(actions). An empty list of
    problems is not stale, it is success, so this returns False for it.
    """
    forgive = {str(n).strip().lower() for n in (planned or ()) if str(n).strip()}
    if not problems or not forgive:
        return False
    return all(_only_blocked_by(p.get("error") or "", forgive) for p in problems)


def dry_run_plan(actions, validate, planned=None):
    """VALIDATE_ONLY every edited object BEFORE anything is written.

    `validate(edoc) -> (ok, message)`. Returns [] when the whole plan is clean, otherwise a list
    of {"id","name","error"}. A cascade applied halfway leaves the target inconsistent and the
    import still blocked, so the plan is all-or-nothing and this is the gate.

    One expected failure is forgiven. A model that strips a column CANNOT validate cleanly while
    its own answers and boards still reference that column — the platform answers 14544 and names
    them. That is the plan working, not a problem, so a failure whose named dependents are ALL
    objects this same plan removes passes. A failure naming anything else, or failing for any
    other reason, is a genuine blocker and stops the whole cascade before a single write.

    `planned` is the set from planned_names(actions); pass it or nothing is forgiven.
    """
    forgive = {str(n).strip().lower() for n in (planned or ()) if str(n).strip()}
    problems = []
    for a in actions:
        if not a.get("new_edoc"):
            continue                      # a delete has nothing to validate
        try:
            ok, msg = validate(a["new_edoc"])
        except Exception as e:
            ok, msg = False, str(e)
        if ok:
            continue
        if forgive and _only_blocked_by(msg, forgive):
            continue
        problems.append({"id": a["id"], "name": a.get("name"), "error": msg})
    return problems


def snapshot_plan(actions, fetch_tml, write_file):
    """Save each object's CURRENT TML before it is changed.

    There is no undo for any of this, so the pre-change TML is the only way back: re-import the
    saved file and the object returns. `write_file(name, text)` decides where it lands. Returns
    the list of paths written. A snapshot that cannot be taken is itself a reason to stop, so
    failures are raised rather than swallowed.
    """
    written = []
    for a in actions:
        edoc = fetch_tml(a["id"])
        if not edoc:
            raise RuntimeError(f"could not read {a.get('name') or a['id']} to snapshot it; "
                               "nothing has been changed")
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_"
                       for ch in str(a.get("name") or a["id"]))[:80]
        written.append(write_file(f"{a['id']}__{safe}.tml", edoc))
    return written


def delete_after_snapshot(rows, fetch_tml, write_file, delete, on_result=None):
    """Delete whole objects on the target, but only after every one of them is saved.

    The snapshot is taken for ALL rows before the FIRST delete, so a snapshot that fails (raised
    by snapshot_plan) leaves the target untouched. `delete(type, id)` returns (ok, status,
    detail) and is expected to verify, since metadata/delete answers 204 whether or not anything
    went. Returns ({id: "deleted" or the reason it was not}, [snapshot paths]).
    """
    paths = snapshot_plan(rows, fetch_tml, write_file)
    results = {}
    for r in rows:
        try:
            ok, _status, detail = delete(r.get("type") or "ANSWER", r["id"])
        except Exception as e:
            ok, detail = False, str(e)[:120]
        results[r["id"]] = "deleted" if ok else detail
        if on_result:
            on_result(r, ok, results[r["id"]])
    return results, paths


def run_plan(actions, client, fetch_tml, validate, write_snapshot, report=lambda _m: None):
    """Carry out a confirmed clean-up plan on the target, with every safeguard, in one place.

    The sequence the "What the target holds" panel ran inline, unchanged: check the client has
    every method the plan needs (missing_capabilities), save every object's current TML
    (snapshot_plan), validate the whole plan (dry_run_plan, forgiving only a 14544 that names
    objects the plan itself removes), then write leaves first (apply_order) and stop at the first
    write that fails or does not verify. Nothing is written unless all three checks pass.

    `fetch_tml(id)` reads an object's current TML, `validate(edoc) -> (ok, message)` is a
    VALIDATE_ONLY call, `write_snapshot(name, text) -> path` saves one file, and `report(line)`
    receives the progress lines the page shows. Returns {"status": "refused" | "stopped" |
    "applied", "reason", "problems", "results": {id: detail}, "applied": int, "snapshot_dir"}.
    """
    import os
    acts = list(actions or [])
    out = {"status": "refused", "reason": "", "problems": [], "results": {}, "applied": 0,
           "snapshot_dir": None}
    if not acts:
        out.update(status="applied", reason="nothing to change on the target")
        return out
    miss = missing_capabilities(acts, client)
    if miss:
        out["reason"] = ("Stopped before changing anything: this session is running an "
                         "out-of-date client, missing " + ", ".join(f"`{m}`" for m in miss)
                         + ". Restart the app (the client is cached for the life of the "
                           "process) and try again.")
        return out
    try:
        report("Saving each object's current TML…")
        paths = snapshot_plan(acts, fetch_tml, write_snapshot)
    except Exception as e:
        out["reason"] = f"Stopped before changing anything: {e}"
        return out
    snap_dir = os.path.dirname(str(paths[0])) if paths else None
    out["snapshot_dir"] = snap_dir
    report(f"✓ saved {len(paths)} file(s) to `{snap_dir}`")
    report("Validating the whole plan against the target…")
    problems = dry_run_plan(acts, validate, planned_names(acts))
    for p in problems:
        report(f"✗ {p.get('name') or p['id']}: {p['error']}")
    if problems:
        out.update(problems=problems,
                   reason="The plan does not validate, so nothing was changed on the target.")
        return out
    report("✓ the whole plan validates")
    for a in apply_order(acts):
        name = a.get("name") or a["id"]
        try:
            if a["action"] == "delete":
                ok, _, detail = client.delete_metadata_verified(a["type"], a["id"])
            else:
                ok, detail = client.apply_tml_verified(a["id"], a["new_edoc"],
                                                       **(a.get("verify") or {}))
        except Exception as e:
            ok, detail = False, str(e)
        out["results"][a["id"]] = detail or ("ok" if ok else "failed")
        report(("✓ " if ok else "✗ ") + f"{name}: {out['results'][a['id']]}")
        if not ok:
            report("Stopping here. What was already applied stays applied — re-import the TML "
                   f"in `{snap_dir}` to put it back.")
            out.update(status="stopped",
                       reason=(f"Applied {out['applied']} of {len(acts)}, then {name} failed: "
                               f"{out['results'][a['id']]}. What was applied stays applied; "
                               f"the TML saved in `{snap_dir}` puts it back."))
            return out
        out["applied"] += 1
    out.update(status="applied", reason=f"Applied {out['applied']} of {len(acts)}")
    return out


def plan_signature(actions):
    """A short, order-free fingerprint of what a plan changes, so a confirmation typed for one
    plan is not carried over to a different one."""
    import hashlib
    key = sorted((str(a.get("id")), str(a.get("action"))) for a in (actions or []))
    return hashlib.sha1(repr(key).encode()).hexdigest()[:10]


def join_key_signature(actions):
    """Fingerprint of the join keys a plan removes; empty when it removes none. Changes only when
    those joins change, so ticking an unrelated root keeps the acknowledgement."""
    import hashlib
    key = sorted((str(a.get("id")),
                  sorted((j.get("from", ""), j.get("with", ""), j.get("on", ""))
                         for j in (a["join_key"].get("joins") or [])))
                 for a in (actions or []) if a.get("join_key"))
    return hashlib.sha1(repr(key).encode()).hexdigest()[:10] if key else ""
