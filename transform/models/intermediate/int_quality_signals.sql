-- One row per response (its latest version, not held by quarantine): the measurements behind the quality
-- flags, the flags themselves, and whether the response is reportable. The rules and their defaults are the
-- ones in the brief (3.5) and in `quality:` of the survey config; generator/quality.py applies the same rules
-- to the generated data, and tests/e2e/test_quality_flags.py compares the two (SC5).
--
--   bot_honeypot          the hidden honeypot field is not empty
--   bot_speed             finished in under `bot_speed.max_seconds` with `bot_speed.min_answers` or more answers
--   speeder               duration under `speeder.median_ratio` x the survey's median duration over the last
--                         30 days (needs `speeder.min_sample` finished responses, else `fallback_seconds`)
--   straightliner         `straightline.min_items` or more answers with the same value on one scale
--   duplicate_superseded  the same respondent_key completes the same survey again: every complete after the first
--   duplicate_payload     the same answers as an earlier complete, within `duplicate_payload_window_minutes`;
--                         only for responses with `duplicate_payload_min_answers` or more answers, because a short
--                         questionnaire repeats by chance
--   partial               not finished
-- A complete is a finished response that answered overall liking. Free text counts in the payload hash.
with config as (
    select distinct on (survey_key)
        survey_key,
        config -> 'quality' as q
    from {{ source('meta', 'survey_config_version') }}
    order by survey_key, loaded_at desc, config_version_id desc
),

base as (
    select d.*
    from {{ ref('int_response_design') }} as d
    where d.response_key not in (
        select response_key from {{ ref('int_rule_evaluations') }} where grain = 'response' and severity = 'block'
    )
),

per_event as (
    select
        event_id,
        coalesce(bool_or(field_role = 'hidden' and question_key = 'honeypot'
            and nullif(btrim(raw_value_text), '') is not null), false) as honeypot_filled,
        coalesce(bool_or(field_role = 'answer' and parse_status in ('mapped', 'text')
            and question_key = 'overall_liking'), false) as has_liking,
        md5(string_agg(
            question_key || '=' || coalesce(answer_value_numeric::text, lower(btrim(raw_value_text))),
            '|' order by question_key
        ) filter (where field_role = 'answer' and parse_status in ('mapped', 'text'))) as answer_hash
    from {{ ref('int_answers_mapped') }}
    group by event_id
),

same_value as (
    select event_id, max(n) as straightline_max
    from (
        select event_id, scale_key, answer_value_numeric, count(*) as n
        from {{ ref('int_answers_mapped') }}
        where parse_status = 'mapped'
        group by event_id, scale_key, answer_value_numeric
    ) as t
    group by event_id
),

signals as (
    select
        b.response_key,
        b.survey_key,
        b.respondent_key,
        b.is_finished,
        b.answered_count,
        b.response_created_at,
        b.response_updated_at,
        case when b.is_finished
            then extract(epoch from (b.response_updated_at - b.response_created_at))::numeric
        end as duration_seconds,
        p.honeypot_filled,
        coalesce(s.straightline_max, 0) as straightline_max,
        p.answer_hash,
        (b.is_finished and p.has_liking) as is_complete,
        (b.is_finished and p.has_liking
            and b.answered_count >= coalesce((c.q #>> '{duplicate_payload_min_answers}')::int, 8)) as is_payload_candidate,
        max(b.response_created_at) over (partition by b.survey_key) as newest_created_at
    from base as b
    inner join per_event as p on p.event_id = b.latest_event_id
    left join same_value as s on s.event_id = b.latest_event_id
    left join config as c on c.survey_key = b.survey_key
),

medians as (
    select
        survey_key,
        count(*) as n_finished,
        percentile_cont(0.5) within group (order by duration_seconds) as median_seconds
    from signals
    where is_finished and response_created_at >= newest_created_at - interval '30 days'
    group by survey_key
),

ranked as (
    select
        s.*,
        case when s.is_complete and s.respondent_key is not null then
            row_number() over (
                partition by s.survey_key, s.respondent_key
                order by s.response_updated_at, s.response_key
            )
        end as complete_rank,
        case when s.is_payload_candidate then
            lag(s.response_created_at) over (
                partition by s.survey_key, s.answer_hash
                order by s.response_created_at, s.response_key
            )
        end as previous_same_payload_at
    from signals as s
),

scored as (
    select
        r.*,
        coalesce((c.q #>> '{bot_speed,max_seconds}')::numeric, 5) as bot_speed_max_seconds,
        coalesce((c.q #>> '{bot_speed,min_answers}')::int, 3) as bot_speed_min_answers,
        coalesce((c.q #>> '{straightline,min_items}')::int, 4) as straightline_min_items,
        coalesce((c.q #>> '{duplicate_payload_window_minutes}')::numeric, 10) as payload_window_minutes,
        case
            when coalesce(m.n_finished, 0) >= coalesce((c.q #>> '{speeder,min_sample}')::int, 50)
                then coalesce((c.q #>> '{speeder,median_ratio}')::numeric, 0.33) * m.median_seconds
            else coalesce((c.q #>> '{speeder,fallback_seconds}')::numeric, 20)
        end as speeder_threshold_seconds,
        case when c.q ? 'excluded_flags'
            then array(select jsonb_array_elements_text(c.q -> 'excluded_flags'))
            else array['bot_honeypot', 'bot_speed', 'speeder', 'duplicate_superseded', 'duplicate_payload']
        end as excluded_flags
    from ranked as r
    left join config as c on c.survey_key = r.survey_key
    left join medians as m on m.survey_key = r.survey_key
)

select
    response_key,
    duration_seconds,
    speeder_threshold_seconds,
    straightline_max,
    complete_rank,
    previous_same_payload_at,
    array_remove(array[
        case when honeypot_filled then 'bot_honeypot' end,
        case when duration_seconds < bot_speed_max_seconds and answered_count >= bot_speed_min_answers
            then 'bot_speed' end,
        case when duration_seconds < speeder_threshold_seconds then 'speeder' end,
        case when straightline_max >= straightline_min_items then 'straightliner' end,
        case when complete_rank > 1 then 'duplicate_superseded' end,
        case when response_created_at - previous_same_payload_at <= payload_window_minutes * interval '1 minute'
            then 'duplicate_payload' end,
        case when not is_finished then 'partial' end
    ], null) as quality_flags,
    excluded_flags
from scored
