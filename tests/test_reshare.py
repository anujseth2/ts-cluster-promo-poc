"""L1: services/reshare, giving promoted content on the target the same sharing as the source.

The permission details below are shaped exactly as ps-internal returned them on 2026-12-07
(security/metadata/fetch-permissions, permission_type DEFINED).
"""
from services import reshare as rs


def _detail(author, *grants):
    blocks = {}
    for ptype, name, level in grants:
        blocks.setdefault(ptype, []).append({"principal_name": name, "permission": level,
                                             "shared_permission": "NO_ACCESS"})
    return {"metadata_author": {"name": author},
            "principal_permission_info": [{"principal_type": t, "principal_permissions": p}
                                          for t, p in blocks.items()]}


MODEL = {"name": "Sales Model", "kind": "Model", "meta_type": "LOGICAL_TABLE",
         "source_id": "s-model", "target_id": "t-model"}
TABLE = {"name": "sales", "kind": "Table", "meta_type": "LOGICAL_TABLE",
         "source_id": "s-table", "target_id": "t-table"}


def test_source_shares_and_the_author_are_carried_at_their_levels():
    src = {"s-model": _detail("promo.tester", ("USER_GROUP", "Retail", "READ_ONLY"),
                              ("USER", "viewer.one", "READ_ONLY"))}
    rows = rs.plan([MODEL], src, {}, lambda t, n: True, importer="svc.promoter")
    got = {(r["principal"], r["ptype"], r["level"], r["status"]) for r in rows}
    assert got == {("Retail", "USER_GROUP", "READ_ONLY", rs.ADD),
                   ("viewer.one", "USER", "READ_ONLY", rs.ADD),
                   ("promo.tester", "USER", "MODIFY", rs.ADD)}


def test_a_principal_missing_on_the_target_is_flagged_not_shared():
    src = {"s-table": _detail("promo.tester", ("USER_GROUP", "Dev Only", "MODIFY"))}
    rows = rs.plan([TABLE], src, {}, lambda t, n: n != "Dev Only", importer="svc")
    dev_only = next(r for r in rows if r["principal"] == "Dev Only")
    assert dev_only["status"] == rs.MISSING
    assert all(k[2] != "Dev Only" for k in rs.batches(rows)), "never sent"


def test_nothing_is_lowered_and_a_rerun_changes_nothing():
    src = {"s-model": _detail("promo.tester", ("USER_GROUP", "Retail", "READ_ONLY"))}
    tgt = {"t-model": _detail("svc", ("USER_GROUP", "Retail", "MODIFY"),
                              ("USER", "promo.tester", "MODIFY"))}
    rows = rs.plan([MODEL], src, tgt, lambda t, n: True, importer="svc")
    assert {r["status"] for r in rows} == {rs.ALREADY}
    assert rs.batches(rows) == {}


def test_the_importer_and_system_are_not_given_edit_on_what_they_own():
    for author in ("svc.promoter", "SYSTEM"):
        rows = rs.plan([MODEL], {"s-model": _detail(author)}, {}, lambda t, n: True,
                       importer="svc.promoter")
        assert [r["status"] for r in rows] == [rs.OWNER]


def test_an_object_that_did_not_land_is_reported_once():
    rows = rs.plan([{**MODEL, "target_id": None}],
                   {"s-model": _detail("a", ("USER_GROUP", "G", "MODIFY"))}, {},
                   lambda t, n: True, importer="svc")
    assert [r["status"] for r in rows] == [rs.NOT_LANDED]


def test_one_share_call_per_principal_and_level_covers_many_objects():
    src = {"s-model": _detail("a", ("USER_GROUP", "G", "READ_ONLY")),
           "s-table": _detail("a", ("USER_GROUP", "G", "READ_ONLY"))}
    rows = rs.plan([MODEL, TABLE], src, {}, lambda t, n: True, importer="svc")
    b = rs.batches(rows)
    assert b[("LOGICAL_TABLE", "USER_GROUP", "G", "READ_ONLY")] == ["t-model", "t-table"]
    assert b[("LOGICAL_TABLE", "USER", "a", "MODIFY")] == ["t-model", "t-table"]


def test_a_principal_named_twice_keeps_the_higher_level():
    d = _detail("promo.tester", ("USER", "promo.tester", "READ_ONLY"))
    assert rs.source_grants(d) == [{"type": "USER", "name": "promo.tester",
                                    "level": "MODIFY", "why": "author"}]


def test_apply_marks_a_row_added_only_when_the_target_reads_it_back():
    class Resp:
        def __init__(self, code): self.status_code, self.text = code, ""

    class Client:
        host = "https://t"
        def __init__(self): self.granted, self.calls = {}, []
        class _S: pass
        def _post(self, path, payload):
            return {"metadata_permission_details": [
                {"metadata_id": m["identifier"], "principal_permission_info": [
                    {"principal_type": "USER_GROUP", "principal_permissions": [
                        {"principal_name": n, "permission": lv}
                        for (i, n), lv in self.granted.items() if i == m["identifier"]]}]}
                for m in payload["metadata"]]}

    cl = Client()

    def _share(url, json, timeout):
        cl.calls.append(json)
        name = json["permissions"][0]["principal"]["identifier"]
        if name == "Refused":
            return Resp(400)
        for i in json["metadata_identifiers"]:
            cl.granted[(i, name)] = json["permissions"][0]["share_mode"]
        return Resp(204)
    cl._session = type("S", (), {"post": staticmethod(_share)})()

    src = {"s-model": _detail("svc", ("USER_GROUP", "Retail", "READ_ONLY"),
                              ("USER_GROUP", "Refused", "MODIFY"))}
    rows = rs.plan([MODEL], src, {}, lambda t, n: True, importer="svc")
    rs.apply(cl, rows)
    st = {r["principal"]: r["status"] for r in rows}
    assert st["Retail"] == "added"
    assert st["Refused"].startswith("failed: HTTP 400")
    assert all(c["message"] for c in cl.calls), "share 400s without a message"


def test_an_object_not_found_on_the_source_is_reported_not_skipped():
    rows = rs.plan([{**MODEL, "source_id": None}], {}, {}, lambda t, n: True, importer="svc")
    assert [r["status"] for r in rows] == [rs.NO_SOURCE]
    assert rs.batches(rows) == {}


# ── groups named per cluster (...-DEV-... on dev, ...-TEST-... on test) ─────────────────────
DEV_SBU = "SG-ACME-BI-DEV-SALES-ANALYST"
TEST_SBU = "SG-ACME-BI-TEST-SALES-ANALYST"
DEV_COMM = "SG-ACME-BI-DEV-FINANCE-ANALYST"       # no test counterpart
ON_TEST = {TEST_SBU.lower(), "author.one"}


def _on_test(ptype, name):
    return name.lower() in ON_TEST


def test_the_swap_changes_only_the_cluster_name_as_a_whole_word():
    swap = rs.name_swap("dev", "test")
    assert swap(DEV_SBU) == TEST_SBU
    assert swap("team-dev-readers") == "team-test-readers"
    assert swap("Dev Analysts") == "Test Analysts"
    assert swap("DEVELOPERS") is None and swap("Retail") is None
    assert rs.name_swap("dev", "dev") is None and rs.name_swap("", "test") is None


def test_a_group_found_only_under_the_target_name_is_offered_not_added():
    src = {"s-table": _detail("author.one", ("USER_GROUP", DEV_SBU, "MODIFY"),
                              ("USER_GROUP", DEV_COMM, "READ_ONLY"),
                              ("USER", "gone.author", "MODIFY"))}
    rows = rs.plan([TABLE], src, {}, _on_test, importer="promo.account",
                   rename=rs.name_swap("dev", "test"))
    by = {r["principal"]: r for r in rows}
    assert by[DEV_SBU]["status"] == rs.RENAMED
    assert by[DEV_SBU]["target_principal"] == TEST_SBU
    assert by[DEV_COMM]["status"] == rs.MISSING and "target_principal" not in by[DEV_COMM]
    assert by["gone.author"]["status"] == rs.MISSING          # users are never renamed
    assert by["author.one"]["status"] == rs.ADD
    sent = {k[2] for k in rs.batches(rows)}
    assert sent == {"author.one"}, "an offered group is not sent until it is ticked"
    assert rs.rename_offers(rows) == [(DEV_SBU, TEST_SBU, 1)]


def test_without_a_rename_the_old_behaviour_holds():
    src = {"s-table": _detail("author.one", ("USER_GROUP", DEV_SBU, "MODIFY"))}
    rows = rs.plan([TABLE], src, {}, _on_test, importer="promo.account")
    assert next(r for r in rows if r["principal"] == DEV_SBU)["status"] == rs.MISSING


def test_a_renamed_group_that_already_has_access_is_already_there():
    src = {"s-table": _detail("author.one", ("USER_GROUP", DEV_SBU, "READ_ONLY"))}
    tgt = {"t-table": _detail("promo.account", ("USER_GROUP", TEST_SBU, "MODIFY"))}
    rows = rs.plan([TABLE], src, tgt, _on_test, importer="promo.account",
                   rename=rs.name_swap("dev", "test"))
    row = next(r for r in rows if r["principal"] == DEV_SBU)
    assert row["status"] == rs.ALREADY and row["target_principal"] == TEST_SBU
    assert rs.rename_offers(rows) == []


def test_a_ticked_offer_is_shared_with_the_target_group_and_read_back_by_that_name():
    class Resp:
        def __init__(self, code): self.status_code, self.text = code, ""

    class Client:
        host = "https://t"
        def __init__(self): self.granted, self.calls = {}, []
        def _post(self, path, payload):
            return {"metadata_permission_details": [
                {"metadata_id": m["identifier"], "principal_permission_info": [
                    {"principal_type": "USER_GROUP", "principal_permissions": [
                        {"principal_name": n, "permission": lv}
                        for (i, n), lv in self.granted.items() if i == m["identifier"]]}]}
                for m in payload["metadata"]]}

    cl = Client()

    def _share(url, json, timeout):
        cl.calls.append(json)
        for i in json["metadata_identifiers"]:
            cl.granted[(i, json["permissions"][0]["principal"]["identifier"])] = \
                json["permissions"][0]["share_mode"]
        return Resp(204)
    cl._session = type("S", (), {"post": staticmethod(_share)})()

    src = {"s-model": _detail("promo.account", ("USER_GROUP", DEV_SBU, "MODIFY")),
           "s-table": _detail("promo.account", ("USER_GROUP", DEV_SBU, "MODIFY"))}
    rows = rs.plan([MODEL, TABLE], src, {}, _on_test, importer="promo.account",
                   rename=rs.name_swap("dev", "test"))
    assert rs.rename_offers(rows) == [(DEV_SBU, TEST_SBU, 2)]
    rs.accept_renames(rows, [(DEV_SBU, TEST_SBU)])
    rs.apply(cl, rows)
    assert [c["permissions"][0]["principal"]["identifier"] for c in cl.calls] == [TEST_SBU]
    grp = [r for r in rows if r["ptype"] == "USER_GROUP"]
    assert len(grp) == 2 and {r["status"] for r in grp} == {"added"}
    assert all(r["principal"] == DEV_SBU and rs.target_name(r) == TEST_SBU for r in grp)
    assert {r["status"] for r in rows if r["ptype"] == "USER"} == {rs.OWNER}


def test_an_unticked_offer_is_never_sent():
    src = {"s-table": _detail("promo.account", ("USER_GROUP", DEV_SBU, "MODIFY"))}
    rows = rs.plan([TABLE], src, {}, _on_test, importer="promo.account",
                   rename=rs.name_swap("dev", "test"))
    rs.accept_renames(rows, [])
    assert rs.batches(rows) == {}
