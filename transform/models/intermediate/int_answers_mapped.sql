-- Every field of every event, mapped with the survey config that was valid when the response was
-- created: which question (or hidden field) it is, and for scaled questions its numeric value.
-- Rebuilt in full on every run, so a config change re-maps old events too.
--
-- parse_status:
--   mapped          scaled question, label found in the scale        -> answer_value_numeric is set
--   text            question without a scale (choice, free text)     -> kept as source text
--   unmapped_label  scaled question, label not in the scale's map    -> excluded from core (rule R012, later)
--   empty           field present but blank
--   hidden          a hidden field (panelist id, product code ...)   -> never an answer
--   unmapped        field not in the config                          -> ignored (rule R010, later)
with answers as (
    select
        a.answer_event_key,
        a.event_id,
        a.source_system,
        a.source_instance,
        a.source_survey_id,
        a.source_response_id,
        a.source_field_id,
        a.raw_value,
        a.raw_value_text,
        (e.response_created_at at time zone '{{ var("timezone") }}')::date as submitted_date
    from {{ ref('stg_answers_long') }} as a
    inner join {{ ref('stg_events') }} as e on e.event_id = a.event_id
),

questions as (
    -- type and scale never change for a question key (validation rule 6), so one row per question
    select distinct survey_key, question_key, question_type, metric, scale_key
    from {{ source('meta', 'question_version') }}
),

mapped as (
    select
        a.*,
        f.survey_key,
        f.question_key,
        coalesce(f.role, 'unmapped') as field_role
    from answers as a
    left join {{ source('meta', 'field_map') }} as f
        on f.source_survey_id = a.source_survey_id
        and f.source_field_id = a.source_field_id
        and a.submitted_date >= f.effective_from
        and (f.effective_to is null or a.submitted_date < f.effective_to)
)

select
    m.answer_event_key,
    m.event_id,
    m.source_system,
    m.source_instance,
    m.source_survey_id,
    m.source_response_id,
    m.source_field_id,
    m.submitted_date,
    m.survey_key,
    m.question_key,
    m.field_role,
    q.question_type,
    q.metric,
    q.scale_key,
    m.raw_value,
    m.raw_value_text,
    l.value as answer_value_numeric,
    case
        when m.field_role <> 'answer' then m.field_role
        when m.raw_value_text is null or m.raw_value_text = '' then 'empty'
        when q.scale_key is null then 'text'
        when l.value is null then 'unmapped_label'
        else 'mapped'
    end as parse_status
from mapped as m
left join questions as q on q.survey_key = m.survey_key and q.question_key = m.question_key
left join {{ source('meta', 'scale_label_map') }} as l
    on l.scale_key = q.scale_key
    -- the same normalization the loader applies to config labels: NFKC, trimmed, lower case
    and l.label_normalized = lower(btrim(normalize(m.raw_value_text, NFKC)))
