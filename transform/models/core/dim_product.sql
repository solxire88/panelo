-- One row per product in a study, from the latest config's `study.products` (blind code -> brand).
-- The blind code is what respondents saw; the brand is for the agency's analysts.
select
    md5(s.study_key || '|' || p.key) as product_key,
    s.study_key,
    s.survey_key,
    p.key as product_code,
    p.value ->> 'brand' as brand,
    p.value ->> 'variant' as variant,
    coalesce((p.value ->> 'benchmark')::boolean, false) as is_benchmark,
    (p.value ->> 'brand') || ' ' || (p.value ->> 'variant') || ' (' || p.key || ')' as product_label
from {{ ref('dim_survey') }} as s
cross join lateral jsonb_each(
    coalesce(
        (
            select c.config #> '{study,products}'
            from {{ source('meta', 'survey_config_version') }} as c
            where c.survey_key = s.survey_key and c.config_sha256 = s.config_sha256
        ),
        '{}'::jsonb
    )
) as p (key, value)
where s.study_key is not null
