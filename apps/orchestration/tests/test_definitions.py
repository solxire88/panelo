from typing import Any

import dagster as dg

from orchestration.definitions import defs, transform_15min

MODELS = {
    ("staging", "stg_events"),
    ("staging", "stg_answers_long"),
    ("intermediate", "int_response_latest"),
    ("intermediate", "int_answers_mapped"),
    ("core", "fact_answer"),
    ("core", "dim_survey"),
    ("core", "dim_respondent"),
    ("intermediate", "int_response_design"),
    ("intermediate", "int_quality_signals"),
    ("core", "fact_answer_text"),
    ("core", "dim_question"),
    ("intermediate", "int_rule_evaluations"),
    ("intermediate", "int_event_outcome"),
    ("quarantine", "rejected_records"),
    ("core", "dim_product"),
    ("core", "dim_study"),
    ("core", "dim_sample_source"),
    ("intermediate", "int_screening"),
    ("core", "fact_response"),
    ("marts", "mart_attribute_scores"),
    ("marts", "mart_jar_penalty"),
    ("marts", "mart_field_disposition"),
    ("marts", "mart_quota_progress"),
    ("marts", "mart_question_dropoff"),
    ("marts", "mart_response_quality_daily"),
    ("marts", "mart_product_scores"),
    ("marts", "mart_survey_index"),
}
GATE = ("raw", "response_event")  # the age and consent gate: an asset, not an external source
SOURCES = {
    ("privacy", "event_respondent"),
    ("meta", "survey_config_version"),
    ("meta", "field_map"),
    ("meta", "question_version"),
    ("meta", "scale_label_map"),
    ("meta", "purged_response_count"),
}


def keys(graph: Any) -> set[tuple[str, ...]]:
    return {tuple(k.path) for k in graph.get_all_asset_keys()}


def test_asset_keys_mirror_schema_and_table() -> None:
    found = keys(defs.resolve_asset_graph())
    assert found >= MODELS
    assert found >= SOURCES
    assert GATE in found
    assert ("meta", "pipeline_run") in found  # the run recorder


def test_sources_are_external_and_models_are_executable() -> None:
    graph = defs.resolve_asset_graph()
    for schema, table in SOURCES:
        assert not graph.get(dg.AssetKey([schema, table])).is_executable
    for schema, table in MODELS:
        assert graph.get(dg.AssetKey([schema, table])).is_executable


def test_lineage_runs_from_raw_to_the_fact_table() -> None:
    graph = defs.resolve_asset_graph()
    upstream = graph.get(dg.AssetKey(["core", "fact_answer"])).parent_keys
    assert dg.AssetKey(["intermediate", "int_answers_mapped"]) in upstream
    assert dg.AssetKey(["intermediate", "int_response_latest"]) in upstream
    assert (
        dg.AssetKey(["raw", "response_event"])
        in graph.get(dg.AssetKey(["staging", "stg_events"])).parent_keys
    )


def test_the_gate_is_upstream_of_every_model_and_executable() -> None:
    """No transform can run before the age and consent gate: it is the root of the lineage."""
    graph = defs.resolve_asset_graph()
    gate = dg.AssetKey(list(GATE))
    assert graph.get(gate).is_executable
    assert graph.get(gate).parent_keys == set()
    config_only = {
        ("core", "dim_survey"),
        ("core", "dim_product"),
        ("core", "dim_question"),
        ("core", "dim_study"),
        ("core", "dim_sample_source"),
    }  # built from YAML, no responses
    for schema, table in MODELS - config_only:
        key = dg.AssetKey([schema, table])
        assert gate in graph.get_ancestor_asset_keys(key), (schema, table)
    for schema, table in config_only:
        assert gate not in graph.get_ancestor_asset_keys(dg.AssetKey([schema, table]))


def test_the_recorder_runs_after_the_fact_table() -> None:
    graph = defs.resolve_asset_graph()
    recorder = graph.get(dg.AssetKey(["meta", "pipeline_run"]))
    assert dg.AssetKey(["core", "fact_answer"]) in recorder.parent_keys


def test_the_job_is_tagged_for_the_single_run_queue() -> None:
    assert transform_15min.tags == {"queue": "transform"}
    job = defs.resolve_job_def("transform_15min")
    selected = {tuple(k.path) for k in job.asset_layer.executable_asset_keys}
    assert MODELS | {("meta", "pipeline_run"), ("quality", "soda_contracts"), GATE} == selected


def test_sensors_run_by_default_and_tick_every_minute() -> None:
    sensors = {s.name: s for s in defs.sensors or []}
    assert set(sensors) == {"transform_sensor", "record_failed_runs", "erasure_sensor"}
    assert sensors["transform_sensor"].default_status == dg.DefaultSensorStatus.RUNNING
    assert sensors["transform_sensor"].minimum_interval_seconds == 60
    assert sensors["record_failed_runs"].default_status == dg.DefaultSensorStatus.RUNNING
    assert sensors["erasure_sensor"].default_status == dg.DefaultSensorStatus.RUNNING
    assert sensors["erasure_sensor"].minimum_interval_seconds == 60


def test_erasure_shares_the_transform_queue_so_the_two_never_overlap() -> None:
    """Both jobs carry queue=transform and dagster.yaml allows one such run at a time."""
    erasure = defs.resolve_job_def("erasure")
    assert erasure.tags == {"queue": "transform"}
    assert transform_15min.tags == erasure.tags
    graph = defs.resolve_asset_graph()
    asset = graph.get(dg.AssetKey(["privacy", "erasure"]))
    assert asset.is_executable
    assert {tuple(k.path) for k in erasure.asset_layer.executable_asset_keys} == {
        ("privacy", "erasure")
    }
