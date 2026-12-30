-- One row per survey and the name of its wide mart. The post-hook builds those tables (macro pivot_survey),
-- so onboarding a survey needs no new model.
-- depends_on: {{ ref('fact_response') }}
-- depends_on: {{ ref('fact_answer') }}
{{ config(post_hook="{{ build_wide_marts() }}") }}

select distinct
    survey_key,
    'mart_survey__' || survey_key as table_name
from {{ source('meta', 'question_version') }}
