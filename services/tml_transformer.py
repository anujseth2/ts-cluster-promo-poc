"""
TML transformation logic — pure dict/JSON operations, no thoughtspot_tml library.

Cross-cluster promotion keeps object names IDENTICAL across clusters (identity is
carried by obj_id, not by name). The only rewrites are on the data layer:

  1. FQN stripping on table refs inside models (force obj_id resolution on import)
  2. Connection name remap   source -> target   (clusters point at different connections)
  3. db / schema remap        source -> target   (clusters point at different warehouses)

Any value that is already a ThoughtSpot variable token (e.g. ${dc_db}) is left
untouched, so a future move to parameterised TML is a no-op here.
"""

import json
import re
import yaml
from typing import Dict, List, Tuple, Optional

from services.sql_view import rewrite_locations


# Top-level TML type keys. A ThoughtSpot View ("view") is a saved search over a model or
# tables; it promotes like a model: it sits on other objects, and models can sit on it.
# A SQL View ("sql_view") is a table defined by a query; it promotes like a table.
TML_TYPE_KEYS = ("liveboard", "answer", "model", "worksheet", "view", "table", "sql_view")

# Transform warning prefix for a SQL View whose query names a table without its catalog: the
# rewrite can't point it anywhere, so it reads from the target connection's default catalog.
SQL_UNQUALIFIED = "SQL View names a table without its catalog"


# Transform warning for an object whose TML kind this tool does not handle. Such an object is
# left out of the files that are validated and imported, so it must never read as validated.
UNPROMOTABLE = "Unknown TML type — this tool can't promote it, so it is not validated or imported"


def unpromotable_objects(warnings: List[dict]) -> List[str]:
    """Names of the objects transform_items could not handle (see UNPROMOTABLE)."""
    return sorted({w.get("object", "") for w in warnings or [] if w.get("issue") == UNPROMOTABLE})


def _tml_type(doc: dict) -> Optional[str]:
    for key in TML_TYPE_KEYS:
        if key in doc:
            return key
    return None


def _is_var(v) -> bool:
    """True if the value is a ThoughtSpot variable token like ${dc_db} — leave those alone."""
    return isinstance(v, str) and v.strip().startswith("${")


# ── Dependency extraction ──────────────────────────────────────────────────────

def extract_model_refs(doc: dict) -> List[str]:
    """
    Return the names of models/worksheets referenced by a liveboard or answer.
    Liveboard: liveboard.visualizations[].answer.tables[].name
    Answer:    answer.tables[].name
    """
    refs = []
    for viz in doc.get("liveboard", {}).get("visualizations", []):
        for tbl in viz.get("answer", {}).get("tables", []):
            name = tbl.get("name") or tbl.get("alias")
            if name:
                refs.append(name)
    for tbl in doc.get("answer", {}).get("tables", []):
        name = tbl.get("name") or tbl.get("alias")
        if name:
            refs.append(name)
    return list(set(refs))


def _ref(t: dict) -> Optional[dict]:
    name = t.get("name") or t.get("alias")
    if not name:
        return None
    return {"name": name, "obj_id": t.get("obj_id") or None, "fqn": t.get("fqn") or None}


def ref_key(r: dict) -> tuple:
    """What identifies a reference exactly: its obj_id, else its GUID, else only its name."""
    return (("obj_id", r["obj_id"]) if r.get("obj_id")
            else ("fqn", r["fqn"]) if r.get("fqn") else ("name", r["name"]))


def _dedupe_refs(refs) -> List[dict]:
    out = {}
    for r in refs:
        if r:
            out.setdefault(ref_key(r), r)
    return list(out.values())


def extract_model_ref_ids(doc: dict) -> List[dict]:
    """Like extract_model_refs, but each reference as {name, obj_id, fqn}.

    A name is not an identity: two objects can share one (a table and a SQL View did on a test
    cluster, and the name lookup took the table). The exported TML also carries the exact obj_id
    (include_obj_id_ref) or GUID (fqn) of what it references, so resolve by those when present."""
    tbls = [t for viz in doc.get("liveboard", {}).get("visualizations", [])
            for t in viz.get("answer", {}).get("tables", [])]
    tbls += doc.get("answer", {}).get("tables", [])
    return _dedupe_refs(_ref(t) for t in tbls)


def extract_table_ref_ids(doc: dict) -> List[dict]:
    """Like extract_table_refs, but each reference as {name, obj_id, fqn} (see above)."""
    typ = _tml_type(doc)
    if typ not in ("model", "worksheet", "view"):
        return []
    node = doc[typ]
    return _dedupe_refs(_ref(t) for key in ("tables", "model_tables") for t in node.get(key, []))


def export_failure(item) -> Optional[str]:
    """ThoughtSpot's reason an object in a TML export came back without its TML, else None.

    The export answers 200 for the batch and marks each object it refused with
    info.status.status_code ERROR and no edoc, e.g. FORBIDDEN "Cannot download TML due to lack
    of access to objects". Read as TML, such an object is an empty document: no obj_id, nothing
    it sits on, so it looked like an object missing its obj_id that Apply could never fix."""
    info = (item or {}).get("info") or {}
    status = info.get("status") or {}
    code = str(status.get("status_code") or "OK").upper()
    if code == "OK" and (item or {}).get("edoc"):
        return None
    msg = str(status.get("error_message") or "").strip()
    m = re.search(r"Error Message:\s*(.+)", msg)
    reason = (m.group(1) if m else msg.splitlines()[0] if msg else "no TML came back").strip()
    kind = re.search(r"Error Code:\s*([A-Z_]+)", msg)
    return f"{kind.group(1)}: {reason}" if kind and kind.group(1) not in reason else reason


def export_failures(items) -> List[dict]:
    """[{name, id, error}] for every object in a TML export that came back without its TML."""
    out = []
    for it in items or []:
        why = export_failure(it)
        if why:
            info = it.get("info") or {}
            out.append({"name": info.get("name") or info.get("id") or "?",
                        "id": info.get("id"), "error": why})
    return out


def extract_table_refs(doc: dict) -> List[str]:
    """
    Return the names of the objects a model, worksheet or view sits on.
    Used to walk the dependency chain down to the tables. For a view these are usually models,
    and a model's may include a view, so the caller resolves each name to its kind.
    """
    refs = []
    typ = _tml_type(doc)
    if typ in ("model", "worksheet", "view"):
        node = doc[typ]
        # Worksheets and views use `tables`; Models (10.12+) use `model_tables`.
        for key in ("tables", "model_tables"):
            for t in node.get(key, []):
                name = t.get("name") or t.get("alias")
                if name:
                    refs.append(name)
    return list(set(refs))


# ── Data-layer remap helpers ────────────────────────────────────────────────────

def _remap_connection(node: dict, source_connection: str, target_connection: str,
                      connection_map: Optional[dict] = None):
    """Point a table/model's connection reference at the target cluster's connection.

    With `connection_map` ({source name: target name}) each connection is remapped on its own
    and a connection the map does not name is left untouched. Without it, the older single
    pair applies, where a blank source name meant every connection."""
    conn = node.get("connection")
    if not isinstance(conn, dict) or not conn.get("name") or _is_var(conn["name"]):
        return
    if connection_map is not None:
        tgt = connection_map.get(conn["name"])
        if tgt:
            conn.pop("fqn", None)
            conn.pop("obj_id", None)
            conn["name"] = tgt
        return
    if not source_connection or conn["name"] == source_connection:
        # The source connection's GUID/obj_id are meaningless on the target cluster, so
        # drop them and let the import resolve the connection by name on the target.
        conn.pop("fqn", None)
        conn.pop("obj_id", None)
        if target_connection:
            conn["name"] = target_connection


def _remap_location(node: dict, db_map: dict, schema_map: dict,
                    location_map: Optional[dict] = None):
    """Rewrite db / schema to the target warehouse's names (skip variable tokens).

    `location_map` ({(db, schema): (db, schema)}) maps a database and schema as a pair, so two
    databases that share a schema name are told apart; it wins over the older separate maps."""
    key = (node.get("db") or "", node.get("schema") or "")
    if location_map and key in location_map and not any(_is_var(x) for x in key if x):
        node["db"], node["schema"] = location_map[key]
        return
    for key, mapping in (("db", db_map), ("schema", schema_map)):
        val = node.get(key)
        if val and not _is_var(val) and mapping and val in mapping:
            node[key] = mapping[val]


# ── Single-document transform ──────────────────────────────────────────────────

def transform_doc(
    doc: dict,
    source_connection: str = "",
    target_connection: str = "",
    db_map: Optional[dict] = None,
    schema_map: Optional[dict] = None,
    table_remap: Optional[dict] = None,
    column_case_map: Optional[dict] = None,
    connection_map: Optional[dict] = None,
    location_map: Optional[dict] = None,
    sql_overrides: Optional[dict] = None,
) -> Tuple[dict, List[str]]:
    """
    Apply the data-layer transforms to a single TML document dict.
    Names are preserved. Returns (transformed_doc, warnings).

    table_remap: {source_table_name_lower -> {"db","schema","db_table"}} captured from the
    table matcher. When a physical table is a matched pair, its binding is repointed to the
    TARGET table's actual db/schema/db_table (so a renamed physical table still binds). This
    wins over the static db_map/schema_map; unmatched tables fall back to those.

    column_case_map: {source_table_name_lower -> {db_column_name_lower -> target_actual_case}}.
    Some warehouses bind external columns case-sensitively, so a source column CID cannot import
    against a target warehouse column cid. When the two match case-insensitively we recase ONLY
    the physical db_column_name to the target's casing; the logical `name` is left untouched so
    joins, formulas, and visualizations that reference it by name are unaffected.

    A SQL View gets the same three things on its own terms: its connection is remapped, the
    `catalog.schema` of each table its query reads is rewritten by the same location mapping
    (or the whole query replaced by `sql_overrides[view name lower]`, the team's own SQL for the
    target), and each declared `sql_output_column` is recased through column_case_map under the
    view's name, the `name` models bind to left as it is.
    """
    warnings = []
    db_map    = db_map or {}
    schema_map = schema_map or {}
    table_remap = table_remap or {}
    column_case_map = column_case_map or {}

    # Feedback (Spotter reference questions + business terms) has no data layer. Keep obj_id
    # for cross-cluster identity, drop the cluster-local guid, and remap nothing — its column
    # references (search_tokens like [Job Id]) are by name, which is preserved across clusters.
    if "nls_feedback" in doc:
        doc.pop("guid", None)
        return doc, warnings

    typ = _tml_type(doc)
    if not typ:
        return doc, [UNPROMOTABLE]

    obj = doc[typ]

    if typ == "table":
        # Physical table: this is where db / schema / db_table / connection actually live.
        obj.pop("fqn", None)
        _remap_connection(obj, source_connection, target_connection, connection_map)
        tr = table_remap.get((obj.get("name", "") or "").strip().lower())
        if tr:
            # Matched pair: repoint to the target's physical table (disclosed on the matcher
            # screen, so not re-surfaced as a transform warning here).
            for k in ("db", "schema", "db_table"):
                if tr.get(k):
                    obj[k] = tr[k]
        else:
            _remap_location(obj, db_map, schema_map, location_map)

        # Align column casing to the target warehouse (case-sensitive binding). Recase only
        # db_column_name; leave the logical `name` alone so references by name still resolve.
        cc = column_case_map.get((obj.get("name", "") or "").strip().lower())
        if cc:
            for col in obj.get("columns", []) or []:
                dbn = col.get("db_column_name")
                if dbn:
                    tgt = cc.get(dbn.strip().lower())
                    if tgt and tgt != dbn:
                        col["db_column_name"] = tgt

    elif typ == "sql_view":
        obj.pop("fqn", None)
        _remap_connection(obj, source_connection, target_connection, connection_map)
        key = (obj.get("name", "") or "").strip().lower()
        override = (sql_overrides or {}).get(key)
        if override and override.strip():
            obj["sql_query"] = override
        elif isinstance(obj.get("sql_query"), str):
            obj["sql_query"], _changes, unqualified = rewrite_locations(
                obj["sql_query"], location_map, db_map, schema_map)
            for ref in unqualified:
                warnings.append(f"{SQL_UNQUALIFIED}: {ref}")
        cc = column_case_map.get(key)
        if cc:
            for col in obj.get("sql_view_columns", []) or []:
                out = col.get("sql_output_column")
                if out:
                    tgt = cc.get(out.strip().lower())
                    if tgt and tgt != out:
                        col["sql_output_column"] = tgt

    elif typ in ("model", "worksheet"):
        # Model references tables by name + fqn; strip fqn so import resolves by obj_id.
        # Worksheets use `tables`; Models (10.12+) use `model_tables`.
        for key in ("tables", "model_tables"):
            for t in obj.get(key, []):
                t.pop("fqn", None)
                _remap_connection(t, source_connection, target_connection, connection_map)
                _remap_location(t, db_map, schema_map, location_map)

    elif typ == "view":
        # A view references what it sits on (a model, or tables) by name + fqn, like an answer.
        # The fqn is a source GUID, so strip it and let the import resolve by obj_id.
        for t in obj.get("tables", []) or []:
            if isinstance(t, dict):
                t.pop("fqn", None)

    elif typ == "answer":
        # An answer references its MODEL via tables[] carrying a source-cluster fqn. That fqn
        # is invalid on the target, so strip it to force obj_id resolution (same rule as the
        # model->table refs above). Names/columns are preserved cross-cluster.
        _strip_model_ref_fqns(obj)

    elif typ == "liveboard":
        # A liveboard embeds a full answer per visualization; strip the model-ref fqn in each.
        for viz in obj.get("visualizations", []):
            ans = viz.get("answer")
            if isinstance(ans, dict):
                _strip_model_ref_fqns(ans)

    return doc, warnings


def _strip_model_ref_fqns(answer: dict):
    """Strip the source-cluster fqn from an answer's model references (answer.tables[]) so the
    import resolves the model by obj_id on the target. Mirrors the model->table fqn strip; the
    leaf->model link carries obj_id, and a source fqn does not exist on the target cluster."""
    for t in answer.get("tables", []) or []:
        if isinstance(t, dict):
            t.pop("fqn", None)


# ── Batch transform ─────────────────────────────────────────────────────────────

def transform_items(
    items: List[dict],
    source_connection: str = "",
    target_connection: str = "",
    db_map: Optional[dict] = None,
    schema_map: Optional[dict] = None,
    table_remap: Optional[dict] = None,
    column_case_map: Optional[dict] = None,
    connection_map: Optional[dict] = None,
    location_map: Optional[dict] = None,
    sql_overrides: Optional[dict] = None,
) -> Tuple[List[dict], List[dict]]:
    """
    Transform a list of raw API items (each with 'edoc' string + 'info' dict).
    Returns (transformed_items, all_warnings).
    """
    result = []
    all_warnings = []

    for item in items:
        info = item.get("info", {})
        name = info.get("name", "unknown")
        edoc = item.get("edoc", "{}")
        doc  = json.loads(edoc) if edoc.strip().startswith("{") else yaml.safe_load(edoc)

        doc, warns = transform_doc(doc, source_connection, target_connection,
                                   db_map, schema_map, table_remap, column_case_map,
                                   connection_map, location_map, sql_overrides)
        for w in warns:
            all_warnings.append({"object": name, "issue": w})

        result.append({**item, "edoc": json.dumps(doc)})

    return result, all_warnings


# ── Issue detection ─────────────────────────────────────────────────────────────

def detect_issues(items: List[dict]) -> List[dict]:
    """Flag objects with no obj_id — required for cross-cluster identity matching."""
    issues = []
    for item in items:
        info = item.get("info", {})
        name = info.get("name", "")
        typ  = info.get("type", "")
        edoc = item.get("edoc", "{}")
        doc  = json.loads(edoc) if edoc.strip().startswith("{") else yaml.safe_load(edoc)
        if not doc.get("obj_id"):
            issues.append({
                "object": name,
                "type":   typ,
                "issue":  "No obj_id set — required for cross-cluster identity matching",
            })
    return issues


# ── Serialisation helpers ────────────────────────────────────────────────────────

def items_to_files(items: List[dict]) -> Dict[str, str]:
    """
    Convert transformed API items → {relative_path: json_string} for git commit.
    Structure:  tables/<name>.table.tml
                models/<name>.model.tml
                liveboards/<name>.liveboard.tml
                answers/<name>.answer.tml
    """
    TYPE_FOLDER = {
        "model":     "models",
        "worksheet": "models",
        # Views sit in models/ so every step that validates or imports models takes them too.
        "view":      "models",
        "liveboard": "liveboards",
        "answer":    "answers",
        "table":     "tables",
        # A SQL View reads the warehouse directly, like a table, and models sit on it, so it goes
        # with the tables: validated and imported before the models.
        "sql_view":  "tables",
    }
    files = {}
    for item in items:
        info     = item.get("info", {})
        name     = info.get("name", "unknown")
        edoc     = item.get("edoc", "{}")
        doc      = json.loads(edoc) if edoc.strip().startswith("{") else yaml.safe_load(edoc)
        if "nls_feedback" in doc:
            # Feedback carries no name in the doc; use the associated model's name (info.name).
            safe_fb = name.replace(" ", "_").replace("/", "-")
            files[f"feedback/{safe_fb}.feedback.tml"] = json.dumps(doc, indent=2)
            continue
        typ      = _tml_type(doc)
        if not typ:
            continue
        obj_name  = doc[typ].get("name", name)
        folder    = TYPE_FOLDER.get(typ, typ + "s")
        safe_name = obj_name.replace(" ", "_").replace("/", "-")
        path      = f"{folder}/{safe_name}.{typ}.tml"
        files[path] = json.dumps(doc, indent=2)
    return _ordered_files(files)


def _doc_of(content: str) -> dict:
    try:
        return json.loads(content) if content.strip().startswith("{") else yaml.safe_load(content)
    except Exception:
        return {}


def _order_by_dependency(entries: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """Order (path, content) pairs of models and views so each comes after the ones it sits on.

    A view sits on a model, and a model can sit on a view, so neither "models first" nor
    "views first" is right. Edges come from the names and obj_ids each one references; anything
    not in the set is ignored, and a cycle (not expected) keeps the original order."""
    ident, refs = {}, {}
    for i, (_, content) in enumerate(entries):
        d = _doc_of(content)
        typ = _tml_type(d)
        node = (d.get(typ) or {}) if typ else {}
        ident[i] = {x for x in (node.get("name"), d.get("obj_id")) if x}
        r = set()
        for key in ("tables", "model_tables"):
            for t in node.get(key, []) or []:
                if isinstance(t, dict):
                    r |= {x for x in (t.get("name"), t.get("obj_id")) if x}
        refs[i] = r
    deps = {i: {j for j in ident if j != i and ident[j] & refs[i]} for i in ident}
    out, done = [], set()
    while len(done) < len(entries):
        ready = [i for i in range(len(entries)) if i not in done and deps[i] <= done]
        if not ready:
            ready = [i for i in range(len(entries)) if i not in done]
        for i in ready:
            out.append(entries[i]); done.add(i)
    return out


def _ordered_files(files: Dict[str, str]) -> Dict[str, str]:
    """Tables first, then models and views in dependency order, then everything else."""
    tables = [(p, c) for p, c in files.items() if p.startswith("tables/")]
    models = [(p, c) for p, c in files.items() if p.startswith("models/")]
    rest   = [(p, c) for p, c in files.items() if not p.startswith(("tables/", "models/"))]
    return dict(tables + _order_by_dependency(models) + rest)


def files_to_tml_strings(files: Dict[str, str]) -> List[str]:
    """
    Convert {path: content} from git back to a list of TML strings for import,
    ordered so dependencies import first: tables -> models -> feedback -> liveboards/answers.
    Feedback imports after its model (it references the model's columns by name).
    """
    tables, models, feedback, others = [], [], [], []
    for path, content in _ordered_files(files).items():
        if path.startswith("tables/"):
            tables.append(content)
        elif path.startswith("models/"):
            models.append(content)
        elif path.startswith("feedback/"):
            feedback.append(content)
        else:
            others.append(content)
    return tables + models + feedback + others


# ── Feedback (Spotter reference questions + business terms) granular selection ────

def _feedback_phrase(entry: dict) -> str:
    """Human-readable label for one feedback entry (robust to field naming)."""
    return (entry.get("feedback_phrase")
            or entry.get("parent_question")
            or entry.get("search_tokens")
            or "").strip()


def feedback_key(model: str, type_: str, phrase: str) -> Tuple[str, str, str]:
    """Stable identity for one feedback entry across re-exports."""
    return (model, type_, phrase)


def parse_feedback_items(items: List[dict]) -> List[dict]:
    """
    Flatten raw FEEDBACK API items into selectable picker entries. One dict per
    nls_feedback.feedback[] entry: {model, type, phrase, tokens}. Non-feedback items
    are ignored. The stable selection key is feedback_key(model, type, phrase).
    """
    out = []
    for item in items:
        edoc = item.get("edoc", "") or ""
        if not edoc.strip():
            continue
        doc = json.loads(edoc) if edoc.strip().startswith("{") else yaml.safe_load(edoc)
        if not isinstance(doc, dict) or "nls_feedback" not in doc:
            continue
        model = item.get("info", {}).get("name", "unknown")
        for e in (doc.get("nls_feedback", {}) or {}).get("feedback", []) or []:
            out.append({
                "model":  model,
                "type":   e.get("type", ""),
                "phrase": _feedback_phrase(e),
                "tokens": (e.get("search_tokens") or "").strip(),
            })
    return out


def filter_feedback(items: List[dict], selected_keys) -> List[dict]:
    """
    Keep only feedback entries whose feedback_key is in selected_keys. Feedback docs
    left with no selected entries are dropped entirely; non-feedback items pass through
    untouched. selected_keys=None -> no filtering (promote all feedback, back-compat).
    """
    if selected_keys is None:
        return items
    result = []
    for item in items:
        edoc = item.get("edoc", "") or ""
        doc = (json.loads(edoc) if edoc.strip().startswith("{")
               else yaml.safe_load(edoc)) if edoc.strip() else {}
        if not isinstance(doc, dict) or "nls_feedback" not in doc:
            result.append(item)
            continue
        model   = item.get("info", {}).get("name", "unknown")
        entries = (doc.get("nls_feedback", {}) or {}).get("feedback", []) or []
        kept = [e for e in entries
                if feedback_key(model, e.get("type", ""), _feedback_phrase(e)) in selected_keys]
        if not kept:
            continue
        doc["nls_feedback"]["feedback"] = kept
        result.append({**item, "edoc": json.dumps(doc)})
    return result
