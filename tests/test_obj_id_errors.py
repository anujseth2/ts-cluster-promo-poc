"""L1: update-obj-id failures must name the object, not blame privileges.

ps-internal 2026-09-22: asking for an obj_id another object already holds returns HTTP 500 with
code 14009 / DUPLICATE_CUSTOM_OBJECT_ID. The app reported every failure as "account needs
DATAMANAGEMENT or ADMINISTRATION", which sent the operator to check rights that were fine.
"""
from services.ts_client import TSClient

_REAL_DUP = {"error": {"message": {"debug": {
    "code": 14009, "incident_id_guid": "e67e6cce-278d-4bbe-80c8-ac0aa85997aa",
    "debug": "[\"Error Code: FAILED_TO_COMMIT Incident Id: e67e6cce\\nError Message: "
             "com.thoughtspot.atlas.AtlasException:  code\\u003dDUPLICATE_CUSTOM_OBJECT_ID, "
             "id\\u003d5e1e64d9-e87c-443b-a5f2-fa526f1de7a3 customObjectId\\u003dzz_probe_other\"]"}}}}


class _Resp:
    def __init__(self, status, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def test_duplicate_obj_id_is_named_and_not_called_a_privilege_problem():
    msg = TSClient._obj_id_error(_Resp(500, _REAL_DUP))
    assert "`zz_probe_other`" in msg, "name the obj_id that is taken"
    assert "already held by a different object" in msg
    assert "DATAMANAGEMENT" not in msg, "a 500 collision is not a rights problem"


def test_a_real_privilege_failure_still_says_so():
    msg = TSClient._obj_id_error(_Resp(403, None, "forbidden"))
    assert "DATAMANAGEMENT" in msg and "ADMINISTRATION" in msg


def test_an_unrecognised_failure_shows_the_status_and_body():
    msg = TSClient._obj_id_error(_Resp(502, None, "upstream exploded"))
    assert "502" in msg and "upstream exploded" in msg


class _Client(TSClient):
    """Batch fails; individual calls succeed except the one holding a duplicate."""
    def __init__(self, bad_obj_id):
        self._bad = bad_obj_id
        self.singles = 0

    def _update_obj_id_once(self, mappings):
        if len(mappings) > 1:
            return _Resp(500, _REAL_DUP)
        self.singles += 1
        m = mappings[0]
        return _Resp(500, _REAL_DUP) if m["new_obj_id"] == self._bad else _Resp(204)


def test_a_failed_batch_is_retried_one_by_one_to_name_the_culprit():
    # The API takes the whole batch in one call, so one bad mapping fails all of them and says
    # nothing about which. Without the per-object retry a 20-object fix is an opaque 500.
    c = _Client("taken_id")
    maps = [{"identifier": "g1", "new_obj_id": "fine_a"},
            {"identifier": "g2", "new_obj_id": "taken_id"},
            {"identifier": "g3", "new_obj_id": "fine_b"}]
    try:
        c.update_obj_ids(maps)
        assert False, "must raise"
    except RuntimeError as e:
        msg = str(e)
    assert c.singles == 3, "every mapping is probed"
    assert "2 of 3" in msg and "1 failed" in msg
    assert "taken_id" in msg and "zz_probe_other" in msg
    assert "fine_a" not in msg, "do not blame the ones that worked"


def test_a_clean_batch_never_retries():
    class _Ok(TSClient):
        def __init__(self): self.calls = 0
        def _update_obj_id_once(self, mappings):
            self.calls += 1
            return _Resp(204)
    c = _Ok()
    assert c.update_obj_ids([{"identifier": "g", "new_obj_id": "x"}]) is True
    assert c.calls == 1
    assert c.update_obj_ids([]) is True and c.calls == 1


def test_find_objects_by_name_sends_the_original_spelling():
    # metadata/search's `identifier` is CASE-SENSITIVE. Lowercasing the query before sending it
    # returns zero rows, so the blocking object looks "not visible" when it is right there — which
    # would tell the operator to go chase an owner for something they could delete themselves.
    sent = []

    class _C(TSClient):
        def __init__(self): pass
        def _post(self, path, payload):
            ident = payload["metadata"][0]["identifier"]
            sent.append(ident)
            if ident != "DEP TEST Answer (uses O Clerk)":
                return []
            return [{"metadata_id": "g1", "metadata_name": "DEP TEST Answer (uses O Clerk)",
                     "metadata_type": "ANSWER",
                     "metadata_header": {"authorName": "anuj.seth"}}]

    got = _C().find_objects_by_name(["DEP TEST Answer (uses O Clerk)", "Ghost Object"])
    assert all(s == s.strip() and s != s.lower() or s == "Ghost Object" for s in sent), sent
    assert "DEP TEST Answer (uses O Clerk)" in sent, "query must use the original spelling"
    hit = got["dep test answer (uses o clerk)"]
    assert hit == {"id": "g1", "type": "ANSWER",
                   "name": "DEP TEST Answer (uses O Clerk)", "author": "anuj.seth"}
    assert "ghost object" not in got, "a name that resolves to nothing is simply absent"


def test_duplicate_error_names_the_holder_when_it_can_be_found():
    # obj_ids are arbitrary strings, so "it is taken" leaves the operator with nothing to act on.
    # Naming the holder is what turns the error into a fix — especially when several objects share
    # a NAME and the wrong one got picked, which is exactly the ps-internal ORDERS case.
    class _C(TSClient):
        def __init__(self): pass
        def _update_obj_id_once(self, mappings): return _Resp(500, _REAL_DUP)
        def find_holder_of_obj_id(self, obj_id, types=None):
            return {"id": "605b4cc0", "name": "ORDERS", "type": "LOGICAL_TABLE",
                    "obj_id": obj_id, "author": "misha.beek@thoughtspot.com"}
    try:
        _C().update_obj_ids([{"identifier": "g", "new_obj_id": "orders"}])
        assert False, "must raise"
    except RuntimeError as e:
        msg = str(e)
    assert "**ORDERS**" in msg and "605b4cc0" in msg
    assert "misha.beek@thoughtspot.com" in msg
    assert "sharing a NAME" in msg, "point at the usual cause"
    assert "per org" in msg and "per cluster" not in msg, \
        "VERIFIED per-org on ps-internal 2026-09-22, not per-cluster"


def test_an_invisible_holder_is_said_to_be_invisible():
    class _C(TSClient):
        def __init__(self): pass
        def _update_obj_id_once(self, mappings): return _Resp(500, _REAL_DUP)
        def find_holder_of_obj_id(self, obj_id, types=None): return None
    try:
        _C().update_obj_ids([{"identifier": "g", "new_obj_id": "orders"}])
        assert False
    except RuntimeError as e:
        msg = str(e)
    assert "cannot see" in msg and "owner or an admin" in msg


# Customer cluster 2026-12-11: a suggested obj_id equal to the table's own name is refused when a second
# table has the same name (HTTP 400, code 13146).
_NAME_CLASH = {"error": {"message": {"debug": {
    "code": 13146, "incident_id_guid": "00000000-0000-0000-0000-000000000001",
    "trace_id_guid": "tracing-disabled",
    "debug": "[\"Cannot set obj_id to the name of an existing object in this org\"]"}}}}


class _Clash(TSClient):
    """Refuses any obj_id in `shared` (names another object also has); everything else sets."""
    def __init__(self, shared):
        self.shared, self.sent = set(shared), []

    def _update_obj_id_once(self, mappings):
        self.sent.append([m["new_obj_id"] for m in mappings])
        if any(m["new_obj_id"] in self.shared for m in mappings):
            return _Resp(400, _NAME_CLASH)
        return _Resp(204)


def test_a_shared_name_falls_back_to_name_plus_short_id():
    c = _Clash({"dim_parent"})
    maps = [{"identifier": "g1", "new_obj_id": "fact_sales", "fallback_obj_id": "fact_sales-g1"},
            {"identifier": "ab12cd34-0000", "new_obj_id": "dim_parent",
             "fallback_obj_id": "dim_parent-ab12cd34"}]
    assert c.update_obj_ids(maps) is True
    assert c.obj_id_fallbacks == [("dim_parent", "dim_parent-ab12cd34")]
    assert ["dim_parent-ab12cd34"] in c.sent
    assert ["fact_sales-g1"] not in c.sent, "a name that sets fine keeps its name"


def test_a_single_shared_name_falls_back_too():
    c = _Clash({"dim_parent"})
    assert c.update_obj_ids([{"identifier": "g", "new_obj_id": "dim_parent",
                              "fallback_obj_id": "dim_parent-g"}]) is True
    assert c.obj_id_fallbacks == [("dim_parent", "dim_parent-g")]


def test_no_fallback_for_an_obj_id_the_user_typed():
    # Only our own suggestion carries a fallback. A value the user typed is never swapped.
    c = _Clash({"my_choice"})
    try:
        c.update_obj_ids([{"identifier": "g", "new_obj_id": "my_choice"}])
        assert False, "must raise"
    except RuntimeError as e:
        assert "13146" in str(e) or "name of an existing object" in str(e)
    assert c.sent == [["my_choice"]]


def test_a_taken_obj_id_is_not_mistaken_for_a_shared_name():
    # 14009 (obj_id held by another object) is a different failure: no silent fallback.
    class _C(_Client):
        def find_holder_of_obj_id(self, obj_id, types=None): return None
    c = _C("taken_id")
    try:
        c.update_obj_ids([{"identifier": "g1", "new_obj_id": "taken_id", "fallback_obj_id": "x-g1"}])
        assert False, "must raise"
    except RuntimeError as e:
        assert "taken_id" in str(e)
    assert c.obj_id_fallbacks == []


def _held_by(holder_name):
    class _C(_Client):
        def find_holder_of_obj_id(self, obj_id, types=None):
            return {"id": "h1", "name": holder_name, "type": "LOGICAL_TABLE", "obj_id": obj_id}
    return _C("dimvendor_deprecated")


def test_a_taken_obj_id_held_by_a_same_named_table_falls_back():
    # Two tables named "dimvendor - deprecated": one already holds the slug, so the other gets
    # name + short ID, the same as when the name itself is refused.
    c = _held_by("dimvendor - deprecated")
    assert c.update_obj_ids([{"identifier": "7a5b8297-x", "new_obj_id": "dimvendor_deprecated",
                              "fallback_obj_id": "dimvendor_deprecated-7a5b8297",
                              "name": "dimvendor - deprecated"}]) is True
    assert c.obj_id_fallbacks == [("dimvendor_deprecated", "dimvendor_deprecated-7a5b8297")]


def test_a_taken_obj_id_held_by_a_differently_named_object_is_not_swapped():
    c = _held_by("Some other table")
    try:
        c.update_obj_ids([{"identifier": "g1", "new_obj_id": "dimvendor_deprecated",
                           "fallback_obj_id": "dimvendor_deprecated-g1",
                           "name": "dimvendor - deprecated"}])
        assert False, "must raise"
    except RuntimeError as e:
        assert "Some other table" in str(e)
    assert c.obj_id_fallbacks == []
