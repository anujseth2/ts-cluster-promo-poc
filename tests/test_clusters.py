"""L1: services/clusters — named clusters and the directions content may move between them."""
from services import clusters as cl

GSK = {"TS_CLUSTERS": "dev, test, prod", "TS_FORBIDDEN_DIRECTIONS": "test:prod"}


def test_without_clusters_the_original_two_blocks_are_the_one_direction():
    c = cl.clusters_from_env({})
    assert cl.is_legacy(c) and cl.allowed_directions(c) == [("source", "target")]


def test_test_and_prod_never_touch_each_other():
    c = cl.clusters_from_env(GSK)
    assert c == {"dev": "DEV", "test": "TEST", "prod": "PROD"}
    dirs = cl.allowed_directions(c, cl.forbidden_pairs(GSK))
    assert ("test", "prod") not in dirs and ("prod", "test") not in dirs
    assert set(dirs) == {("dev", "test"), ("dev", "prod"), ("test", "dev"), ("prod", "dev")}


def test_each_direction_keeps_its_own_mappings_and_starts_without_any():
    team = {"tags": ["x"], "connection_map": {"A": "Test A"}}   # an older single-direction setup
    d = ("dev", "prod")
    fresh = cl.for_direction(team, d, legacy=False)
    assert "connection_map" not in fresh, "dev->test choices must not pre-select on prod"
    assert fresh["tags"] == ["x"], "scope stays shared by the team"
    saved = cl.save_for_direction(team, d, False, {"connection_map": {"A": "Prod A"}})
    assert saved["connection_map"] == {"A": "Test A"}, "the team's own setting is left alone"
    assert cl.for_direction(saved, d, False)["connection_map"] == {"A": "Prod A"}
    assert "connection_map" not in cl.for_direction(saved, ("dev", "test"), False)


def test_a_single_direction_setup_saves_where_it_always_has():
    saved = cl.save_for_direction({"connection_map": {}}, ("source", "target"), True,
                                  {"connection_map": {"A": "B"}})
    assert saved == {"connection_map": {"A": "B"}}


def test_remembered_choices_are_kept_per_direction():
    assert cl.choices_key("Respiratory", ("dev", "prod"), False) == "Respiratory [dev->prod]"
    assert cl.choices_key("Respiratory", ("source", "target"), True) == "Respiratory"
