# Spec Delta

## Purpose

What must hold whenever TML Validation changes objects on the target cluster to clear an import
blocked by "deleted columns have dependents" (ThoughtSpot error 14544). Changes to the target are
the only irreversible thing this page does, and they touch other people's content.

## ADDED Requirements

### Requirement: Typed DELETE before any target change
The tool SHALL NOT change any object on the target until the operator has typed DELETE for the
exact set of target changes about to be made. Case and surrounding spaces are ignored.

#### Scenario: Nothing typed
- **WHEN** target changes are ticked and the confirmation box is empty or holds anything other than DELETE
- **THEN** the control that would apply them is disabled

#### Scenario: DELETE typed
- **WHEN** the operator types `delete`, `DELETE` or ` Delete ` for the ticked target changes
- **THEN** that confirmation is satisfied

#### Scenario: The ticked set changes after DELETE was typed
- **WHEN** the operator types DELETE and then ticks or unticks a clean-up root
- **THEN** the confirmation box is empty again and must be typed again before anything can be applied

#### Scenario: No target changes ticked
- **WHEN** no clean-up root is ticked
- **THEN** no DELETE confirmation is shown or required

### Requirement: Separate acknowledgement for removing a join key
When any ticked target change removes a column that a model on the target joins on, the tool SHALL
require a separate acknowledgement, in addition to DELETE, that names how many joins and which
tables leave that model.

#### Scenario: A ticked change removes a join key
- **WHEN** a ticked clean-up root strips a join-key column from a target model
- **THEN** the tool lists, per model, the joins that go, the tables cut off and the model columns lost, and applying stays disabled until the operator ticks "I understand this removes N join(s) and N table(s) from the model on the target", even with DELETE typed

#### Scenario: No ticked change removes a join key
- **WHEN** no ticked clean-up root strips a join-key column
- **THEN** no join-key acknowledgement is shown or required

#### Scenario: The join keys being removed change after the acknowledgement
- **WHEN** the operator acknowledges and then ticks another root that removes a different join key
- **THEN** the acknowledgement is cleared and must be given again for the new set

#### Scenario: A join key that holds the column's own table on
- **WHEN** stripping the column would cut its own table off the model
- **THEN** that object cannot be planned, and the refusal rule for unplannable plans applies

### Requirement: The confirmation states what will change on the target
Before DELETE is typed, the tool SHALL state the target host, how many models will have columns
stripped, how many boards will lose tiles, how many objects will be deleted, and that each object's
current TML is saved first and is the only way back.

#### Scenario: Confirmation text
- **WHEN** target changes are ticked
- **THEN** the text next to the DELETE box names the `TS_TARGET_HOST` value and the three counts, and says there is no undo other than the saved TML

### Requirement: A plan any part of which cannot be planned is refused whole
If any object in the clean-up tree cannot be planned, for example because its TML or dependents
cannot be read or the edit would cut off the column's own table, the tool SHALL refuse to change
anything on the target, and SHALL list each such object with the reason.

#### Scenario: One object cannot be read
- **WHEN** the walk of the target could not read one object that ThoughtSpot named as blocking
- **THEN** no target change can be applied, and the page names that object and why

#### Scenario: An unreadable bystander
- **WHEN** an object found only by following dependents cannot be read, and ThoughtSpot did not name it as blocking
- **THEN** it does not cause the refusal

### Requirement: The client is checked before the first write
Before the first target write, the tool SHALL check that the running client can perform every kind
of change in the plan, and SHALL stop with nothing changed if it cannot.

#### Scenario: Out-of-date cached client
- **WHEN** the plan includes a delete or an edit and the client in this session lacks the method for it
- **THEN** nothing is written, and the message says to restart the app

### Requirement: Every object is snapshotted before the first write
Before the first target write, the tool SHALL save the current TML of every object in the plan to a
timestamped folder under `logs/snapshots/`. If any snapshot cannot be taken, the tool SHALL stop
with nothing changed.

#### Scenario: All snapshots taken
- **WHEN** the operator confirms a plan of three objects
- **THEN** three files exist in one new `logs/snapshots/<timestamp>/` folder before the first write is sent

#### Scenario: A snapshot fails
- **WHEN** the current TML of any object in the plan cannot be read
- **THEN** no object on the target is changed, and the message says so

### Requirement: The whole plan is dry-run before the first write
Before the first target write, the tool SHALL validate every edited object's new TML against the
target with `VALIDATE_ONLY`. If any fails, the tool SHALL stop with nothing changed, except that a
14544 naming only objects this same plan removes is expected and SHALL NOT stop it.

#### Scenario: A model blocked only by its own planned dependents
- **WHEN** a model's new TML fails validation with a 14544 naming only answers and boards that the same plan deletes or trims
- **THEN** the dry run passes for that model

#### Scenario: A model blocked by something outside the plan
- **WHEN** a model's new TML fails with a 14544 naming an object that the plan does not change
- **THEN** nothing on the target is changed, and the failing object and message are shown

#### Scenario: Any other validation failure
- **WHEN** any edited object fails validation for a reason other than a 14544
- **THEN** nothing on the target is changed

### Requirement: Writes go leaves first and stop at the first failure
The tool SHALL apply the plan children first, so a model loses a column only after nothing below
it still uses it. It SHALL stop at the first failed write, and SHALL say what was applied and where
the snapshots are.

#### Scenario: Order of writes
- **WHEN** a plan strips a model and deletes an answer built on it
- **THEN** the answer is deleted before the model is edited

#### Scenario: A write fails partway
- **WHEN** the second of four writes fails
- **THEN** the third and fourth are not attempted, and the page says one was applied and names the snapshot folder to re-import from

#### Scenario: A delete the platform accepts but does not carry out
- **WHEN** a delete returns success but the object is still on the target
- **THEN** it counts as a failed write

### Requirement: Every target change is logged with its outcome
The tool SHALL append one record per confirmed plan to `logs/target_deletes.jsonl`, naming the
host, team, and for each object its id, name, type, action, author, the columns involved and its
outcome, whether the plan completed, stopped partway or was refused before writing.

#### Scenario: A plan that stopped partway
- **WHEN** a plan of four stops after one write
- **THEN** the record lists all four, with the first marked applied, the second with its failure and the rest without an outcome

### Requirement: Objects in the promotion are never target changes
The tool SHALL NOT plan any change to an object that the current bundle is itself promoting, since
the import rewrites it.

#### Scenario: The promoted model is named as a dependent
- **WHEN** ThoughtSpot names the model being promoted among the objects blocking a column
- **THEN** it appears in no clean-up root or subtree, and the page says the import rewrites it
