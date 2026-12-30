# generator

Synthetic respondents for the Halden Research product test `cig_product_test_q1`, delivered as signed
Formbricks webhooks, with a ground-truth file saying what the pipeline must end up with. Standard
library only.

```bash
make secrets                                     # creates secrets/formbricks_main_webhook_secret
uv run survey-generator --count 25 --seed 7 \
    --url http://localhost:8080/hooks/formbricks_main --truth truth.jsonl      # 25 responses = ~100 events
uv run survey-generator --count 1000 --defects screener --out requests.jsonl   # no network needed
```

| Option | Meaning |
| --- | --- |
| `--count` | responses to generate. A finished response sends 4 events, a screen-out 4, a refused consent 3, an unanswered consent 1 |
| `--seed` | same seed, same respondents, same ids |
| `--rate` | events per second (0 = as fast as possible) |
| `--url` / `--out` | POST each signed request / also write them to a JSONL file |
| `--truth` | one ground-truth line per response |
| `--defects screener` | 3% under-18, 3% refused consent, 1% unanswered consent (off by default until the gate exists, P2) |
| `--defects quality` | adds a four-item attribute rating grid, then per respondent at most one defect: 2% honeypot bot, 1.5% bot speed (1-4 s), 3% speeder (6-20 s), 3% straightliner, 3% partial, 2% copied payload, 2% same panelist again. The truth file lists `expected_flags` per response, computed by `generator/quality.py` with the same rules as the dbt models |
| `--duplicates` | send this fraction of events a second time, later in the run (e.g. `0.15`), like a sender retrying after a timeout |
| `--retries` | retries per event on network errors, 429 and 5xx (default 3); each retry is signed afresh and keeps the same `webhook-id`. Other 4xx answers are never retried |
| `--screen-out-rate` | share of non-smokers who end after the screener (default 0.10) |
| `--secret-file` | signing secret, default `secrets/formbricks_main_webhook_secret` |

The summary line reports `deliveries` (POSTs, including repeats), `distinct_events`, `answered_duplicate`
(repeats the receiver recognised), `retries` and `failed`. Each truth line also has `duplicate_deliveries`.

## What it simulates

- Three fictional, blind-coded products (`384`, `517`, `921`) tested monadically, balanced inside each quota cell.
- Overall liking on the 9-point scale from a Beta distribution per product (skewed to "like", as real data is).
  Purchase intent follows liking with noise; just-about-right ratings depend on the product.
- Two panels: `panel_fr_a` (France, French) and `panel_be_b` (Belgium, 60% French, 40% English).
- Quota cells `daily|occasional` x `18_34|35_54|55p` in the hidden field `sample_cell`; the blind code in `product_code`.
- Answers are the option LABEL TEXT in the respondent's language, as Formbricks stores them.

## Shape and signing

Payloads copy the recorded Formbricks 6.2.3 deliveries (`tests/contract/fixtures/formbricks/`): same keys,
compact JSON, same four-event sequence, cumulative answers, hidden fields inside `data`. Signing is
Standard Webhooks; the unit tests check that `generator.signing.sign` reproduces the signatures Formbricks
recorded. A test also compares the key structure of generated bodies with the fixtures.

## Not recorded yet (assumptions to confirm by re-recording)

- How Formbricks encodes a refused consent. The generator sends `"consent": "dismissed"`.
- `language` is `"fr"` or `"en"`; the fixtures only show the default language (`null`).
- `ttc` (time to complete) is `{"_total": 0}` as recorded. Speeders need real durations (P2).
- Defects beyond the screener (bots, speeders, straightliners, duplicates, partials) arrive in P2.
