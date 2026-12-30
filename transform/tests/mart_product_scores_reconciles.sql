-- The mart must account for every overall-liking answer of a response that has a study and a product,
-- and the per-score counts must add up to the same n.
with direct as (
    select count(*) as n
    from {{ ref('fact_answer') }} as a
    inner join {{ ref('fact_response') }} as r on r.response_key = a.response_key
    where a.question_key = 'overall_liking' and a.answer_value_numeric is not null
      and r.study_key is not null and r.product_code is not null and r.is_reportable
),

scores as (
    select
        coalesce(sum(n_liking), 0) as n,
        coalesce(sum({% for score in range(1, 10) %}n_liking_score_{{ score }}{% if not loop.last %} + {% endif %}{% endfor %}), 0) as by_score
    from {{ ref('mart_product_scores') }}
)

select direct.n as direct_n, scores.n as mart_n, scores.by_score as mart_by_score
from direct, scores
where direct.n <> scores.n or direct.n <> scores.by_score
