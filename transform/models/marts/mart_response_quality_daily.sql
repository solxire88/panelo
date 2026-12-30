-- Response quality per day x survey x source: totals, each flag, and responses held in quarantine.
with responses as (
    select
        submitted_date as quality_date,
        survey_key,
        source_system,
        count(*) as n_responses,
        count(*) filter (where is_reportable) as n_reportable,
        {%- for flag in ['bot_honeypot', 'bot_speed', 'speeder', 'straightliner', 'duplicate_superseded',
                         'duplicate_payload', 'partial'] %}
        count(*) filter (where '{{ flag }}' = any(quality_flags)) as n_{{ flag }}{{ ',' if not loop.last }}
        {%- endfor %}
    from {{ ref('fact_response') }}
    group by 1, 2, 3
),

held as (
    select
        (q.first_detected_at at time zone '{{ var("timezone") }}')::date as quality_date,
        q.survey_key,
        l.source_system,
        count(distinct l.response_key) as n_quarantined
    from {{ ref('rejected_records') }} as q
    inner join {{ ref('int_response_latest') }} as l on l.latest_event_id = q.event_id
    where q.grain = 'response' and q.severity = 'block' and q.survey_key is not null
    group by 1, 2, 3
)

select
    md5(quality_date::text || '|' || survey_key || '|' || source_system) as quality_key,
    quality_date,
    survey_key,
    source_system,
    coalesce(n_responses, 0) as n_responses,
    coalesce(n_reportable, 0) as n_reportable,
    {%- for flag in ['bot_honeypot', 'bot_speed', 'speeder', 'straightliner', 'duplicate_superseded',
                     'duplicate_payload', 'partial'] %}
    coalesce(n_{{ flag }}, 0) as n_{{ flag }},
    {%- endfor %}
    coalesce(n_quarantined, 0) as n_quarantined
from responses
full join held using (quality_date, survey_key, source_system)
