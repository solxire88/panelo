-- One row per response of a survey with a smoker (qualification) question: which option was answered and
-- whether it qualifies (brief 3.6, incidence). The answer text is mapped back to the option key with the
-- same normalization as scale labels. A response that did not answer has no row (it was not screened).
with config as (
    select distinct on (survey_key)
        survey_key,
        config #>> '{screener,smoker_field}' as smoker_field,
        coalesce(config #> '{screener,qualifying_values}', '[]'::jsonb) as qualifying,
        config -> 'questions' as questions
    from {{ source('meta', 'survey_config_version') }}
    order by survey_key, loaded_at desc, config_version_id desc
),

options as (
    select
        c.survey_key,
        c.smoker_field,
        o.key as option_key,
        c.qualifying @> to_jsonb(o.key) as is_qualifying,
        lower(btrim(normalize(l.label, NFKC))) as label_normalized
    from config as c
    cross join lateral jsonb_array_elements(c.questions) as q (question)
    cross join lateral jsonb_each(q.question -> 'options') as o (key, value)
    cross join lateral jsonb_array_elements_text(o.value) as l (label)
    where q.question ->> 'key' = c.smoker_field
)

select distinct on (r.response_key)
    r.response_key,
    o.option_key as smoker_type,
    o.is_qualifying as is_qualified
from {{ ref('int_response_latest') }} as r
inner join {{ ref('int_answers_mapped') }} as a on a.event_id = r.latest_event_id
inner join options as o
    on o.survey_key = a.survey_key and o.smoker_field = a.question_key
    and o.label_normalized = lower(btrim(normalize(a.raw_value_text, NFKC)))
order by r.response_key, o.option_key
