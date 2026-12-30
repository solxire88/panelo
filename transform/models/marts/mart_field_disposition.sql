-- Fieldwork per day x study x sample source. `screened` answered the qualification question; incidence is
-- qualified / screened. Responses deleted by the age and consent gate are only known per day and survey, so
-- they appear as their own rows (sample_source 'not_recorded') and are never part of `screened`. There is no
-- "over quota" state in the data.
with responses as (
    select
        r.submitted_date as field_date,
        r.study_key,
        coalesce(r.sample_source, 'unknown') as sample_source,
        count(*) as n_responses,
        count(r.is_qualified) as n_screened,
        count(*) filter (where r.is_qualified) as n_qualified,
        count(*) filter (where not r.is_qualified) as n_not_qualified,
        count(*) filter (where not r.is_finished) as n_partial,
        count(*) filter (where r.is_finished and r.is_reportable
            and exists (
                select 1 from {{ ref('fact_answer') }} as a
                where a.response_key = r.response_key and a.question_key = 'overall_liking'
            )) as n_complete,
        count(*) filter (where not r.is_reportable) as n_quality_removed
    from {{ ref('fact_response') }} as r
    where r.study_key is not null
    group by 1, 2, 3
),

purged as (
    select
        c.purge_date as field_date,
        s.study_key,
        'not_recorded' as sample_source,
        coalesce(sum(c.responses) filter (where c.reason = 'underage'), 0) as n_purged_underage,
        coalesce(sum(c.responses) filter (where c.reason = 'no_consent'), 0) as n_purged_no_consent,
        coalesce(sum(c.responses) filter (where c.reason = 'screener_incomplete'), 0) as n_purged_incomplete
    from {{ source('meta', 'purged_response_count') }} as c
    inner join {{ ref('dim_survey') }} as s on s.survey_key = c.survey_key
    where s.study_key is not null
    group by 1, 2
)

select
    md5(field_date::text || '|' || study_key || '|' || sample_source) as disposition_key,
    field_date,
    study_key,
    sample_source,
    coalesce(n_responses, 0) as n_responses,
    coalesce(n_screened, 0) as n_screened,
    coalesce(n_qualified, 0) as n_qualified,
    coalesce(n_not_qualified, 0) as n_not_qualified,
    coalesce(n_partial, 0) as n_partial,
    coalesce(n_complete, 0) as n_complete,
    coalesce(n_quality_removed, 0) as n_quality_removed,
    coalesce(n_purged_underage, 0) as n_purged_underage,
    coalesce(n_purged_no_consent, 0) as n_purged_no_consent,
    coalesce(n_purged_incomplete, 0) as n_purged_incomplete
from responses
full join purged using (field_date, study_key, sample_source)
