"""Sharing on the target when the connection drops.

Run on a real cluster: the operator read the import results for a few minutes, then pressed
"Add 10 share(s)". The first share call got no answer at all (the connection that sat idle was
closed: RemoteDisconnected) and the page showed a raw traceback. Nothing had landed; Check again
and a second press shared all 10. The token was fine throughout.
"""
import pytest
import requests

from services import reshare as rs
from test_reshare import MODEL, TABLE, _detail


class _Resp:
    def __init__(self, code):
        self.status_code, self.text = code, ""


class _Client:
    """A target whose share endpoint drops the connection for the first `drops` calls."""
    host = "https://t"

    def __init__(self, drops=0, read_fails=False):
        self.granted, self.sent, self.drops, self.read_fails = {}, [], drops, read_fails
        client = self

        def _share(url, json, timeout):
            client.sent.append(json)
            if client.drops:
                client.drops -= 1
                raise requests.exceptions.ConnectionError(
                    "('Connection aborted.', RemoteDisconnected('Remote end closed connection "
                    "without response'))")
            for i in json["metadata_identifiers"]:
                client.granted[(i, json["permissions"][0]["principal"]["identifier"])] = \
                    json["permissions"][0]["share_mode"]
            return _Resp(204)
        self._session = type("S", (), {"post": staticmethod(_share)})()

    def _post(self, path, payload):
        if self.read_fails:
            raise requests.exceptions.ConnectionError("read-back dropped too")
        return {"metadata_permission_details": [
            {"metadata_id": m["identifier"], "principal_permission_info": [
                {"principal_type": "USER_GROUP", "principal_permissions": [
                    {"principal_name": n, "permission": lv}
                    for (i, n), lv in self.granted.items() if i == m["identifier"]]}]}
            for m in payload["metadata"]]}


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    monkeypatch.setattr(rs.time, "sleep", lambda _s: None)


def _rows():
    """Only the rows to add (the author is the importer, so its own row is left out)."""
    src = {"s-model": _detail("svc", ("USER_GROUP", "Retail", "READ_ONLY")),
           "s-table": _detail("svc", ("USER_GROUP", "Retail", "READ_ONLY"),
                              ("USER_GROUP", "Ops", "MODIFY"))}
    rows = rs.plan([MODEL, TABLE], src, {}, lambda t, n: True, importer="svc")
    return [r for r in rows if r["status"] == rs.ADD]


def test_a_dropped_connection_is_tried_again_and_the_share_lands():
    cl, rows = _Client(drops=1), _rows()
    rs.apply(cl, rows)                                       # must not raise
    assert {r["status"] for r in rows} == {"added"}
    assert len(cl.sent) == len(rs.batches(_rows())) + 1, "only the dropped call is sent again"


def test_a_connection_that_keeps_dropping_marks_the_rows_failed_and_carries_on():
    cl, rows = _Client(drops=3), _rows()                     # the first batch loses all 3 tries
    rs.apply(cl, rows)
    failed = [r for r in rows if r["status"].startswith("failed: ")]
    added = [r for r in rows if r["status"] == "added"]
    assert failed and added, "the other batches are still sent"
    assert all("no answer from the target after 3 tries (ConnectionError)" in r["status"]
               for r in failed)


def test_a_share_whose_answer_was_lost_but_landed_reads_back_as_added():
    cl, rows = _Client(), _rows()
    real = cl._session.post

    def _lands_then_drops(url, json, timeout):
        real(url, json, timeout)                             # the target applies it...
        raise requests.exceptions.ConnectionError("...and the answer never comes back")
    cl._session = type("S", (), {"post": staticmethod(_lands_then_drops)})()
    rs.apply(cl, rows)
    assert {r["status"] for r in rows} == {"added"}, "the read-back decides, not the lost answer"


def test_when_the_read_back_fails_the_sent_shares_are_not_confirmed_not_failed():
    cl, rows = _Client(read_fails=True), _rows()
    rs.apply(cl, rows)
    assert {r["status"] for r in rows} == {
        "not confirmed: couldn't read the target back (ConnectionError)"}


def test_the_counts_line_groups_reasons_and_problems_lists_each_reason_once():
    rows = [{"status": "added"}, {"status": "failed: HTTP 400: bad"},
            {"status": "failed: HTTP 400: bad"}, {"status": "failed: no answer"},
            {"status": "not confirmed: couldn't read the target back (Timeout)"},
            {"status": rs.MISSING}]
    assert rs.summary(rows) == {"added": 1, "failed": 3, "not confirmed": 1, rs.MISSING: 1}
    assert rs.problems(rows) == {
        "failed": ["HTTP 400: bad", "no answer"],
        "not confirmed": ["couldn't read the target back (Timeout)"]}
    assert rs.problems([{"status": "added"}, {"status": rs.ALREADY}]) == {}


@pytest.mark.parametrize("version,expect", [
    ("1.35.0", "large"), ("1.46.1", "large"), ("nightly", "large"),
    ("1.47.0", 442), ("1.50.0", 442)])
def test_a_name_column_is_as_wide_as_its_longest_name_where_streamlit_allows(version, expect):
    names = ["x" * 55, "short", None]                        # 55 = a long per-cluster group name
    assert rs.name_width(names, version) == expect


def test_name_width_stays_between_medium_and_a_cap():
    assert rs.name_width(["ab12345"], "1.50.0") == 200
    assert rs.name_width([], "1.50.0") == 200
    assert rs.name_width(["x" * 200], "1.50.0") == 640
