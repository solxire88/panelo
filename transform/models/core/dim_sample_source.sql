-- One row per panel sample source named by a study. (The config holds only the source code; provider name
-- and country are not modelled.)
with latest as (
    select distinct on (survey_key) survey_key, config -> 'study' as study
    from {{ source('meta', 'survey_config_version') }}
    order by survey_key, loaded_at desc, config_version_id desc
)

select distinct
    md5((study ->> 'study_key') || '|' || code) as sample_source_key,
    study ->> 'study_key' as study_key,
    code as sample_source
from latest
cross join lateral jsonb_array_elements_text(coalesce(study -> 'sample_sources', '[]'::jsonb)) as s (code)
where study ->> 'study_key' is not null
