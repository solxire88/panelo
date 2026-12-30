-- Attribute ratings per study x product x sample source x attribute: counts and sums only (never a mean).
select
    md5(r.study_key || '|' || r.product_code || '|' || coalesce(r.sample_source, '') || '|' || q.attribute)
        as score_key,
    r.study_key,
    r.product_code,
    p.product_label,
    coalesce(r.sample_source, 'unknown') as sample_source,
    q.attribute,
    count(*) as n_rating,
    sum(a.answer_value_numeric)::numeric as rating_sum,
    sum(a.answer_value_numeric * a.answer_value_numeric)::numeric as rating_sumsq
from {{ ref('fact_response') }} as r
inner join {{ ref('fact_answer') }} as a on a.response_key = r.response_key
inner join {{ ref('dim_question') }} as q on q.question_version_key = a.question_version_key
left join {{ ref('dim_product') }} as p on p.study_key = r.study_key and p.product_code = r.product_code
where r.is_reportable and r.study_key is not null and r.product_code is not null
  and q.attribute is not null and q.question_type <> 'jar' and a.answer_value_numeric is not null
group by r.study_key, r.product_code, p.product_label, r.sample_source, q.attribute
