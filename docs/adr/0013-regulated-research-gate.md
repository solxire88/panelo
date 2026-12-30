# 0013. A regulated-research gate that deletes, before any transform

- Status: accepted
- Date: 2026-11-29
- Deciders: project owner
- Related: [0002](0002-single-postgres-schemas-and-roles.md), 0008 (raw mutability, planned), brief section 3.8 and section 8

## Context and problem statement

The demo scenario is market research on cigarette products. Two facts shape everything:

- **Minors must never be in the data.** The legal age to buy tobacco in France and Belgium is 18, and research
  codes forbid testing tobacco on minors. A response from someone under 18 is not "low quality data": it is data
  that must not exist in the system.
- **Smoking habits can be health data** (GDPR art. 9). Processing needs explicit consent; a response without it
  must not be analysed, and a refusal must be honoured immediately.

The survey tool is a source we do not control, so we cannot rely on its logic to stop these responses at the door.
Webhooks arrive anyway, sometimes before the tool's own screening ends the survey.

Question: where and how do we keep minors and non-consenting people out of every analysis table?

## Decision drivers

- A minor's response must be absent from every layer, not hidden from some of them.
- The proof must be a test, not a convention (SC13, SC14).
- The raw layer is otherwise immutable; any exception must be narrow, audited and attributable to one role.
- Counting what was removed must not require keeping what was removed.

## Considered options

1. **Gate that deletes in raw, before any transform (chosen).**
2. Mark as ineligible and filter downstream.
3. Quarantine them like invalid records.
4. Reject at the receiver.

## Decision

A step `screen_and_pseudonymize` runs first in every transform run, as the `privacy_admin` role:

- it decides per **response** (the newest event carries all answers, because Formbricks answers are cumulative),
  with a pure function: consent refused wins over under-18; both answered and fine passes; otherwise the response
  waits, and after 24 hours it is deleted as `screener_incomplete`;
- a failing response has **every raw event deleted**, plus whatever its events already left in the dbt staging
  tables (a response can pass, then change its answers);
- dbt reads only events the gate has screened (`screen_state` `passed` or `not_regulated`), with `screened_at` as
  its incremental cursor, so nothing unscreened or deleted can reach a transform;
- all that remains of a purged response is one count per day, survey and reason in
  `meta.purged_response_count`, and a counts-only row in the append-only `audit.privacy_action`;
- **fail closed** on text the config does not know: an unrecognised consent answer is refused, an unrecognised age
  answer cannot pass.

Who may do what is enforced by grants (migration 0004), not by convention:

| Role | Rights relevant here |
| --- | --- |
| `ingest_rw` | Insert only the columns the receiver sets. It cannot insert `screen_state` or `screened_at`, so a compromised receiver cannot pre-mark an event as screened |
| `privacy_admin` | Delete raw events; update `screen_state` and `screened_at` and no other column; write the counts and the audit log |
| `transform_rw` | Read everything it needs; cannot write the purge counts (the default privileges of migration 0001 would have allowed it; found by a test and revoked) |
| any role | No update or delete on `audit.privacy_action`: a trigger refuses it even for the owner |

## Consequences

Good:

- The guarantee is simple to state and to test: after the gate, no failing response exists in raw, staging,
  intermediate, core or marts.
- Counting needs no retained content; the audit log cannot be rewritten.
- The gate is a pure decision plus one transaction; each branch has a unit test.

Accepted costs:

- **Raw is no longer immutable.** Three audited privacy jobs may delete from it (this gate, erasure,
  retention), all as `privacy_admin`. ADR 0008 will state the full rule.
- **A failing response exists in raw for up to one transform cycle** (about 6 minutes) before the gate runs.
  The DPIA records this window.
- A response that never answers consent and age is held for 24 hours before it is deleted and counted.
- A survey with no config cannot be screened: it waits (7 days) and is then deleted and counted under `unknown`.
- Not yet covered: the reconciliation pulls (P3) must apply the same screener in memory, and the receiver does not
  reject minors at the door (option 4) because it only sees the envelope.

## Why not the alternatives

- **Filter downstream:** the data stays in raw and in any table built before the filter existed. A bug or a new model
  that forgets the filter exposes it. Deletion has no such failure mode.
- **Quarantine:** quarantine keeps the row so it can be fixed and replayed. A minor's response must not be kept.
- **Reject at the receiver:** the receiver verifies a signature and reads the envelope; deciding on answers would make
  it parse content and need the survey config, and a response only becomes decidable once the age question is
  answered, which can be a later event.

## Confirmation

- `tests/e2e/test_age_consent_gate.py`: under-18 (3%), refused (3%) and unanswered (1%) consent injected by the
  generator; none is in any layer, each is counted once, the unanswered are counted after 24 hours, a late event of
  a purged response is deleted without a second count, a response that passes and then withdraws consent is removed
  from staging too, unknown surveys, fail-closed text, and a refusal to run the gate as any other role.
- `packages/privacy/tests/test_decision.py`: every branch of the decision.
- `packages/pipeline_common/tests/test_migrations.py`: the column-level insert, the narrow `privacy_admin` rights and
  the append-only audit log.
- Mutation checks: staging ignoring `screen_state`, the gate not cleaning staging, and minors passing each make a
  test fail.
