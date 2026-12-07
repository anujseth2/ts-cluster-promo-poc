# Proposal

## Why

On TML Validation, after a dry run finds both target blockers (error 14544, "deleted columns have
dependents") and columns to drop, the operator has to apply each one on its own, and each one
validates again. The target clean-up ("What the target holds") has its own Apply, which writes to
the target and re-validates. "Apply all resolutions & re-validate" applies the column drops and
re-validates. A GSK run that needs both costs two or three validations against a cold Databricks
warehouse, and in between the page drops out of the single "Apply all" mode into per-section
buttons. This was held back on 2026-11-06 because it touches target deletes, the bundle, saved
choices and the validation state together, which is where that day's regressions came from.

## What Changes

- When a full dry run has produced findings, the operator ticks roots under **What the target
  holds** and ticks drops, realigns, recasings and table prunes in the other sections, then clicks
  **one** button. That button applies the target clean-up, then the bundle changes, then runs
  **one** validation of the resulting bundle.
- The target clean-up no longer has its own Apply button while a dry-run result is on screen. Its
  ticks feed the single action instead, which follows the code's existing rule for every other
  section ("per-section apply only in the single-pass path").
- The DELETE confirmation and the join-key acknowledgement move from the clean-up panel to sit next
  to the single button, with a restated summary of what will change on the target. They are
  required only when the action includes target changes, and they reset whenever the set of target
  changes they confirm changes.
- If the target part is refused or stops partway, the bundle part is not applied, no validation
  runs, and the operator's ticks for the bundle stay as they were.
- The post-action validation forgives a 14544 that names only objects the clean-up just removed
  (the target's dependency state lags a write, as the clean-up does today), and reports anything
  else, including a new block the drops themselves create.
- **Fix:** in that lag case today's clean-up stores an empty error list next to the validation's
  OK list, so after the page refreshes it shows "Validation passed". It will say the clean-up
  applied and the target is catching up instead. The outcome of every run of the action (applied,
  refused, stopped partway, target catching up, request failed) is kept for one refresh, so the
  snapshot folder and the reason stay on screen.
- After any target write, cached readings of the target's dependents are discarded, including the
  list on Git Operations, which today can still show objects the clean-up has deleted.
- The clean-up's sequence (capability check, snapshots, whole-plan dry run, leaves-first writes,
  stop on first failure, audit log) moves from `app.py` into `services/target_cascade.py`, so the
  single-pass Apply and the new single action call the same code and the sequence can be
  unit-tested without a cluster.
- The single action writes one `logs/apply_detail.jsonl` record for its bundle changes (today's
  "Apply all" writes none), next to the existing `logs/target_deletes.jsonl` record for the target
  changes.

No behaviour is removed for an operator who ticks only one kind of change. Ticking only drops
behaves as "Apply all" does today. Ticking only target clean-up behaves as the clean-up's Apply
does today.

## Capabilities

### New Capabilities
- `target-cleanup`: what must hold whenever TML Validation changes objects on the target cluster to
  clear a 14544 block. Covers typed DELETE, the separate join-key acknowledgement, snapshots before
  any write, the whole-plan dry run, refusing a plan any part of which cannot be planned,
  leaves-first writes that stop at the first failure, and the audit log. These are today's
  safeguards, written down so this change and later ones are held to them.
- `validation-resolution`: applying the operator's ticked resolutions on TML Validation once a dry
  run has produced findings. Covers the single action, the order of its parts, what happens when a
  part fails, the one validation that follows, and the session state and remembered team choices
  left behind.

### Modified Capabilities
- None. The project has no specs yet.

## Safeguards this change touches, and how each is kept

| Safeguard | How the change touches it | How it is kept |
|---|---|---|
| Typing DELETE before any write to the target | The confirmation box moves from the clean-up panel to the single button. | Required whenever the action includes target changes. The button stays disabled until it is typed. It resets when the set of target changes changes, so a DELETE typed for one plan cannot confirm a larger one. It is not asked for when the action has no target changes, as "Apply all" does not ask today. |
| Separate acknowledgement when a join key is removed | Moves with the DELETE box. | Still a separate tick, on top of DELETE, required whenever any ticked target change removes a join key. It resets when the join keys it acknowledges change. The bundle-side join-key warning for ticked drops is still shown. |
| Snapshot of every target object before it is written | The single action now reaches the target. | Every object in the plan is snapshotted before the first write. If any snapshot fails, nothing is written to the target and nothing changes in the bundle. |
| Target writes are all-or-nothing | The action now has a target part and a bundle part. | Unchanged for the target: capability check, whole-plan dry run, and refusal when any object in the tree cannot be planned, all before the first write. Extended to the whole action: the bundle part is not applied unless the target part completed. |
| Validation is a dry run and never writes to the target | One validation now follows a target write. | The validation is `VALIDATE_ONLY`. The only target writes are the confirmed clean-up actions, and they all happen before the validation starts. |

The session state this touches is listed key by key in `design.md`: remembered team choices
(`skip_columns`, `prune_tables`, `realign_types`, `recase_target_approved`), the validation and
dry-run results that `_prepare_bundle` clears on a rebuild, the per-section tick sets, and the
clean-up's cached walk of the target.

## Out of scope

- **Single-pass mode.** After any apply, until the operator runs "Validate against target" again,
  the page shows per-section buttons that each re-validate. That is unchanged, and so is the
  clean-up's own Apply button in that mode.
- **Unlocking Next.** Next still needs a fresh "Validate against target" after any apply, as it does
  today. Running the full dry run as the one validation would unlock Next directly. Decision D6 in
  `design.md` recommends against it, and needs Anuj's confirmation.
- **Planning the clean-up for drops that are only ticked.** The clean-up plan covers what
  ThoughtSpot has already reported and the drops already applied. It is not re-walked as drops are
  ticked, because that would read the target on every click. A new block that a ticked drop
  creates is reported by the one validation.
- **"Skip specific columns", Source Audit drops, and "Clear all realignments".** They do not
  validate after applying, so nothing changes there.
- **Git Operations' "Delete N objects on the target".** It deletes without a snapshot or a dry run,
  so it does not meet the snapshot safeguard. That is a gap, but on another page. Proposed as a
  follow-up.
- **"Tables to drop whole" ticked by default.** These come from the dry run's copy, which dropped
  every column it found. If the operator unticks the join-key drop that cut a table off, the table
  is still ticked, and applying it prunes a table that is still connected and remembers the prune
  for the team. Fixed separately on `fix/d7-drop-whole` before this change (decision D7 in
  `design.md`): tables are ticked only when the ticked drops really cut them off or empty them,
  and a prune lasts for the session only.

## Impact

- `app.py`, TML Validation (step 3): the clean-up panel (around lines 4130 to 4385), the "Apply all"
  block (around lines 4985 to 5067), and the state each one clears.
- `services/target_cascade.py`: a new function that runs a confirmed plan, holding the sequence
  `app.py` runs inline today. Existing functions are unchanged.
- `services/import_diagnostics.py` or a new small module: a pure function for the bundle part, so
  the order realign, recase, drop, prune can be tested without Streamlit.
- Tests: new unit tests for the run-a-plan sequence, the bundle part, and the state left behind.
  `tests/test_target_cascade.py`, `tests/test_gsk_replay_2026_11_06.py` and
  `tests/test_gsk_replay_2026_11_06_respbio.py` must keep passing unchanged.
- Logs: `logs/target_deletes.jsonl` (unchanged shape), `logs/apply_detail.jsonl` (new
  `combined_apply` tag), `logs/validate_runs.jsonl` (one record per action instead of two or three).
- No change to the ThoughtSpot or GitHub APIs used, to the config files, or to
  `config/choices.local.json`'s format.
