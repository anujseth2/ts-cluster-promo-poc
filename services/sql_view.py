"""ThoughtSpot SQL Views: read and rewrite a view's SQL for promotion (pure logic, no I/O).

A SQL View is a ThoughtSpot table defined by a query instead of one warehouse table. Its TML
(`sql_view`) holds the query (`sql_query`) and the columns it declares (`sql_view_columns`: a
logical `name` and the `sql_output_column` it binds to). ThoughtSpot matches each declared
`sql_output_column` to a name the query returns, case included, and runs the query on the
warehouse when the view is validated or imported.

Promoting a view therefore means three things, all done here on the SQL text:
  * point its `catalog.schema.table` references at the target's catalog and schema
    (`rewrite_locations`), using the same mapping the promoted tables use;
  * work out the names the query returns on the target (`output_columns`): an alias or a named
    column comes back as written, a `*` comes back in the table's own casing;
  * take out a column the target lacks (`remove_output`), when it is a plain item of the select
    list and used nowhere else.

The SQL is read with a small tokenizer, so nothing inside a string literal or a comment is taken
for a table or a column. What it can't follow (a `*` over a join or a subquery, a table named
without its catalog) is reported, never guessed. The output-name rules are the ones verified on
Databricks; other warehouses fold unquoted names differently.
"""
import re
from typing import Callable, Dict, List, Optional, Tuple

_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<comment>--[^\n]*|/\*.*?\*/)
  | (?P<string>'(?:[^'\\]|\\.|'')*')
  | (?P<qident>`(?:[^`]|``)*`|"(?:[^"]|"")*")
  | (?P<var>\$\{[^}]*\})
  | (?P<word>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<punct>.)
""", re.X | re.S)

# A FROM list ends at any of these (at the same parenthesis depth).
_FROM_END = {"WHERE", "GROUP", "ORDER", "HAVING", "LIMIT", "OFFSET", "FETCH", "QUALIFY", "WINDOW",
             "UNION", "INTERSECT", "EXCEPT", "MINUS", "CLUSTER", "DISTRIBUTE", "SORT", "LATERAL",
             "PIVOT", "UNPIVOT"}
_SET_OPS = {"UNION", "INTERSECT", "EXCEPT", "MINUS"}
# Words that can follow a table or a select item without being its alias.
_NOT_ALIAS = _FROM_END | {
    "ON", "USING", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS", "NATURAL", "SEMI",
    "ANTI", "TABLESAMPLE", "VERSION", "TIMESTAMP", "FOR", "AT", "BEFORE", "CHANGES", "SAMPLE",
    "WITH", "SELECT", "FROM", "AS", "END", "NULL", "TRUE", "FALSE", "AND", "OR", "NOT", "IS", "IN",
    "LIKE", "BETWEEN", "THEN", "ELSE", "WHEN", "CASE", "DESC", "ASC"}
_BARE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class _Tok:
    __slots__ = ("kind", "text", "start", "end")

    def __init__(self, kind, text, start, end):
        self.kind, self.text, self.start, self.end = kind, text, start, end

    @property
    def up(self) -> str:
        return self.text.upper() if self.kind == "word" else ""

    @property
    def value(self) -> str:
        """The identifier's name: quotes stripped, doubled quotes undone."""
        if self.kind == "qident":
            q = self.text[0]
            return self.text[1:-1].replace(q + q, q)
        return self.text

    @property
    def is_ident(self) -> bool:
        return self.kind in ("word", "qident", "var")

    def is_p(self, ch) -> bool:
        return self.kind == "punct" and self.text == ch


def _tokens(sql: str) -> List[_Tok]:
    out = []
    for m in _TOKEN.finditer(sql or ""):
        kind = m.lastgroup
        if kind not in ("ws", "comment"):
            out.append(_Tok(kind, m.group(), m.start(), m.end()))
    return out


def _chain(toks, i) -> Tuple[List[_Tok], int]:
    """A dotted name starting at toks[i] (a.b.c); returns its parts and the index after it."""
    parts, j = [toks[i]], i + 1
    while j + 1 < len(toks) and toks[j].is_p(".") and toks[j + 1].is_ident:
        parts.append(toks[j + 1])
        j += 2
    return parts, j


def _alias(toks, j) -> Tuple[Optional[str], int]:
    if j < len(toks) and toks[j].up == "AS" and j + 1 < len(toks) and toks[j + 1].is_ident:
        return toks[j + 1].value, j + 2
    if j < len(toks) and toks[j].kind in ("word", "qident") and toks[j].up not in _NOT_ALIAS:
        return toks[j].value, j + 1
    return None, j


def _text(parts) -> str:
    return ".".join(p.text for p in parts)


def _scan(sql: str) -> dict:
    """Walk the SQL once: every table it reads, the CTE names it defines, and each SELECT's scope."""
    toks = _tokens(sql)
    frames = [{"select": None, "state": None, "expect": False}]
    selects, refs, ctes = [], [], set()
    i, n = 0, len(toks)
    while i < n:
        t, f = toks[i], frames[-1]
        if t.is_p("("):
            if f["expect"]:                       # a subquery or table function in FROM
                f["expect"] = False
                if f["select"] is not None:
                    f["select"]["from_other"] = True
            frames.append({"select": None, "state": None, "expect": False})
            i += 1
            continue
        if t.is_p(")"):
            if len(frames) > 1:
                frames.pop()
            i += 1
            continue
        up = t.up
        if up == "SELECT":
            s = {"depth": len(frames) - 1, "kw": i, "list_end": None, "from": [],
                 "from_other": False, "set_op": False}
            selects.append(s)
            if f["select"] is not None and f["state"] == "setop":
                f["select"]["set_op"] = s["set_op"] = True
            f.update(select=s, state="list", expect=False)
            i += 1
            continue
        if up in _SET_OPS:
            if f["select"] is not None:
                f["select"]["set_op"] = True
                if f["select"]["list_end"] is None:
                    f["select"]["list_end"] = i
            f.update(state="setop", expect=False)
            i += 1
            continue
        if up == "FROM" and f["state"] == "list":
            f["select"]["list_end"] = i
            f.update(state="from", expect=True)
            i += 1
            continue
        if f["state"] == "from":
            if up == "JOIN" or t.is_p(","):
                f["expect"] = True
                i += 1
                continue
            if up in _FROM_END:
                f.update(state=None, expect=False)
                i += 1
                continue
        if f["expect"]:
            f["expect"] = False
            if t.is_ident and up not in _NOT_ALIAS:
                parts, j = _chain(toks, i)
                if j < n and toks[j].is_p("("):     # a table function, not a table
                    if f["select"] is not None:
                        f["select"]["from_other"] = True
                    i = j
                    continue
                alias, j = _alias(toks, j)
                ref = {"parts": parts, "alias": alias, "select": f["select"]}
                refs.append(ref)
                if f["select"] is not None:
                    f["select"]["from"].append(ref)
                i = j
                continue
        # A CTE: <name> AS ( right after WITH or a comma.
        if (t.kind in ("word", "qident") and i + 2 < n and toks[i + 1].up == "AS"
                and toks[i + 2].is_p("(") and i > 0
                and (toks[i - 1].is_p(",") or toks[i - 1].up in ("WITH", "RECURSIVE"))):
            ctes.add(t.value.lower())
        i += 1
    for s in selects:
        if s["list_end"] is None:
            s["list_end"] = _list_end(toks, s["kw"])
    main = min(selects, key=lambda s: s["depth"]) if selects else None
    return {"toks": toks, "refs": refs, "ctes": ctes, "selects": selects, "main": main}


def _list_end(toks, kw) -> int:
    """Where a SELECT list with no FROM ends: its closing parenthesis, or the end."""
    depth = 0
    for j in range(kw + 1, len(toks)):
        if toks[j].is_p("("):
            depth += 1
        elif toks[j].is_p(")"):
            if depth == 0:
                return j
            depth -= 1
        elif depth == 0 and (toks[j].up in _FROM_END or toks[j].is_p(";")):
            return j
    return len(toks)


def _is_table_ref(ref, ctes) -> bool:
    return not (len(ref["parts"]) == 1 and ref["parts"][0].value.lower() in ctes)


# ── catalog.schema rewrite ────────────────────────────────────────────────────────────────────

def table_refs(sql: str) -> List[dict]:
    """Every warehouse table the SQL reads: [{"text", "catalog", "schema", "table"}], CTEs left
    out. catalog/schema are "" when the SQL doesn't name them."""
    sc = _scan(sql)
    out = []
    for r in sc["refs"]:
        if not _is_table_ref(r, sc["ctes"]):
            continue
        vals = [p.value for p in r["parts"]]
        vals = [""] * (3 - len(vals)) + vals if len(vals) < 3 else vals[-3:]
        out.append({"text": _text(r["parts"]), "catalog": vals[0], "schema": vals[1],
                    "table": vals[2]})
    return out


def _requote(new: str, old: _Tok) -> str:
    if old.kind == "qident":
        q = old.text[0]
        return q + new.replace(q, q + q) + q
    return new if _BARE.match(new) else "`" + new.replace("`", "``") + "`"


def rewrite_locations(sql: str, location_map: Optional[dict] = None, db_map: Optional[dict] = None,
                      schema_map: Optional[dict] = None) -> Tuple[str, List[dict], List[str]]:
    """Point the SQL's `catalog.schema.table` references at the target.

    `location_map` is {(catalog, schema): (catalog, schema)}, the same pairs the promoted tables
    use; `db_map` / `schema_map` are the older single renames, used only where no pair applies.
    Names match exactly, ignoring case and quoting (Databricks catalog and schema names are not
    case-sensitive). Returns (new_sql, changes, unqualified): changes = [{"from", "to"}] per
    rewritten reference; unqualified = references that name no catalog, which read from whatever
    the connection's default is and so can't be pointed anywhere by this rewrite."""
    sc = _scan(sql)
    lmap = {(a.lower(), b.lower()): v for (a, b), v in (location_map or {}).items()}
    dmap = {k.lower(): v for k, v in (db_map or {}).items()}
    smap = {k.lower(): v for k, v in (schema_map or {}).items()}
    edits, changes, unqualified = [], [], []
    for r in sc["refs"]:
        if not _is_table_ref(r, sc["ctes"]):
            continue
        parts = r["parts"]
        if len(parts) < 3:
            unqualified.append(_text(parts))
            continue
        cat, sch = parts[-3], parts[-2]
        if cat.kind == "var" or sch.kind == "var":
            continue
        tgt = lmap.get((cat.value.lower(), sch.value.lower()))
        if tgt is None:
            tgt = (dmap.get(cat.value.lower(), cat.value), smap.get(sch.value.lower(), sch.value))
        new_cat, new_sch = tgt
        if (new_cat or cat.value) == cat.value and (new_sch or sch.value) == sch.value:
            continue
        before = _text(parts)
        if new_cat and new_cat != cat.value:
            edits.append((cat.start, cat.end, _requote(new_cat, cat)))
        if new_sch and new_sch != sch.value:
            edits.append((sch.start, sch.end, _requote(new_sch, sch)))
        after = ".".join([*(p.text for p in parts[:-3]),
                          _requote(new_cat, cat) if new_cat and new_cat != cat.value else cat.text,
                          _requote(new_sch, sch) if new_sch and new_sch != sch.value else sch.text,
                          parts[-1].text])
        changes.append({"from": before, "to": after})
    out = sql
    for s, e, txt in sorted(edits, reverse=True):
        out = out[:s] + txt + out[e:]
    return out, changes, sorted(set(unqualified))


# ── what the query returns ────────────────────────────────────────────────────────────────────

def _items(sc) -> List[dict]:
    """The main SELECT's list, one entry per item:
    {"kind": star|column|expr, "output": name or None, "qual": [names], "column": name or None,
     "first": tok index, "last": tok index}."""
    s = sc["main"]
    if s is None:
        return []
    toks = sc["toks"]
    lo, hi = s["kw"] + 1, s["list_end"]
    if lo < hi and toks[lo].up in ("DISTINCT", "ALL"):
        lo += 1
    groups, cur, depth = [], [], 0
    for j in range(lo, hi):
        t = toks[j]
        if t.is_p("("):
            depth += 1
        elif t.is_p(")"):
            depth -= 1
        if depth == 0 and t.is_p(","):
            groups.append(cur)
            cur = []
        else:
            cur.append(j)
    if cur:
        groups.append(cur)
    items = []
    for g in groups:
        tk = [toks[j] for j in g]
        it = {"kind": "expr", "output": None, "qual": [], "column": None,
              "first": g[0], "last": g[-1]}
        if len(tk) == 1 and tk[0].is_p("*"):
            it.update(kind="star")
        elif tk[0].is_ident:
            parts, k = _chain(tk, 0)
            if k + 2 == len(tk) and tk[k].is_p(".") and tk[k + 1].is_p("*"):
                it.update(kind="star", qual=[p.value for p in parts])
            elif k == len(tk) or (_alias(tk, k)[1] == len(tk) and _alias(tk, k)[0] is not None):
                alias = _alias(tk, k)[0] if k < len(tk) else None
                it.update(kind="column", qual=[p.value for p in parts[:-1]],
                          column=parts[-1].value, output=alias or parts[-1].value)
        if it["kind"] == "expr" and len(tk) >= 2:
            if tk[-2].up == "AS" and tk[-1].is_ident:
                it["output"] = tk[-1].value
            elif (tk[-1].kind in ("word", "qident") and tk[-1].up not in _NOT_ALIAS
                  and (tk[-2].is_p(")") or tk[-2].kind in ("string", "number"))):
                it["output"] = tk[-1].value
        items.append(it)
    return items


def _source_ref(sc, qual: List[str]) -> Optional[int]:
    """Index (in sc["refs"]) of the main SELECT's table a qualifier points at; with no qualifier,
    its only table. None when that can't be told."""
    s = sc["main"]
    frm = s["from"] if s else []
    ctes = sc["ctes"]
    if not qual:
        if len(frm) == 1 and not s["from_other"] and _is_table_ref(frm[0], ctes):
            return sc["refs"].index(frm[0])
        return None
    ql = [q.lower() for q in qual]
    hits = []
    for r in frm:
        names = [p.value.lower() for p in r["parts"]]
        if (len(ql) == 1 and r["alias"] and r["alias"].lower() == ql[0]) or \
                (not r["alias"] and names[-len(ql):] == ql) or names == ql:
            hits.append(r)
    if len(hits) == 1 and _is_table_ref(hits[0], ctes):
        return sc["refs"].index(hits[0])
    return None


def sources(sql: str) -> List[dict]:
    """The tables the main SELECT's columns come from, as table_refs entries plus "index" (the
    key output_columns' reader gets). Only these need reading to check the view's columns."""
    sc = _scan(sql)
    want = set()
    for it in _items(sc):
        if it["kind"] in ("star", "column"):
            ix = _source_ref(sc, it["qual"])
            if ix is not None:
                want.add(ix)
    out = []
    for ix in sorted(want):
        parts = sc["refs"][ix]["parts"]
        vals = [p.value for p in parts]
        vals = [""] * (3 - len(vals)) + vals if len(vals) < 3 else vals[-3:]
        out.append({"index": ix, "text": _text(parts), "catalog": vals[0], "schema": vals[1],
                    "table": vals[2]})
    return out


def output_columns(sql: str, read: Optional[Callable[[int], Optional[Dict[str, str]]]] = None
                   ) -> dict:
    """The names the query returns, as the warehouse will return them.

    `read(index)` gives a source table's columns as {lower: actual} (None when unknown); the index
    is the one `sources` reports. Returns
      {"outputs": {lower: as returned}, "missing": {output lower: "table.column"},
       "complete": bool, "untraced": [why], "checked": bool, "unchecked": [why]}
    An aliased item or a named column comes back as written; a `*` in the table's own casing. A
    named column its table lacks is in "missing" (the query fails on it), not in "outputs".
    "complete" is False when an item's name or a `*`'s table couldn't be worked out: then a
    declared column absent from "outputs" may still be returned, so it can't be called missing.
    "checked" is True only when every column and `*` came from a table that was read, so every
    name in "outputs" is known to exist there. A named column from a table that wasn't read still
    has a known name (it's in "outputs"), but nothing says the table has it: it's in "unchecked"."""
    sc = _scan(sql)
    read = read or (lambda _i: None)
    outputs, missing, untraced, unchecked = {}, {}, [], []
    if sc["main"] is None:
        return {"outputs": {}, "missing": {}, "complete": False, "untraced": ["no SELECT found"],
                "checked": False, "unchecked": ["no SELECT found"]}
    for it in _items(sc):
        if it["kind"] == "expr":
            if it["output"]:
                outputs[it["output"].lower()] = it["output"]
            else:
                untraced.append("an expression with no alias")
            continue
        ix = _source_ref(sc, it["qual"])
        cols = read(ix) if ix is not None else None
        if it["kind"] == "star":
            label = ".".join(it["qual"] + ["*"])
            if ix is None:
                untraced.append(f"{label} (its table can't be told)")
            elif cols is None:
                untraced.append(f"{label} (its table couldn't be read)")
            else:
                for low, actual in cols.items():
                    outputs.setdefault(low, actual)
            continue
        if cols is not None and it["column"].lower() not in cols:
            missing[it["output"].lower()] = f"{_text(sc['refs'][ix]['parts'])}.{it['column']}"
        else:
            outputs[it["output"].lower()] = it["output"]
            if cols is None:
                label = ".".join(it["qual"] + [it["column"]])
                unchecked.append(f"{label} (its table "
                                 + ("can't be told)" if ix is None else "couldn't be read)"))
    unchecked = untraced + unchecked
    return {"outputs": outputs, "missing": missing, "complete": not untraced,
            "untraced": untraced, "checked": not unchecked, "unchecked": unchecked}


# ── taking a column out ───────────────────────────────────────────────────────────────────────

def remove_output(sql: str, output: str) -> Optional[str]:
    """The SQL without the select-list item that returns `output`, or None when that isn't safe:
    the item must be a plain column (optionally aliased) whose column and output names appear
    nowhere else in the SQL, the query must have no UNION/INTERSECT/EXCEPT (the branches must keep
    the same columns), and at least one other item must remain."""
    sc = _scan(sql)
    s = sc["main"]
    if s is None or s["set_op"]:
        return None
    items = _items(sc)
    hits = [it for it in items if it["kind"] == "column" and it["output"].lower() == output.lower()]
    if len(hits) != 1 or len(items) < 2:
        return None
    it = hits[0]
    toks = sc["toks"]
    names = {it["column"].lower(), it["output"].lower()}

    def _named(t):
        return t.kind in ("word", "qident") and t.value.lower() in names
    inside = sum(1 for j in range(it["first"], it["last"] + 1) if _named(toks[j]))
    if sum(1 for t in toks if _named(t)) != inside:
        return None                     # used elsewhere: a join, a filter, an ORDER BY, a CTE
    k = items.index(it)
    first, last = toks[it["first"]], toks[it["last"]]
    if k + 1 < len(items):              # take the item and the comma after it
        start, end = first.start, toks[items[k + 1]["first"]].start
    else:                               # last item: take the comma before it
        start, end = toks[items[k - 1]["last"]].end, last.end
    return sql[:start] + sql[end:]


# ── a view as a table ─────────────────────────────────────────────────────────────────────────

def physical_table(doc: dict):
    """(node, columns key, physical-name key) for a document that binds columns to the warehouse:
    a table (`columns` / `db_column_name`) or a SQL View (`sql_view_columns` /
    `sql_output_column`); (None, None, None) for anything else. Lets a step that recases or drops
    a table's warehouse columns treat a SQL View's output columns the same way."""
    if isinstance(doc, dict):
        if isinstance(doc.get("table"), dict):
            return doc["table"], "columns", "db_column_name"
        if isinstance(doc.get("sql_view"), dict):
            return doc["sql_view"], "sql_view_columns", "sql_output_column"
    return None, None, None


def names_output(sql: str, output: str) -> bool:
    """True when a select-list item (not a `*`) returns `output`: dropping that declared column
    then also needs the item out of the SQL, where a column from a `*` needs nothing."""
    sc = _scan(sql)
    return any(it["kind"] != "star" and (it["output"] or "").lower() == (output or "").lower()
               for it in _items(sc))
