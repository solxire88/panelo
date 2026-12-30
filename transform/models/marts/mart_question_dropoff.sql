-- Where respondents stop, per week x survey x question. A question is asked of a response if a wording of it
-- was valid on the submission date; conditional questions are left out. A response reached a question when it
-- finished or answered the previous asked question (or a later one); it dropped here when it stopped right
-- after that previous question.
with answered as (
    select r.latest_event_id as event_id, a.question_key
    from {{ ref('int_response_latest') }} as r
    inner join {{ ref('int_answers_mapped') }} as a on a.event_id = r.latest_event_id
    where a.field_role = 'answer' and a.parse_status in ('mapped', 'text')
),

asked as (
    select
        r.response_key,
        r.survey_key,
        date_trunc('week', r.submitted_date)::date as week,
        r.is_finished,
        q.question_key,
        q.position,
        a.question_key is not null as is_answered
    from {{ ref('fact_response') }} as r
    inner join {{ ref('int_response_latest') }} as l on l.response_key = r.response_key
    inner join {{ ref('dim_question') }} as q
        on q.survey_key = r.survey_key and not q.is_conditional
        and r.submitted_date >= q.valid_from and r.submitted_date < q.valid_to
    left join answered as a on a.event_id = l.latest_event_id and a.question_key = q.question_key
),

ordered as (
    select
        *,
        max(position) filter (where is_answered) over (partition by response_key) as last_answered,
        lag(position) over (partition by response_key order by position) as previous_position
    from asked
)

select
    md5(week::text || '|' || survey_key || '|' || question_key) as dropoff_key,
    week,
    survey_key,
    question_key,
    min(position) as position,
    count(*) filter (where is_finished or previous_position is null
        or coalesce(last_answered, 0) >= previous_position) as n_reached,
    count(*) filter (where is_answered) as n_answered,
    count(*) filter (where not is_finished
        and coalesce(last_answered, 0) = coalesce(previous_position, 0)) as n_dropped_here
from ordered
group by 1, 2, 3, 4
