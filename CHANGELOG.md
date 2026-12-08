# Changelog

## v1.0.1 (unreleased)

### Fixed
- The TML saved before anything on the target is deleted is now always written as UTF-8. On
  Windows it was written in the system's default encoding: a character that encoding lacks
  (such as ✓ or 東) stopped the clean-up before anything was changed, and others (such as é)
  were saved in a form other than UTF-8.
- The team settings (`config/teams.local.json`, `config/choices.local.json`) and the logs are
  read and written as UTF-8 on every machine, so a hand-edited name with an accent reads the
  same on Windows as on a Mac.
- A test now fails if any file the app opens does not name its encoding.

Upgrade as for v1.0.0. The line under the title should then read `v1.0.1 · main · ...`.

## v1.0.0 (2026-12-08)

The first release. It promotes a team's ThoughtSpot content from one cluster to another
through Git, finds what would stop the import before anything is written, and offers a fix
for each problem it finds.

### Promotion
- A team's content is chosen by tags, by an AD group (content its members created), or both.
  The tool walks from the liveboards and answers down to their models and tables, so the
  whole stack ships together.
- The direction is picked from the configured clusters (for example dev, test and prod), and
  pairs that must never meet, such as test and prod, are blocked. Connection, database and
  schema mappings and remembered choices are kept per direction.
- Objects keep their names. `obj_id` is the identity across clusters, and only the data layer
  is remapped (connection, database, schema).
- After the import, each object is shared on the target the way it is shared on the source,
  and its author gets edit. Sharing only adds, and every share is read back before it is
  reported.

### Validation before import
- "Validate against target" runs the bundle against the target without writing anything and
  finds every column the target warehouse lacks in one round.
- Each problem is explained in plain language, with the objects it names, instead of the
  platform's raw message.
- When the target refuses to lose a column because its own objects use it, "What the target
  holds" lists those objects, the boards and answers that depend on them, and the joins that
  use the column, and plans what to remove or edit.

### Resolving what it finds
- Missing columns can be dropped from the bundle, with the visualizations, formulas and joins
  that use them. Dropping a join-key column shows the joins, tables and columns it takes with
  it and needs a separate acknowledgement.
- A table that a drop cuts off from its model is offered for removal, ticked only when it is
  really cut off. The fact table is never removed.
- One action applies everything ticked: the clean-up on the target first, then the bundle
  changes, then one validation. The confirmation (type DELETE) belongs to that exact plan
  and empties when the plan changes.
- Choices are remembered per team and direction, so the next promotion applies them again.

### Safety
- Before anything on the target is deleted or edited, by the clean-up or by Git Operations,
  each object's TML is saved under `logs/snapshots/<time>/`. If any object can't be saved,
  nothing is deleted.
- Deletes, edits and shares on the target are logged under `logs/`.
- The version line under the title shows the release, branch, commit and date, so a
  screenshot shows what a machine is running.

### Running it
- Tested on Windows and Linux with Python 3.9 and 3.12. The suite runs on every pull request
  and push to `main` (`.github/workflows/tests.yml`), and never reaches a cluster.
- No new packages or settings compared with the previous `main`.

### Upgrading a machine
Stop the app, then in the tool's folder:

```
git fetch origin --tags
git checkout main
git pull
```

Start the app again. The line under the title should read `v1.0.0 · main · ...`.

### Known limits
- A table cut off through only some of its aliases is not flagged.
- Deleting from Git Operations has no dry run of its own (the TML is still saved first).
- The saved TML is written in the system's default encoding, which on Windows is usually not
  UTF-8.
