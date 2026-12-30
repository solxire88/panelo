-- The records that currently fail a rule. DERIVED state: fix the config or the source and the next run drops
-- the row and accepts the record. A response-grain 'block' holds the response out of core and the marts;
-- an answer-grain 'block' excludes only that answer; 'warn' keeps the record and shows schema drift.
select
    e.rejection_key,
    e.event_id,
    e.survey_key,
    e.grain,
    e.source_field_id,
    e.rule_code,
    e.severity,
    e.detail,
    e.first_received_at as first_detected_at,
    l.last_received_at as last_detected_at  -- never the clock: a rebuild must give the same rows (SC4)
from {{ ref('int_rule_evaluations') }} as e
inner join {{ ref('int_response_latest') }} as l on l.response_key = e.response_key
