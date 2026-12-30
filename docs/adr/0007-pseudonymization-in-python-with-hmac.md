# 0007. Pseudonymization in Python with a keyed hash

- Status: accepted
- Date: 2026-11-29
- Deciders: project owner
- Related: [0002](0002-single-postgres-schemas-and-roles.md), [0013](0013-regulated-research-gate.md)

## Context and problem statement

Analysis needs to count people (how many respondents, how many responses each) but must not hold the identifier
that names them. The panelist id from a panel provider is the only identity field in the demo, and it is
personal data. Question: how do we keep a stable pseudonym, and where do we compute it?

## Decision drivers

- Stable: the same person gets the same pseudonym in every response, so respondents can be counted.
- One-way and keyed: a leaked analysis table must not let anyone recompute pseudonyms from a list of ids.
- The identifier must never reach staging, core or marts, including by accident through a new model.
- The key must be handled like any other secret: a file, never configuration, logs or run config.
- Erasure must be able to find exactly the pseudonyms an id produced.

## Considered options

1. **HMAC-SHA256 in Python, inside the gate (chosen).**
2. Plain hash (SHA-256) of the id in SQL or dbt.
3. Random tokens stored in a lookup table.
4. Encryption of the id.

## Decision

`respondent_key = hex(HMAC-SHA256(key, "respondent:" + normalized id))`, computed in Python by the
`privacy_admin` gate, in the same transaction that marks the event as passed (so no screened event lacks one):

- the key is a 32-byte secret in `secrets/hmac_key_v1`; the code reads it from a file, and a key that is not 64 hex
  characters is refused;
- `privacy.hmac_key_registry` stores the key version and the first 8 hex characters of its SHA-256, never the key.
  The gate refuses to run with a key whose fingerprint differs from the one on record, so a wrong or rotated-by-mistake
  key cannot silently create unlinkable pseudonyms;
- `privacy.event_respondent` holds one row per screened event, with `ON DELETE CASCADE` to the raw event: deleting an
  event (the gate, retention, erasure) deletes its pseudonym, so no pseudonym outlives its event;
- identity fields are marked by the survey config (`respondent.identity_fields`, role `pii` in `meta.field_map`) and are
  **removed from the answers in dbt staging**, so the identifier never reaches an analysis table; `dim_respondent` and
  `fact_response.respondent_key` carry only the hash;
- a response with no identity value gets one key per response (`anonymous:` prefix), so its events still group, and an
  anonymous key can never equal an identity key;
- **fail closed**: without the key the gate passes nothing, but it still deletes minors and refusals.

## Consequences

Good:

- Counting people needs no identifier; a table leak reveals no id and no pseudonym can be recomputed without the key.
- The "respondent:" prefix is a fixed rule, so erasure intake (a later task) computes the same value from a
  `panelist_id` and finds the right rows.
- The rules are testable: the tests recompute the HMAC independently, scan every text column of every analysis table for
  panelist ids, and check the key appears in no log, run config, dbt artifact or table.

Accepted costs:

- **The key is a single point of failure.** Lose it and old pseudonyms can no longer be matched with new ones; leak it
  and ids can be tested against pseudonyms. It is created once, never overwritten, and must be backed up with the
  database (P6). Rotation needs a new version and a re-key job, not yet built.
- The raw table still holds the identifier until retention tokenization (a later P2 task) replaces it.
- A change to which fields are identity fields does not rewrite old staging rows; run `dbt build --full-refresh` for
  the staging models after changing it.
- Banding of other personal fields (age, region) is specified but not implemented: the demo survey collects none.

## Why not the alternatives

- **Plain SHA-256:** anyone with a list of panelist ids (a panel provider, an attacker with a guess list) can recompute
  every pseudonym. A key makes the hash useless without it.
- **Lookup table of random tokens:** the table is itself the identifier store and needs the same protection plus its own
  erasure path; a keyed hash needs only the key.
- **Encryption:** reversible by design, which is the opposite of the goal for analysis data.
- **In SQL or dbt:** the key would pass through a transform, risking logs and compiled SQL in `target/`; Python in the
  gate keeps the key in one process.

## Confirmation

- `packages/privacy/tests/test_pseudonym.py`: the documented HMAC, normalization, key loading, the key never printed.
- `tests/e2e/test_pseudonymization.py`: keys equal an independent HMAC; one person in two responses is one respondent;
  anonymous grouping; the registry stores no key; the gate fails closed without the key and refuses a different one;
  deletion removes the pseudonym; only `privacy_admin` can write it; no analysis table holds a panelist id.
- `tests/e2e/test_dagster_job.py`: the key is in no Dagster log, run config, run tag, dbt artifact or table.
- Mutation check: staging keeping the identity field makes a test fail.
