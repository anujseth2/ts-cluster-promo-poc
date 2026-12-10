"""The sharing section on Import Results: what a failed share looks like, and the table layout.

Before: a dropped connection while sharing showed a raw traceback, the counts line would have
carried each failure's full text, and Status sat to the right of two wide name columns, off the
edge of the window.
"""
import json

import pytest
import streamlit as st

from validation_page import Page, dry_run_state

LONG_TEST = "GRP-AB-CD-ANALYTICS-PLATFORM-CLOUD-TEST-COMMERCIAL-UNIT-ANALYST"   # 63 characters
LONG_DEV = LONG_TEST.replace("-TEST-", "-DEV-")


def _row(obj, principal, status, ptype="USER_GROUP", renamed_to=None):
    r = {"object": obj, "kind": "Table", "meta_type": "LOGICAL_TABLE", "target_id": "t-" + obj,
         "principal": principal, "ptype": ptype, "level": "MODIFY",
         "why": "shared on the source", "status": status}
    if renamed_to:
        r["target_principal"] = renamed_to
    return r


ROWS = [
    _row("fact_sales", "someone", "added", ptype="USER"),
    _row("fact_sales", "Ops", "failed: no answer from the target after 3 tries (ConnectionError)"),
    _row("dim_cust", "Ops", "failed: no answer from the target after 3 tries (ConnectionError)"),
    _row("dim_cust", "Retail", "not confirmed: couldn't read the target back (Timeout)"),
    _row("dim_cust", LONG_DEV, "already there", renamed_to=LONG_TEST),
]


def _results_page(tmp_path, monkeypatch):
    s = dry_run_state()
    s.update({"step": 5, "max_step": 5, "validation_errors": [],
              "import_phase": "complete",
              "import_results": [{"name": n, "status": "OK", "type": "LOGICAL_TABLE",
                                  "error": "", "new_id": "t-" + n}
                                 for n in ("fact_sales", "dim_cust")],
              "recon_report": [{"object": n, "type": "Table", "verified": "present", "ok": True}
                               for n in ("fact_sales", "dim_cust")],
              "_rs_rows": [dict(r) for r in ROWS]})
    return Page(tmp_path, monkeypatch, state=s).run()


def _share_table(p):
    for df in p.at.dataframe:
        if "Share with" in df.value.columns:
            return df
    raise AssertionError("no share table on the page")


def test_failed_shares_are_told_once_with_their_reason_and_no_traceback(tmp_path, monkeypatch):
    p = _results_page(tmp_path, monkeypatch)
    counts = " ".join(m.value for m in p.at.markdown)
    assert "**2** failed" in counts and "**1** not confirmed" in counts
    assert "ConnectionError)" not in counts, "reasons stay out of the counts line"
    err = " ".join(e.value for e in p.at.error)
    assert "**2 share(s) did not go through:** no answer from the target after 3 tries " \
           "(ConnectionError)." in err
    assert "**1 share(s) were sent but not confirmed:** couldn't read the target back " \
           "(Timeout)." in err
    assert err.count("no answer from the target") == 1, "each reason once, not once per row"
    assert "Check again" in err


def test_status_sits_before_the_names_and_name_columns_fit_the_longest(tmp_path, monkeypatch):
    p = _results_page(tmp_path, monkeypatch)
    cols = list(_share_table(p).value.columns)
    src_col = next(c for c in cols if c.startswith("Name on "))   # "Name on <source cluster>"
    assert cols.index("Status") < cols.index("Share with") < cols.index(src_col)
    assert cols.index("Access") < cols.index("Share with")
    config = json.loads(_share_table(p).proto.columns)
    if tuple(int(x) for x in st.__version__.split(".")[:2]) >= (1, 47):
        assert config["Share with"]["width"] == round(len(LONG_TEST) * 7.6) + 24
        assert config[src_col]["width"] == round(len(LONG_DEV) * 7.6) + 24
    else:
        pytest.skip("pixel widths need Streamlit 1.47")
