-- Product scores for the dashboard: one row per study x product x sample source x quota cell.
-- ONLY additive counts and sums are stored (n, sum, sum of squares, top-2-box counts), so Superset can
-- recompute means and spreads at any grain and a mean is never averaged over means. Small-cell
-- suppression (n < 30) is applied in the Superset metrics, not here, so totals stay correct.
-- n_liking_score_1..9 count the responses giving each overall-liking score (the distribution chart);
-- they add up to n_liking, so the same n is the reporting base for every metric.
with per_response as (
    select
        r.response_key,
        r.study_key,
        r.product_code,
        r.sample_source,
        r.quota_cell,
        max(a.answer_value_numeric) filter (where a.question_key = 'overall_liking') as liking,
        max(a.answer_value_numeric) filter (where a.question_key = 'purchase_intent') as purchase_intent
    from {{ ref('fact_response') }} as r
    inner join {{ ref('fact_answer') }} as a on a.response_key = r.response_key
    where r.study_key is not null and r.product_code is not null
        and r.is_reportable  -- bots, speeders and duplicates are not counted (quality flags, brief 3.5)
    group by r.response_key, r.study_key, r.product_code, r.sample_source, r.quota_cell
)

select
    md5(p.study_key || '|' || p.product_code || '|' || coalesce(p.sample_source, '') || '|' || coalesce(p.quota_cell, ''))
        as score_key,
    p.study_key,
    p.product_code,
    d.product_label,
    d.is_benchmark,
    coalesce(p.sample_source, 'unknown') as sample_source,
    coalesce(p.quota_cell, 'unknown') as quota_cell,
    count(*) as n_responses,
    count(p.liking) as n_liking,
    coalesce(sum(p.liking), 0)::numeric as liking_sum,
    coalesce(sum(p.liking * p.liking), 0)::numeric as liking_sumsq,
    count(*) filter (where p.liking >= 8) as liking_top2_n,
    {%- for score in range(1, 10) %}
    count(*) filter (where p.liking = {{ score }}) as n_liking_score_{{ score }},
    {%- endfor %}
    count(p.purchase_intent) as n_purchase_intent,
    count(*) filter (where p.purchase_intent >= 4) as pi_top2_n
from per_response as p
left join {{ ref('dim_product') }} as d on d.study_key = p.study_key and d.product_code = p.product_code
group by p.study_key, p.product_code, d.product_label, d.is_benchmark, p.sample_source, p.quota_cell
