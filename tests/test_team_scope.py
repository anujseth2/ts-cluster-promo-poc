"""L1: services/team_scope, a team scoped by an AD group, by tags, or by both."""
import pytest

from services import team_scope as ts


def test_a_team_with_only_tags_is_scoped_as_before():
    s = ts.scope_of({"tags": ["jk-test", " "]})
    assert s == {"tags": ["jk-test"], "ad_group": ""}
    assert ts.resolve_authors(s, lambda n: pytest.fail("no group lookup without a group")) == (None, [])
    assert ts.describe(s) == "tagged `jk-test`"


def test_an_ad_group_team_lists_what_its_members_created():
    s = ts.scope_of({"ad_group": " Respiratory Authors "})
    row = {"name": "Respiratory Authors", "users": [{"name": "b.user"}, {"name": "a.user"}],
           "sub_groups": [{"name": "Respiratory Contractors"}]}
    users, subs = ts.resolve_authors(s, {"Respiratory Authors": row}.get)
    assert users == ["a.user", "b.user"]
    assert subs == ["Respiratory Contractors"], "nested groups are reported, not silently dropped"
    assert ts.describe(s) == "created by members of AD group `Respiratory Authors`"


def test_group_and_tags_together_are_described_as_both():
    s = ts.scope_of({"ad_group": "G", "tags": ["t"]})
    assert ts.describe(s) == "created by members of AD group `G` and tagged `t`"


def test_a_missing_group_never_falls_back_to_everything():
    s = ts.scope_of({"ad_group": "Typo Group"})
    with pytest.raises(ts.ScopeError, match="not found on dev.example"):
        ts.resolve_authors(s, lambda n: None, host="dev.example")


def test_an_empty_group_never_falls_back_to_everything():
    s = ts.scope_of({"ad_group": "Empty"})
    with pytest.raises(ts.ScopeError, match="no members.*Inner"):
        ts.resolve_authors(s, lambda n: {"users": [], "sub_groups": [{"name": "Inner"}]})


def test_the_search_sends_the_authors_with_the_tags_and_an_empty_list_finds_nothing():
    from services.ts_client import TSClient
    cl = TSClient.__new__(TSClient)
    sent = []
    cl._post = lambda path, payload: sent.append(payload) or []
    assert cl.search_by_tags(["jk-test"], types=["ANSWER"], authors=["a.user"]) == []
    assert sent[0]["created_by_user_identifiers"] == ["a.user"]
    assert sent[0]["tag_identifiers"] == ["jk-test"]
    sent.clear()
    assert cl.search_by_tags([], types=["ANSWER"], authors=[]) == []
    assert sent == [], "an empty member list must not run the unfiltered search"
    cl.search_by_tags([], types=["ANSWER"])
    assert "created_by_user_identifiers" not in sent[0], "no group means no author filter"
