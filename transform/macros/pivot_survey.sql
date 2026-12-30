{#
  Wide marts, one per survey: marts.mart_survey__<survey_key>, one row per response and one column per
  question key (brief section 3.6). The columns come from meta.question_version at run time, so a new survey
  gets its table with no new SQL (goal G5), and a renamed field keeps its column because the key is stable.
  A removed question keeps its column. Scaled questions are numbers, choices are the source label; free text
  is never here (see core.fact_answer_text).

  pivot_survey(survey_key) builds one table; build_wide_marts() builds all of them and is the post-hook of
  marts.mart_survey_index, which is why that model declares its refs.
#}
{% macro wide_mart_name(survey_key) -%}mart_survey__{{ survey_key }}{%- endmacro %}

{% macro pivot_survey(survey_key) %}
    {%- set columns = run_query(
        "select question_key, bool_or(scale_key is not null) as scaled, min(position) as position "
        ~ "from " ~ source('meta', 'question_version') ~ " where survey_key = '" ~ survey_key ~ "' "
        ~ "and question_type <> 'free_text' group by question_key order by 3, 1"
    ) %}
    drop table if exists {{ this.schema }}.{{ wide_mart_name(survey_key) }};
    create table {{ this.schema }}.{{ wide_mart_name(survey_key) }} as
    select
        r.response_key,
        r.study_key,
        r.product_code,
        r.sample_source,
        r.quota_cell,
        r.region,
        r.language,
        r.submitted_date,
        r.is_finished,
        r.is_reportable,
        r.quality_flags
        {%- for row in columns.rows %},
        max({{ 'a.answer_value_numeric' if row['scaled'] else 'a.answer_value_text' }})
            filter (where a.question_key = '{{ row['question_key'] }}') as {{ adapter.quote(row['question_key']) }}
        {%- endfor %}
    from {{ ref('fact_response') }} as r
    left join {{ ref('fact_answer') }} as a on a.response_key = r.response_key
    where r.survey_key = '{{ survey_key }}'
    group by r.response_key, r.study_key, r.product_code, r.sample_source, r.quota_cell, r.region,
        r.language, r.submitted_date, r.is_finished, r.is_reportable, r.quality_flags;
{% endmacro %}

{% macro build_wide_marts() %}
    {%- if execute %}
        {%- set surveys = run_query("select distinct survey_key from " ~ source('meta', 'question_version') ~ " order by 1") %}
        {%- for row in surveys.rows %}
            {{ pivot_survey(row['survey_key']) }}
        {%- endfor %}
    {%- endif %}
{% endmacro %}
