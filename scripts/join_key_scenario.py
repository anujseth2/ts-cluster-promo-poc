#!/usr/bin/env python3
"""Build (or tear down) the join-key test scenario on ps-internal, in the customer's Bookings Model shape.

A fact (`jk_sales`, samples.bakehouse.sales_transactions) joins one dim on its own key
(`jk_customers` on customerID) and two aliases of another dim (`jk_franchise (east)` and
`(west)`) on a composite key that includes transactionID. Dropping transactionID removes both
alias joins and cuts the franchise dim off, while the fact stays joined to customers.

Each org gets its own temporary Databricks connection (they are deleted again by --teardown):

    python3 scripts/join_key_scenario.py --connections SOURCE:"JK Source" TARGET:"JK Target"
    python3 scripts/join_key_scenario.py --build SOURCE:"JK Source" [TARGET:"JK Target"]
    python3 scripts/join_key_scenario.py --answer TARGET      # an answer built on transactionID
    python3 scripts/join_key_scenario.py --teardown SOURCE TARGET PROD

A side is a .env prefix (TS_<SIDE>_HOST / _TOKEN / _DBX_*). --build lays the full content (with the
key) in every side named, and tags it `jk-test` on the first. Connection ids are kept in
logs/join_key_connections.json for the teardown.
"""
import json
import os
import pathlib
import sys
import warnings

warnings.filterwarnings("ignore")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from dotenv import load_dotenv, dotenv_values  # noqa: E402
load_dotenv(ROOT / ".env", override=True)
from services.ts_client import TSClient  # noqa: E402

STATE = ROOT / "logs" / "join_key_connections.json"
TAG = "jk-test"
FACT, DIM, CUST, MODEL = "jk_sales", "jk_franchise", "jk_customers", "jk_model"
ANSWER = "jk_txn_answer"
TYPES = {FACT: "LOGICAL_TABLE", DIM: "LOGICAL_TABLE", CUST: "LOGICAL_TABLE", MODEL: "LOGICAL_TABLE",
         ANSWER: "ANSWER"}


def client(side):
    return TSClient(os.getenv(f"TS_{side}_HOST"), token=os.getenv(f"TS_{side}_TOKEN"))


def col(name, dtype, kind="ATTRIBUTE"):
    c = {"name": name, "db_column_name": name, "properties": {"column_type": kind},
         "db_column_properties": {"data_type": dtype}}
    if kind == "MEASURE":
        c["properties"]["aggregation"] = "SUM"
    return c


def mcol(name, cid, kind="ATTRIBUTE"):
    return {"name": name, "column_id": cid, "properties": {"column_type": kind}}


def objects(conn, with_key=True):
    fact_cols = [col("customerID", "INT64"), col("franchiseID", "INT64"),
                 col("totalPrice", "INT64", "MEASURE")]
    if with_key:
        fact_cols.insert(0, col("transactionID", "INT64"))
    on = "[{a}::franchiseID] = [jk_sales::franchiseID]"
    if with_key:
        on += " AND [{a}::supplierID] = [jk_sales::transactionID]"
    tables = [{"name": FACT, "obj_id": FACT},
              {"name": CUST, "obj_id": CUST,
               "joins": [{"with": FACT, "on": "[jk_customers::customerID] = [jk_sales::customerID]",
                          "type": "INNER", "cardinality": "ONE_TO_MANY"}]}]
    for alias in ("jk_franchise (east)", "jk_franchise (west)"):
        tables.append({"name": DIM, "obj_id": DIM, "alias": alias,
                       "joins": [{"with": FACT, "on": on.format(a=DIM), "type": "INNER",
                                  "cardinality": "ONE_TO_MANY"}]})
    mcols = [mcol("Total Price", f"{FACT}::totalPrice", "MEASURE"),
             mcol("Customer State", f"{CUST}::state"),
             mcol("Franchise East", "jk_franchise (east)::name"),
             mcol("City West", "jk_franchise (west)::city")]
    if with_key:
        mcols.append(mcol("Transaction ID", f"{FACT}::transactionID"))
    src = {"db": "samples", "schema": "bakehouse", "connection": {"name": conn}}
    return [
        {"obj_id": FACT, "table": {"name": FACT, "db_table": "sales_transactions", **src,
                                   "columns": fact_cols}},
        {"obj_id": DIM, "table": {"name": DIM, "db_table": "sales_franchises", **src,
            "columns": [col("franchiseID", "INT64"), col("name", "VARCHAR"),
                        col("city", "VARCHAR"), col("supplierID", "INT64")]}},
        {"obj_id": CUST, "table": {"name": CUST, "db_table": "sales_customers", **src,
            "columns": [col("customerID", "INT64"), col("state", "VARCHAR")]}},
        {"obj_id": MODEL, "model": {"name": "JK Sales Model", "model_tables": tables,
            "columns": mcols, "properties": {"is_bypass_rls": False, "join_progressive": True}}},
    ]


def find(cl, oid):
    d = cl._post("/api/rest/2.0/metadata/search",
                 {"metadata": [{"type": TYPES[oid], "obj_identifier": oid}], "record_size": 5})
    return [(r["metadata_id"], r["metadata_name"]) for r in (d if isinstance(d, list) else [])]


def _pairs(args):
    out = []
    for a in args:
        side, _, name = a.partition(":")
        out.append((side.strip().upper(), name.strip()))
    return out


def connections(args):
    env = dotenv_values(ROOT / ".env")
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    for side, name in _pairs(args):
        host = env[f"TS_{side}_DBX_HOST"].replace("https://", "").rstrip("/")
        cl = client(side)
        r = cl._session.post(f"{cl.host}/api/rest/2.0/connection/create", json={
            "name": name, "data_warehouse_type": "DATABRICKS", "validate": False,
            "description": "Temporary: promotion tool tests. Delete after.",
            "data_warehouse_config": {"configuration": {
                "host": host, "http_path": f"/sql/1.0/warehouses/{env[f'TS_{side}_DBX_WAREHOUSE']}",
                "user": "token", "password": env[f"TS_{side}_DBX_TOKEN"]},
                "externalDatabases": []}}, timeout=180)
        print(side, name, r.status_code, "" if r.ok else r.text[:200])
        if r.ok:
            state[f"{side}:{name}"] = r.json()["id"]
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, indent=1))


def build(args):
    pairs = _pairs(args)
    for side, conn in pairs:
        cl = client(side)
        objs = objects(conn)
        for batch in (objs[:3], objs[3:]):
            for r in cl.import_tml([json.dumps(o) for o in batch], policy="ALL_OR_NONE"):
                print(f"  {side} {r['status']:<7} {r['name']!r:<20} {(r.get('error') or '')[:200]}")
    side = pairs[0][0]
    cl = client(side)
    cl._session.post(f"{cl.host}/api/rest/2.0/tags/create", json={"name": TAG}, timeout=30)
    meta = [{"identifier": find(cl, o)[0][0], "type": TYPES[o]} for o in TYPES if find(cl, o)]
    r = cl._session.post(f"{cl.host}/api/rest/2.0/tags/assign",
                         json={"metadata": meta, "tag_identifiers": [TAG]}, timeout=30)
    print(f"tagged {len(meta)} on {side}: HTTP {r.status_code}")


def answer(args):
    """An answer on the model that uses Transaction ID: what a promotion dropping the key breaks."""
    cols = ["Transaction ID", "Customer State"]
    for side in [a.strip().upper() for a in args]:
        cl = client(side)
        model = find(cl, MODEL)
        if not model:
            print(f"  {side}: no JK Sales Model; run --build first")
            continue
        tml = {"obj_id": ANSWER, "answer": {
            "name": "JK Txn Answer",
            "tables": [{"id": "JK Sales Model", "name": "JK Sales Model", "fqn": model[0][0]}],
            "search_query": " ".join(f"[{c}]" for c in cols),
            "answer_columns": [{"name": c} for c in cols],
            "table": {"table_columns": [{"column_id": c} for c in cols],
                      "ordered_column_ids": cols},
            "display_mode": "TABLE_MODE"}}
        for r in cl.import_tml([json.dumps(tml)], policy="ALL_OR_NONE"):
            print(f"  {side} {r['status']:<7} {r['name']!r:<20} {(r.get('error') or '')[:200]}")


def teardown(args):
    for side in [a.strip().upper() for a in args]:
        cl = client(side)
        for oid in (ANSWER, MODEL, FACT, DIM, CUST):
            for g, _ in find(cl, oid):
                cl._session.post(f"{cl.host}/api/rest/2.0/metadata/delete",
                                 json={"metadata": [{"identifier": g, "type": TYPES[oid]}]}, timeout=60)
            print(f"  {side} {oid}: still there: {bool(find(cl, oid))}")
        cl._session.post(f"{cl.host}/api/rest/2.0/tags/{TAG}/delete", timeout=30)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    for key, cid in list(state.items()):
        side = key.split(":", 1)[0]
        if side in [a.strip().upper() for a in args]:
            cl = client(side)
            r = cl._session.post(f"{cl.host}/api/rest/2.0/connections/{cid}/delete", timeout=60)
            print("connection", key, "delete:", r.status_code)
            state.pop(key)
    STATE.write_text(json.dumps(state, indent=1))


if __name__ == "__main__":
    {"--connections": connections, "--build": build, "--answer": answer,
     "--teardown": teardown}[sys.argv[1]](sys.argv[2:])
