-- One row per pseudonymous respondent: the keyed hash made by the gate, never the identifier. Counts
-- people across responses without being able to name them. Analysis only: never contact or targeting.
select
    r.respondent_key,
    min(r.identity_basis) as identity_basis,
    min(r.identity_basis) = 'anonymous' as is_anonymous,
    min(r.key_version) as key_version,
    min(e.received_at) as first_seen_at,
    max(e.received_at) as last_seen_at,
    count(distinct e.source_response_id) as response_count
from {{ source('privacy', 'event_respondent') }} as r
inner join {{ ref('stg_events') }} as e on e.event_id = r.event_id
group by r.respondent_key
