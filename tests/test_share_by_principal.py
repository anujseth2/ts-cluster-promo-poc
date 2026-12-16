"""Sharing on Import Results tells each group and user once, for the whole promoted package.

Before: the line above the share table counted object-by-object rows ("67 not on the target ·
101 already there"), which read as 67 of something and named nobody, the button said "Add 67
share(s)", and after sharing nothing said who now had access. The package is shared as a whole,
so the summary, the button and the message after sharing are all about groups and users.
"""
import services.reshare as rs
from validation_page import Page, dry_run_state

OBJECTS = ("fact_sales", "dim_cust", "dim_date", "dim_region")


def _row(obj, principal, status, ptype="USER_GROUP", level="MODIFY", renamed_to=None):
    r = {"object": obj, "kind": "Table", "meta_type": "LOGICAL_TABLE", "target_id": "t-" + obj,
         "principal": principal, "ptype": ptype, "level": level,
         "why": "shared on the source", "status": status}
    if renamed_to:
        r["target_principal"] = renamed_to
    return r


# Every object shared the same way, as a promoted package usually is: 16 rows, 5 groups or users.
PACKAGE = [r for o in OBJECTS for r in (
    _row(o, "TEAM-DEV-ANALYST", rs.ALREADY, renamed_to="TEAM-TEST-ANALYST"),
    _row(o, "OTHER-DEV-ANALYST", rs.MISSING),
    _row(o, "u1001", rs.MISSING, ptype="USER"),
    _row(o, "u3003", rs.ALREADY, ptype="USER"),
)] + [_row(o, "u2002", rs.ALREADY, ptype="USER") for o in OBJECTS]


# ── who(): one entry per group or user ─────────────────────────────────────────────────────────
def test_each_group_and_user_is_named_once_under_its_target_name():
    w = rs.who(PACKAGE)
    assert list(w) == ["missing", "has access"]
    assert [(e["name"], e["ptype"]) for e in w["has access"]] == [
        ("TEAM-TEST-ANALYST", "USER_GROUP"), ("u2002", "USER"), ("u3003", "USER")], \
        "groups first, then users, each by name; a renamed group under its target name"
    assert [e["name"] for e in w["missing"]] == ["OTHER-DEV-ANALYST", "u1001"]
    assert all(e["objects"] == 4 for e in w["has access"])


def test_one_object_still_to_share_puts_the_group_under_to_share():
    rows = [_row("a", "G", rs.ALREADY), _row("b", "G", rs.ALREADY),
            _row("c", "G", rs.ADD, level="READ_ONLY")]
    w = rs.who(rows)
    assert list(w) == ["to share"]
    assert w["to share"][0]["objects"] == 1 and w["to share"][0]["levels"] == ["view"]


def test_a_failure_outranks_everything_and_its_reason_is_not_part_of_the_standing():
    rows = [_row("a", "G", "added"), _row("b", "G", "failed: HTTP 500: boom"),
            _row("c", "G", rs.ADD)]
    assert list(rs.who(rows)) == ["failed"]


def test_rows_without_a_group_or_user_are_left_out():
    gap = {**_row("x", "", rs.NOT_LANDED), "ptype": ""}
    assert rs.who([gap, _row("a", "G", rs.ALREADY)]) == {
        "has access": [{"name": "G", "ptype": "USER_GROUP", "objects": 1, "levels": ["edit"]}]}


def test_levels_run_view_then_edit():
    rows = [_row("a", "G", "added", level="MODIFY"), _row("b", "G", "added", level="READ_ONLY")]
    assert rs.shared_now(rows)[0]["levels"] == ["view", "edit"]


def test_shared_now_is_only_what_a_share_just_reached():
    rows = [_row("a", "G", "added"), _row("a", "H", rs.ALREADY), _row("a", "u9", "added",
                                                                     ptype="USER")]
    assert [e["name"] for e in rs.shared_now(rows)] == ["G", "u9"]


def test_names_line_and_count_words():
    es = rs.who(PACKAGE)["has access"]
    assert rs.names_line(es) == "1 group: `TEAM-TEST-ANALYST` · 2 users: `u2002`, `u3003`"
    assert rs.names_line(es[:1], levels=True) == "1 group: `TEAM-TEST-ANALYST` (edit)"
    assert rs.count_words(es) == "1 group and 2 users"
    assert rs.count_words(es[1:]) == "2 users"
    assert rs.count_words(es[:1]) == "1 group"


# ── the page ─────────────────────────────────────────────────────────────────────────────────────
def _results_page(tmp_path, monkeypatch, rows, **extra):
    s = dry_run_state()
    s.update({"step": 5, "max_step": 5, "validation_errors": [],
              "import_phase": "complete",
              "import_results": [{"name": n, "status": "OK", "type": "LOGICAL_TABLE",
                                  "error": "", "new_id": "t-" + n} for n in OBJECTS],
              "recon_report": [{"object": n, "type": "Table", "verified": "present", "ok": True}
                               for n in OBJECTS],
              "_rs_rows": [dict(r) for r in rows], **extra})
    return Page(tmp_path, monkeypatch, state=s).run()


def _summary(p):
    return next(m.value for m in p.at.markdown if "**Already have access**" in m.value
                or "**Will be shared with**" in m.value)


def test_the_summary_names_groups_and_users_not_row_counts(tmp_path, monkeypatch):
    p = _results_page(tmp_path, monkeypatch, PACKAGE)
    s = _summary(p)
    assert "**Already have access** · 1 group: `TEAM-TEST-ANALYST` · 2 users: `u2002`, " \
           "`u3003`" in s
    assert "so not shared** · 1 group: `OTHER-DEV-ANALYST` · 1 user: `u1001`" in s
    for name in ("TEAM-TEST-ANALYST", "OTHER-DEV-ANALYST", "u1001", "u2002", "u3003"):
        assert s.count(f"`{name}`") == 1, f"{name} named once for the whole package"
    assert "**16**" not in s and "**8**" not in s and "already there" not in s
    assert p.button(key="rs_apply") is None, "nothing left to share, so no button"


def test_the_button_counts_groups_and_users_and_a_ticked_renamed_group(tmp_path, monkeypatch):
    rows = ([_row(o, "u1001", rs.ADD, ptype="USER") for o in OBJECTS]
            + [_row(o, "TEAM-DEV-ANALYST", rs.RENAMED, renamed_to="TEAM-TEST-ANALYST")
               for o in OBJECTS])
    p = _results_page(tmp_path, monkeypatch, rows)
    assert p.button(key="rs_apply").label == "Share the package with 1 user on target"
    p.checkbox("rs_ren::TEAM-DEV-ANALYST::TEAM-TEST-ANALYST").check()
    p.run()
    assert p.button(key="rs_apply").label == \
        "Share the package with 1 group and 1 user on target"


def test_after_sharing_a_message_names_who_got_access(tmp_path, monkeypatch):
    sent = []

    def _apply(client, rows, message=""):
        sent.extend(r for r in rows if r["status"] == rs.ADD)
        for r in rows:
            if r["status"] == rs.ADD:
                r["status"] = "added"
        return rows

    monkeypatch.setattr(rs, "apply", _apply)
    rows = ([_row(o, "TEAM-TEST-ANALYST", rs.ADD, level="READ_ONLY") for o in OBJECTS[:2]]
            + [_row(o, "TEAM-TEST-ANALYST", rs.ADD) for o in OBJECTS[2:]]
            + [_row(o, "u1001", rs.ADD, ptype="USER") for o in OBJECTS]
            + [_row(o, "u2002", rs.ALREADY, ptype="USER") for o in OBJECTS])
    p = _results_page(tmp_path, monkeypatch, rows)
    assert "**Will be shared with** · 1 group: `TEAM-TEST-ANALYST` (view, edit) · 1 user: " \
           "`u1001` (edit)" in _summary(p)
    p.button(key="rs_apply").click()
    p.run()
    p.refresh()
    assert len(sent) == 8
    ok = " ".join(e.value for e in p.at.success)
    assert "**Shared the package on target** with 1 group: `TEAM-TEST-ANALYST` (view, edit) · " \
           "1 user: `u1001` (edit). Each has the access it has on source, confirmed by reading " \
           "target back." in ok
    assert "u2002" not in ok, "only who this share reached, not who already had access"
    assert "**Already have access** · 1 group: `TEAM-TEST-ANALYST` · 2 users: `u1001`, " \
           "`u2002`" in _summary(p)
    assert p.button(key="rs_apply") is None


# ── nothing left to share ────────────────────────────────────────────────────────────────────────
# A re-promotion updates the objects in place and they keep their shares, so the button often has
# nothing to do. Before, the page then showed no button and no word, which read as "the sharing
# options are gone".
def _infos(p):
    return " ".join(e.value for e in p.at.info)


def test_says_nothing_is_left_to_share_when_everyone_on_the_target_has_access(tmp_path,
                                                                               monkeypatch):
    p = _results_page(tmp_path, monkeypatch, PACKAGE)
    assert "Nothing left to share: every group and user that exists on target already has " \
           "access." in _infos(p)
    assert p.button(key="rs_apply") is None


def test_says_so_when_nobody_exists_on_the_target(tmp_path, monkeypatch):
    rows = [_row(o, "OTHER-DEV-ANALYST", rs.MISSING) for o in OBJECTS]
    p = _results_page(tmp_path, monkeypatch, rows)
    assert "Nothing to share: none of these groups or users exist on target." in _infos(p)


def test_quiet_while_there_is_something_to_do_or_just_done(tmp_path, monkeypatch):
    to_share = PACKAGE + [_row("fact_sales", "NEW-TEST-GROUP", rs.ADD)]
    renamed = PACKAGE + [_row("fact_sales", "X-DEV-ANALYST", rs.RENAMED,
                              renamed_to="X-TEST-ANALYST")]
    failed = PACKAGE + [_row("fact_sales", "NEW-TEST-GROUP", "failed: HTTP 500: boom")]
    for rows in (to_share, renamed, failed):
        p = _results_page(tmp_path / str(len(rows)) / rows[-1]["status"][:6], monkeypatch, rows)
        assert "Nothing" not in _infos(p), rows[-1]["status"]
    added = [dict(r, status="added") for r in PACKAGE if r["status"] == rs.ALREADY]
    p = _results_page(tmp_path / "done", monkeypatch, PACKAGE, _rs_added=added)
    assert p.at.success and "Nothing" not in _infos(p), "the success message says it already"


# ── the tick box for a group found under its target-cluster name ─────────────────────────────────
# It ended in "· N object(s)" whatever the case, which read as object-by-object sharing. A group
# gets exactly the objects its source group has, so the line counts only when that is part of the
# package.
_REN = "rs_ren::TEAM-DEV-ANALYST::TEAM-TEST-ANALYST"


def _ren(obj, status=rs.RENAMED):
    return _row(obj, "TEAM-DEV-ANALYST", status, renamed_to="TEAM-TEST-ANALYST")


def test_a_group_on_the_whole_package_is_offered_without_a_count(tmp_path, monkeypatch):
    p = _results_page(tmp_path, monkeypatch, [_ren(o) for o in OBJECTS])
    assert p.checkbox(_REN).label == \
        "Share with `TEAM-TEST-ANALYST`  ·  shared on source with `TEAM-DEV-ANALYST`"


def test_still_no_count_when_the_target_group_already_has_some_of_it(tmp_path, monkeypatch):
    rows = [_ren(o, rs.ALREADY) for o in OBJECTS[:2]] + [_ren(o) for o in OBJECTS[2:]]
    p = _results_page(tmp_path, monkeypatch, rows)
    assert "object" not in p.checkbox(_REN).label


def test_a_group_on_part_of_the_package_says_which_part(tmp_path, monkeypatch):
    rows = [_ren(o) for o in OBJECTS[:2]] + [_row(o, "u2002", rs.ALREADY, ptype="USER")
                                              for o in OBJECTS]
    p = _results_page(tmp_path, monkeypatch, rows)
    assert p.checkbox(_REN).label == (
        "Share with `TEAM-TEST-ANALYST` on 2 of the 4 objects  ·  shared on source with "
        "`TEAM-DEV-ANALYST` on those 2 only")
