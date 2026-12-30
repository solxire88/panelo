-- One row per free-text answer of a response's latest version, holding the REDACTED text only.
--
-- A comment can contain a name, an email, a phone number or an order number the respondent chose to
-- write. The age and consent gate redacts it with Presidio (privacy.text_redaction) when the response
-- passes; this model reads that result and never the original. An answer whose redaction is not there
-- yet has no row: it appears in the first run after the gate has written it, never in plain form.
select
    md5(r.response_key || '|' || a.question_key) as answer_text_key,
    r.response_key,
    a.survey_key,
    a.question_key,
    t.redacted_text as answer_text,
    t.entity_counts,
    t.engine as redaction_engine,
    r.is_finished as response_is_finished,
    r.response_updated_at as answered_at,
    r.latest_event_id as event_id
from {{ ref('int_response_latest') }} as r
inner join {{ ref('int_answers_mapped') }} as a on a.event_id = r.latest_event_id
inner join {{ source('privacy', 'text_redaction') }} as t
    on t.source_system = a.source_system
    and t.source_instance = a.source_instance
    and t.source_survey_id = a.source_survey_id
    and t.source_response_id = a.source_response_id
    and t.source_field_id = a.source_field_id
    and t.text_md5 = md5(a.raw_value_text)
where a.field_role = 'answer'
  and a.parse_status = 'text'
  and a.question_type = 'free_text'
  and r.response_key not in (
      select response_key from {{ ref('int_rule_evaluations') }} where grain = 'response' and severity = 'block'
  )
