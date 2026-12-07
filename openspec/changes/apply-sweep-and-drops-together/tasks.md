# Tasks

Every test task comes before the code it covers, and records the failing run (command and the
failure line) before the code is written. Tests run with `/usr/bin/python3 -m pytest -q`. The
baseline before this change is 2232 passed, 53 skipped. D6 is confirmed as recommended; D7 was
built separately on `fix/d7-drop-whole` (prunes are session-only), and 2.3 follows it.

## 1. Run a confirmed plan in one place (`services/target_cascade.py`)

- [x] 1.1 Write failing tests in `tests/test_target_cascade.py` for `run_plan` with a fake client and fake `fetch_tml`/`validate`/`write_snapshot`. Cover: refused with no snapshot and no write when a client method is missing; refused with no write when any snapshot raises; refused with no write when the dry run has a problem; a 14544 naming only planned objects does not refuse; writes go leaves first; the first failed write stops the rest, which get no result; a delete that does not verify counts as failed; `snapshot_dir`, `applied` and `results` are returned; `report` receives the progress lines. Verify: they fail on import of `run_plan`.
- [x] 1.2 Write failing tests for `plan_signature(actions)` and `join_key_signature(actions)`. Each must be stable when the same roots are ticked in a different order, change when a root is added or removed, and (for the join-key signature) change only when the join keys being removed change. Verify: they fail on import.
- [x] 1.3 Implement `run_plan`, `plan_signature` and `join_key_signature` with the sequence in design D4 and nothing more. Verify: 1.1 and 1.2 pass, the 47 existing tests in that file pass unchanged, and the full suite passes.

## 2. Bundle part, remembered choices and settling the page (`services/resolution_apply.py`)

- [x] 2.1 Write failing tests for `collect_ticks`. Realign wins over drop on the same column. Recase wins over drop. Source Audit's `src_drop_selected` and `src_type_drop_selected` are folded in. Invalid-formula and dangling names stay bare. Ticked tables are carried. Verify: the tests fail on import.
- [x] 2.2 Write failing tests for `bundle_part` on `tests/tml_factory.py` shapes. It runs realign, recase, drop, prune in that order. It returns the drop manifest and what it changed. It does not mutate its input. Applying the same ticks to its output changes nothing further. Verify: the tests fail on import.
- [x] 2.3 Write failing tests for `remember`. Scoped drops go to `skip_columns` and bare ones do not. Every drop goes to `dropped_col_names`. Pruned tables go to `prune_tables`, realigns to `realign_types`, recasings to `recase_target_approved`. The `team_choices` snapshot built from that state lists the scoped drops and not the prunes (session only, D7). Rebuild check: applying `prune_tables` then `skip_columns` to the pre-action bundle, as `_prepare_bundle` does, leaves none of the dropped scoped columns and none of the pruned tables. Verify: the tests fail on import.
- [x] 2.4 Write failing tests for `settle`, one per outcome, using a `dict` as state:
  - **refused:** state deep-equal to before, plus the report.
  - **stopped partway:** `DRYRUN_KEYS`, `validation_errors`, `validation_ok`, `CLEANUP_CACHE_KEYS`, `casc_pick_*` and `GITOPS_DEP_KEYS` gone. Bundle ticks kept. Report `stopped` with the snapshot folder.
  - **applied, validation passed:** results replaced; dry-run keys, ticks, confirmations and target caches gone; `IMPORT_KEYS`, `silent_drops` and `_source_col_map` gone.
  - **applied, still blocked:** errors stored, report `blocked`.
  - **lagging:** `validation_errors == []`, `validation_ok` absent, report `lagging`.
  - **a 14544 naming an object outside the plan:** not lagging.
  - **request failed after a target write:** validation and dry-run keys gone.
  - **request failed after a bundle-only change:** dry-run keys and ticks kept.
  - **target-only:** `IMPORT_KEYS` and `silent_drops` kept.
  - **nothing ticked:** `IMPORT_KEYS` gone.
  - `accepted_warnings` goes with the dry-run keys.

  Verify: the tests fail on import.
- [x] 2.5 Implement `services/resolution_apply.py` as design D5 describes. Verify: 2.1 to 2.4 pass and the full suite passes.
- [x] 2.6 Point `app.py` lines 3971, 4150 and 4369 at `CLEANUP_CACHE_KEYS`, keeping each site's behaviour (3971 still leaves `_casc_key`). Verify: the full suite passes, and `grep -n '"_casc_nodes", "_casc_roots"' app.py` finds no hand-kept list.

## 3. Page-test harness for TML Validation (design D10)

- [x] 3.1 Build `tests/validation_page.py` as D10 describes: a copy of `app.py` in `tmp_path`; fake `TSClient` and `GitClient` recording calls; dummy `TS_*` and `GITHUB_*` variables; sockets blocked; step 3 seeded with a bundle, a dry-run result holding a 14544 and two missing columns, and a prepared `_casc_*` walk with one join-key root and one plain root. Verify: a smoke test renders step 3 without an exception, shows today's clean-up Apply and "Apply all", and opens no socket.
- [x] 3.2 Add guard tests for the harness. Opening a socket fails the test. Nothing is written under the real `config/` or `logs/` (compare their listings and modification times before and after). Verify: both pass.

## 4. The single action in dry-run mode (`app.py`)

- [x] 4.1 Write failing page tests for what is shown:
  - The clean-up panel has no Apply in dry-run mode.
  - The bottom label counts target objects, realigns, recasings, columns and tables.
  - DELETE is shown and required only when a root is ticked, and empties when another root is ticked.
  - The join-key acknowledgement is required for the join-key root and empties when the join keys change.
  - With an unplannable object in `_casc_blocked` and a root ticked, the action is disabled and its help says why. Unticking the roots enables it.
  - The "covers what ThoughtSpot has reported so far" line shows when both kinds are ticked.
  - The bundle-side join-key warning shows for a ticked join-key drop.

  Verify: they fail against the current page.
- [x] 4.2 Write failing page tests for the click, asserting the fake client's call log, the session and the files under the temporary `logs/`:
  - **Both ticked:** snapshots, then dry-run validates, then writes leaves first, then exactly one bundle `VALIDATE_ONLY`. The bundle has lost the two columns. One new record each in `target_deletes.jsonl` (with the snapshot folder in `snapshot`), `apply_detail.jsonl` (`combined_apply`) and `validate_runs.jsonl`.
  - **Dry run fails:** no write, bundle unchanged, no validation, ticks kept.
  - **Second write fails:** bundle unchanged, no validation, the report with the snapshot folder shows after the rerun, no clean-up plan offered.
  - **Lagging:** the report shows, and "Validation passed" does not.
  - **A drop creates a new 14544:** reported as blocked.
  - **Drops only:** no DELETE asked; the session matches today's "Apply all" for the same ticks (captured by running 3.1's harness against the unchanged page first).
  - **Clean-up only:** `IMPORT_KEYS` untouched.
  - **Remembered:** with `_choices_loaded_for` set to the team, the temporary `choices.local.json` lists the scoped drops after the next run.

  Verify: they fail against the current page.
- [x] 4.3 Implement design D1, D2, D3, D8 and D9 in `app.py`: the panel publishes `pending_target` and loses its Apply in dry-run mode; the bottom block shows the confirmations and runs the D3 sequence through `collect_ticks`, `bundle_part`, `run_plan`, `remember` and `settle`; `_apply_report` shows once under Stage 1. Verify: 4.1 and 4.2 pass, 3.1 and 3.2 still pass, and the full suite passes.

## 5. Single-pass mode keeps its Apply, on the shared code

- [x] 5.1 Write failing page tests for single-pass mode, seeded with `validation_errors` holding a 14544 and no dry-run result. The panel shows its own Apply. Its DELETE and acknowledgement empty when the plan changes. Clicking it calls the fake client in the `run_plan` order. A lagging result shows the report, not "Validation passed". Verify: the plan-change and lagging tests fail against the current page, and the others pass both before and after.
- [x] 5.2 Write a failing structural test that `app.py` calls neither `snapshot_plan(`, `dry_run_plan(`, `apply_order(` nor `missing_capabilities(` directly, so the gate sequence has one home. Verify: it fails against the current `app.py`.
- [x] 5.3 Rewrite the single-pass Apply (today lines 4220 to 4385) to use `run_plan`, the signature-keyed widgets and `settle`. Verify: 5.1 and 5.2 pass, and so do groups 1 to 4 and the full suite.

## 6. Regression checks across the groups

- [x] 6.1 Run the full suite. Verify: every test passes, the skipped count is still 53, and the passed count is 2232 plus the new tests.
- [x] 6.2 Run `tests/test_gsk_replay_2026_11_06.py` and `tests/test_gsk_replay_2026_11_06_respbio.py`. Verify: they pass, and `git diff --stat` shows neither file changed.

## 7. Live check on ps-internal

- [x] 7.1 Mint source and target tokens with `~/.claude/tools/mint_token.py` (source org 1417628299, target org 790309399). Build the join-key scenario with `~/Downloads/ts-promo-e2e-scenarios/jk_scenario.py --build`. Add a warehouse-missing column to the promoted table so a drop is needed. Verify: "Validate against target" in the real UI lists a 14544 naming the model's joins, with a join-key root under "What the target holds", and the missing column.
- [x] 7.2 In the real UI, tick the join-key root and the missing-column drop, type DELETE, then tick another root and check that DELETE emptied. Type it again, tick the join-key acknowledgement, and click once. Verify: one new `logs/snapshots/<ts>/` folder holds every planned object; `logs/target_deletes.jsonl` has one record whose `snapshot` names that folder; `logs/validate_runs.jsonl` gained exactly one record from the click; the report on the page says what was applied.
- [x] 7.3 Run "Validate against target", then do the real import on Git Operations. Verify: the dry run is clean, the import succeeds, and Import Results shows the model updated in place with the join and dropped column gone on the target.
- [x] 7.4 Re-run the same promotion from step 1 for the same team. Verify: the remembered drop is applied and listed, the prune is decided afresh, no clean-up is offered or applied without a new DELETE, the dry run is clean, and the import reports every object updated in place with no duplicates.
- [ ] 7.5 Tear down with `jk_scenario.py --teardown`, and record elapsed time and tokens for the trial. Verify: `jk_scenario.py --status` shows nothing left on either org.

## Notes from the build

- 3.1: after a click whose handler calls `st.rerun()`, AppTest's tree keeps elements the rerun did
  not redraw, so `Page.refresh()` reruns with no widget values to read the page as a reload shows
  it.
- 5.1: `settle(..., keep_ticks=True)` for the panel's own Apply, which changes only the target and
  so leaves the page's bundle ticks alone, as it always has.
- 6.1: 2320 passed, 53 skipped (the 2295 after groups 1 and 2, plus 25 new).
- 7 (2026-12-08, PromoAD dev->test on ps-internal, scenario `d6_scenario.py`: promoted
  `jk_sales_d6` + "JK D6 Model"; on test, "JK D6 Target Model" joining it to `jk_customers` on
  `customerID`, "JK D6 Region Answer" on that model and "JK D6 Table Answer" on the table; the
  test warehouse lacks `customerID`). The first dry run showed the target model as a
  "disagreement": the walk read only model columns, and the 14544 names the column but returns the
  table file as "unknown". Fixed (15c81a0, 9982928): the walk also plans joins on a
  table-qualified column, reads the fact from the model's cardinality, and pairs the blocked
  column with the table the same validation found it missing on. Then one click applied 3 of 3
  (snapshot `logs/snapshots/20261208-012417`), dropped the column, and validated once; DELETE
  emptied when a second root was ticked; PR anujseth2/ts-cluster-promo#61 imported 1 created +
  1 updated in place; a fresh-session re-run applied the remembered drop, offered no clean-up,
  validated clean and re-imported 2 updated in place, 0 duplicates. 2325 passed, 53 skipped.

## Workflow follow-up

- Adversarial pass (TRIAL.md step 5): a separate reviewer, given only these specs and the branch,
  lists every other reader and writer of the keys in `design.md` and tries to break each one.
- Proposed follow-ups found while writing this change, none of them part of it:
  - Git Operations' "Delete N objects on the target" has no snapshot or dry run.
  - The clean-up walk is not reset when step 1's selection changes.
- Archive the change after Anuj approves the branch.
