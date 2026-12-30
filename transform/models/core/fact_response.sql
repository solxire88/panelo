-- One row per response (its latest version) that is not held by quarantine: who in the design it belongs to
-- and how it went. The panelist id is not here (see int_response_design); respondent_key is its keyed hash.
select
    d.response_key,
    d.survey_key,
    d.study_key,
    d.source_system,
    d.source_response_id,
    d.respondent_key,
    d.sample_source,
    d.product_code,
    d.quota_cell,
    d.region,
    s.smoker_type,
    s.is_qualified,
    d.response_created_at as started_at,
    d.response_updated_at as submitted_at,
    (d.response_updated_at at time zone '{{ var("timezone") }}')::date as submitted_date,
    d.is_finished,
    d.answered_count,
    d.language,
    d.device_type,
    d.event_count,
    d.first_received_at,
    d.last_received_at,
    q.duration_seconds,
    q.quality_flags,
    not (q.quality_flags && q.excluded_flags) as is_reportable
from {{ ref('int_response_design') }} as d
inner join {{ ref('int_quality_signals') }} as q on q.response_key = d.response_key
left join {{ ref('int_screening') }} as s on s.response_key = d.response_key
where d.response_key not in (
    select response_key from {{ ref('int_rule_evaluations') }} where grain = 'response' and severity = 'block'
)
