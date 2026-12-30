-- One row per answered question of a response's latest version. Only answered values are stored
-- (missingness is derived, not stored). Hidden fields, fields outside the config, blank answers and
-- scaled answers whose label is not in the scale's map are NOT facts; they stay in int_answers_mapped,
-- visible with their parse_status.
--
-- Free-text answers are NOT facts here. A comment can contain a phone number, an email or an IBAN the
-- respondent chose to write, and nothing in core or the marts may hold one (SC9). They stay in staging and
-- intermediate (readable by the transform role only); core.fact_answer_text holds their REDACTED text.
-- question_version_key: the wording that was valid on the local submission date (point-in-time join on half-open
-- ranges). A date before the first version (rule R021) or after a removal takes the nearest one, so the key is
-- never null.
select
    md5(r.response_key || '|' || a.question_key) as answer_key,
    v.question_version_key,
    (r.response_updated_at at time zone '{{ var("timezone") }}')::date as submitted_date,
    r.response_key,
    a.survey_key,
    a.question_key,
    a.question_type,
    a.metric,
    a.raw_value_text as answer_value_text,
    a.answer_value_numeric,
    a.parse_status,
    r.is_finished as response_is_finished,
    r.response_updated_at as answered_at,
    r.latest_event_id as event_id
from {{ ref('int_response_latest') }} as r
inner join {{ ref('int_answers_mapped') }} as a on a.event_id = r.latest_event_id
left join lateral (
    select d.question_version_key
    from {{ ref('dim_question') }} as d
    where d.survey_key = a.survey_key and d.question_key = a.question_key
    order by
        (d.valid_from <= (r.response_updated_at at time zone '{{ var("timezone") }}')::date) desc,
        case when d.valid_from <= (r.response_updated_at at time zone '{{ var("timezone") }}')::date
            then d.valid_from end desc,
        d.valid_from
    limit 1
) as v on true
where a.field_role = 'answer'
  and a.parse_status in ('mapped', 'text')
  and a.question_type <> 'free_text'
  and r.response_key not in (
      select response_key from {{ ref('int_rule_evaluations') }} where grain = 'response' and severity = 'block'
  )
