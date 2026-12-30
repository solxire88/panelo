-- study totals summed from the daily disposition mart equal a direct count (brief 3.6)
with mart as (
    select study_key, sum(n_responses) as n from {{ ref('mart_field_disposition') }} group by 1
),

fact as (
    select study_key, count(*) as n from {{ ref('fact_response') }} where study_key is not null group by 1
)

select study_key, mart.n as in_mart, fact.n as in_fact
from mart full join fact using (study_key)
where coalesce(mart.n, 0) <> coalesce(fact.n, 0)
