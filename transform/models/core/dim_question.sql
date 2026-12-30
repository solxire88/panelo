-- Slowly changing dimension type 2, built from config, not from dbt snapshots (brief C5, ADR 0005): one row
-- per question wording era. `meta.question_version` is re-flattened from the latest config of each survey, which
-- carries the whole dated history, so a full rebuild gives the same rows. valid_to is exclusive.
select
    md5(survey_key || '|' || question_key || '|' || version_no::text) as question_version_key,
    survey_key,
    question_key,
    version_no,
    effective_from as valid_from,
    coalesce(effective_to, date '9999-12-31') as valid_to,
    effective_to is null as is_current,
    question_type,
    metric,
    scale_key,
    attribute,
    position,
    is_conditional,
    label_en,
    label_fr,
    comparability_group
from {{ source('meta', 'question_version') }}
