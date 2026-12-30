-- One row per response (its latest version) with its place in the study design: survey, study, product,
-- sample source and quota cell, pivoted from the hidden fields by their canonical names. The panelist id
-- is deliberately NOT here: it was stripped in staging; respondent_key is its keyed hash from the gate.
-- Quarantine rules read this; core.fact_response is this minus the held responses.
with hidden as (
    select
        event_id,
        max(raw_value_text) filter (where question_key = 'sample_source') as sample_source,
        max(raw_value_text) filter (where question_key = 'product_code') as product_code,
        max(raw_value_text) filter (where question_key = 'quota_cell') as quota_cell
    from {{ ref('int_answers_mapped') }}
    where field_role = 'hidden'
    group by event_id
),

bands as (
    -- the banded personal values written by the gate (a postcode became its region before staging);
    -- the newest event that carried the field wins, because later events may not repeat it
    select
        e.source_system,
        e.source_instance,
        e.source_survey_id,
        e.source_response_id,
        (array_agg(b.band order by e.event_id desc) filter (where b.band_kind = 'region_fr_be'))[1] as region
    from {{ source('privacy', 'event_band') }} as b
    inner join {{ ref('stg_events') }} as e on e.event_id = b.event_id
    group by 1, 2, 3, 4
),

surveys as (
    select
        event_id,
        max(survey_key) as survey_key,
        count(*) filter (where field_role = 'answer' and parse_status in ('mapped', 'text')) as answered_count
    from {{ ref('int_answers_mapped') }}
    group by event_id
)

select
    r.response_key,
    r.latest_event_id,
    s.survey_key,
    d.study_key,
    r.source_system,
    r.source_instance,
    r.source_survey_id,
    r.source_response_id,
    pk.respondent_key,
    h.sample_source,
    h.product_code,
    h.quota_cell,
    bd.region,
    r.response_created_at,
    r.response_updated_at,
    r.is_finished,
    s.answered_count,
    r.language,
    r.device_type,
    r.event_count,
    r.first_received_at,
    r.last_received_at
from {{ ref('int_response_latest') }} as r
inner join surveys as s on s.event_id = r.latest_event_id
left join hidden as h on h.event_id = r.latest_event_id
left join {{ source('privacy', 'event_respondent') }} as pk on pk.event_id = r.latest_event_id
left join bands as bd
    on bd.source_system = r.source_system
    and bd.source_instance = r.source_instance
    and bd.source_survey_id = r.source_survey_id
    and bd.source_response_id = r.source_response_id
left join {{ ref('dim_survey') }} as d on d.survey_key = s.survey_key
where s.survey_key is not null
