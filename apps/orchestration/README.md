# orchestration

Dagster definitions for the survey pipeline. Business logic lives in plain Python packages and dbt;
this package stays a thin layer that wires them into assets, sensors and schedules (ADR 0001).
