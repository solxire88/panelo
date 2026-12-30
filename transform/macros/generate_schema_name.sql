{#
  Use the configured schema name as is (staging, intermediate, core, marts), not dbt's default of
  "<target schema>_<custom schema>". The schemas are created by Alembic and owned by transform_rw.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- if custom_schema_name is none -%}
        {{ target.schema }}
    {%- else -%}
        {{ custom_schema_name | trim }}
    {%- endif -%}
{%- endmacro %}
