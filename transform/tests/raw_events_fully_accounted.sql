-- SC6: every screened raw event ends in exactly one outcome, and no outcome exists for an event that is not in
-- raw. Returns the offending events (none when the books balance).
with screened as (
    select event_id
    from {{ source('raw', 'response_event') }}
    where screen_state in ('passed', 'not_regulated')
),

outcomes as (
    select event_id, count(*) as n from {{ ref('int_event_outcome') }} group by event_id
)

select s.event_id, o.n as outcomes, 'no or several outcomes' as problem
from screened as s
left join outcomes as o on o.event_id = s.event_id
where o.n is distinct from 1

union all

select o.event_id, o.n, 'outcome for an event that is not in raw'
from outcomes as o
where o.event_id not in (select event_id from screened)
