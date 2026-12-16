"""Share promoted content on the target the way it is shared on the source.

Importing TML makes the importing account the owner of what it creates and carries no sharing
(verified on ps-internal 2026-12-03), so a promoted object lands visible only to the promotion
account. The customer's requirement (Nov 2026): the target copy gets the same shares as the source, same
groups and users at the same level, and the object's author gets edit (MODIFY) on it.

The rules:
  * Only ever adds. A grant the target already holds at or above the level is left alone, and
    nothing is removed or lowered, so running it again changes nothing.
  * Groups and users are matched by name. One that doesn't exist on the target is flagged and
    not shared, never guessed.
  * A group missing under its own name may exist under the target cluster's name: some customers
    name their groups per cluster (...-DEV-... on dev, ...-TEST-... on test). Such a group is
    offered as "renamed on the target", with the
    source name beside it, and shared only when the operator ticks it, because a test group can
    hold different people on purpose. Users are never renamed.
  * The author's edit is skipped when the author is the account doing the import (it owns the
    object there already) or ThoughtSpot's own `system`.

Calls: security/metadata/fetch-permissions (DEFINED) on both clusters, groups/search and
users/search on the target, and security/metadata/share (needs `message`, even with
notify_on_share off).
"""
import re
import time

import requests

LEVEL = {"NO_ACCESS": 0, "READ_ONLY": 1, "MODIFY": 2}

# A share call that got no answer at all: the connection was dropped (a proxy, or the cluster
# closing a connection that sat idle while the operator read the results) or it timed out. Sharing
# only adds, and the same share sent twice changes nothing, so sending it again is safe even when
# the first one did land.
_DROPPED = (requests.exceptions.ConnectionError, requests.exceptions.Timeout,
            requests.exceptions.ChunkedEncodingError)
_WAITS = (3, 8)   # seconds before the second and third try
WORD = {"READ_ONLY": "view", "MODIFY": "edit"}
KIND = {"USER_GROUP": "group", "USER": "user"}

ADD, ALREADY, MISSING, OWNER, NOT_LANDED, NO_SOURCE, RENAMED = (
    "add", "already there", "not on the target", "owner already", "object not on the target",
    "object not found on the source", "renamed on the target")


def name_swap(source_cluster, target_cluster):
    """A function giving a group's name on the target cluster: the source cluster's name swapped
    for the target's wherever it stands as a whole word in the group name, in the same case
    ("BI-DEV-SALES-ANALYST" to "BI-TEST-SALES-ANALYST" for dev to test; "DEVELOPERS" is left
    alone). Returns None for a name the swap doesn't change, and
    the function itself is None when either cluster has no name."""
    src, tgt = (source_cluster or "").strip(), (target_cluster or "").strip()
    if not src or not tgt or src.lower() == tgt.lower():
        return None
    pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(src) + r"(?![A-Za-z0-9])", re.IGNORECASE)

    def _case(m):
        w = m.group(0)
        if w.isupper():
            return tgt.upper()
        if w.islower():
            return tgt.lower()
        return tgt[:1].upper() + tgt[1:].lower() if w[:1].isupper() else tgt

    def swap(name):
        out = pat.sub(_case, name or "")
        return out if out != (name or "") else None
    return swap


def target_name(row):
    """The name a row's share goes to on the target: the renamed group when it was offered one."""
    return row.get("target_principal") or row["principal"]


def name_on_target(row):
    """The name the row's group or user has on the target, or None when it isn't there."""
    return None if row["status"] == MISSING else target_name(row)


def objects_with(rows, ptype, principal):
    """How many distinct objects of the package the source shares with this group or user."""
    return len({r["object"] for r in rows
                if r.get("ptype") == ptype and r["principal"].lower() == principal.lower()})


def rename_offers(rows):
    """[(source group, target group, objects)] for the renamed groups still awaiting a decision."""
    n = {}
    for r in rows:
        if r["status"] == RENAMED:
            k = (r["principal"], r["target_principal"])
            n[k] = n.get(k, 0) + 1
    return [(s, t, c) for (s, t), c in sorted(n.items())]


def accept_renames(rows, pairs):
    """Turn the renamed rows of the (source group, target group) pairs the operator ticked into
    shares to add. The rest stay offered and are never sent."""
    want = {(s.lower(), t.lower()) for s, t in pairs}
    for r in rows:
        if r["status"] == RENAMED and (r["principal"].lower(),
                                       r["target_principal"].lower()) in want:
            r["status"] = ADD
    return rows


def source_grants(detail, author_edit=True):
    """[{type, name, level, why}] for one source object, from its DEFINED permission detail:
    every group and user share at its level, plus the author at MODIFY. A principal named twice
    keeps its higher level."""
    out = {}

    def _put(ptype, name, level, why):
        if not name or level not in ("READ_ONLY", "MODIFY"):
            return
        key = (ptype, name.lower())
        have = out.get(key)
        if not have or LEVEL[level] > LEVEL[have["level"]]:
            out[key] = {"type": ptype, "name": name, "level": level, "why": why}

    for block in (detail or {}).get("principal_permission_info") or []:
        ptype = block.get("principal_type")
        if ptype not in KIND:
            continue
        for p in block.get("principal_permissions") or []:
            _put(ptype, p.get("principal_name"), p.get("permission"), "shared on the source")
    if author_edit:
        author = ((detail or {}).get("metadata_author") or {}).get("name")
        _put("USER", author, "MODIFY", "author")
    return list(out.values())


def target_level(detail, ptype, name):
    """The level defined on the target object for this principal (NO_ACCESS when none)."""
    for block in (detail or {}).get("principal_permission_info") or []:
        if block.get("principal_type") != ptype:
            continue
        for p in block.get("principal_permissions") or []:
            if (p.get("principal_name") or "").lower() == (name or "").lower():
                return p.get("permission") or "NO_ACCESS"
    return "NO_ACCESS"


def plan(objects, src_details, tgt_details, exists, importer, author_edit=True, rename=None):
    """One row per (object, principal).

    objects: [{name, kind, meta_type, source_id, target_id}], source_id / target_id None when
             the object can't be found on that cluster (reported, never skipped).
    src_details / tgt_details: {id: DEFINED permission detail}.
    exists(ptype, name) -> bool, for the target cluster.
    importer: the username doing the import (it owns what it created).
    rename: name_swap(...) for the direction, or None. A group missing under its own name is
            looked up under the swapped name, and when found is offered (RENAMED), not added.
    """
    rows = []
    me = (importer or "").lower()
    for o in objects:
        gap = (NO_SOURCE if not o.get("source_id")
               else NOT_LANDED if not o.get("target_id") else None)
        if gap:
            rows.append({**_obj(o), "principal": "", "ptype": "", "level": "", "why": "",
                         "status": gap})
            continue
        grants = source_grants(src_details.get(o["source_id"]), author_edit)
        for g in grants:
            status, on_target = ADD, None
            if g["why"] == "author" and g["name"].lower() in (me, "system"):
                status = OWNER
            elif not exists(g["type"], g["name"]):
                status = MISSING
                alt = rename(g["name"]) if rename and g["type"] == "USER_GROUP" else None
                if alt and exists(g["type"], alt):
                    on_target = alt
                    status = RENAMED
            if status in (ADD, RENAMED) and LEVEL[target_level(
                    tgt_details.get(o["target_id"]), g["type"], on_target or g["name"])] \
                    >= LEVEL[g["level"]]:
                status = ALREADY
            row = {**_obj(o), "principal": g["name"], "ptype": g["type"],
                   "level": g["level"], "why": g["why"], "status": status}
            if on_target:
                row["target_principal"] = on_target
            rows.append(row)
    return rows


def _obj(o):
    return {"object": o["name"], "kind": o["kind"], "meta_type": o["meta_type"],
            "target_id": o.get("target_id")}


def batches(rows):
    """{(meta_type, ptype, principal, level): [target ids]} for the rows still to add, so each
    share call carries one principal at one level for many objects of one type."""
    out = {}
    for r in rows:
        if r["status"] == ADD:
            out.setdefault((r["meta_type"], r["ptype"], target_name(r), r["level"]),
                           []).append(r["target_id"])
    return out


def summary(rows):
    """{status: count}. "failed: <why>" and "not confirmed: <why>" count under the word before
    the colon, so the counts line stays one short line however many reasons there are."""
    n = {}
    for r in rows:
        k = r["status"].split(":", 1)[0]
        n[k] = n.get(k, 0) + 1
    return n


# How a group or user stands across the whole promoted package, worst first. The package is shared
# as a whole, so each group or user is told once: one still to share on a single object is "to
# share", even when every other object already has it.
_STANDING = {"failed": 0, "not confirmed": 1, ADD: 2, RENAMED: 3, MISSING: 4,
             "added": 5, ALREADY: 5, OWNER: 5}
STANDINGS = ("failed", "not confirmed", "to share", "renamed", "missing", "has access")


def who(rows):
    """{standing: [{"name", "ptype", "levels", "objects"}]}, one entry per distinct group or user,
    filed under the worst standing any of its rows has. The name is the one it has on the target;
    levels are the access words ("view", "edit") of the rows that set its standing, and objects how
    many of those rows there are. Rows with no group or user (an object that couldn't be read) are
    left out. Standings come in STANDINGS order, groups before users, each sorted by name."""
    best = {}
    for r in rows:
        rank = _STANDING.get(r["status"].split(":", 1)[0])
        if not r.get("ptype") or rank is None:
            continue
        key = (r["ptype"], target_name(r).lower())
        e = best.get(key)
        if e is None or rank < e["rank"]:
            e = best[key] = {"rank": rank, "name": target_name(r), "ptype": r["ptype"],
                             "levels": set(), "objects": 0}
        if rank == e["rank"]:
            e["levels"].add(r["level"])
            e["objects"] += 1
    out = {}
    for e in sorted(best.values(), key=lambda e: (e["rank"], e["ptype"] != "USER_GROUP",
                                                  e["name"].lower())):
        out.setdefault(STANDINGS[e["rank"]], []).append({
            "name": e["name"], "ptype": e["ptype"], "objects": e["objects"],
            "levels": [WORD[lv] for lv in sorted(e["levels"], key=LEVEL.get) if lv in WORD]})
    return out


def shared_now(rows):
    """The who() entries for the groups and users a share just reached (rows marked "added")."""
    return who([r for r in rows if r["status"] == "added"]).get("has access", [])


def names_line(entries, levels=False):
    """'2 groups: `A`, `B` · 1 user: `x`', groups first. With levels each name carries its access,
    '`A` (edit)'."""
    parts = []
    for ptype in ("USER_GROUP", "USER"):
        es = [e for e in entries if e["ptype"] == ptype]
        if es:
            names = ", ".join(f"`{e['name']}`" + (f" ({', '.join(e['levels'])})"
                                                  if levels and e["levels"] else "") for e in es)
            parts.append(f"{len(es)} {KIND[ptype]}{'' if len(es) == 1 else 's'}: {names}")
    return " · ".join(parts)


def count_words(entries):
    """'1 group and 2 users', '3 groups', '1 user'."""
    bits = []
    for ptype in ("USER_GROUP", "USER"):
        n = sum(1 for e in entries if e["ptype"] == ptype)
        if n:
            bits.append(f"{n} {KIND[ptype]}{'' if n == 1 else 's'}")
    return " and ".join(bits)


def problems(rows):
    """{"failed" | "not confirmed": [distinct reasons]} for the rows a share did not settle."""
    out = {}
    for r in rows:
        head, sep, why = r["status"].partition(": ")
        if sep and head in ("failed", "not confirmed"):
            out.setdefault(head, [])
            if why not in out[head]:
                out[head].append(why)
    return out


def name_width(names, streamlit_version):
    """A table column width that shows the longest of these names whole. Group names run long and
    differ only in the middle (...-DEV-SALES-ANALYST against ...-TEST-SALES-ANALYST), and the
    widest preset, "large" (400px), clipped their last letters. Streamlit takes a width in pixels
    from 1.47; before that the widest preset is all there is."""
    try:
        major, minor = (int(x) for x in str(streamlit_version).split(".")[:2])
    except ValueError:
        return "large"
    if (major, minor) < (1, 47):
        return "large"
    longest = max((len(n or "") for n in names), default=0)
    # ~7.2px a character in the table's font, measured off a clipped 400px column; 7.6 leaves room.
    return max(200, min(640, round(longest * 7.6) + 24))


# ── calls ───────────────────────────────────────────────────────────────────────────────────

def read_permissions(client, items, batch=50):
    """{id: DEFINED permission detail} for [(id, meta_type)]."""
    out = {}
    by_type = {}
    for oid, mtype in items:
        by_type.setdefault(mtype, []).append(oid)
    for mtype, ids in by_type.items():
        for i in range(0, len(ids), batch):
            d = client._post("/api/rest/2.0/security/metadata/fetch-permissions", {
                "metadata": [{"identifier": x, "type": mtype} for x in ids[i:i + batch]],
                "permission_type": "DEFINED"}) or {}
            for m in d.get("metadata_permission_details") or []:
                out[m.get("metadata_id")] = m
    return out


def principal_checker(client):
    """exists(ptype, name) for the target, one lookup per principal."""
    seen = {}

    def exists(ptype, name):
        key = (ptype, (name or "").lower())
        if key not in seen:
            if ptype == "USER_GROUP":
                rows = client._post("/api/rest/2.0/groups/search", {"group_identifier": name})
            else:
                rows = client._post("/api/rest/2.0/users/search", {"user_identifier": name})
            seen[key] = bool(rows)
        return seen[key]
    return exists


def _send_share(client, body):
    """POST one share. (response, None), or (None, why) when every try lost the connection."""
    last = None
    for attempt in range(len(_WAITS) + 1):
        try:
            return client._session.post(f"{client.host}/api/rest/2.0/security/metadata/share",
                                        json=body, timeout=120), None
        except _DROPPED as e:
            last = e
            if attempt < len(_WAITS):
                time.sleep(_WAITS[attempt])
    return None, (f"no answer from the target after {len(_WAITS) + 1} tries "
                  f"({type(last).__name__})")


def apply(client, rows, message="Shared to match the source cluster after a promotion"):
    """Send the shares, then read every touched object back and mark each row "added" only when
    the target now holds the grant. Returns the rows (updated in place).

    Never raises for the cluster's sake: a share that fails is marked "failed: <why>", and when the
    read-back itself fails the sent rows are marked "not confirmed", since they may well have
    landed. Check again re-reads the target and offers whatever is still missing."""
    errors = {}
    for (mtype, ptype, name, level), ids in batches(rows).items():
        r, lost = _send_share(client, {
            "metadata_type": mtype, "metadata_identifiers": ids,
            "permissions": [{"principal": {"identifier": name, "type": ptype},
                             "share_mode": level}],
            "notify_on_share": False, "message": message})
        if lost or r.status_code != 204:
            why = lost or f"HTTP {r.status_code}: {r.text[:200]}"
            for i in ids:
                errors[(i, ptype, name.lower())] = why
    todo = [r for r in rows if r["status"] == ADD]
    try:
        after = read_permissions(client, sorted({(r["target_id"], r["meta_type"]) for r in todo}))
    except Exception as e:
        after, unread = None, f"couldn't read the target back ({type(e).__name__})"
    for r in todo:
        err = errors.get((r["target_id"], r["ptype"], target_name(r).lower()))
        if after is not None:
            # The read-back decides: a share whose answer was lost may still have landed.
            now = target_level(after.get(r["target_id"]), r["ptype"], target_name(r))
            r["status"] = ("added" if LEVEL[now] >= LEVEL[r["level"]]
                           else "failed: " + (err or f"target still shows {now} after the share"))
        else:
            r["status"] = ("failed: " + err) if err else ("not confirmed: " + unread)
    return rows


def find_by_obj_id(client, obj_id, meta_type):
    """The GUID of the object with this obj_id on a cluster, or None."""
    if not obj_id:
        return None
    rows = client._post("/api/rest/2.0/metadata/search", {
        "metadata": [{"type": meta_type, "obj_identifier": obj_id}], "record_size": 5})
    rows = rows if isinstance(rows, list) else (rows or {}).get("metadata", [])
    return rows[0].get("metadata_id") if rows else None


def session_user(client):
    """The username this client is signed in as."""
    r = client._session.get(f"{client.host}/api/rest/2.0/auth/session/user", timeout=30)
    r.raise_for_status()
    return (r.json() or {}).get("name") or ""
