"""Superset settings. Secrets are read from files in /run/secrets, never from the environment."""

from pathlib import Path
from urllib.parse import quote_plus


def _secret(name: str) -> str:
    return Path("/run/secrets", name).read_text(encoding="utf-8").strip()


SECRET_KEY = _secret("superset_secret_key")

# Superset's own metadata database (not the warehouse). Dashboards read the warehouse through a
# separate read-only connection created in P1 (role bi_ro, marts only).
_DB_PASSWORD = quote_plus(_secret("superset_db_password"))
SQLALCHEMY_DATABASE_URI = f"postgresql+psycopg2://superset:{_DB_PASSWORD}@postgres:5432/superset"

# Behind Caddy: trust X-Forwarded-* headers.
ENABLE_PROXY_FIX = True

# Dashboard and query results are cached for 5 minutes (freshness budget, brief section 2.2).
# Filesystem cache: the stack has no Redis, and nothing here needs async queries.
_CACHE = {
    "CACHE_TYPE": "FileSystemCache",
    "CACHE_DIR": "/app/superset_home/cache",
    "CACHE_DEFAULT_TIMEOUT": 300,
}
CACHE_CONFIG = {**_CACHE, "CACHE_KEY_PREFIX": "meta_"}
DATA_CACHE_CONFIG = {**_CACHE, "CACHE_KEY_PREFIX": "data_"}

# Keep the demo dataset out of the metadata database.
SUPERSET_LOAD_EXAMPLES = False

# The banner and section titles of the dashboards are markdown with a class for the styles in
# infra/superset/brand/dashboard.css. Sanitization stays on: scripts, inline styles and event handlers are removed.
HTML_SANITIZATION = True
HTML_SANITIZATION_SCHEMA_EXTENSIONS = {"attributes": {"div": ["className"], "span": ["className"]}}

# --- Panelo identity. Files are in the image under static/assets/panelo (infra/deploy/superset/Dockerfile);
# nothing is loaded from another host.
_BRAND = "/static/assets/panelo"
APP_NAME = "Panelo"
APP_ICON = f"{_BRAND}/logo.svg"
FAVICONS = [{"href": f"{_BRAND}/favicon.svg", "type": "image/svg+xml"}]

# A theme set here replaces Superset's whole default, so the tokens its front end needs are all listed
# (without brandLogoHref the app fails to start).
_TOKENS = {
    "brandAppName": APP_NAME,
    "brandLogoHref": "/",
    "brandLogoMargin": "18px 0",
    "brandIconMaxWidth": 37,
    "transitionTiming": 0.3,
    "fontUrls": [],
    "fontSizeXS": "8",
    "fontSizeXXL": "28",
    "fontWeightNormal": "400",
    "fontWeightLight": "300",
    "fontWeightStrong": "600",
    "fontWeightBold": "700",
    "colorEditorSelection": "#fff5cf",
    "brandLogoAlt": APP_NAME,
    "brandLogoUrl": APP_ICON,
    "brandLogoHeight": "24px",
    "brandSpinnerUrl": f"{_BRAND}/mark.svg",
    "colorPrimary": "#00736B",
    "colorLink": "#00736B",
    "colorError": "#B3261E",
    "colorWarning": "#8A5200",
    "colorSuccess": "#1D6B3E",
    "colorInfo": "#3A6FD8",
    "colorBgLayout": "#F3F7F6",
    "colorTextBase": "#10282C",
    "fontFamily": "'Public Sans', Helvetica, Arial, sans-serif",
    "fontFamilyCode": "'IBM Plex Mono', 'Courier New', monospace",
}


def _chart_overrides(surface: str, ink: str, line: str) -> dict[str, dict[str, object]]:
    """ECharts options laid over every chart of a type. An object given for `series` applies to each series."""
    tooltip = {
        "borderWidth": 1,
        "borderColor": line,
        "padding": [10, 14],
        "extraCssText": "border-radius: 8px; box-shadow: 0 6px 20px rgba(16, 40, 44, .16);",
    }
    legend = {
        "icon": "roundRect",
        "itemWidth": 10,
        "itemHeight": 10,
        "itemGap": 18,
        "selector": False,
    }
    base = {"tooltip": tooltip, "legend": legend}
    axes = {"xAxis": {"axisTick": {"show": False}}, "yAxis": {"axisTick": {"show": False}}}
    # the border in the card's colour separates touching segments
    bars = {
        "itemStyle": {"borderRadius": 3, "borderColor": surface, "borderWidth": 1},
        "barMaxWidth": 36,
    }
    return {
        "echarts_timeseries_bar": {**base, **axes, "series": bars},
        "echarts_timeseries_line": {**base, **axes},
        # one size: Superset scales bubbles from the smallest to the largest value, not from zero, which would show
        # 71 respondents as a dot next to 153
        "bubble_v2": {
            **base,
            "series": {"symbolSize": 26, "itemStyle": {"borderColor": surface, "borderWidth": 2}},
        },
        "radar": {
            **base,
            "radar": {
                "center": ["50%", "55%"],
                "radius": "68%",
                "axisName": {"color": ink, "fontSize": 13, "fontWeight": 600},
                "splitArea": {"show": False},
                "splitLine": {"lineStyle": {"color": line}},
                "axisLine": {"lineStyle": {"color": line}},
            },
            "series": {"areaStyle": {"opacity": 0.1}, "lineStyle": {"width": 2}},
        },
        "heatmap_v2": {
            "tooltip": tooltip,
            "series": {"label": {"fontSize": 15, "fontWeight": 600}},
        },
    }


THEME_DEFAULT = {
    "token": {
        **_TOKENS,
        # the tints Ant Design derives from dark brand colours come out grey
        "colorPrimaryBg": "#E0F0EE",
        "colorPrimaryBgHover": "#CDE6E3",
        "colorSuccessBg": "#E3F3E8",
        "colorWarningBg": "#FCEFD6",
        "colorErrorBg": "#FBE4E2",
    },
    "algorithm": "default",
    "echartsOptionsOverridesByChartType": _chart_overrides("#FFFFFF", "#10282C", "#D3E0DE"),
}
THEME_DARK = {
    "token": {
        **_TOKENS,
        "brandLogoUrl": f"{_BRAND}/logo-dark.svg",
        "colorPrimary": "#159C92",
        "colorLink": "#4FD1C4",
        "colorBgBase": "#0B1F22",
        "colorBgLayout": "#0B1F22",
        "colorTextBase": "#E8F2F0",
        "colorEditorSelection": "#5c4d1a",
        # the surfaces of the health app's dark mode; the derived ones are a bright teal
        "colorBgContainer": "#122F34",
        "colorBgElevated": "#173A40",
        "colorBorder": "#2F565D",
        "colorBorderSecondary": "#24464C",
        "colorSplit": "#24464C",
        "colorPrimaryBg": "#17474A",
        "colorPrimaryBgHover": "#1C5659",
        "colorSuccessBg": "#17402F",
        "colorSuccess": "#5CC58B",
    },
    "algorithm": "dark",
    "echartsOptionsOverridesByChartType": _chart_overrides("#122F34", "#E8F2F0", "#24464C"),
}

# Chart colours: five categorical ones in a fixed order, and a diverging scale (dislike to like).
_DIVERGING = [
    "#8F3D0B",
    "#B9551A",
    "#DC7E45",
    "#EDB28C",
    "#C9D1D0",
    "#8ECBC4",
    "#4AA89F",
    "#00857C",
    "#005B55",
]
EXTRA_CATEGORICAL_COLOR_SCHEMES = [
    {
        "id": "panelo",
        "label": "Panelo",
        "description": "Panelo categorical colours",
        "isDefault": True,
        "colors": ["#008F86", "#D9651C", "#3A6FD8", "#B08A00", "#C04A86"],
    },
    {
        "id": "panelo_segments",
        "label": "Panelo segments",
        "description": "For splits that are not products",
        "isDefault": False,
        "colors": ["#B08A00", "#C04A86", "#3A6FD8"],
    },
    {
        "id": "panelo_liking",
        "label": "Panelo liking scale",
        "description": "Nine steps, dislike to like, grey midpoint",
        "isDefault": False,
        "colors": _DIVERGING,
    },
]
EXTRA_SEQUENTIAL_COLOR_SCHEMES = [
    {
        "id": "panelo_diverging",
        "label": "Panelo diverging",
        "description": "Dislike to like, grey midpoint",
        "isDiverging": True,
        "colors": _DIVERGING,
    },
    {
        "id": "panelo_sequential",
        "label": "Panelo sequential",
        "description": "One hue, light to dark",
        "isDiverging": False,
        "colors": ["#D9EFEC", "#A9D8D2", "#6FBDB5", "#2F9F96", "#00786F"],
    },
]
