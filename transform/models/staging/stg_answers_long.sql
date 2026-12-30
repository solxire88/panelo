{{
    config(
        materialized='incremental',
        incremental_strategy='delete+insert',
        unique_key='answer_event_key',
        on_schema_change='append_new_columns',
    )
}}

-- One row per event x field: every key of the answers object, exactly as sent. Staging knows nothing
-- about the survey config; int_answers_mapped decides what each field means.
select
    md5(e.event_id::text || '|' || a.key) as answer_event_key,
    e.event_id,
    e.received_at,
    e.screened_at,
    e.source_system,
    e.source_instance,
    e.source_survey_id,
    e.source_response_id,
    a.key as source_field_id,
    a.value as raw_value,
    case jsonb_typeof(a.value)
        when 'string' then a.value #>> '{}'
        when 'null' then null
        else a.value::text
    end as raw_value_text
from {{ ref('stg_events') }} as e
cross join lateral jsonb_each(e.answers) as a (key, value)
{% if is_incremental() %}
where e.screened_at > (
    select coalesce(max(t.screened_at), '1970-01-01'::timestamptz) - interval '15 minutes'
    from {{ this }} as t
)
{% endif %}
