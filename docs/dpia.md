# Data protection impact assessment (template)

For: **<client and study>**. Completed by: **<name, role>**. Date: **<date>**. Review at least yearly and
whenever the pipeline, the survey or the panel changes.

This is a template. The facts in the "What the pipeline does" column describe what this repository
enforces and tests today. The client's data protection officer (DPO) decides the policy values and fills the
fields marked **DPO**: the pipeline enforces a policy, it does not choose one.

> The demo scenario (Halden Research, cigarette product tests with adult smokers from panels in France and
> Belgium) is fictional. Replace every example with the real study before using this document.

## 1. Why a DPIA

The survey asks about smoking habits, which can reveal health information (GDPR art. 9 special category data).
The study is market research with no profiling of individuals, but it concerns a regulated product and must exclude minors.
Treat every response as possible health data. **DPO:** confirm the assessment that a DPIA is required.

## 2. The processing

| Question | Answer |
| --- | --- |
| Controller | **DPO:** the client |
| Processor | The agency that operates this pipeline |
| Purpose | Measure liking, purchase intent and attribute ratings of blind-coded products. Analysis only: never contact, re-targeting or individual profiling |
| Data subjects | Adult smokers recruited by panel providers in France and Belgium |
| Data collected | Answers to the survey, a panelist id from the panel provider, device type, language, timestamps. No name, email or phone number is requested |
| Free text | Possible. Comments can contain personal data the respondent chooses to write. Until redaction exists they are **kept out of the core and mart layers entirely** (a scan test checks core, marts and quarantine for emails, phones and IBANs); they remain in staging and intermediate, readable only by the transform role |
| Lawful basis | Art. 6(1)(a) and art. 9(2)(a): **explicit consent**, asked first (question position 1). **DPO:** confirm |
| Recipients | Superset users with the right role (see section 5) |
| Transfers outside the EEA | **DPO:** none by design (the stack runs where you deploy it) |

## 3. Necessity and proportionality

- **Adults only.** The age band is asked second. A response from someone under 18 is deleted, never analysed.
- **Consent first.** A refusal ends the response; nothing after it is analysed.
- **Data minimisation.** No direct identifier is collected. The panelist id is the only identity field and is
  pseudonymized with a keyed hash (HMAC-SHA256) by the gate and removed from the analysis tables
  ([ADR 0007](adr/0007-pseudonymization-in-python-with-hmac.md)).
- **Small groups are not reported.** Scores for fewer than 30 respondents are hidden in every dashboard.
- **Health-related comments** are counted by theme, never shown verbatim (from P4).
- **Retention.** **DPO:** raw personal data is tokenized after **<n>** days (default 30; demo 14) and responses are
  deleted after **<n>** days (default 730).

## 4. How the age and consent gate works, and its limits

What the pipeline does (see [ADR 0013](adr/0013-regulated-research-gate.md)):

| Situation | What happens | Where it is tested |
| --- | --- | --- |
| Consent refused | The response is deleted from every layer; counted once as `no_consent` | `tests/e2e/test_age_consent_gate.py` |
| Age band under 18 | Deleted from every layer; counted once as `underage` | same |
| Both refusal and under-18 | Counted as `no_consent` | `packages/privacy/tests/test_decision.py` |
| Consent or age not answered | Held back from every transform; deleted after 24 hours as `screener_incomplete` | same |
| Answer text the config does not know | Consent: treated as refused. Age: cannot pass, expires as `screener_incomplete` | same |
| Late event of a response already purged | Deleted again, not counted twice | same |
| A response that passed and then withdraws consent | Deleted from raw and from the dbt staging tables; derived tables rebuild without it on the next run | same |
| Survey with no configuration | Cannot be screened; deleted after 7 days, counted under `unknown` | same |

What remains of a purged response: one daily count per survey and reason, and one audit row with counts only.
No identifier, answer or payload is kept.

**Known window.** A failing response exists in the raw table from the moment its webhook arrives until the next
transform run starts: up to the transform interval (about 6 minutes) plus the run time of the gate.
The raw table is readable only by the receiver (insert only), the transform role, and the privacy role. **DPO:**
confirm this window is acceptable, or ask for a shorter one.

**Not yet covered** (tracked in the roadmap): the daily reconciliation pulls must apply the same screening in memory
(P3); the receiver does not itself reject minors, because it only reads the envelope of a webhook.

## 5. Access and security

| Control | What the pipeline does |
| --- | --- |
| Database roles | One role per component with the least rights (ADR 0002). The BI role reads aggregate tables only |
| Who can delete raw events | One role, `privacy_admin`; it cannot edit anything else in a raw event |
| Who can pre-mark an event as screened | Nobody but the gate: the receiver's insert right excludes those columns |
| Audit | `audit.privacy_action` is append-only; a trigger refuses update, delete and truncate |
| Pseudonymization key | A secret file, version and fingerprint on record; the gate refuses a different key and, without the key, passes nothing. **DPO / operator:** who holds the key and its backup |
| Secrets | One file per secret, never in git, logs or configuration; the stack refuses to start without them |
| Webhook authenticity | Signed requests only (Standard Webhooks), 5-minute timestamp window, size limit, rate limit |
| Dashboards | Read-only connection to the aggregate schema; scores under 30 respondents hidden |
| Backups | **DPO / operator:** encrypted, with a documented restore test (P6) |

**DPO:** list the Superset roles and who holds them (analyst, client viewer), and the review cycle for access.

## 6. Data subject rights

| Right | How it is met |
| --- | --- |
| Information, consent withdrawal | The survey text and the panel provider. Withdrawal before the survey ends is honoured by the gate |
| Access, rectification | Through the panel provider, who holds the identity behind the panelist id. **DPO:** confirm the procedure |
| Erasure (art. 17) | Request by panelist id through the panel provider; one transaction deletes the person from raw and every dbt layer, adds them to a suppression list (a re-sent webhook is deleted by the gate), and verifies zero rows left; a second verification follows the next transform run. Aggregated marts are rebuilt by that run. Due within 30 days ([ADR 0008](adr/0008-raw-mutability-limited-to-privacy-jobs.md)) |
| Objection | As withdrawal |

## 7. Risks and mitigations

| Risk | Likelihood | Severity | Mitigation | Residual |
| --- | --- | --- | --- | --- |
| A minor's response is analysed | **DPO** | High | Age gate deleting before any transform; tested at every layer | **DPO** |
| Health data is processed without explicit consent | **DPO** | High | Consent asked first; refusal deleted; unrecognised consent text refused | **DPO** |
| Re-identification from a small group | **DPO** | Medium | Scores hidden under 30 respondents; no identity columns in the analysis layer | **DPO** |
| Unauthorised access to raw data | **DPO** | High | Least-privilege roles; read-only BI role; secrets as files | **DPO** |
| A transform reads data before the gate | **DPO** | High | The gate is the root of the transform lineage; dbt reads screened events only; tested | **DPO** |
| Personal data in a free-text comment | **DPO** | Medium | Redaction (P2); counts-only health themes (P4) | **DPO** |
| Loss of the audit trail | **DPO** | Medium | Append-only log, trigger-enforced | **DPO** |

## 8. Decision

**DPO:** consulted on **<date>**. Residual risk accepted: **<yes / no, with conditions>**. Next review:
**<date>**.
