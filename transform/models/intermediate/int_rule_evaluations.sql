-- One row per failed rule, per response or per answer, evaluated on each response's latest version.
-- Severity 'block' at response grain HOLDS the response (it leaves core and the marts); at answer grain it
-- excludes only that answer; 'warn' flags and keeps. The detail never holds respondent content: field ids,
-- question keys and counts only. Dates are compared on the local calendar date (deployment timezone).
with field_dates as (
    select distinct on (survey_key)
        survey_key,
        (config #>> '{study,field_start}')::date as field_start,
        (config #>> '{study,field_end}')::date as field_end
    from {{ source('meta', 'survey_config_version') }}
    order by survey_key, loaded_at desc, config_version_id desc
),

first_dates as (
    select survey_key, min(effective_from) as first_date
    from {{ source('meta', 'question_version') }}
    group by survey_key
),

latest as (
    select
        l.response_key,
        l.latest_event_id as event_id,
        l.first_received_at,
        l.last_received_at,
        l.response_updated_at,
        d.survey_key,
        d.study_key,
        d.product_code,
        ((l.response_updated_at at time zone '{{ var("timezone") }}')::date) as submitted_date
    from {{ ref('int_response_latest') }} as l
    left join {{ ref('int_response_design') }} as d on d.response_key = l.response_key
),

response_rules as (
    -- R001: the response's fields map to no configured survey
    select response_key, event_id, survey_key, 'R001_unknown_survey' as rule_code, 'block' as severity,
        'response' as grain, null::text as source_field_id, first_received_at,
        '{}'::jsonb as detail
    from latest
    where survey_key is null

    union all

    -- R020: submitted more than 10 minutes after we received it (a clock that cannot be trusted)
    select response_key, event_id, survey_key, 'R020_future_timestamp', 'block', 'response', null,
        first_received_at,
        jsonb_build_object('minutes_ahead', round(extract(epoch from (
            response_updated_at - last_received_at)) / 60))
    from latest
    where survey_key is not null and response_updated_at > last_received_at + interval '10 minutes'

    union all

    -- R021: submitted before the survey's first question wording existed (accepted, flagged)
    select l.response_key, l.event_id, l.survey_key, 'R021_before_survey_start', 'warn', 'response', null,
        l.first_received_at,
        jsonb_build_object('days_before', f.first_date - l.submitted_date)
    from latest as l
    inner join first_dates as f on f.survey_key = l.survey_key
    where l.submitted_date < f.first_date

    union all

    -- R022: outside the study's field dates (accepted, flagged)
    select l.response_key, l.event_id, l.survey_key, 'R022_outside_field_dates', 'warn', 'response', null,
        l.first_received_at,
        jsonb_build_object('before_start', l.submitted_date < f.field_start)
    from latest as l
    inner join field_dates as f on f.survey_key = l.survey_key
    where l.submitted_date < f.field_start or l.submitted_date > f.field_end

    union all

    -- R023: the product code is missing or not one of the study's products
    select l.response_key, l.event_id, l.survey_key, 'R023_unknown_product', 'block', 'response', null,
        l.first_received_at,
        jsonb_build_object('product_code_present', l.product_code is not null)
    from latest as l
    where l.survey_key is not null and l.study_key is not null
      and not exists (
          select 1 from {{ ref('dim_product') }} as p
          where p.study_key = l.study_key and p.product_code = l.product_code
      )
),

answer_rules as (
    select
        l.response_key, l.event_id, l.survey_key,
        case a.parse_status when 'unmapped_label' then 'R012_unmapped_label' else 'R010_unmapped_field' end
            as rule_code,
        case a.parse_status when 'unmapped_label' then 'block' else 'warn' end as severity,
        'answer' as grain,
        a.source_field_id,
        l.first_received_at,
        case a.parse_status
            when 'unmapped_label' then jsonb_build_object('question_key', a.question_key,
                'scale_key', a.scale_key)
            else jsonb_build_object('source_field_id', a.source_field_id)
        end as detail
    from latest as l
    inner join {{ ref('int_answers_mapped') }} as a on a.event_id = l.event_id
    where a.parse_status in ('unmapped_label', 'unmapped')
)

select
    md5(event_id::text || '|' || coalesce(source_field_id, '') || '|' || rule_code) as rejection_key,
    response_key, event_id, survey_key, grain, source_field_id, rule_code, severity, detail,
    first_received_at
from (select * from response_rules union all select * from answer_rules) as evaluations
