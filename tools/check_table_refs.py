#!/usr/bin/env python3
"""Which models did the old by-name walk resolve to the wrong object? Read-only.

Until the walk resolved references by obj_id, Select Assets looked up each table a model sits on
by NAME and took the first object with that name. Where two objects share a name (a table and a
SQL View did on a test cluster) the promotion set could hold an object the model does not use.

For every model and ThoughtSpot View the account can see, this exports the TML (with obj_id refs,
as the tool does), resolves each table reference both ways and prints where they disagree. It
changes nothing on the cluster.

    python tools/check_table_refs.py --prefix DEV          # env TS_DEV_* from .env, like the app
    python tools/check_table_refs.py --prefix SOURCE --out logs/refs.csv
"""
import argparse
import csv
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from services.tml_transformer import extract_table_ref_ids, export_failures  # noqa: E402
from services.ts_client import TSClient  # noqa: E402


def client(prefix: str) -> TSClient:
    """The same client the app builds from TS_<prefix>_*: a token wins over user/password."""
    g = lambda k: os.environ.get(k, "")  # noqa: E731
    host, proxy, org = g(f"TS_{prefix}_HOST"), g("TS_PROXY"), g(f"TS_{prefix}_ORG")
    if not host:
        sys.exit(f"TS_{prefix}_HOST is not set")
    if g(f"TS_{prefix}_TOKEN"):
        return TSClient(host, token=g(f"TS_{prefix}_TOKEN"), org_id=org, proxy=proxy)
    return TSClient(host, username=g(f"TS_{prefix}_USERNAME"),
                    password=g(f"TS_{prefix}_PASSWORD"), org_id=org, proxy=proxy)


def models(c: TSClient):
    """[(GUID, name)] of every model, worksheet and View the account can see."""
    out, off = [], 0
    while True:
        items = c._post("/api/rest/2.0/metadata/search", {
            "metadata": [{"type": "LOGICAL_TABLE"}], "record_size": 500, "record_offset": off})
        items = items if isinstance(items, list) else items.get("metadata", [])
        out += [(it["metadata_id"], it["metadata_name"]) for it in items
                if c._is_model_kind((it.get("metadata_header") or {}).get("type") or "")]
        if len(items) < 500:
            return out
        off += 500


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--prefix", default="DEV", help="env prefix, e.g. DEV for TS_DEV_*")
    ap.add_argument("--out", default=str(ROOT / "logs" / "table_ref_check.csv"))
    a = ap.parse_args()
    load_dotenv(ROOT / ".env")
    c = client(a.prefix.upper())
    t0 = time.time()

    ms = models(c)
    print(f"{len(ms)} model(s)/View(s) visible", flush=True)
    refs_by_model, refused = {}, []
    for i in range(0, len(ms), 20):
        raw = c.export_tml([g for g, _ in ms[i:i + 20]])
        items = raw if isinstance(raw, list) else raw.get("object", [])
        refused += export_failures(items)
        for it in items:
            if not it.get("edoc"):
                continue
            doc = yaml.safe_load(it["edoc"]) or {}
            refs_by_model[(it.get("info") or {}).get("id")] = extract_table_ref_ids(doc)
    names = {g: n for g, n in ms}
    all_refs = [r for rs in refs_by_model.values() for r in rs]
    uniq = sorted({r["name"] for r in all_refs})
    print(f"exported {len(refs_by_model)}, refused {len(refused)}; {len(all_refs)} table ref(s), "
          f"{len(uniq)} distinct name(s). Resolving by name (old) ...", flush=True)

    by_name = {}
    for k, n in enumerate(uniq, 1):
        by_name.update(c._resolve_names([n]))           # exactly what the old walk did
        if k % 200 == 0:
            print(f"  {k}/{len(uniq)}", flush=True)
    print("Resolving by obj_id/GUID (new) ...", flush=True)

    rows, wrong, found_now, lost_now = [], set(), set(), set()
    for mg, rs in refs_by_model.items():
        got =c._resolve_refs(rs) if rs else []
        by_ref = {}
        for nm, gid, sub in got:
            by_ref.setdefault(nm, []).append((gid, sub))
        for r in rs:
            old = by_name.get(r["name"])
            new = by_ref.get(r["name"], [])
            new_ids = {g for g, _ in new}
            if old and new and old[0] not in new_ids:
                verdict = "WRONG OBJECT"
                wrong.add(mg)
            elif not old and new:
                verdict = "was missing, now found"
                found_now.add(mg)
            elif old and not new:
                verdict = "found by name only"   # should not happen: names are the fallback
                lost_now.add(mg)
            else:
                verdict = "same"
            rows.append([names.get(mg, mg), mg, r["name"], r.get("obj_id") or "", verdict,
                         old[0] if old else "", old[1] if old else "",
                         ";".join(g for g, _ in new), ";".join(s for _, s in new)])

    pathlib.Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["model", "model_guid", "table_ref", "ref_obj_id", "verdict",
                    "by_name_guid", "by_name_type", "exact_guid", "exact_type"])
        w.writerows(rows)

    print(f"\nRESULT {len(refs_by_model)} model(s) checked in {time.time() - t0:.0f}s: "
          f"{len(wrong)} resolved to a WRONG OBJECT by name, {len(found_now)} with a table the "
          f"name lookup missed, {len(lost_now)} found by name only. Details: {a.out}")
    for r in rows:
        if r[4] != "same":
            print(f"  {r[4]:<22} | {r[0]} | {r[2]} | name: {r[5][:8]} {r[6]} | exact: "
                  f"{r[7][:8]} {r[8]}")
    for x in refused:
        print(f"  not exportable         | {x['name']} | {x['error'][:80]}")


if __name__ == "__main__":
    main()
