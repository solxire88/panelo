-- Reportable completes per quota cell against `study.quotas`. `n_complete_24h` counts the 24 hours before the
-- study's latest submission (not before "now"), so a rebuild gives the same rows (SC4).
with latest as (
    select distinct on (survey_key) config -> 'study' as study
    from {{ source('meta', 'survey_config_version') }}
    order by survey_key, loaded_at desc, config_version_id desc
),

targets as (
    select study ->> 'study_key' as study_key, q.key as quota_cell, max(q.value::int) as target
    from latest
    cross join lateral jsonb_each_text(coalesce(study -> 'quotas', '{}'::jsonb)) as q (key, value)
    where study ->> 'study_key' is not null
    group by 1, 2
),

completes as (
    select
        r.study_key,
        coalesce(r.quota_cell, 'unknown') as quota_cell,
        r.submitted_at,
        max(r.submitted_at) over (partition by r.study_key) as study_latest
    from {{ ref('fact_response') }} as r
    where r.study_key is not null and r.is_finished and r.is_reportable
      and exists (
          select 1 from {{ ref('fact_answer') }} as a
          where a.response_key = r.response_key and a.question_key = 'overall_liking'
      )
),

counted as (
    select
        study_key,
        quota_cell,
        count(*) as n_complete,
        count(*) filter (where submitted_at > study_latest - interval '24 hours') as n_complete_24h
    from completes
    group by 1, 2
)

select
    md5(study_key || '|' || quota_cell) as quota_key,
    study_key,
    quota_cell,
    t.target,
    coalesce(c.n_complete, 0) as n_complete,
    coalesce(c.n_complete_24h, 0) as n_complete_24h
from targets as t
full join counted as c using (study_key, quota_cell)
