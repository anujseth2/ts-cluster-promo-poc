"""Page-test harness for TML Validation (combined apply, design D10).

Runs the real app.py with Streamlit's AppTest, sealed off from every cluster and local file:

  * the script is a COPY in a temporary folder, so everything it writes next to itself
    (config/teams.local.json, config/choices.local.json, logs/*.jsonl, logs/snapshots/) lands
    there and a test can never touch a developer's remembered choices or logs;
  * TSClient and GitClient are fakes that record every call and answer from the scenario below;
  * every TS_* / GITHUB_* / DATABRICKS* variable is replaced, so no real token is in reach;
  * sockets are blocked, so a missed patch fails the test instead of reaching a cluster.

The scenario is the customer's shape on a small scale. The promotion dropped `fact_sales::region`, which
the target warehouse lacks, and the target refuses to lose it (14544) because two of its objects
use it: "Their Answer", and "Other Model", which joins `dim_reg` on region and has a board
hanging off it. The dry run also found `fact_sales::week` missing from the target warehouse.
"""
import json
import os
import shutil
import socket
from pathlib import Path

import streamlit as st
from streamlit.testing.v1 import AppTest

from services.import_diagnostics import classify_import_errors

REPO = Path(__file__).resolve().parent.parent

ERR_14544 = ("Deleted columns have dependents.<br/>- <b>region</b></br><ul>"
             "<li>Their Answer </li><li>Other Model</li></ul><br/><b>SOLUTION:</b><br/>Either "
             "replace the deleted columns, or remove the dependencies.<br/>")
ERR_WEEK = ("External column with name: workspace.target.fact_sales.week does not exist in "
            "connection Target Conn.")


def _table(name, *cols):
    return json.dumps({"obj_id": name, "table": {"name": name, "columns": [
        {"name": c, "db_column_name": c,
         "db_column_properties": {"data_type": "VARCHAR"}} for c in cols]}})


def _bundle(with_region):
    fact = ["k", "week", "amount"] + (["region"] if with_region else [])
    cols = [{"name": "Amount", "column_id": "fact_sales::amount"},
            {"name": "Week", "column_id": "fact_sales::week"},
            {"name": "Customer", "column_id": "dim_cust::name"}]
    if with_region:
        cols.append({"name": "Region", "column_id": "fact_sales::region"})
    model = json.dumps({"obj_id": "sales_model", "model": {"name": "Sales", "model_tables": [
        {"name": "fact_sales", "joins": [{"with": "dim_cust", "on": "[fact_sales::k] = [dim_cust::k]",
                                          "type": "INNER", "cardinality": "MANY_TO_ONE"}]},
        {"name": "dim_cust"}], "columns": cols}})
    return [{"edoc": _table("fact_sales", *fact), "info": {"name": "fact_sales", "id": "t1"}},
            {"edoc": _table("dim_cust", "k", "name"), "info": {"name": "dim_cust", "id": "t2"}},
            {"edoc": model, "info": {"name": "Sales", "id": "m_sales"}}]


# What the target holds.
OTHER_MODEL = json.dumps({"model": {"name": "Other Model", "model_tables": [
    {"name": "fact_sales", "joins": [
        {"with": "dim_cust", "on": "[fact_sales::k] = [dim_cust::k]"},
        {"with": "dim_reg", "on": "[fact_sales::region] = [dim_reg::region]"}]},
    {"name": "dim_cust"}, {"name": "dim_reg"}],
    "columns": [{"name": "Amount", "column_id": "fact_sales::amount"},
                {"name": "Region", "column_id": "fact_sales::region"},
                {"name": "Region Label", "column_id": "dim_reg::label"}]}})
THEIR_BOARD = json.dumps({"liveboard": {"name": "Their Board", "visualizations": [
    {"id": "Viz_1", "answer": {"name": "By region", "answer_columns": [{"name": "Region"}]}},
    {"id": "Viz_2", "answer": {"name": "Total", "answer_columns": [{"name": "Amount"}]}}],
    "layout": {"tiles": [{"visualization_id": "Viz_1"}, {"visualization_id": "Viz_2"}]}}})
THEIR_ANSWER = json.dumps({"answer": {"name": "Their Answer",
                                      "answer_columns": [{"name": "region"}]}})

TARGET_OBJECTS = {
    "a1": {"name": "Their Answer", "type": "ANSWER", "tml": THEIR_ANSWER},
    "om": {"name": "Other Model", "type": "LOGICAL_TABLE", "tml": OTHER_MODEL},
    "lb": {"name": "Their Board", "type": "LIVEBOARD", "tml": THEIR_BOARD},
}
TARGET_DEPS = {"om": [{"id": "lb", "name": "Their Board", "type": "PINBOARD_ANSWER_BOOK"}]}


def ok_all(strings, policy):
    return [{"name": f"file{i}", "status": "OK", "error": ""} for i, _ in enumerate(strings)]


class _Recorder:
    """Answers any method nobody needed to fake with an empty list, and records it."""
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def _call(*a, **k):
            self.calls.append((name,) + tuple(a))
            return []
        return _call


class FakeTarget(_Recorder):
    def __init__(self):
        self.calls = []
        self.objects = {k: dict(v) for k, v in TARGET_OBJECTS.items()}
        self.deps = {k: list(v) for k, v in TARGET_DEPS.items()}
        self.validate = ok_all       # (tml strings, policy) -> results, for every import_tml
        self.fail_write = set()      # ids whose write fails

    def find_objects_by_name(self, names, types=None):
        self.calls.append(("find_objects_by_name", tuple(names)))
        out = {}
        for n in names:
            for oid, o in self.objects.items():
                if o["name"].lower() == n.strip().lower():
                    out[n.lower()] = {"id": oid, "type": o["type"], "name": o["name"],
                                      "author": "someone.else"}
        return out

    def export_tml(self, ids):
        self.calls.append(("export_tml", tuple(ids)))
        return [{"edoc": self.objects[i]["tml"]} for i in ids if i in self.objects]

    def list_dependents(self, ids, obj_type="LOGICAL_TABLE", record_size=500):
        self.calls.append(("list_dependents", tuple(ids)))
        return {i: list(self.deps.get(i, [])) for i in ids}

    def import_tml(self, strings, policy="PARTIAL"):
        self.calls.append(("import_tml", policy, len(strings)))
        return self.validate(list(strings), policy)

    def delete_metadata_verified(self, mtype, oid):
        self.calls.append(("delete", oid))
        if oid in self.fail_write:
            return False, 500, "the target refused the delete"
        self.objects.pop(oid, None)
        return True, 204, "deleted"

    def apply_tml_verified(self, oid, edoc, **_k):
        self.calls.append(("apply", oid))
        if oid in self.fail_write:
            return False, "the target rejected it"
        self.objects[oid]["tml"] = edoc
        return True, "applied and verified on the target"

    def list_connection_names(self):
        return []

    def writes(self):
        return [c for c in self.calls if c[0] in ("delete", "apply")]

    def validations(self, policy="VALIDATE_ONLY"):
        return [c for c in self.calls if c[0] == "import_tml" and c[1] == policy]


class FakeSource(_Recorder):
    def __init__(self):
        self.calls = []


class FakeGit(_Recorder):
    def __init__(self, *_a, **_k):
        self.calls = []


def dry_run_state():
    """Step 3 right after "Validate against target" found the 14544 and the missing column."""
    err_rows = [{"name": "fact_sales", "type": "LOGICAL_TABLE", "status": "ERROR",
                 "error": ERR_14544},
                {"name": "fact_sales", "type": "LOGICAL_TABLE", "status": "ERROR",
                 "error": ERR_WEEK}]
    return {
        "step": 3, "max_step": 3, "selected_ids": ["m_sales"],
        "transformed_items": _bundle(with_region=False),
        "_source_raw_items": _bundle(with_region=True),
        "_export_fb_state": (False, frozenset()),
        "dropped_col_names": {"fact_sales::region"}, "skip_columns": {"fact_sales::region"},
        "dropped_cascade_names": {"fact_sales::region", "Region"},
        "validation_errors": err_rows, "validation_ok": [],
        "discovered_findings": classify_import_errors(err_rows),
        "discovered_meta": {"clean": False, "passes": 1, "reason": "stuck"},
        "accepted_warnings": [],
    }


class Page:
    """One sealed run of the app. `page.at` is the AppTest, `page.target` the fake target."""

    def __init__(self, tmp_path, monkeypatch, state=None):
        self.dir = Path(tmp_path) / "app"
        self.dir.mkdir(parents=True)
        shutil.copy(REPO / "app.py", self.dir / "app.py")
        shutil.copy(REPO / "ui_feedback.py", self.dir / "ui_feedback.py")
        (self.dir / "config").mkdir()
        shutil.copy(REPO / "config" / "teams.json", self.dir / "config" / "teams.json")
        self.socket_attempts = []

        for k in list(os.environ):
            if k.startswith(("TS_", "GITHUB_", "DATABRICKS")):
                monkeypatch.delenv(k, raising=False)
        for k, v in {"TS_SOURCE_HOST": "https://source.invalid", "TS_SOURCE_TOKEN": "dummy",
                     "TS_TARGET_HOST": "https://target.invalid", "TS_TARGET_TOKEN": "dummy",
                     "GITHUB_TOKEN": "dummy", "GITHUB_REPO": "owner/repo"}.items():
            monkeypatch.setenv(k, v)

        def _no_socket(*a, **k):
            self.socket_attempts.append(a)
            raise RuntimeError("page tests never open a socket")

        # On Windows, asyncio builds its event loop's wake-up pipe from a socket pair, which
        # Python makes by connecting to itself on the loopback address. That never leaves the
        # machine, so it is let through; any other address still fails the test.
        _real_connect = socket.socket.connect

        def _loopback_only(sock, address, *a, **k):
            host = address[0] if isinstance(address, tuple) and address else address
            if host in ("127.0.0.1", "::1"):
                return _real_connect(sock, address, *a, **k)
            return _no_socket(address)
        monkeypatch.setattr(socket.socket, "connect", _loopback_only)
        monkeypatch.setattr(socket, "create_connection", _no_socket)

        self.target, self.source = FakeTarget(), FakeSource()
        page = self

        class _TS:
            def __new__(cls, host, *a, **k):
                return page.target if "target" in str(host) else page.source

        import services.git_client as gcm
        import services.ts_client as tsm
        monkeypatch.setattr(tsm, "TSClient", _TS)
        monkeypatch.setattr(gcm, "GitClient", FakeGit)
        st.cache_resource.clear()

        self.at = AppTest.from_file(str(self.dir / "app.py"), default_timeout=60)
        for k, v in (dry_run_state() if state is None else state).items():
            self.at.session_state[k] = v

    def run(self):
        self.at.run()
        assert not self.at.exception, [str(e.value)[:2000] for e in self.at.exception]
        return self

    def refresh(self):
        """Run again as a reload of the same session would, and keep only what that run draws.

        After a click whose handler calls st.rerun(), AppTest's element tree still holds elements
        from the run before the rerun that the rerun did not redraw (a browser drops them), and
        running again from that tree sends their stale widget values. This sends none, so the
        tree is exactly what the page now shows."""
        from streamlit.proto.WidgetStates_pb2 import WidgetStates
        self.at._run(WidgetStates())
        assert not self.at.exception, [str(e.value)[:2000] for e in self.at.exception]
        return self

    # ── reading the page ──────────────────────────────────────────────────────────────────────
    def state(self, key, default=None):
        try:
            return self.at.session_state[key]
        except KeyError:
            return default

    def button(self, key=None, label_starts=None):
        for b in self.at.button:
            if (key and b.key == key) or (label_starts and (b.label or "").startswith(label_starts)):
                return b
        return None

    def checkbox(self, key):
        for c in self.at.checkbox:
            if c.key == key:
                return c
        return None

    def text_input_starting(self, prefix):
        return [t for t in self.at.text_input if (t.key or "").startswith(prefix)]

    def texts(self):
        out = []
        for kind in ("markdown", "caption", "warning", "error", "success", "info"):
            out += [str(getattr(e, "value", "")) for e in getattr(self.at, kind)]
        return "\n".join(out)

    def log(self, name):
        p = self.dir / "logs" / name
        return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() \
            else []
