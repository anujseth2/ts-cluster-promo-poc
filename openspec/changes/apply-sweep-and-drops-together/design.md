# Design

Line numbers refer to `app.py` at `1d4a26f`.

## Context

See `proposal.md` for why. What shapes the approach:

- TML Validation (step 3, lines 2607 to 5104) has two modes. **Dry-run mode**: `discovered_findings`
  is set, every section hides its own apply button (`if not _discovered and st.button(...)`), and
  one "Apply all resolutions & re-validate" at the bottom (lines 4985 to 5067) applies every tick.
  **Single-pass mode**: after any apply, `discovered_findings` is gone and each section shows its
  own apply-and-re-validate button. Next is gated on `discovered_meta` (line 5103), so after any
  apply the operator has to run "Validate against target" again.
- The clean-up panel "What the target holds" (lines 4130 to 4385) is the one section that breaks
  the rule. Its Apply shows in both modes. Its plan (`_acts`), unplannable list (`_cblk`), authors,
  and the `_c_tml` and `_c_validate` closures are locals inside `if dep_blocked:` and
  `if _blk_names:`, so code at the bottom of the page cannot see them today.
- The clean-up's gates run inline in `app.py`: `missing_capabilities`, `snapshot_plan`,
  `dry_run_plan`, `apply_order` and the client's `delete_metadata_verified` and
  `apply_tml_verified`, then `_log_target_delete`, then `_revalidate_target_only` with
  `stale_after_apply`. Each function has unit tests in `tests/test_target_cascade.py` (47 tests).
  The sequence and its stop conditions have none, because no test can import `app.py`.
- Streamlit re-runs the whole script on every click. `st.rerun()` raises, so anything after it in
  the run, including `_remember_choices(team_name)` at line 6181, runs on the next pass. A keyed
  widget that is not rendered in a run loses its state.
- The clean-up walk of the target is cached in `_casc_*`, keyed on `(blocked names, scan names)`.
  The scan names come from `dropped_col_names` and `dropped_cascade_names`, so applying a drop
  changes the key and the next render walks the target again.

## Goals / Non-Goals

**Goals:**
- One copy of the clean-up's gate sequence, called by both the single action and the single-pass
  Apply, with each stop condition unit-tested without a cluster.
- The bundle part, the recording of remembered choices, and the state left behind after each
  outcome as functions over a plain mapping, so tests can drive them with a `dict` in place of
  `st.session_state`.
- No new session key that holds a plan. The pending target plan is recomputed on every run from the
  ticks and the cached walk.

**Non-Goals:**
- Any change to how the walk plans (`plan_tree`, `subtree_actions`, `_walk`), how findings are
  classified, or how the dry run probes.
- Page tests for any step other than TML Validation (D10).
- Re-walking the target as drops are ticked.

## Decisions

### D1. One button at the bottom, where "Apply all" is

In dry-run mode the clean-up panel keeps its tree, ticks, "Re-read the target", the unplannable
list and the join-key description, and loses its Apply. "Apply all resolutions & re-validate"
becomes the single action. Its label adds the target count, for example "Apply all resolutions &
re-validate · 3 target object(s) · 1 realign · 4 column(s) + 1 table(s) to drop".

The panel publishes a local value for the run, `pending_target`, with `actions`, `blocked`,
`authors`, `fetch_tml`, `validate` and `client`. It is `None` when the panel did not render or
nothing is ticked. The bottom block reads it. It is a plain local in the script run, not a session
key, so it can never outlive the ticks it came from.

*Alternatives.* An "also apply the drops" tick on the panel's Apply puts two buttons on the page
that can write to the target. A single button inside the panel cannot work, because the panel only
renders when there is a 14544 and the drops exist without one.

### D2. The confirmation sits next to the single button and is keyed to the plan

When `pending_target` has actions, the bottom block shows the existing red "This will change
`<host>`: N object(s)…" text, the DELETE box and, when any action has `join_key`, the existing
join-key description and acknowledgement tick. It then shows the line saying the clean-up covers
what ThoughtSpot has reported so far. The button is disabled until DELETE and the
acknowledgement are satisfied, or when a root is ticked and `blocked` is non-empty. In that case
its help text says why.

The widget keys carry a short hash, so a changed plan gets a fresh, empty widget:

- DELETE: `apply_all_del_confirm::<sha1 of sorted (id, action) of actions>[:10]`
- Acknowledgement: `apply_all_jk_ack::<sha1 of sorted (id, join_key.joins) of the actions that have join_key>[:10]`

The single-pass panel's `blk_del_confirm` and `blk_jk_ack` get the same suffixes, because the
`target-cleanup` spec applies to every path. An old suffixed widget is not rendered on the next
run, so Streamlit drops its state.

*Alternative.* Leaving DELETE in the panel puts the confirmation a screen away from the button
that acts on it, and, as today, keeps a DELETE typed for one plan valid after more roots are ticked.

### D3. Order: compute the bundle, then change the target, then commit, then validate once

```
1. new_items, summary = bundle_part(transformed_items, ticks)      pure, nothing in session changes
2. if pending_target has actions:
       outcome = run_plan(...)                                      services/target_cascade.py
       if outcome.status in ("refused", "stopped"): record report, settle, rerun   (bundle untouched)
3. commit: transformed_items = new_items; _record_drop(manifest); remember(state, summary);
           _log_apply_detail("combined_apply", ...)
4. one VALIDATE_ONLY of new_items less skip_objects (the _revalidate_target_only path),
   inside try/except like _safe_validate, with stale_after_apply when the target part ran
5. settle(state, outcome, validation); record report; rerun
```

The bundle is computed first, so an exception in `drop_columns` or a prune can only happen before
anything has been written to the target. It is committed after the target part, so a refused or
stopped target part leaves the session exactly as it was.

*Alternatives.* Bundle first, then target: a refused target part would then need the session rolled
back, and that rollback would be the next regression. Validate between the two parts: that is
today's behaviour, and it reports blocks the clean-up is about to clear.

### D4. The gate sequence moves to `services/target_cascade.run_plan`

```
run_plan(actions, client, fetch_tml, validate, write_snapshot, report) ->
    {"status": "refused" | "stopped" | "applied",
     "reason": str, "problems": [...], "results": {id: detail},
     "applied": int, "snapshot_dir": str | None}
```

It runs exactly today's sequence: `missing_capabilities`, `snapshot_plan` (a raise means
refused), `dry_run_plan(actions, validate, planned_names(actions))` (any problem means refused),
then `apply_order` with `delete_metadata_verified` or `apply_tml_verified`, stopping at the first
failure (stopped). `report(msg)` receives the same progress lines the status box shows today.
`app.py` keeps the Streamlit parts: the status box, `_write_snap` under `logs/snapshots/<ts>/`, and
`_log_target_delete`, whose record's `snapshot` field now carries the snapshot folder. The single-pass Apply (lines 4220 to
4385) is rewritten to call it, with no change in behaviour beyond D2's keys and D8's report.

*Alternatives.* A second inline copy would let the two paths' safeguards drift apart. 2026-09-24,
when the client lacked a method mid-cascade, shows what one missing check costs. A nested function
in `app.py` cannot be imported by a test.

### D5. Bundle part, remembered choices and settling the page as plain functions

A new module, `services/resolution_apply.py`, with no Streamlit import:

- `collect_ticks(state, fml_drop, dang_drop, tbl_drop)` returns `{realign, recase, drops, tables}`.
  It reads the tick sets exactly as lines 4988 to 5009 do today, with realign and recase winning
  over drop.
- `bundle_part(items, ticks)` runs `realign_column_types`, `recase_columns`, `drop_columns` and
  `prune_tables_whole`, in that order. It returns `(new_items, summary)`, where `summary` holds the
  drop manifest and what was realigned, recased, dropped and pruned.
- `remember(state, summary)` updates `realign_types`, `recase_target_approved`,
  `dropped_col_names`, `skip_columns` (scoped `table::col` only) and `prune_tables`, the same
  writes as lines 5023 to 5043.
- `settle(state, *, target, bundle_changed, validation)` makes every state change listed in
  "Session state" below for each outcome. `validation` is `None` when no validation ran, or
  `{"ok": bool, "errors": [...], "ok_rows": [...], "lagging": bool}`.
- Constants `DRYRUN_KEYS`, `TICK_KEYS`, `CLEANUP_CACHE_KEYS`, `IMPORT_KEYS` and `GITOPS_DEP_KEYS`.
  `app.py` lines 3971, 4150 and 4369 switch to `CLEANUP_CACHE_KEYS`, so the three hand-kept copies
  of the cache-key list become one, with no change in behaviour.

`app.py` passes `st.session_state` as `state`. The tests pass a `dict`.

### D6. The one validation is a single `VALIDATE_ONLY` (confirmed by Anuj, 2026-11-26)

The validation after the action is the single validate that both of today's apply paths already
run, not the multi-pass dry run. Next therefore still needs "Validate against target", as today.

*Why.* (a) No new state transitions: both existing paths end in exactly this state. (b) A dry run
started seconds after a target write would meet the dependency-state lag on its first pass and list
just-removed objects as blockers, and the clean-up panel would then walk them and say "ThoughtSpot
and this tool disagree". The single validate already has `stale_after_apply` for that lag. (c) A
dry run can take several passes on a cold warehouse, and the operator can start one when they are
ready.

*Alternative.* Run `_run_discover` as the one validation. Next would unlock directly when clean,
and the page would stay in dry-run mode, so the single action would stay the only apply button.
The cost is (b) and (c). Not chosen.

### D7. Default-ticked "Tables to drop whole" (superseded)

Built separately on `fix/d7-drop-whole`, before this change (decision 2026-11-26): a table is
ticked by default only when the drops ticked on the page really empty it or cut it off from a
model it is joined in on the source, and a prune lasts for the session only, never remembered for
the team. This change's bundle part prunes exactly the ticked tables, as "Apply all" did.

### D8. A one-shot report survives the refresh

`settle` writes `_apply_report = {"kind": ..., "lines": [...]}`, where `kind` is one of `applied`,
`blocked`, `lagging`, `refused`, `stopped` or `request_failed`. The page shows it once, under
Stage 1, and pops it, the same pattern as `_realign_pruned` at line 3355. The report fixes the
"Validation passed" shown for a lagging target: `settle` sets `validation_errors = []` and **pops**
`validation_ok`, so the `elif "validation_ok" in st.session_state` branch at line 5069 cannot
fire, and the report says the target is catching up. It also keeps the snapshot folder on screen
after a partial stop.

### D9. Which target caches go after a target write

After any target write, including a partial stop: `CLEANUP_CACHE_KEYS`, every `casc_pick_<root>`,
and Git Operations' `_tgt_dep_rows` and `tgt_dep_selected`. Not `_tgt_conn_names`,
`_column_case_map`, `_warehouse_col_map` or `_target_modeled_map`: they describe connections,
tables and the warehouse, and the clean-up never changes those.

### D10. Page tests with Streamlit's `AppTest`, sealed off from every cluster and local file

`app.py` has no tests, and most of what the specs require is page behaviour: which button shows in
which mode, when DELETE empties, which keys survive a click. Streamlit 1.50 (installed) has
`streamlit.testing.v1.AppTest`, which runs the script, lets a test tick boxes, type and click, and
exposes `session_state`. A harness, `tests/validation_page.py`, does the following:

- **Copies `app.py` into `tmp_path`** and runs that copy, with the repo on `sys.path`. Everything
  the script writes relative to `Path(__file__).parent` lands in the temporary folder instead of
  the working tree: `config/teams.local.json`, `config/choices.local.json`, `logs/*.jsonl` and
  `logs/snapshots/`. A test can therefore never overwrite a developer's remembered choices.
- **Replaces `TSClient` and `GitClient`** in `sys.modules` with fakes that record every call and
  answer from fixtures. It sets dummy `TS_*` and `GITHUB_*` variables, so `load_dotenv` (which does
  not override) never supplies a real token.
- **Blocks sockets** for the whole test, so a missed patch fails the test instead of reaching a
  cluster.
- **Seeds session state** for step 3: a bundle, `_export_fb_state` matching (so
  `_prepare_bundle` does not export), a dry-run result with a 14544 and missing columns, and a
  prepared `_casc_*` walk, so the panel renders without walking anything.

The harness is test code only. The trial's own rule (every behaviour has a test that fails before
the code) cannot be met for the page wiring without it.

## Session state

Every key the action reads or writes, and every other place that reads or writes it. R means read,
W written, P popped.

### Bundle and objects

| Key | This change | Other places |
|---|---|---|
| `transformed_items` | R before the action. W at commit (D3 step 3). | W: `_prepare_bundle` 1337; Source Audit 2273, 2506, 2586; self-heal 2628; skip apply 2828; casing apply 3692; missing-column apply 3832; type apply 4663; formula apply 4694; property removal 4822; Apply all 5022 to 5042 (replaced). P: `_nav` 888; step 0 1375, 1559; clear realigns 3379. R: `_join_key_warning` 723; `_prepare_bundle` 1137, 1147; findings 3438, 3471, 3493, 3537; missing-column rows 3724; the clean-up's post-apply check 4324 (replaced); types 4414, 4424; Git Operations 5111; Results 5715 to 6143. |
| `skip_objects` | R, filtering what is validated. | W: isolation "Skip selected" 4969. R: 2668, 4974, Git Operations 5112. |
| `_source_raw_items` | R, through `_join_key_warning` (the remembered-drops warning) and the walk's join matching 3991. | W: `_prepare_bundle` 1273. R: `_source_table_coords` 589, `_remembered_panel` 680, `_put_back` 709, self-heal 2624, accepted warnings 3527, debug capture 4942, Results 5935, 5971. |

### Ticks consumed by the action

| Key | This change | Other places |
|---|---|---|
| `wh_drop_selected` | R. P on success (as today). | W: 3725 and the editor callback through `_select_editor` 3782; Tick shown and Clear shown 3770 to 3776. P: step 0 1386. |
| `src_drop_selected` | R. P on success. **Set on Source Audit**, applied here. | W: Source Audit 2353 and 2372. P: step 0 1383. |
| `src_type_drop_selected` | R. P on success. **Set on Source Audit.** | W: Source Audit 2417 and 2468. P: step 0 1384. |
| `tm_drop_selected`, `tm_realign_selected` | R. P on success. | W: 4421, 4422, 4530, 4608 and the bulk buttons 4520 to 4527 and 4589 to 4604. P: step 0 1387. |
| `_tm_realign_to` | R (realign targets). Not popped (as today). | W: 4508. P: step 0 1387. |
| `tc_recase_selected`, `tc_drop_selected` | R. P on success. | W: 3623, 3624, 3655 and the bulk buttons 3646 to 3653; casing apply clears them 3693. P: step 0 1390. |
| `_tc_case_to` | R (target casing). Not popped (as today). | W: 3641. P: step 0 1391. |
| `dropfml_<name>`, `dropdang_<obj>_<name>`, `droptbl_<table>` | R through the locals `fml_drop`, `dang_drop` and `tbl_drop`. Not popped (as today: default-ticked widgets). | Only the checkboxes at 4689, 4726 and 4741. |
| `casc_pick_<root id>` | R through `_picked_roots`. P after any target write (D9). | W: the checkbox at 4139. P: today's clean-up success 4375 (replaced by `settle`). |
| `apply_all_del_confirm::<hash>`, `apply_all_jk_ack::<hash>` | **New.** W by the widgets. P after a target write. | None. |
| `blk_del_confirm::<hash>`, `blk_jk_ack::<hash>` | Renamed from `blk_del_confirm` and `blk_jk_ack` (D2). Single-pass panel only. | Today: 4182, 4215, P 4369. No other readers. |

### Remembered team choices (saved by `_remember_choices` at 6181, after the rerun)

| Key | This change | Other places |
|---|---|---|
| `skip_columns` | W, scoped drops only. | R: `_choices_snapshot` 632, rebuild 1310, Left out list 2744. W: `_load_team_choices` 644; Source Audit 2267; skip apply 2822; casing 3690; missing-column 3822; type 4661; Apply all 5036 (replaced). P or filtered: forget 692, Put back 705, step 0 1391. |
| `dropped_col_names` | W, every drop. | R: Source Audit 2393; casing filter 3491; Already dropped 3805; **the clean-up's scan names 3909, its join matching 4000 and its qualified names 4038**; types 4427; Validation passed count 5084; Git Operations 5290, 5350, 5363; Results 5908, 5976. W: load 645; rebuild 1314; Source Audit 2268; 2823, 3687, 3819, 4658, 4696, 5033 (replaced). P: forget 692, Put back 705, step 0 1376. |
| `prune_tables` | W, ticked tables. | R: snapshot 633, rebuild 1305, Results 5907. W: load 646; Put back 710 to 716; rebuild 1322; step 0 1555, 1578, 1923; Source Audit 2272; 2827, 3831, 5043 (replaced). P: forget 692, step 0 1391. |
| `realign_types` | W, ticked realigns. | R: snapshot 634; rebuild 1326 (and W 1333 when it prunes stale ones); Source Audit 2394; active list 3362; Results 5980. W: load 647; Source Audit 2504; self-heal 2629; type apply 4653; Apply all 5023 (replaced). P: forget 692, step 0 1385, clear realigns 3375. |
| `recase_target_approved` | W, ticked recasings. | R: snapshot 636, rebuild 1290, Source Audit 2395. W: load 648; casing apply 3682; Apply all 5028 (replaced). P: forget 693, step 0 1390. |
| `dropped_cascade_names`, `dropped_cols_count`, `dropped_vizs_count`, `dropped_joins_count`, `dropped_formula_names` | W through `_record_drop` 414. | R: **the clean-up's scan names 3910 and 4039**; Validation passed 5088, 5089; Git Operations 5291, 5351; Results 5909, 6029. W: Git Operations 5269 (`dropped_vizs_count`). P: step 0 1376 to 1378. |
| `_choices_saved`, `_choices_loaded_for`, `_choices_remembered` | Not touched. `_remember_choices` compares the snapshot with `_choices_saved` on the next run and writes `config/choices.local.json`. | W: `_load_team_choices` 656 to 658, `_remember_choices` 669, `_put_back` 713 (edits the remembered list in place), forget 695. R: `_remembered_panel` 674, `_remember_choices` 664 and 667. |
| `_source_col_map` | P on success unless the change was target-only, as Apply all does today ("stale after drops"). | R: `_choices_snapshot` 625 as a **fallback** to `_source_case_durable`; rebuild 1284; Source Audit 2285, 2314; Results 5972. W: Source Audit 2307. P: step 0 1383. Safe to pop: Source Audit sets `_source_case_durable` beside it (2311), so remembered source recasings are unaffected. |

### Validation and dry-run results

| Key | This change | Other places |
|---|---|---|
| `discovered_findings`, `discovered_meta` | R (which mode). P after any validation that answered, and after a target write (`DRYRUN_KEYS`). Kept when refused, or when the request fails after a bundle-only change. | W: `_run_discover` 3109, 3110; isolation merge 4901. R: 3313, 3325, 3411, 3413, 4898, Next gate 5103. P: `_prepare_bundle` 1145; skip apply 2833; clear realigns 3381; clean-up success 4372 (replaced); property removal 4833; Skip selected 4971; Apply all 5056 (replaced). |
| `accepted_warnings` | P together with `discovered_*` (part of `DRYRUN_KEYS`). Today's Apply all and clean-up leave it, so warnings from an old dry run sit beside a new result. | W: `_run_discover` 3112. R: 3331, 3341, 3419. P: `_prepare_bundle` 1145, clear realigns 3381. |
| `validation_errors`, `validation_ok` | W from the one validation. For a lagging target: `validation_errors = []` and `validation_ok` **popped** (D8). P after a partial stop or a failed request following a target write. | W: `_run_discover` 3115 to 3118; per-section applies 3701, 3859, 4672, 4704, 4980; clean-up 4379 to 4383 (replaced); Apply all 5051 (replaced); Git Operations 5556. R: Stage 2 gate 3406, 3114; Validation passed 5069. P: `_nav` 888, `_prepare_bundle` 1144, skip apply 2832, clear realigns 3380, property removal 4832. |
| `_last_validate` | W by the one validation, or a failure record when the request fails. | W: module `_run_validation` 191, `_revalidate_target_only` 242, `_safe_validate` 256, page-local 2859, 3135. R: run log 3387. |
| `_apply_report` | **New** (D8). W by `settle`. R and P once under Stage 1. | None. |

### Import in progress (`IMPORT_KEYS`) and Git Operations

| Key | This change | Other places |
|---|---|---|
| `import_phase`, `import_core_results`, `import_leaf_files`, `import_leaf_errors`, `import_core_failed`, `merge_failed` | P after a validation that answered, unless the change was target-only. | Git Operations R and W 5190 to 5683. P: module `_run_validation` 174, `_prepare_bundle` 1148, page-local `_run_validation` 2844. |
| `silent_drops` | P on the same rule as `IMPORT_KEYS`. | Git Operations R and W 5278 to 5281, P 5558. P: `_prepare_bundle` 1150; per-section applies 3703, 3861, 4674, 4706, 4982; Apply all 5053 (replaced). |
| `pr_url` | Not touched. Git Operations commits again whenever `_pr_bundle_sig` differs (5167), so a changed bundle cannot reuse an old PR. | Git Operations W 5172, 5554. P: `_nav` 888, `_prepare_bundle` 1148, 2832, 3380, 4832. |
| `_tgt_dep_rows`, `tgt_dep_selected` (`GITOPS_DEP_KEYS`) | P after any target write (D9). | Git Operations: W 5406, 5525, 5426 and the editor 5460. R 5355. |

### The clean-up's cached walk (`CLEANUP_CACHE_KEYS`)

| Key | This change | Other places |
|---|---|---|
| `_casc_key`, `_casc_nodes`, `_casc_roots`, `_casc_blocked`, `_casc_disp`, `_casc_authors`, `_casc_unres`, `_casc_joins`, `_casc_inpromo`, `_casc_res_err` | R through the panel's locals, which become `pending_target`. P after any target write. | W: the walk 4044 to 4054. P: key change 3970 to 3973 (all but `_casc_key`), Re-read 4150, clean-up success 4369 (replaced). Not reset by step 0 (1371 to 1392): a new selection that hits the same blocked and scan names reuses the walk. That predates this change; recorded under Risks. |

### Keys deliberately not touched

`skip_selected` and `_skip_gen` (Skip specific columns has its own Apply, which does not validate);
`recase_approved` and `_source_case_durable` (source recasings); `src_type_realign_selected`;
`isolation`; `_tm_key2`, `_tm_types`, `_tm_src_types`, `_tm_target_full` and `_tm_source_full`
(keyed on the findings, so they refresh themselves); `_last_drop_report`; and the editor
generations `_gen_<base>`.

## Risks / Trade-offs

- [A ticked drop creates a block that the clean-up plan did not cover] → The validation reports it.
  It is not forgiven, because `stale_after_apply` only forgives complaints that name planned
  objects. The page says so before the click (D2). Covered by a `settle` test and by the live run.
- [Refactoring safety code that has been verified live] → `run_plan` is extracted with no change in
  sequence. The existing 47 cascade tests stay as they are. New `run_plan` tests use fakes for every
  stop condition before the single-pass Apply is switched to it. The live join-key run exercises
  both the single action and the single-pass Apply.
- [Tick sets are popped but data_editor widget state is not bumped] → As today. If ticks reappear on
  screen in the live run, `settle` also bumps `_gen_<base>` for the affected editors, the way the
  bulk buttons do.
- [`st.rerun()` discards the status box] → `_apply_report` (D8) carries the outcome, snapshot
  folder and failures across the refresh.
- [A process killed between target writes] → As today: snapshots are on disk before the first
  write, and the log is written per plan. With the snapshot folder in the log record, the way back is
  findable without the screen.
- [The DELETE box moves away from the tree] → The confirmation restates host and counts (the
  `target-cleanup` spec), and the hash key empties it whenever the plan changes.
- [The walk is not reset when the selection changes on step 1] → Exists today, outside this change.
  "Re-read the target" is the operator's remedy. Listed as a follow-up.
- [Git Operations deletes without a snapshot or dry run] → Outside this change. Listed as a
  follow-up, since it falls short of the snapshot safeguard.

## Migration Plan

Nothing to migrate. `config/choices.local.json` keeps its format. `logs/target_deletes.jsonl`
fills its existing `snapshot` field, and `logs/apply_detail.jsonl` gains a new tag. Both are append-only, and
nothing in the repo reads them back. Rollback is reverting the branch. The customer only gets this through
a tagged release after the live run (task group 7).

## Open Questions

- The exact wording of the label and of the report lines. It can be settled in review of the
  running page without changing the specs.
