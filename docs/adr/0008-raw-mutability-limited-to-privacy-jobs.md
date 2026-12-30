# 0008. Raw is immutable except for three audited privacy jobs

- Status: accepted
- Date: 2026-11-29
- Deciders: project owner
- Related: [0002](0002-single-postgres-schemas-and-roles.md), [0007](0007-pseudonymization-in-python-with-hmac.md), [0013](0013-regulated-research-gate.md)

## Context and problem statement

`raw.response_event` is the only copy of what the survey tools sent. Everything else can be rebuilt from it plus the
config, so it must not change: replays, audits and "what did we really receive" depend on that. But privacy law and
research rules require deleting some of it: minors, refusals, erased people, expired data. Question: how do we keep raw
trustworthy and still allow those deletions?

## Decision drivers

- Ordinary code (the receiver, dbt, Dagster assets, Superset) must be unable to change or delete raw rows.
- Every exception is narrow, named, attributable to one role, and leaves an audit trail.
- A deletion is real: it removes the row from raw and from every derived layer.

## Considered options

1. **Immutable by grants, with three named privacy jobs as the only exception (chosen).**
2. A soft-delete flag in raw.
3. A separate "quarantine" copy of deleted rows.
4. Make raw mutable for the pipeline roles and rely on code review.

## Decision

Raw is append-only for every role except `privacy_admin`, and `privacy_admin` is used by exactly three jobs:

| Job | What it may do to raw | Audit |
| --- | --- | --- |
| Age and consent gate ([0013](0013-regulated-research-gate.md)) | Set `screen_state` and `screened_at`; delete events of a failing response | `audit.privacy_action` `screen_purge`, counts only; `meta.purged_response_count` |
| Erasure (art. 17) | Delete every event of a requested person, then add them to the suppression list | `audit.privacy_action` `erasure`, the request row, `privacy.suppression` |
| Retention (a later task) | Tokenize raw personal data after N days; delete responses after M days | `audit.privacy_action` `retention_*` |

Enforced by grants, not by convention (migration 0004):

- `ingest_rw` inserts only the columns the receiver sets, so it cannot mark an event as screened;
- `privacy_admin` can update `screen_state` and `screened_at` and delete rows, and nothing else: it cannot change a
  payload, a response id or any other column;
- `transform_rw`, `bi_ro` and the others have no write on raw at all;
- `audit.privacy_action` has no update or delete for anyone, enforced by a trigger as well.

Deleting a raw event deletes its pseudonym too (`ON DELETE CASCADE`), and the jobs delete what the event left in the dbt
layers in the same transaction.

## Consequences

Good:

- A bug in ordinary code cannot alter or delete raw; a privacy job can do only the three things above.
- Every deletion is countable and attributable; nothing about a deleted person is kept except a hash on the
  suppression list, which exists to keep them out.

Accepted costs:

- **Replay from raw cannot restore deleted data**: that is the point, and it means a restore from backup must replay the
  erasure ledger and the suppression list (P6).
- A backup taken before an erasure still holds the person until it expires; the backup retention is the client's
  decision (35 days by default) and goes in the DPIA.
- `privacy_admin` is powerful: its password is a secret file used only inside the Dagster code location.

## Why not the alternatives

- **Soft-delete flag:** the data is still there; the point of the law is that it is not.
- **Quarantine copy:** a second copy of exactly the data that must not exist.
- **Mutable raw guarded by review:** a convention a future change can break silently; grants cannot be forgotten.

## Confirmation

- `packages/pipeline_common/tests/test_migrations.py`: the column-level grants, `privacy_admin` unable to edit payloads,
  the append-only audit log.
- `tests/e2e/test_age_consent_gate.py`, `tests/e2e/test_erasure.py`: the two jobs delete from every layer, are counted
  once, and run only as `privacy_admin` (other roles are refused).
