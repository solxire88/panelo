-- Exactly one outcome for every screened raw event (success criterion SC6):
--   quarantined  the event's response is held by a blocking response-level rule (even older versions)
--   superseded   a newer event of the same response replaced it (answers are cumulative)
--   accepted     the newest event of a response that is not held
-- Events the gate deleted (minors, refusals, erased people) are not in raw any more; their only trace is the
-- daily count in meta.purged_response_count. The test raw_events_fully_accounted compares this model with raw.
with held as (
    select distinct response_key
    from {{ ref('int_rule_evaluations') }}
    where grain = 'response' and severity = 'block'
)

select
    e.event_id,
    e.source_system,
    e.source_instance,
    e.source_survey_id,
    e.source_response_id,
    e.received_at,
    e.screened_at,
    case
        when held.response_key is not null then 'quarantined'
        when l.latest_event_id <> e.event_id then 'superseded'
        else 'accepted'
    end as outcome
from {{ ref('stg_events') }} as e
inner join {{ ref('int_response_latest') }} as l
    on l.response_key = md5(e.source_system || '|' || e.source_instance || '|' || e.source_survey_id || '|' || e.source_response_id)
left join held on held.response_key = l.response_key
