"""SQL View SQL handling: catalog.schema rewrite, output names, taking a column out."""
from services.sql_view import (output_columns, remove_output, rewrite_locations, sources,
                               table_refs)

LMAP = {("dev_cat", "sales"): ("test_cat", "sales_t")}


def test_rewrite_three_part_reference():
    sql = "SELECT b.* FROM dev_cat.sales.txn b"
    new, changes, unq = rewrite_locations(sql, LMAP)
    assert new == "SELECT b.* FROM test_cat.sales_t.txn b"
    assert changes == [{"from": "dev_cat.sales.txn", "to": "test_cat.sales_t.txn"}]
    assert unq == []


def test_rewrite_ignores_case_and_keeps_quoting():
    sql = "SELECT * FROM `DEV_CAT`.`Sales`.`txn` JOIN dev_cat.sales.dim d ON 1=1"
    new, changes, _ = rewrite_locations(sql, LMAP)
    assert new == "SELECT * FROM `test_cat`.`sales_t`.`txn` JOIN test_cat.sales_t.dim d ON 1=1"
    assert len(changes) == 2


def test_rewrite_leaves_strings_comments_and_columns_alone():
    sql = ("-- reads dev_cat.sales.txn\n"
           "SELECT b.a, 'dev_cat.sales.txn' AS s FROM dev_cat.sales.txn b "
           "WHERE b.c = 'x' /* dev_cat.sales.x */")
    new, changes, _ = rewrite_locations(sql, LMAP)
    assert new.count("dev_cat.sales.txn") == 2        # the comment and the string literal
    assert "FROM test_cat.sales_t.txn b" in new
    assert len(changes) == 1


def test_unmapped_pair_is_left_and_unqualified_reported():
    sql = "SELECT * FROM other.s.t JOIN s2.t2 ON 1=1 JOIN t3 ON 1=1"
    new, changes, unq = rewrite_locations(sql, LMAP)
    assert new == sql and changes == []
    assert unq == ["s2.t2", "t3"]


def test_cte_and_subquery_tables():
    sql = ("WITH base AS (SELECT * FROM dev_cat.sales.txn) "
           "SELECT q.a FROM (SELECT a FROM dev_cat.sales.dim) q JOIN base ON 1=1")
    new, changes, unq = rewrite_locations(sql, LMAP)
    assert "test_cat.sales_t.txn" in new and "test_cat.sales_t.dim" in new
    assert unq == []                                  # `base` is a CTE, not a table
    assert {r["table"] for r in table_refs(sql)} == {"txn", "dim"}


def test_legacy_db_and_schema_maps():
    new, _, _ = rewrite_locations("SELECT * FROM a.b.c", None, {"a": "a2"}, {"b": "b2"})
    assert new == "SELECT * FROM a2.b2.c"


def test_star_outputs_take_the_tables_casing():
    sql = "SELECT b.* FROM cat.s.txn b"
    src = sources(sql)
    assert [s["table"] for s in src] == ["txn"]
    r = output_columns(sql, lambda ix: {"terr_key": "TERR_KEY", "amt": "AMT"})
    assert r["complete"] and r["outputs"] == {"terr_key": "TERR_KEY", "amt": "AMT"}


def test_named_and_aliased_columns_come_back_as_written():
    sql = "SELECT b.terr_key, b.AMT AS Amount, sum(x) total, 1 AS one FROM cat.s.txn b"
    r = output_columns(sql, lambda ix: {"terr_key": "TERR_KEY", "amt": "AMT", "x": "X"})
    assert r["outputs"] == {"terr_key": "terr_key", "amount": "Amount", "total": "total",
                            "one": "one"}
    assert r["complete"] and r["missing"] == {}


def test_named_column_the_table_lacks_is_missing():
    sql = "SELECT b.TERR_KEY, b.GONE FROM cat.s.txn b"
    r = output_columns(sql, lambda ix: {"terr_key": "TERR_KEY"})
    assert r["missing"] == {"gone": "cat.s.txn.GONE"}
    assert "gone" not in r["outputs"]


def test_star_over_a_join_or_subquery_is_untraced():
    r = output_columns("SELECT * FROM a.b.c JOIN a.b.d ON 1=1", lambda ix: {"x": "X"})
    assert not r["complete"] and r["untraced"]
    r = output_columns("SELECT * FROM (SELECT x FROM a.b.c) q", lambda ix: {"x": "X"})
    assert not r["complete"]
    r = output_columns("SELECT c.* FROM a.b.c JOIN a.b.d ON 1=1", lambda ix: {"x": "X"})
    assert r["complete"] and r["outputs"] == {"x": "X"}


def test_unreadable_table_leaves_it_incomplete():
    r = output_columns("SELECT * FROM a.b.c", lambda ix: None)
    assert not r["complete"] and "couldn't be read" in r["untraced"][0]


def test_expression_without_alias_is_incomplete():
    r = output_columns("SELECT a + b FROM a.b.c", lambda ix: {"a": "a", "b": "b"})
    assert not r["complete"]


def test_remove_plain_item():
    sql = "SELECT b.TERR_KEY, b.GONE, b.AMT FROM cat.s.txn b"
    assert remove_output(sql, "GONE") == "SELECT b.TERR_KEY, b.AMT FROM cat.s.txn b"
    assert remove_output(sql, "amt") == "SELECT b.TERR_KEY, b.GONE FROM cat.s.txn b"
    assert remove_output(sql, "TERR_KEY") == "SELECT b.GONE, b.AMT FROM cat.s.txn b"


def test_remove_aliased_item():
    sql = "SELECT b.A, b.GONE AS Lost FROM cat.s.txn b"
    assert remove_output(sql, "lost") == "SELECT b.A FROM cat.s.txn b"


def test_no_remove_when_used_elsewhere_or_unsafe():
    assert remove_output("SELECT b.A, b.GONE FROM t b WHERE b.GONE > 0", "GONE") is None
    assert remove_output("SELECT b.A, b.GONE FROM t b ORDER BY GONE", "GONE") is None
    assert remove_output("SELECT b.*, x FROM t b", "x") is not None
    assert remove_output("SELECT b.* FROM t b", "A") is None            # comes from a star
    assert remove_output("SELECT b.GONE FROM t b", "GONE") is None       # the only item
    assert remove_output("SELECT a, b FROM t UNION SELECT a, b FROM u", "b") is None
    assert remove_output("SELECT a + b AS c, d FROM t", "c") is None     # an expression
