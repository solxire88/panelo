{{
    config(
        materialized='incremental',
        incremental_strategy='delete+insert',
        unique_key='event_id',
        on_schema_change='append_new_columns',
    )
}}

-- One row per raw event of any source. Every source writes the same envelope into raw (webhooks as Formbricks sends
-- it, the pull connectors, Google Forms and file uploads build it on the way in; ADR 0016): the envelope parsed into columns, the answers kept as one jsonb
-- object (they hold the survey answers AND the hidden fields; stg_answers_long separates them), minus the
-- identity fields.
--
-- Only events the age and consent gate has screened ('passed' or 'not_regulated') are read: nothing
-- unscreened, and nothing the gate deleted, ever reaches a transform. The incremental cursor is
-- screened_at, not received_at: a response can pass hours after its first event arrived, and its old
-- events must still be picked up.
select
    e.event_id,
    e.source_system,
    e.source_instance,
    e.source_survey_id,
    e.source_response_id,
    e.source_event_id,
    e.event_type,
    e.received_at,
    e.screen_state,
    e.screened_at,
    e.source_event_at,
    (e.payload #>> '{data,finished}')::boolean as is_finished,
    (e.payload #>> '{data,createdAt}')::timestamptz as response_created_at,
    (e.payload #>> '{data,updatedAt}')::timestamptz as response_updated_at,
    e.payload #>> '{data,language}' as language,
    e.payload #>> '{data,meta,userAgent,device}' as device_type,
    -- the identity fields (config role 'pii', e.g. the panelist id) are removed here: they were hashed by
    -- the gate into privacy.event_respondent and must not reach any analysis table
    coalesce(e.payload #> '{data,data}', '{}'::jsonb) - coalesce(
        (
            select array_agg(f.source_field_id)
            from {{ source('meta', 'field_map') }} as f
            where f.role = 'pii' and f.source_survey_id = e.source_survey_id
        ),
        '{}'::text[]
    ) as answers
from {{ source('raw', 'response_event') }} as e
where e.screen_state in ('passed', 'not_regulated')
{% if is_incremental() %}
  -- 15 minute overlap: a row committed out of order is still picked up (brief C10);
  -- delete+insert on event_id makes the re-read idempotent.
  and e.screened_at > (
      select coalesce(max(t.screened_at), '1970-01-01'::timestamptz) - interval '15 minutes'
      from {{ this }} as t
  )
{% endif %}
