"""Which content a team covers.

A team is scoped by its tags, by an AD group, or by both. With an AD group the team's content is
what the group's members created (the customer, Nov 2026: "a team is an AD group, and its content is what
the group's members authored"). With both, content must match both: created by a member AND
carrying one of the tags.

In config/teams.local.json:

    "Analytics": {"ad_group": "TS-Analytics-Authors", "tags": []}

The group is looked up on the SOURCE cluster of the direction being promoted. Its direct members
count; members of a group nested inside it do not, and the operator is told when there are any.
"""


def scope_of(team_cfg) -> dict:
    cfg = team_cfg or {}
    tags = [str(t).strip() for t in (cfg.get("tags") or []) if str(t).strip()]
    return {"tags": tags, "ad_group": str(cfg.get("ad_group") or "").strip()}


def describe(scope) -> str:
    """One line for the sidebar and step 1: what this team's content is."""
    parts = []
    if scope["ad_group"]:
        parts.append(f"created by members of AD group `{scope['ad_group']}`")
    if scope["tags"]:
        parts.append("tagged " + ", ".join(f"`{t}`" for t in scope["tags"]))
    return " and ".join(parts)


def group_members(group_row) -> tuple:
    """(member usernames, names of nested groups) from a groups/search row."""
    row = group_row or {}
    users = [u.get("name") for u in (row.get("users") or []) if u.get("name")]
    subs = [g.get("name") or g.get("id") for g in (row.get("sub_groups") or [])]
    return sorted(set(users)), [s for s in subs if s]


class ScopeError(Exception):
    """The team's scope can't be resolved, so no content may be listed (never "everything")."""


def resolve_authors(scope, find_group, host="") -> tuple:
    """For a team with an AD group: (member usernames, nested group names).
    For a team without one: (None, []), meaning "don't filter by author".

    Raises ScopeError when the group doesn't exist on the source or has no members. Either way
    an empty author list must never reach the search, because an unfiltered search returns every
    object the account can see, which is the opposite of what the team asked for."""
    if not scope["ad_group"]:
        return None, []
    row = find_group(scope["ad_group"])
    where = f" on {host}" if host else ""
    if not row:
        raise ScopeError(f"AD group `{scope['ad_group']}` was not found{where}. Check the name "
                         "in Admin > Groups (it must match exactly), or that it has been synced "
                         "to this cluster.")
    users, subs = group_members(row)
    if not users:
        nested = (f" It has nested group(s) ({', '.join(subs)}), whose members are not counted."
                  if subs else "")
        raise ScopeError(f"AD group `{scope['ad_group']}` has no members{where}, so there is "
                         f"no content to list.{nested}")
    return users, subs
