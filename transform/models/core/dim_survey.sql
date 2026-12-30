-- One row per survey, from the LATEST config loaded by `pipeline config load`.
select distinct on (survey_key)
    survey_key,
    config ->> 'display_name' as display_name,
    config ->> 'status' as status,
    coalesce((config ->> 'regulated')::boolean, false) as is_regulated,
    config #>> '{source,system}' as source_system,
    config #>> '{source,instance}' as source_instance,
    config #>> '{study,study_key}' as study_key,
    config_sha256 as config_sha256,
    loaded_at as config_loaded_at
from {{ source('meta', 'survey_config_version') }}
order by survey_key, loaded_at desc, config_version_id desc
