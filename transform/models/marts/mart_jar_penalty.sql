-- JAR penalty (brief 3.6) per study x product x attribute: how many answered too little (1-2), just right (3)
-- and too much (4-5), and the sum of the overall liking of each group. Shares and penalties are computed from
-- these at query time. A response counts if it has both the JAR answer and the liking it is compared with
-- (`penalty_on`).
with config as (
    select distinct on (survey_key) survey_key, config -> 'questions' as questions
    from {{ source('meta', 'survey_config_version') }}
    order by survey_key, loaded_at desc, config_version_id desc
),

jar_questions as (
    select
        c.survey_key,
        q.question ->> 'key' as question_key,
        q.question ->> 'penalty_on' as penalty_on,
        coalesce(q.question ->> 'attribute', q.question ->> 'key') as attribute
    from config as c
    cross join lateral jsonb_array_elements(c.questions) as q (question)
    where q.question ->> 'type' = 'jar'
),

answered as (
    select
        r.study_key,
        r.product_code,
        j.attribute,
        jar.answer_value_numeric as jar,
        liking.answer_value_numeric as liking
    from {{ ref('fact_response') }} as r
    inner join {{ ref('fact_answer') }} as jar on jar.response_key = r.response_key
    inner join jar_questions as j on j.survey_key = jar.survey_key and j.question_key = jar.question_key
    inner join {{ ref('fact_answer') }} as liking
        on liking.response_key = r.response_key and liking.question_key = j.penalty_on
    where r.is_reportable and r.study_key is not null and r.product_code is not null
      and jar.answer_value_numeric is not null and liking.answer_value_numeric is not null
)

select
    md5(a.study_key || '|' || a.product_code || '|' || a.attribute) as penalty_key,
    a.study_key,
    a.product_code,
    p.product_label,
    a.attribute,
    count(*) as n_total,
    count(*) filter (where a.jar <= 2) as n_too_little,
    count(*) filter (where a.jar = 3) as n_just_right,
    count(*) filter (where a.jar >= 4) as n_too_much,
    coalesce(sum(a.liking) filter (where a.jar <= 2), 0)::numeric as liking_sum_too_little,
    coalesce(sum(a.liking) filter (where a.jar = 3), 0)::numeric as liking_sum_just_right,
    coalesce(sum(a.liking) filter (where a.jar >= 4), 0)::numeric as liking_sum_too_much
from answered as a
left join {{ ref('dim_product') }} as p on p.study_key = a.study_key and p.product_code = a.product_code
group by a.study_key, a.product_code, p.product_label, a.attribute
