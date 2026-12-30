-- One row per study, from the latest config's `study` block of its surveys (the newest load wins).
select distinct on (study ->> 'study_key')
    study ->> 'study_key' as study_key,
    study ->> 'client' as client,
    study ->> 'category' as category,
    study ->> 'methodology' as methodology,
    (study ->> 'field_start')::date as field_start,
    (study ->> 'field_end')::date as field_end,
    (study ->> 'target_completes')::int as target_completes
from (
    select distinct on (survey_key) survey_key, loaded_at, config -> 'study' as study
    from {{ source('meta', 'survey_config_version') }}
    order by survey_key, loaded_at desc, config_version_id desc
) as latest
where study ->> 'study_key' is not null
order by study ->> 'study_key', loaded_at desc
