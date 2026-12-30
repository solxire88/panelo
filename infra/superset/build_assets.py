"""Write the Superset dashboards as code into infra/superset/assets/ (the format `superset export` produces).

    uv run python infra/superset/build_assets.py        (or: make superset-assets)

The files in assets/ are reviewed in pull requests and imported by bootstrap.sh. This script is the
source of the metric wrapper, the chart specifications and the layouts; the look is in brand/dashboard.css.
UUIDs are derived from names, so the output is the same every time. Standard library plus PyYAML.
"""

import html
import json
import re
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ASSETS = HERE / "assets"
NAMESPACE = uuid.UUID("6f1c1a52-0c55-4d0a-9b53-5a1e0b6e2a11")
DATABASE_NAME = "warehouse"
DEFAULT_MIN_CELL_SIZE = 30

# Colour schemes defined in superset_config.py.
COLOR_SCHEME = "panelo"
LIKING_SCHEME = "panelo_liking"  # nine colours, dislike to like, grey midpoint
# for splits that are not products, so nobody reads teal as a product
SEGMENT_SCHEME = "panelo_segments"
SEQUENTIAL_SCHEME = "panelo_sequential"  # one hue, light to dark
TEAL, ORANGE, BLUE, OCHRE, PINK = "#008F86", "#D9651C", "#3A6FD8", "#B08A00", "#C04A86"
CATEGORICAL = (TEAL, ORANGE, BLUE, OCHRE, PINK)  # the order of the "panelo" scheme

# Metrics that keep one colour on every chart. Products are added from the survey configs.
METRIC_COLORS = {
    "share_too_little_pct": BLUE,
    "share_just_right_pct": TEAL,
    "share_too_much_pct": ORANGE,
    "penalty_too_little": BLUE,
    "penalty_too_much": ORANGE,
    "screened": "#8ECBC4",
    "qualified": "#4AA89F",
    "completes": "#00786F",
    "straightliner_pct": BLUE,
    "partial_pct": OCHRE,
    "speeder_pct": ORANGE,
    "bot_honeypot_pct": PINK,
}


def make_uuid(kind: str, name: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{kind}:{name}"))


def surveys(*, include_template: bool = False) -> list[dict[str, Any]]:
    """The survey configs. Files starting with "_" are templates, not surveys."""
    return [
        yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted((ROOT / "config" / "surveys").glob("*.yml"))
        if include_template or not path.name.startswith("_")
    ]


def min_cell_size() -> int:
    """The strictest reporting base among the survey configs (regulated surveys refuse under 30)."""
    sizes = [
        int((config.get("reporting") or {}).get("min_cell_size", DEFAULT_MIN_CELL_SIZE))
        for config in surveys(include_template=True)
    ]
    return max(sizes or [DEFAULT_MIN_CELL_SIZE])


def rated_attributes() -> list[str]:
    """Attributes with a rating question (not just-about-right), in questionnaire order."""
    found: dict[str, None] = {}
    for config in surveys():
        for question in config["questions"]:
            if question.get("attribute") and question["type"] != "jar":
                found[question["attribute"]] = None
    return list(found)


def attribute_label(attribute: str) -> str:
    """Also the metric's name: the radar chart prints metric names, not their labels, on its axes."""
    return attribute.replace("_", " ").capitalize()


def products() -> list[tuple[str, str]]:
    """(blind code, label) of every product, labelled as `dim_product` does."""
    return [
        (str(code), f"{product['brand']} {product['variant']} ({code})")
        for config in surveys()
        for code, product in ((config.get("study") or {}).get("products") or {}).items()
    ]


def label_colors() -> dict[str, str]:
    """Colour follows the thing, not its rank: filtering a product out never repaints the others."""
    colors = dict(METRIC_COLORS)
    for number, (code, label) in enumerate(products()):
        colors[code] = colors[label] = CATEGORICAL[number % len(CATEGORICAL)]
    return colors


def wrap(expression: str, base_n: str, threshold: int) -> str:
    """Suppress a metric when fewer than `threshold` respondents stand behind it."""
    return f"case when sum({base_n}) >= {threshold} then {expression} end"


def dump(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


def database() -> dict[str, Any]:
    return {
        "database_name": DATABASE_NAME,
        # the password is masked on purpose: bootstrap.sh sets the real one from the bi_ro secret file
        "sqlalchemy_uri": "postgresql+psycopg2://bi_ro:XXXXXXXXXX@postgres:5432/warehouse",
        "cache_timeout": None,
        "expose_in_sqllab": False,
        "allow_run_async": False,
        "allow_ctas": False,
        "allow_cvas": False,
        "allow_dml": False,
        "allow_file_upload": False,
        "extra": {
            "metadata_params": {},
            "engine_params": {},
            "metadata_cache_timeout": {},
            "schemas_allowed_for_file_upload": [],
        },
        "impersonate_user": False,
        "configuration_method": "sqlalchemy_form",
        "uuid": make_uuid("database", DATABASE_NAME),
        "version": "1.0.0",
    }


def dataset_metrics(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The dataset's metrics, plus one per rated attribute if it has `per_attribute`."""
    metrics = dict(spec["metrics"])
    if metric := spec.get("per_attribute"):
        for attribute in rated_attributes():
            metrics[attribute_label(attribute)] = {
                **metric,
                "label": attribute_label(attribute),
                "expression": metric["expression"].replace("{attribute}", attribute),
            }
    return metrics


def dataset(name: str, spec: dict[str, Any], threshold: int) -> dict[str, Any]:
    return {
        "table_name": name,
        "main_dttm_col": None,
        "description": f"marts.{name}: additive counts and sums. Metrics are suppressed under n = {threshold}.",
        "default_endpoint": None,
        "offset": 0,
        "cache_timeout": 300,  # the 5 minute dashboard cache of the freshness budget (brief 2.2)
        "catalog": DATABASE_NAME,
        "schema": "marts",
        "sql": None,
        "params": None,
        "template_params": None,
        "filter_select_enabled": True,
        "fetch_values_predicate": None,
        "extra": None,
        "normalize_columns": False,
        "always_filter_main_dttm": False,
        "folders": None,
        "uuid": make_uuid("dataset", name),
        "metrics": [
            {
                "metric_name": metric_name,
                "verbose_name": metric["label"],
                "metric_type": None,
                "expression": wrap(
                    metric["expression"].replace("{min}", str(threshold)),
                    metric["base_n"],
                    threshold,
                ),
                "description": f"Suppressed when {metric['base_n']} sums to under {threshold}.",
                "d3format": metric.get("d3format"),
                "currency": None,
                "extra": None,
                "warning_text": None,
            }
            for metric_name, metric in dataset_metrics(spec).items()
        ],
        "columns": [
            {
                "column_name": column["name"],
                "verbose_name": column.get("label"),
                "is_dttm": column.get("temporal", False),
                "is_active": True,
                "type": column["type"],
                "advanced_data_type": None,
                "groupby": True,
                "filterable": True,
                "expression": column.get("expression"),
                "description": None,
                "python_date_format": None,
                "datetime_format": None,
                "extra": None,
            }
            for column in [*spec["columns"], *spec.get("calculated_columns", [])]
        ],
        "version": "1.0.0",
        "database_uuid": make_uuid("database", DATABASE_NAME),
    }


# --- chart specifications ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Chart:
    name: str
    dataset: str
    params: dict[str, Any]
    width: int
    height: int  # grid units of 8 px
    description: str | None = None


@dataclass(frozen=True)
class Heading:
    """A section title between rows of charts."""

    title: str
    text: str


@dataclass(frozen=True)
class Filter:
    name: str
    dataset: str
    column: str


@dataclass(frozen=True)
class Dashboard:
    slug: str
    title: str
    description: str
    question: str  # the headline of the banner: what the page answers
    lead: str
    rows: list[Heading | list[Chart]]
    filters: list[Filter] = field(default_factory=list)


COMMON: dict[str, Any] = {"adhoc_filters": [], "extra_form_data": {}, "row_limit": 1000}
LIKING_AXIS = {
    "min": 1,
    "max": 9,
    "interval": 4,
    "axisLabel": {"formatter": "{value}"},
}  # 5 = neither
PERCENT_AXIS = {"min": 0, "max": 100, "interval": 25, "axisLabel": {"formatter": "{value}"}}
# shares that add up to 100.0000001 would otherwise lose their last segment
STACK_AXIS = {
    **PERCENT_AXIS,
    "max": 100.01,
    "axisLabel": {"formatter": "{value}", "showMaxLabel": False},
}


def bar(
    metrics: list[str],
    groupby: list[str] | None = None,
    *,
    x_axis: str = "product_label",
    orientation: str = "vertical",
    stack: bool = False,
    show_value: bool = True,
    number_format: str = ".2f",
    weekly: bool = False,
    value_axis: dict[str, Any] | None = None,
    descending: bool = False,
) -> dict[str, Any]:
    params = {
        **COMMON,
        "viz_type": "echarts_timeseries_bar",
        "x_axis": x_axis,
        "metrics": metrics,
        "groupby": groupby or [],
        "orientation": orientation,
        "stack": "Stack" if stack else None,
        "show_legend": len(metrics) > 1 or bool(groupby),
        "legendOrientation": "top",
        "legendType": "plain",
        "show_value": show_value,
        "y_axis_format": number_format,
        "truncateYAxis": False,
        "color_scheme": COLOR_SCHEME,
        "sort_series_type": "name",
        "sort_series_ascending": not descending,
        "rich_tooltip": True,
    }
    if weekly:
        params.update(time_grain_sqla="P1W", x_axis_time_format="%d %b", xAxisLabelInterval="auto")
    else:
        params.update(
            x_axis_force_categorical=True,
            x_axis_sort_asc=True,
            x_axis_sort_series="name",
            x_axis_sort_series_ascending=True,
        )
    options: dict[str, Any] = {}
    if orientation == "horizontal":
        options["yAxis"] = {"inverse": True}  # ECharts draws categories bottom up
    if value_axis:
        options["yAxis" if orientation == "vertical" else "xAxis"] = value_axis
    params["echart_options"] = json.dumps(options)
    return params


def headline_tile(metric: str, subtitle: str, number_format: str) -> dict[str, Any]:
    """One headline number."""
    return {
        **COMMON,
        "viz_type": "big_number_total",
        "metric": metric,
        "subtitle": subtitle,
        "header_font_size": 0.4,
        "subtitle_font_size": 0.15,
        "y_axis_format": number_format,
    }


def trend_tile(metric: str, date_column: str, subtitle: str, number_format: str) -> dict[str, Any]:
    """A headline number for the whole period with its weekly trend. Weeks under the minimum are gaps."""
    return {
        **COMMON,
        "viz_type": "big_number",
        "metric": metric,
        "x_axis": date_column,
        "time_grain_sqla": "P1W",
        "aggregation": "raw",  # the metric over all rows, not a sum or mean of the weekly values
        "show_trend_line": True,
        "start_y_axis_at_zero": True,
        "subtitle": subtitle,
        "header_font_size": 0.3,
        "subtitle_font_size": 0.15,
        "y_axis_format": number_format,
        "time_format": "%d %b %Y",
        "color_picker": {"r": 0, "g": 143, "b": 134, "a": 1},
        "rolling_type": "None",
    }


def table(groupby: list[str], metrics: list[str], bars: tuple[str, ...] = ()) -> dict[str, Any]:
    """The exact numbers behind the charts. Only the metrics in `bars` get an in-cell bar."""
    return {
        **COMMON,
        "viz_type": "table",
        "query_mode": "aggregate",
        "groupby": groupby,
        "metrics": metrics,
        "all_columns": [],
        "percent_metrics": [],
        "order_by_cols": [],
        "order_desc": True,
        "page_length": 0,
        "include_search": False,
        "show_cell_bars": True,
        "color_pn": True,
        "column_config": {
            metric: {"showCellBars": metric in bars, "horizontalAlign": "right"}
            for metric in metrics
        },
        "table_timestamp_format": "smart_date",
    }


def product_scores() -> Dashboard:
    mart = "mart_product_scores"
    distribution = bar(
        [f"liking_score_{n}_pct" for n in range(1, 10)],
        orientation="horizontal",
        stack=True,
        show_value=False,
        number_format=".0f",
        value_axis=STACK_AXIS,
    )
    distribution["color_scheme"] = LIKING_SCHEME  # one colour per score, in score order
    by_source = bar(["mean_liking"], ["sample_source_label"], value_axis=LIKING_AXIS)
    by_source["color_scheme"] = SEGMENT_SCHEME
    by_group = bar(
        ["mean_liking"],
        x_axis="quota_cell_label",
        orientation="horizontal",
        value_axis=LIKING_AXIS,
    )
    # split by product as well, so that each product keeps its colour; stacked, so that the bars stay full width
    liking = bar(
        ["mean_liking"],
        ["product_code"],
        orientation="horizontal",
        stack=True,
        value_axis=LIKING_AXIS,
    )
    liking.update(show_legend=False, only_total=False)
    top2 = bar(
        ["liking_top2_pct", "pi_top2_pct"],
        orientation="horizontal",
        number_format=".1f",
        value_axis=PERCENT_AXIS,
    )
    top2["color_scheme"] = SEGMENT_SCHEME
    bubble = {
        **COMMON,
        "viz_type": "bubble_v2",
        "series": "product_label",
        "entity": "sample_source_label",
        "x": "mean_liking",
        "y": "pi_top2_pct",
        "size": "respondents",
        "opacity": 0.75,
        "color_scheme": COLOR_SCHEME,
        "show_legend": True,
        "legendOrientation": "top",
        "legendType": "plain",
        "x_axis_label": "Mean overall liking (1-9)",
        "x_axis_title_margin": 30,
        "y_axis_label": "Would buy, %",
        "y_axis_title_margin": 40,
        "xAxisFormat": ".1f",
        "y_axis_format": ".0f",
        "tooltipSizeFormat": ",d",
        "truncateXAxis": False,
        "truncateYAxis": True,
        "y_axis_bounds": [0, 100],
        "order_desc": True,
    }
    return Dashboard(
        slug="product-scores",
        title="Product scores",
        description="Overall liking and purchase intent by product, from marts.mart_product_scores. "
        "Scores are hidden for fewer respondents than the reporting minimum.",
        question="Which product do people like, and would they buy it?",
        lead="Each respondent tries one blind-coded product and scores it from 1 to 9.",
        filters=[
            Filter("Product", mart, "product_label"),
            Filter("Sample source", mart, "sample_source_label"),
        ],
        rows=[
            [
                Chart(name, mart, headline_tile(metric, subtitle, fmt), 3, 20)
                for name, metric, subtitle, fmt in (
                    ("Respondents tested", "respondents", "gave an overall liking score", ",d"),
                    ("Mean overall liking", "mean_liking", "on a scale from 1 to 9", ".2f"),
                    ("Liking top-2-box, %", "liking_top2_pct", "scored it 8 or 9", ".1f"),
                    (
                        "Purchase intent, %",
                        "pi_top2_pct",
                        "would probably or definitely buy",
                        ".1f",
                    ),
                )
            ],
            [
                Chart("Overall liking by product", mart, liking, 5, 40),
                Chart("Liked it, and would buy it (% of respondents)", mart, top2, 7, 40),
            ],
            Heading(
                "Behind the average",
                "Two products with the same mean can split opinion very differently.",
            ),
            [
                Chart("Liking score distribution (% of respondents)", mart, distribution, 7, 48),
                Chart(
                    "Liking against purchase intent",
                    mart,
                    bubble,
                    5,
                    48,
                    "One point per product and sample source.",
                ),
            ],
            Heading(
                "Does it hold across respondents?",
                "Products are compared between different people, so check the mix before reading a gap.",
            ),
            [
                Chart("Overall liking by product and sample source", mart, by_source, 7, 46),
                Chart("Overall liking by respondent group", mart, by_group, 5, 46),
            ],
            [
                Chart(
                    "Scores by product and sample source",
                    mart,
                    table(
                        ["product_label", "sample_source_label"],
                        [
                            "respondents",
                            "mean_liking",
                            "sd_liking",
                            "liking_top2_pct",
                            "pi_top2_pct",
                        ],
                        bars=("liking_top2_pct", "pi_top2_pct"),
                    ),
                    12,
                    34,
                )
            ],
        ],
    )


def jar_penalty() -> Dashboard:
    ratings, jar = "mart_attribute_scores", "mart_jar_penalty"
    axes = [attribute_label(attribute) for attribute in rated_attributes()]
    radar = {
        **COMMON,
        "viz_type": "radar",
        "groupby": ["product_label"],
        "metrics": axes,
        "color_scheme": COLOR_SCHEME,
        "show_legend": True,
        "legendOrientation": "top",
        "legendType": "plain",
        "show_labels": False,
        "number_format": ".2f",
        "is_circle": False,
        # the same 1 to 9 scale on every axis, or the shape would exaggerate small gaps
        "column_config": {
            metric: {"radarMetricMinValue": 1, "radarMetricMaxValue": 9} for metric in axes
        },
    }
    heatmap = {
        **COMMON,
        "viz_type": "heatmap_v2",
        "x_axis": "attribute_label",
        "groupby": "product_label",
        "metric": "mean_rating",
        "linear_color_scheme": SEQUENTIAL_SCHEME,
        "normalize_across": "heatmap",
        "show_legend": False,
        "show_percentage": False,
        "show_values": True,
        "sort_x_axis": "alpha_asc",
        "sort_y_axis": "alpha_desc",
        "legend_type": "continuous",
        "left_margin": 50,
        "bottom_margin": "auto",
        "xscale_interval": 1,
        "yscale_interval": 1,
        "value_bounds": [1, 9],  # the whole scale, so a filter does not repaint the cells
        "echart_options": "{}",
        "y_axis_format": ".2f",
        "border_color": {"r": 255, "g": 255, "b": 255, "a": 1},
        "border_width": 3,
    }
    shares = bar(
        ["share_too_little_pct", "share_just_right_pct", "share_too_much_pct"],
        x_axis="product_attribute_label",
        orientation="horizontal",
        stack=True,
        show_value=False,
        number_format=".0f",
        value_axis=STACK_AXIS,
    )
    penalties = bar(
        ["penalty_too_little", "penalty_too_much"],
        x_axis="product_attribute_label",
        orientation="horizontal",
    )
    return Dashboard(
        slug="jar-penalty",
        title="JAR penalty",
        description="Just-about-right shares and the liking lost by products rated too little or too much.",
        question="What should change in each product?",
        lead="Ratings show where a product is weak. Just-about-right (JAR) answers show in which direction.",
        filters=[
            Filter("Product", jar, "product_label"),
            Filter("Attribute", jar, "attribute_label"),
        ],
        rows=[
            [
                Chart("Sensory profile", ratings, radar, 5, 52),
                Chart("Attribute ratings by product", ratings, heatmap, 7, 52),
            ],
            Heading(
                "Too little, too much, or just about right?",
                "A penalty is the liking of the just-right group minus the liking of the group that "
                "disagreed. It shows only when that group is at least 20% of answers.",
            ),
            [
                Chart("Just-about-right shares", jar, shares, 7, 38),
                Chart("Liking lost when it is not just right", jar, penalties, 5, 38),
            ],
            [
                Chart(
                    "JAR shares and penalties",
                    jar,
                    table(
                        ["product_label", "attribute_label"],
                        [
                            "share_too_little_pct",
                            "share_just_right_pct",
                            "share_too_much_pct",
                            "penalty_too_little",
                            "penalty_too_much",
                            "weighted_penalty_too_little",
                            "weighted_penalty_too_much",
                        ],
                        bars=("share_just_right_pct",),
                    ),
                    12,
                    24,
                )
            ],
        ],
    )


def fieldwork() -> Dashboard:
    disposition, quota = "mart_field_disposition", "mart_quota_progress"
    weekly = bar(
        ["screened", "completes"],
        x_axis="field_date",
        weekly=True,
        show_value=False,
        number_format=",d",
        descending=True,  # screened first
    )
    funnel = bar(
        ["screened", "qualified", "completes"],
        x_axis="study_key",
        orientation="horizontal",
        number_format=",d",
        descending=True,
    )
    progress = bar(
        ["quota_share_pct"],
        x_axis="quota_cell_label",
        orientation="horizontal",
        number_format=".0f",
        value_axis={
            "min": 0,
            "interval": 25,
            "axisLabel": {"formatter": "{value}%", "showMaxLabel": False},
        },
    )
    return Dashboard(
        slug="fieldwork",
        title="Fieldwork",
        description="Screening, incidence, completes and quotas.",
        question="Is fieldwork on track?",
        lead="Who was screened, who qualified, and how close each respondent group is to its target.",
        # not by sample source: one source has fewer respondents a week than the minimum, so that filter would
        # empty every weekly chart; the table below splits the totals by source instead
        filters=[Filter("Study", disposition, "study_key")],
        rows=[
            [
                Chart(name, disposition, trend_tile(metric, "field_date", subtitle, fmt), 3, 24)
                for name, metric, subtitle, fmt in (
                    ("Screened", "screened", "respondents, by week", ",d"),
                    ("Completes", "completes", "reportable interviews, by week", ",d"),
                    ("Incidence, %", "incidence_pct", "of screened respondents qualify", ".1f"),
                    ("Removed by quality flags", "quality_removed", "responses, by week", ",d"),
                )
            ],
            [
                Chart("From screened to complete", disposition, funnel, 5, 44),
                Chart("Screened and completed by week", disposition, weekly, 7, 44),
            ],
            [
                Chart("Quota progress (completes as % of target)", quota, progress, 7, 38),
                Chart(
                    "Completes against target",
                    quota,
                    table(
                        ["quota_cell_label"],
                        ["quota_completes", "quota_target", "quota_share_pct"],
                    ),
                    5,
                    38,
                ),
            ],
            [
                Chart(
                    "Fieldwork by sample source",
                    disposition,
                    table(
                        ["sample_source_label"],
                        ["screened", "completes", "incidence_pct", "quality_removed"],
                        bars=("completes",),
                    ),
                    12,
                    24,
                ),
            ],
        ],
    )


def response_quality() -> Dashboard:
    quality, dropoff = "mart_response_quality_daily", "mart_question_dropoff"
    flags = bar(
        ["straightliner_pct", "partial_pct", "speeder_pct", "bot_honeypot_pct"],
        x_axis="quality_date",
        weekly=True,
        show_value=False,
        number_format=".0f",
    )
    flags["viz_type"] = "echarts_timeseries_line"
    flags.update(markerEnabled=True, markerSize=7)
    answers = bar(
        ["question_answered"],
        x_axis="question_label",
        orientation="horizontal",
        number_format=",d",
    )
    return Dashboard(
        slug="response-quality",
        title="Response quality",
        description="Reportable share and quality flags.",
        question="Can we trust the answers?",
        lead="Bots, speeders and repeat entries are left out of every score. Straightliners and partial "
        "responses stay in, and are flagged here.",
        filters=[Filter("Survey", quality, "survey_key")],
        rows=[
            [
                Chart(name, quality, trend_tile(metric, "quality_date", subtitle, fmt), 3, 24)
                for name, metric, subtitle, fmt in (
                    ("Responses", "quality_responses", "that passed the gate, by week", ",d"),
                    ("Reportable, %", "reportable_pct", "of responses count in the scores", ".1f"),
                    ("Speeders, %", "speeder_pct", "of responses, by week", ".1f"),
                    ("Straightliners, %", "straightliner_pct", "of responses, by week", ".1f"),
                )
            ],
            [
                Chart("Flags by week (% of responses)", quality, flags, 12, 44),
            ],
            Heading(
                "Where do answers thin out?",
                "Respondents who do not qualify stop after the smoker question. The comment is optional.",
            ),
            [Chart("Answers per question", dropoff, answers, 12, 54)],
            [
                Chart(
                    "Response quality by survey",
                    quality,
                    table(
                        ["survey_key", "source_system"],
                        [
                            "quality_responses",
                            "reportable_pct",
                            "speeder_pct",
                            "straightliner_pct",
                            "partial_pct",
                            "bot_honeypot_pct",
                            "bot_speed_pct",
                            "duplicate_pct",
                        ],
                    ),
                    12,
                    18,
                )
            ],
        ],
    )


def dashboards() -> list[Dashboard]:
    return [product_scores(), jar_penalty(), fieldwork(), response_quality()]


# --- export files --------------------------------------------------------------------------------------


def chart_yaml(chart: Chart) -> dict[str, Any]:
    return {
        "slice_name": chart.name,
        "description": chart.description,
        "certified_by": None,
        "certification_details": None,
        "viz_type": chart.params["viz_type"],
        "params": chart.params,
        "query_context": None,
        "cache_timeout": None,
        "uuid": make_uuid("chart", chart.name),
        "version": "1.0.0",
        "dataset_uuid": make_uuid("dataset", chart.dataset),
    }


def banner(dashboard: Dashboard, everything: list[Dashboard]) -> str:
    """The top of a page: what it answers, the study, and links to the other dashboards."""
    links = "".join(
        f'<span class="pn-tab{" pn-tab-on" if other.slug == dashboard.slug else ""}">'
        f'<a href="/superset/dashboard/{other.slug}/">{html.escape(other.title)}</a></span>'
        for other in everything
    )
    studies = html.escape(", ".join(config["display_name"] for config in surveys()))
    return (
        f'<div class="pn-banner"><h1>{html.escape(dashboard.question)}</h1>'
        f"<p>{html.escape(dashboard.lead)}</p>"
        f'<div class="pn-study">{studies}. Nothing is shown for fewer than {min_cell_size()} respondents.'
        f'</div><div class="pn-tabs">{links}</div></div>'
    )


def native_filter(dashboard: Dashboard, spec: Filter) -> dict[str, Any]:
    return {
        "id": f"NATIVE_FILTER-{make_uuid('filter', f'{dashboard.slug}:{spec.name}')[:8]}",
        "name": spec.name,
        "type": "NATIVE_FILTER",
        "filterType": "filter_select",
        "description": "",
        "targets": [
            {"column": {"name": spec.column}, "datasetUuid": make_uuid("dataset", spec.dataset)}
        ],
        "controlValues": {
            "multiSelect": True,
            "enableEmptyFilter": False,
            "defaultToFirstItem": False,
            "inverseSelection": False,
            "searchAllOptions": False,
        },
        "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
        "cascadeParentIds": [],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
    }


def dashboard_yaml(dashboard: Dashboard, everything: list[Dashboard]) -> dict[str, Any]:
    position: dict[str, Any] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": dashboard.title}},
    }

    def add_row(components: list[dict[str, Any]]) -> None:
        row_id = f"ROW-{len(position['GRID_ID']['children']) + 1}"
        position["GRID_ID"]["children"].append(row_id)
        position[row_id] = {
            "type": "ROW",
            "id": row_id,
            "children": [component["id"] for component in components],
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }
        for component in components:
            component.update(children=[], parents=["ROOT_ID", "GRID_ID", row_id])
            position[component["id"]] = component

    def markdown(key: str, code: str, height: int) -> dict[str, Any]:
        return {
            "type": "MARKDOWN",
            "id": f"MARKDOWN-{make_uuid('markdown', f'{dashboard.slug}:{key}')[:8]}",
            "meta": {"width": 12, "height": height, "code": code},
        }

    add_row([markdown("banner", banner(dashboard, everything), 22)])
    chart_number = 0
    for row in dashboard.rows:
        if isinstance(row, Heading):
            text = (
                f'<div class="pn-heading"><h2>{html.escape(row.title)}</h2>'
                f"<p>{html.escape(row.text)}</p></div>"
            )
            add_row([markdown(row.title, text, 9)])
            continue
        components = []
        for chart in row:
            chart_number += 1
            components.append(
                {
                    "type": "CHART",
                    "id": f"CHART-{make_uuid('component', chart.name)[:8]}",
                    "meta": {
                        "width": chart.width,
                        "height": chart.height,
                        "sliceName": chart.name,
                        # a placeholder: the import maps each chart's uuid to the id it gets in this Superset
                        "chartId": chart_number,
                        "uuid": make_uuid("chart", chart.name),
                    },
                }
            )
        add_row(components)
    return {
        "dashboard_title": dashboard.title,
        "description": dashboard.description,
        "css": (HERE / "brand" / "dashboard.css").read_text(encoding="utf-8"),
        "slug": dashboard.slug,
        "certified_by": None,
        "certification_details": None,
        "published": True,
        "uuid": make_uuid("dashboard", dashboard.slug),
        "position": position,
        "metadata": {
            # a dashboard-wide scheme would override the liking scale; each chart sets its own
            "color_scheme": "",
            "refresh_frequency": 0,
            "timed_refresh_immune_slices": [],
            "expanded_slices": {},
            "label_colors": label_colors(),
            "shared_label_colors": [],
            "color_scheme_domain": [],
            "cross_filters_enabled": True,
            "filter_bar_orientation": "HORIZONTAL",
            "native_filter_configuration": [
                native_filter(dashboard, spec) for spec in dashboard.filters
            ],
        },
        "theme_uuid": None,
        "version": "1.0.0",
    }


def file_name(chart_name: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "_", chart_name.lower().replace("%", "pct")).strip("_")


def build() -> None:
    threshold = min_cell_size()
    spec = yaml.safe_load((HERE / "metrics.yml").read_text(encoding="utf-8"))
    if ASSETS.exists():  # regenerate cleanly, so a removed chart does not linger
        for old in ASSETS.rglob("*.yaml"):
            old.unlink()
    dump(
        ASSETS / "metadata.yaml",
        {"version": "1.0.0", "type": "assets", "timestamp": "2026-01-01T00:00:00+00:00"},
    )
    dump(ASSETS / "databases" / f"{DATABASE_NAME}.yaml", database())
    for name, dataset_spec in spec["datasets"].items():
        dump(
            ASSETS / "datasets" / DATABASE_NAME / f"{name}.yaml",
            dataset(name, dataset_spec, threshold),
        )
    everything = dashboards()
    count = 0
    for dashboard in everything:
        dump(
            ASSETS / "dashboards" / f"{dashboard.slug}.yaml", dashboard_yaml(dashboard, everything)
        )
        for row in dashboard.rows:
            for chart in [] if isinstance(row, Heading) else row:
                dump(ASSETS / "charts" / f"{file_name(chart.name)}.yaml", chart_yaml(chart))
                count += 1
    print(
        f"wrote {len(everything)} dashboards, {count} charts, {len(spec['datasets'])} datasets, "
        f"minimum reporting base {threshold}"
    )


if __name__ == "__main__":
    sys.exit(build())
