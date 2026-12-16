"""A SQL View through the promotion: transform, Git layout, column checks, drops."""
import json

from services.connection_map import connections_in
from services.import_diagnostics import (drop_columns, prune_tables_whole, recase_columns,
                                         table_cleanup_findings, warehouse_case_findings,
                                         warehouse_missing_findings)
from services.tml_transformer import SQL_UNQUALIFIED, items_to_files, transform_items
from services.ts_client import TSClient

VIEW = {"guid": "v-1", "obj_id": "peer_sql_view", "sql_view": {
    "name": "Peer SQL View",
    "connection": {"name": "Dev Conn", "obj_id": "dev-conn"},
    "sql_query": "SELECT b.*, b.REGION AS Region_Name FROM dev_cat.sales.peer b",
    "sql_view_columns": [
        {"name": "PEER_KEY", "sql_output_column": "PEER_KEY",
         "properties": {"column_type": "ATTRIBUTE"}},
        {"name": "AMT", "sql_output_column": "AMT", "properties": {"column_type": "MEASURE"}},
        {"name": "Region Name", "sql_output_column": "Region_Name",
         "properties": {"column_type": "ATTRIBUTE"}}]}}

MODEL = {"guid": "m-1", "obj_id": "peer_model", "model": {
    "name": "Peer Model",
    "model_tables": [{"name": "fact", "joins": [
        {"with": "Peer SQL View", "on": "[fact::k] = [Peer SQL View::PEER_KEY]",
         "type": "INNER", "cardinality": "MANY_TO_ONE"}]}, {"name": "Peer SQL View"}],
    "columns": [{"name": "Amount", "column_id": "Peer SQL View::AMT"},
                {"name": "Region", "column_id": "Peer SQL View::Region Name"},
                {"name": "Key", "column_id": "fact::k"}]}}


def _item(doc, typ="sql_view"):
    return {"info": {"name": doc[typ]["name"], "id": doc["guid"], "type": "LOGICAL_TABLE"},
            "edoc": json.dumps(doc)}


def _doc(item):
    return json.loads(item["edoc"])


def test_transform_remaps_connection_rewrites_sql_and_recases_outputs():
    out, warns = transform_items(
        [_item(VIEW)], connection_map={"Dev Conn": "Test Conn"},
        location_map={("dev_cat", "sales"): ("test_cat", "sales")},
        column_case_map={"peer sql view": {"peer_key": "peer_key"}})
    v = _doc(out[0])["sql_view"]
    assert v["connection"] == {"name": "Test Conn"}
    assert v["sql_query"] == "SELECT b.*, b.REGION AS Region_Name FROM test_cat.sales.peer b"
    cols = {c["name"]: c["sql_output_column"] for c in v["sql_view_columns"]}
    assert cols == {"PEER_KEY": "peer_key", "AMT": "AMT", "Region Name": "Region_Name"}
    assert warns == []


def test_team_sql_replaces_the_query_and_unqualified_tables_are_flagged():
    out, _ = transform_items([_item(VIEW)], sql_overrides={
        "peer sql view": "SELECT * FROM test_cat.other.peer"})
    assert _doc(out[0])["sql_view"]["sql_query"] == "SELECT * FROM test_cat.other.peer"
    doc = json.loads(json.dumps(VIEW))
    doc["sql_view"]["sql_query"] = "SELECT * FROM sales.peer"
    _, warns = transform_items([_item(doc)])
    assert warns == [{"object": "Peer SQL View", "issue": f"{SQL_UNQUALIFIED}: sales.peer"}]


def test_git_layout_puts_the_view_with_the_tables_before_models():
    files = items_to_files([_item(MODEL, "model"), _item(VIEW)])
    assert list(files) == ["tables/Peer_SQL_View.sql_view.tml", "models/Peer_Model.model.tml"]


def test_connections_include_the_views():
    assert connections_in([_item(VIEW)]) == ["Dev Conn"]


def test_missing_and_case_findings_read_the_views_outputs():
    # What the query returns on the target: PEER_KEY lowercased there, AMT gone, the alias as written.
    cdw = {"peer sql view": {"peer_key": "peer_key", "region_name": "Region_Name"}}
    miss = warehouse_missing_findings([_item(VIEW)], cdw)
    assert [(f["object"], f["column"], f["verified"]) for f in miss] == [
        ("Peer SQL View", "AMT", True)]
    assert "caveat" not in miss[0], "AMT comes from the *, so dropping the declaration is enough"
    case = warehouse_case_findings([_item(VIEW)], cdw)
    assert [(f["column"], f["target_case"]) for f in case] == [("PEER_KEY", "peer_key")]
    out, n = recase_columns([_item(VIEW)], {"peer sql view": {"peer_key": "peer_key"}})
    assert n == 1
    assert _doc(out[0])["sql_view"]["sql_view_columns"][0]["sql_output_column"] == "peer_key"


def test_dropping_a_named_column_takes_it_out_of_the_query_and_the_model():
    out, man = drop_columns([_item(VIEW), _item(MODEL, "model")], {"Peer SQL View::Region_Name"})
    v = _doc(out[0])["sql_view"]
    assert v["sql_query"] == "SELECT b.* FROM dev_cat.sales.peer b"
    assert [c["name"] for c in v["sql_view_columns"]] == ["PEER_KEY", "AMT"]
    assert [c["name"] for c in _doc(out[1])["model"]["columns"]] == ["Amount", "Key"]
    assert "sql_kept" not in man


def test_a_column_from_the_star_leaves_the_query_alone():
    out, _ = drop_columns([_item(VIEW)], {"Peer SQL View::AMT"})
    assert _doc(out[0])["sql_view"]["sql_query"] == VIEW["sql_view"]["sql_query"]


def test_a_column_used_elsewhere_stays_in_the_query_and_is_reported():
    doc = json.loads(json.dumps(VIEW))
    cdw = {"peer sql view": {"peer_key": "PEER_KEY", "amt": "AMT"}}
    # Another column in the WHERE: this one comes out cleanly.
    doc["sql_view"]["sql_query"] = ("SELECT b.PEER_KEY, b.AMT, b.REGION AS Region_Name "
                                    "FROM dev_cat.sales.peer b WHERE b.PEER_KEY > 0")
    miss = warehouse_missing_findings([_item(doc)], cdw)
    assert [f["column"] for f in miss] == ["Region_Name"] and "caveat" not in miss[0]
    out, man = drop_columns([_item(doc)], {"Peer SQL View::Region_Name"})
    assert _doc(out[0])["sql_view"]["sql_query"] == (
        "SELECT b.PEER_KEY, b.AMT FROM dev_cat.sales.peer b WHERE b.PEER_KEY > 0")
    assert "sql_kept" not in man
    # The column itself, or its alias, used again: the query keeps it, and both say so.
    for where in ("b.REGION <> 'X'", "Region_Name <> 'X'"):
        doc["sql_view"]["sql_query"] = ("SELECT b.PEER_KEY, b.AMT, b.REGION AS Region_Name "
                                        f"FROM dev_cat.sales.peer b WHERE {where}")
        miss = warehouse_missing_findings([_item(doc)], cdw)
        assert "beyond its select list" in miss[0]["caveat"]
        out, man = drop_columns([_item(doc)], {"Peer SQL View::Region_Name"})
        assert _doc(out[0])["sql_view"]["sql_query"] == doc["sql_view"]["sql_query"]
        assert man["sql_kept"] == ["Peer SQL View.Region_Name"]


def test_a_physical_name_drop_reaches_the_model_column_by_its_logical_name():
    table = {"guid": "t", "obj_id": "t", "table": {
        "name": "fact", "db": "c", "schema": "s", "db_table": "fact",
        "columns": [{"name": "Region Name", "db_column_name": "REGION_NAME"},
                    {"name": "k", "db_column_name": "K"}]}}
    model = {"guid": "m", "obj_id": "m", "model": {
        "name": "M", "model_tables": [{"name": "fact"}],
        "columns": [{"name": "Region", "column_id": "fact::Region Name"},
                    {"name": "Key", "column_id": "fact::k"}]}}
    for order in ([_item(table, "table"), _item(model, "model")],
                  [_item(model, "model"), _item(table, "table")]):
        out, _ = drop_columns(order, {"fact::REGION_NAME"})
        docs = [_doc(i) for i in out]
        m = next(d for d in docs if "model" in d)["model"]
        t = next(d for d in docs if "table" in d)["table"]
        assert [c["name"] for c in m["columns"]] == ["Key"]
        assert [c["name"] for c in t["columns"]] == ["k"]


def test_an_emptied_view_is_dropped_whole():
    out, _ = drop_columns([_item(VIEW), _item(MODEL, "model")],
                          {"Peer SQL View::PEER_KEY", "Peer SQL View::AMT",
                           "Peer SQL View::Region_Name"})
    found = table_cleanup_findings(out)
    assert {(f["table"], f["reason"]) for f in found} >= {("Peer SQL View", "empty")}
    pruned, _ = prune_tables_whole(out, {"Peer SQL View"})
    assert [list(_doc(i))[-1] for i in pruned] == ["model"]


def test_table_coords_lists_each_table_a_view_reads():
    class _C(TSClient):
        def __init__(self):
            pass

        def export_tml(self, ids):
            return [_item(VIEW)]
    coords = _C().table_coords(["v-1"])
    assert coords == {"peer sql view::sql::dev_cat.sales.peer": {
        "id": "v-1", "name": "Peer SQL View", "connection": "Dev Conn", "db": "dev_cat",
        "schema": "sales", "db_table": "peer", "sql_view": True}}


def test_thoughtspots_sql_view_errors_are_classified():
    from services.import_diagnostics import classify_import_errors
    found = classify_import_errors([
        {"name": "unknown", "status": "ERROR",
         "error": "Column name [TXN_KEY, REGION, AMT] is not present in SQL query. <br/>"},
        {"name": "zz view", "status": "ERROR",
         "error": "SQL query execution failed: SELECT 1. Error: Error Code: QUERY_EXECUTION_FAILED"}])
    assert [(f["kind"], f.get("columns")) for f in found] == [
        ("sql_view_columns_not_returned", ["TXN_KEY", "REGION", "AMT"]),
        ("sql_view_query_failed", None)]


def test_reconcile_looks_sql_views_up_as_tables():
    from services.reconcile import _TYPE_META
    assert _TYPE_META["SQL View"] == "LOGICAL_TABLE"


# ── a failed view query: which view, and the database's own reason ───────────────────────────
# Shape of ThoughtSpot's VALIDATE_ONLY message when a SQL View's query fails on Databricks
# (captured live on ps-internal, stack trace shortened). The header carries no name.
_FAILED = ("SQL query execution failed: {sql}. Error: Error Code: QUERY_EXECUTION_FAILED Incident "
           "Id: 6a4d6a02\nError Message: Operation failed with error: [no error details from "
           "server] for statement [01f1f93e], with response [TGetOperationStatusResp(status:"
           "TStatus(statusCode:SUCCESS_STATUS), operationState:ERROR_STATE, sqlState:42P01, "
           "errorCode:0, errorMessage:org.apache.hive.service.cli.HiveSQLException: Error running "
           "query: [TABLE_OR_VIEW_NOT_FOUND] org.apache.spark.sql.catalyst."
           "ExtendedAnalysisException: [TABLE_OR_VIEW_NOT_FOUND] The table or view `w`.`gone`."
           "`peer_txn` cannot be found. Verify the spelling and correctness of the schema and "
           "catalog.\nSearch path: [`system`.`session`, `w`.`default`].\nIf you did not qualify "
           "the name with a schema, verify the current_schema() output, or qualify the name with "
           "the correct schema and catalog.\nTo tolerate the error on drop use DROP VIEW IF EXISTS "
           "or DROP TABLE IF EXISTS. SQLSTATE: 42P01; line 3 pos 5\n\tat org.apache.spark.sql.hive."
           "thriftserver.HiveThriftServerErrors$.runningQueryError(HiveThriftServerErrors.scala:57)"
           "\n\tat scala.runtime.java8.JFunction0$mcV$sp.apply(JFunction0$mcV$sp.scala:18)")
_PAIR_A = ("SELECT a.TXN_KEY, a.REGION, b.AMT AS Paired_Amt\nFROM w.gone.peer_txn a\n"
           "JOIN w.gone.peer_txn b ON a.TXN_KEY = b.TXN_KEY")
_PAIR_B = "SELECT TXN_KEY, AMT\nFROM w.gone.peer_txn"


def test_a_failed_query_is_traced_to_its_view_by_its_sql():
    from services.import_diagnostics import sql_view_for_failure
    views = {"pair A": _PAIR_A, "pair B": _PAIR_B}
    assert sql_view_for_failure(_FAILED.format(sql=_PAIR_A), views) == "pair A"
    assert sql_view_for_failure(_FAILED.format(sql=_PAIR_B), views) == "pair B"
    # ThoughtSpot re-spacing the SQL doesn't matter
    assert sql_view_for_failure(_FAILED.format(sql=" ".join(_PAIR_B.split())), views) == "pair B"
    # no SQL in the message, or two views with the same SQL: no guess
    assert sql_view_for_failure("SQL query execution failed", views) is None
    assert sql_view_for_failure(_FAILED.format(sql=_PAIR_B), {"x": _PAIR_B, "y": _PAIR_B}) is None


def test_a_failed_query_shows_the_databases_reason_without_the_stack_trace():
    from services.import_diagnostics import sql_failure_reason
    out = sql_failure_reason(_FAILED.format(sql=_PAIR_A))
    assert out == ("[TABLE_OR_VIEW_NOT_FOUND] The table or view `w`.`gone`.`peer_txn` cannot be "
                   "found. Verify the spelling and correctness of the schema and catalog.\n"
                   "SQLSTATE: 42P01; line 3 pos 5")
    # a message in another shape keeps its text, up to the first stack frame
    assert sql_failure_reason("SQL query execution failed: x. Boom\n\tat a.b.C.d(C.java:1)") == (
        "SQL query execution failed: x. Boom")


def test_columns_from_an_unread_table_are_named_but_not_checked():
    from services.sql_view import output_columns
    sql = "SELECT a.TXN_KEY, b.AMT AS Paired_Amt FROM c.s.t a JOIN c.s.t b ON a.TXN_KEY = b.TXN_KEY"
    unread = output_columns(sql, lambda ix: None)
    assert unread["complete"] and not unread["checked"]
    assert set(unread["outputs"]) == {"txn_key", "paired_amt"}
    assert len(unread["unchecked"]) == 2
    read = output_columns(sql, lambda ix: {"txn_key": "txn_key", "amt": "amt"})
    assert read["complete"] and read["checked"] and read["unchecked"] == []
    star = output_columns("SELECT p.* FROM c.s.t p", lambda ix: None)
    assert not star["complete"] and not star["checked"]
