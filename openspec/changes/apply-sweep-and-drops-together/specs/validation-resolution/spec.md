# Spec Delta

## Purpose

How the operator applies what a TML Validation dry run found: target clean-up and changes to the
promotion bundle, in one action followed by one validation, and what the page, the remembered team
choices and the validation result look like afterwards.

## ADDED Requirements

### Requirement: One action applies target clean-up and bundle resolutions
While a dry-run result is on screen, TML Validation SHALL offer one action that applies every
ticked clean-up root and every ticked bundle resolution (realign, recase, column drop, table prune),
then validates once.

#### Scenario: Both kinds ticked
- **WHEN** the operator ticks a clean-up root, ticks two missing-column drops, types DELETE and clicks the action once
- **THEN** the target clean-up is applied, both columns are dropped from the bundle, and exactly one validation request is sent to the target afterwards

#### Scenario: Only bundle resolutions ticked
- **WHEN** no clean-up root is ticked and the operator ticks drops and clicks the action
- **THEN** no DELETE is asked for, nothing is written to the target, and the result is the same as "Apply all resolutions & re-validate" gives today

#### Scenario: Only clean-up ticked
- **WHEN** only clean-up roots are ticked and the operator confirms and clicks the action
- **THEN** the result is the same as the clean-up's own Apply gives today, including the check that follows it, except that a target still catching up is no longer shown as "Validation passed"

#### Scenario: Nothing ticked
- **WHEN** nothing is ticked and the operator clicks the action
- **THEN** the bundle is validated once, as "Apply all" does today

### Requirement: The clean-up panel has no Apply of its own while a dry-run result is shown
While a dry-run result is on screen, the "What the target holds" panel SHALL offer ticks and the
re-read, but no button that applies them. Its ticks SHALL be applied only by the single action.

#### Scenario: Dry-run result on screen
- **WHEN** a dry run has produced findings that include a 14544 block with clean-up roots
- **THEN** the panel shows the tree and its ticks, and the only control that applies them is the single action

### Requirement: Single-pass mode keeps its per-section buttons
When no dry-run result is on screen but a single validation reported problems, the page SHALL keep
its per-section apply buttons, including the clean-up panel's own Apply, each re-validating as
today.

#### Scenario: After an apply, before the next dry run
- **WHEN** the single action has run and its validation reported a new 14544
- **THEN** the clean-up panel shows its own Apply, gated by DELETE and the join-key acknowledgement as before

### Requirement: The action says what it will do
The single action's label SHALL count both parts: target objects changed, realigns, recasings,
columns and tables dropped. When both parts are ticked, the page SHALL say that the validation
afterwards will report any target object the ticked drops newly block.

#### Scenario: Label with both parts
- **WHEN** one clean-up root covering three objects and four drops are ticked
- **THEN** the label reads with "3 target object(s)" and "4 column(s)"

#### Scenario: Drops that may create a new block
- **WHEN** clean-up roots and drops are both ticked
- **THEN** the page says the clean-up covers what ThoughtSpot has reported so far, and that a column dropped now can block on another target object, which the validation will name

### Requirement: The bundle-side join-key warning is still shown
Before the action, the tool SHALL warn when a ticked bundle drop is a join key in the promotion,
naming the joins that go and the tables cut off, as every drop list does today.

#### Scenario: A ticked drop is a join key
- **WHEN** a ticked missing-column drop is used in a join of the promoted model
- **THEN** the warning above the action names that join and the tables it cuts off

### Requirement: Target first, then bundle, then one validation
The action SHALL finish every target write before it changes the bundle, and SHALL change the
bundle before it validates. The bundle in session SHALL NOT change until the target part has
completed or there was no target part.

#### Scenario: Order observed
- **WHEN** both parts are ticked and the action runs
- **THEN** every snapshot, the dry run and every target write happen before the bundle in session changes, and the validation request is sent last

### Requirement: A refused target part leaves everything unchanged
If the target part is refused before its first write (unplannable object, out-of-date client,
failed snapshot, failed dry run), the action SHALL change nothing in the bundle, run no validation,
and keep every tick, and SHALL say that nothing was changed anywhere.

#### Scenario: The dry run fails
- **WHEN** a clean-up root and three drops are ticked and the dry run of the target plan fails
- **THEN** the bundle still has the three columns, the three drop ticks are still ticked, no validation request is sent, and the dry-run result on screen is the one from before

#### Scenario: Part of the tree cannot be planned
- **WHEN** the clean-up tree contains an object that cannot be planned and a root is ticked
- **THEN** the action is disabled and says why, and unticking every clean-up root enables it for the bundle part alone

### Requirement: A target part that stops partway leaves the bundle unchanged
If a target write fails after an earlier one succeeded, the action SHALL NOT change the bundle and
SHALL NOT validate. It SHALL discard the validation result, the dry-run result and the cached walk
of the target, since all three describe a target that no longer exists.

#### Scenario: Second of three writes fails
- **WHEN** a clean-up of three objects fails on the second write and two drops are ticked
- **THEN** the bundle still has both columns, no validation request is sent, the page says one object was changed and names the snapshot folder, and that message stays on screen after the page refreshes

#### Scenario: No stale plan offered afterwards
- **WHEN** a clean-up stopped partway
- **THEN** the page offers no clean-up plan and no "Validation passed" until "Validate against target" has been run again

### Requirement: Bundle resolutions apply as "Apply all" does today
The bundle part SHALL apply realigns, then recasings, then drops, then table prunes. A column
ticked to realign or recase SHALL NOT also be dropped. Bare-name drops (invalid formulas, dangling
references) SHALL be applied by name.

#### Scenario: Realign and drop ticked on the same column
- **WHEN** a type-mismatch column is ticked both to realign and to drop
- **THEN** it is realigned and not dropped

#### Scenario: Recase and drop ticked on the same column
- **WHEN** a target-casing column is ticked both to recase and to drop
- **THEN** it is recased and not dropped

### Requirement: The action's bundle changes survive a rebuild and are remembered
Every scoped drop, realign and target recasing the action applies SHALL be recorded so that a
rebuild of the bundle from source re-applies it and the team's saved choices include it. A table
prune SHALL be re-applied by a rebuild in the same session and SHALL NOT be saved for the team
(D7). Bare-name drops SHALL NOT be remembered.

#### Scenario: Rebuild after the action
- **WHEN** the action drops `fact_sales::region` and prunes `dim_old`, and the operator then changes a connection so the bundle is rebuilt
- **THEN** the rebuilt bundle has no `fact_sales::region` and no `dim_old`

#### Scenario: Remembered for the team
- **WHEN** the action drops `fact_sales::region`
- **THEN** the team's saved choices list that drop, and the next run of the same content applies it and lists it under the choices applied from earlier runs

#### Scenario: A prune is not remembered
- **WHEN** the action prunes `dim_old`
- **THEN** the team's saved choices do not list it, and the next run of the same content decides afresh whether `dim_old` is cut off

#### Scenario: Bare-name drop
- **WHEN** the action drops the invalid formula column `Margin %` by name
- **THEN** it is not added to the remembered drops

### Requirement: Target changes are not remembered as team choices
Objects changed or deleted on the target SHALL NOT be stored in the team's remembered choices, so a
later run never repeats a target change without its own DELETE.

#### Scenario: Next run of the same content
- **WHEN** the action deleted an answer on the target, and the team runs the same content again
- **THEN** no clean-up is ticked or applied without the operator ticking it and typing DELETE again

### Requirement: The one validation is a dry run of the resulting bundle
After the bundle part, the action SHALL validate the tables and models of the resulting bundle,
less any objects skipped, with `VALIDATE_ONLY`, with no git commit, pull request or import.

#### Scenario: What is validated
- **WHEN** the action completes its bundle part
- **THEN** one `VALIDATE_ONLY` request carries every table and model in the bundle except skipped objects, and nothing is committed or imported

### Requirement: A lagging target is not reported as a failure
When target changes were applied and every complaint left is a 14544 naming only objects the
clean-up just changed, the action SHALL report the clean-up as applied and the target as catching
up, and SHALL NOT list those complaints as blockers.

#### Scenario: Only just-removed objects named
- **WHEN** the validation's only failure is a 14544 naming an answer the clean-up just deleted
- **THEN** the page says the clean-up applied and the target's dependency state has not caught up, to validate again in a minute, lists no blocker, and does not say "Validation passed", including after the page refreshes

#### Scenario: A new block from a ticked drop
- **WHEN** the validation fails with a 14544 naming a target model that the clean-up did not change, because a drop in the same action removed a column it uses
- **THEN** the page reports the import as still blocked and lists that model

#### Scenario: A complaint of another kind
- **WHEN** the validation fails with any error other than a 14544
- **THEN** it is reported as a problem whether or not target changes were applied

### Requirement: The page after a validation that answered
When the validation returns, the tool SHALL replace the validation result with this one, clear the
dry-run result, clear every tick and confirmation the action consumed, and discard the cached walk
of the target when the target was changed.

#### Scenario: State after success
- **WHEN** the action applied both parts and the validation returned
- **THEN** the page shows this validation's result, no dry-run result, no ticked drops, realigns or recasings, no ticked clean-up root, an empty DELETE box, no join-key acknowledgement, and Next stays disabled until "Validate against target" is run again

#### Scenario: Stale "passed" never shown
- **WHEN** the action ran and its validation reported problems
- **THEN** no "Validation passed" message from an earlier validation is shown

### Requirement: A failed validation request after a target change shows no stale result
If the validation request itself fails after the target was changed, the tool SHALL clear the
validation result, the dry-run result and the cached walk of the target, and SHALL say the changes
were applied and validation must be run again.

#### Scenario: Connection reset after a clean-up
- **WHEN** the clean-up and drops applied and the validation request fails with a connection reset
- **THEN** the page shows neither the old blockers nor "Validation passed", and says to run validation again

### Requirement: A failed validation request after bundle-only changes keeps the dry-run result
If the validation request fails and no target change was made, the tool SHALL keep the dry-run
result and the ticks, as "Apply all" does today, so the operator can retry.

#### Scenario: Connection reset after drops only
- **WHEN** only drops were ticked and the validation request fails
- **THEN** the dry-run result and the drop ticks are still on screen, and applying again gives the same bundle

### Requirement: An import in progress is reset unless only the target changed
When the validation returns, the tool SHALL reset any partly-run import and the Git Operations
silent-drop check, so both start again from the new bundle, unless the action changed only the
target, in which case both SHALL be left as they were.

#### Scenario: Bundle changed
- **WHEN** the core objects were imported, liveboards are pending, and the action drops a column
- **THEN** Git Operations no longer shows the import as partly done

#### Scenario: Only the target changed
- **WHEN** only clean-up roots were applied
- **THEN** the import state is unchanged, as with the clean-up's own Apply today

#### Scenario: Nothing ticked
- **WHEN** the action ran with nothing ticked
- **THEN** the import state is reset, as "Apply all" does today

### Requirement: Cached readings of the target are discarded after a target change
After any target write, whether the clean-up completed or stopped partway, the tool SHALL discard
every cached reading of the target's dependents, on this page and on Git Operations.

#### Scenario: Git Operations had listed dependents
- **WHEN** Git Operations listed target dependents earlier in the session, and the action then deletes one of them
- **THEN** Git Operations no longer shows that list and asks for the check to be run again

### Requirement: The action is logged
The action SHALL write one record for its target part to `logs/target_deletes.jsonl`, with the
snapshot folder, when the target part got past its checks, one record for its bundle part to `logs/apply_detail.jsonl` tagged `combined_apply`, and
one record for its validation to `logs/validate_runs.jsonl`.

#### Scenario: Both parts applied
- **WHEN** the action applies a clean-up and drops and validates
- **THEN** each of the three log files has exactly one new record from it
