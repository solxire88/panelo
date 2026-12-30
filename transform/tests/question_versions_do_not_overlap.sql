-- Two versions of one question never cover the same day.
select a.survey_key, a.question_key, a.version_no, b.version_no as other_version_no
from {{ ref('dim_question') }} as a
inner join {{ ref('dim_question') }} as b
    on a.survey_key = b.survey_key and a.question_key = b.question_key and a.version_no < b.version_no
where a.valid_from < b.valid_to and b.valid_from < a.valid_to
