-- every JAR answer counted is in exactly one group
select penalty_key from {{ ref('mart_jar_penalty') }}
where n_total <> n_too_little + n_just_right + n_too_much
