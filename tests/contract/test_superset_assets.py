"""The dashboard as code (infra/superset/assets) obeys the rules that protect respondents and keep it
reviewable. No database or Superset needed: these read the committed YAML."""

import importlib.util
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "infra" / "superset" / "assets"
WRAPPER = re.compile(
    r"^case when sum\((?P<base>\w+)\) >= (?P<threshold>\d+) then (?P<body>.+) end$", re.S
)


def load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def builder() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "build_assets", ROOT / "infra" / "superset" / "build_assets.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DATASETS = {p.stem: load(p) for p in (ASSETS / "datasets" / "warehouse").glob("*.yaml")}
CHARTS = {p.stem: load(p) for p in (ASSETS / "charts").glob("*.yaml")}
DASHBOARDS = [load(p) for p in sorted((ASSETS / "dashboards").glob("*.yaml"))]
DATABASE = load(ASSETS / "databases" / "warehouse.yaml")
MIN_CELL = builder().min_cell_size()


def test_the_committed_assets_are_what_the_generator_writes(tmp_path: Path) -> None:
    """Nobody hand-edits the YAML: change metrics.yml or build_assets.py and regenerate."""
    module = builder()
    module.ASSETS = tmp_path
    module.build()
    expected = {
        p.relative_to(tmp_path): p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.yaml")
    }
    committed = {
        p.relative_to(ASSETS): p.read_text(encoding="utf-8") for p in ASSETS.rglob("*.yaml")
    }
    assert committed == expected, "run `make superset-assets` and commit the result"


def test_the_reporting_minimum_is_at_least_30_for_the_regulated_study() -> None:
    assert MIN_CELL >= 30


@pytest.mark.parametrize("name", sorted(DATASETS))
def test_every_dataset_metric_is_wrapped_for_small_cell_suppression(name: str) -> None:
    metrics = DATASETS[name]["metrics"]
    assert metrics
    columns = {c["column_name"] for c in DATASETS[name]["columns"]}
    for metric in metrics:
        match = WRAPPER.match(metric["expression"].strip())
        assert match, (
            f"{metric['metric_name']} is not wrapped in `case when sum(n) >= N then ... end`"
        )
        assert int(match["threshold"]) == MIN_CELL, metric["metric_name"]
        assert match["base"] in columns, metric["metric_name"]


@pytest.mark.parametrize("name", sorted(DATASETS))
def test_datasets_read_the_marts_schema_only_without_custom_sql(name: str) -> None:
    dataset = DATASETS[name]
    assert dataset["schema"] == "marts"
    assert dataset["sql"] is None  # a virtual dataset could read any table the role can


def test_the_connection_is_the_read_only_role_with_a_masked_password() -> None:
    uri = DATABASE["sqlalchemy_uri"]
    assert uri.startswith("postgresql+psycopg2://bi_ro:XXXXXXXXXX@postgres:5432/warehouse")
    assert DATABASE["expose_in_sqllab"] is False
    for flag in ("allow_dml", "allow_ctas", "allow_cvas", "allow_file_upload"):
        assert DATABASE[flag] is False, flag


def test_no_asset_contains_a_credential() -> None:
    for path in ASSETS.rglob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"://\w+:([^@\s]+)@", text):
            assert match.group(1) == "XXXXXXXXXX", path


@pytest.mark.parametrize("name", sorted(CHARTS))
def test_charts_use_only_saved_metrics_and_known_columns(name: str) -> None:
    """No ad-hoc metric: a chart could otherwise sum a column without the suppression wrapper."""
    chart = CHARTS[name]
    params = chart["params"]
    dataset = next(d for d in DATASETS.values() if d["uuid"] == chart["dataset_uuid"])
    saved = {m["metric_name"] for m in dataset["metrics"]}
    columns = {c["column_name"] for c in dataset["columns"]}

    used = [*params.get("metrics", []), *params.get("percent_metrics", [])]
    bubble = ("x", "y", "size") if chart["viz_type"] == "bubble_v2" else ()
    used += [params[key] for key in ("metric", *bubble) if key in params]
    assert used, name
    for metric in used:
        assert isinstance(metric, str), f"{name}: ad-hoc metric {metric!r}"
        assert metric in saved, f"{name}: {metric} is not a saved dataset metric"
    groupby = params.get("groupby", [])
    grouped = [groupby] if isinstance(groupby, str) else list(groupby)
    grouped += [params[key] for key in ("x_axis", "series", "entity") if key in params]
    for column in grouped:
        assert column in columns, f"{name}: unknown column {column}"
    assert not params.get("adhoc_filters"), f"{name}: charts carry no hidden filters"


def test_the_reporting_minimum_follows_the_survey_configs(tmp_path: Path) -> None:
    module = builder()
    folder = tmp_path / "config" / "surveys"
    folder.mkdir(parents=True)
    (folder / "strict.yml").write_text("reporting: {min_cell_size: 50}", encoding="utf-8")
    module.ROOT = tmp_path
    assert module.min_cell_size() == 50


def test_filters_use_a_known_column_of_a_dataset_on_their_dashboard() -> None:
    by_uuid = {d["uuid"]: d for d in DATASETS.values()}
    chart_dataset = {c["uuid"]: c["dataset_uuid"] for c in CHARTS.values()}
    for dashboard in DASHBOARDS:
        shown = {
            chart_dataset[c["meta"]["uuid"]]
            for c in dashboard["position"].values()
            if isinstance(c, dict) and c.get("type") == "CHART"
        }
        for native in dashboard["metadata"]["native_filter_configuration"]:
            for target in native["targets"]:
                assert target["datasetUuid"] in shown, native["name"]
                columns = {c["column_name"] for c in by_uuid[target["datasetUuid"]]["columns"]}
                assert target["column"]["name"] in columns, native["name"]


def test_products_keep_one_colour_each_on_every_dashboard() -> None:
    labels = [label for _, label in builder().products()]
    assert labels
    for dashboard in DASHBOARDS:
        colors = [dashboard["metadata"]["label_colors"][label] for label in labels]
        assert len(set(colors)) == len(labels), dashboard["slug"]


def test_the_dashboard_places_every_chart_exactly_once() -> None:
    placed = [
        c["meta"]["uuid"]
        for dashboard in DASHBOARDS
        for c in dashboard["position"].values()
        if isinstance(c, dict) and c.get("type") == "CHART"
    ]
    assert sorted(placed) == sorted(c["uuid"] for c in CHARTS.values())


def test_uuids_are_unique_and_stable() -> None:
    uuids = [c["uuid"] for c in CHARTS.values()] + [d["uuid"] for d in DATASETS.values()]
    uuids += [d["uuid"] for d in DASHBOARDS] + [DATABASE["uuid"]]
    assert len(uuids) == len(set(uuids))
