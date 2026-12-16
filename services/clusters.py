"""Which clusters the tool knows, and which way content may move between them.

A customer may have three clusters and promote in more than one direction: dev to prod normally, dev to test to
try a release, test to dev, and prod to dev to recover a change made in prod. Test and prod must
never touch each other. So the clusters are named once in .env and the operator picks a direction:

    TS_CLUSTERS=dev,test,prod              each name reads TS_<NAME>_HOST, _TOKEN, _ORG, _DBX_*...
    TS_FORBIDDEN_DIRECTIONS=test:prod      a pair blocked both ways; several separated by commas

Without TS_CLUSTERS the two original blocks, TS_SOURCE_* and TS_TARGET_*, are the only direction,
so an existing .env works unchanged.
"""

LEGACY = {"source": "SOURCE", "target": "TARGET"}


def clusters_from_env(env) -> dict:
    """{name: env prefix}, in the order TS_CLUSTERS lists them."""
    names = [n.strip().lower() for n in (env.get("TS_CLUSTERS") or "").split(",") if n.strip()]
    if not names:
        return dict(LEGACY)
    return {n: n.upper().replace("-", "_") for n in dict.fromkeys(names)}


def is_legacy(clusters) -> bool:
    return dict(clusters) == LEGACY


def forbidden_pairs(env) -> set:
    """{frozenset({a, b})} for every pair TS_FORBIDDEN_DIRECTIONS blocks, in both directions."""
    out = set()
    for part in (env.get("TS_FORBIDDEN_DIRECTIONS") or "").split(","):
        a, sep, b = part.partition(":")
        if sep and a.strip() and b.strip():
            out.add(frozenset({a.strip().lower(), b.strip().lower()}))
    return out


def allowed_directions(clusters, forbidden=()) -> list:
    """Every (source, target) pair the operator may pick, in cluster order."""
    if is_legacy(clusters):
        return [("source", "target")]
    names = list(clusters)
    blocked = set(forbidden or ())
    return [(s, t) for s in names for t in names
            if s != t and frozenset({s, t}) not in blocked]


def direction_key(direction) -> str:
    """How a direction is stored in the team config and the remembered choices: "dev->prod"."""
    s, t = direction
    return f"{s}->{t}"


def direction_label(direction) -> str:
    s, t = direction
    return f"{s} → {t}"


# Settings that name connections, databases or schemas on a particular pair of clusters.
MAPPING_KEYS = ("connection_map", "location_map", "db_map", "schema_map",
                "source_connection", "target_connection",
                # A SQL View's own query for the target, by view name: it names the target's
                # catalogs, so it belongs to a direction like the other mappings.
                "sql_view_overrides")


def for_direction(team_cfg, direction, legacy) -> dict:
    """The team's settings for this direction. Connection and location mappings name things on two
    particular clusters, so each direction keeps its own under team_cfg["directions"], and a
    direction with none yet starts with none: the team's older single-direction mappings were made
    for another pair of clusters and would pre-select connections the target may not have.
    Everything else (tags, scope) stays shared by the team."""
    cfg = dict(team_cfg or {})
    if legacy:
        return cfg
    for k in MAPPING_KEYS:
        cfg.pop(k, None)
    cfg.update((cfg.get("directions") or {}).get(direction_key(direction)) or {})
    return cfg


def save_for_direction(team_cfg, direction, legacy, values) -> dict:
    """Write mapping settings for this direction back into a copy of the team config."""
    cfg = dict(team_cfg or {})
    if legacy:
        cfg.update(values)
        return cfg
    dirs = dict(cfg.get("directions") or {})
    entry = dict(dirs.get(direction_key(direction)) or {})
    entry.update(values)
    dirs[direction_key(direction)] = entry
    cfg["directions"] = dirs
    return cfg


def choices_key(team, direction, legacy) -> str:
    """The remembered-choices record for a team. Recasings, realignments and drops answer to the
    target's warehouse, so they are kept per direction (a single-direction setup keeps the team's
    original record)."""
    return team if legacy else f"{team} [{direction_key(direction)}]"
