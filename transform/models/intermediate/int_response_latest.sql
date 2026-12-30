-- One row per response: its newest event. Formbricks answers are cumulative (recorded in task 6), so the
-- newest event already holds every answer. Newest = latest source_event_at, then received_at, then
-- event_id. Older events stay in staging; this is the version the core layer reads.
with ranked as (
    select
        e.*,
        row_number() over w as version_rank,
        count(*) over (partition by source_system, source_instance, source_survey_id, source_response_id)
            as event_count,
        min(received_at) over (partition by source_system, source_instance, source_survey_id, source_response_id)
            as first_received_at,
        max(received_at) over (partition by source_system, source_instance, source_survey_id, source_response_id)
            as last_received_at
    from {{ ref('stg_events') }} as e
    window w as (
        partition by source_system, source_instance, source_survey_id, source_response_id
        order by source_event_at desc nulls last, received_at desc, event_id desc
    )
)

select
    md5(source_system || '|' || source_instance || '|' || source_survey_id || '|' || source_response_id)
        as response_key,
    event_id as latest_event_id,
    source_system,
    source_instance,
    source_survey_id,
    source_response_id,
    event_type as latest_event_type,
    is_finished,
    response_created_at,
    response_updated_at,
    language,
    device_type,
    event_count,
    first_received_at,
    last_received_at
from ranked
where version_rank = 1
