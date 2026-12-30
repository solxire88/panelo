# Superset: dashboards as code

`make up` connects Superset to the warehouse and imports the dashboards from this folder. Nothing is clicked.

| File | What it is |
| --- | --- |
| `metrics.yml` | The dataset columns, display labels and metrics, written once, readably |
| `build_assets.py` | Turns `metrics.yml` and the chart specs into `assets/` (`make superset-assets`) |
| `assets/` | The generated YAML in Superset's own export format: connection, 7 datasets, 32 charts, 4 dashboards. Reviewed in pull requests, never edited by hand (a test fails if it differs from the generator) |
| `bootstrap.sh` | Runs in the `superset-init` container: imports `assets/`, overwriting the connection, datasets, charts and dashboards by uuid |
| `superset_config.py` | Superset settings (secrets read from `/run/secrets`), including the Panelo name, theme and chart colours |
| `brand/dashboard.css` | The look of the cards, banner and section titles; copied into every dashboard |
| `brand/` (the rest) | The template hook that loads the locally served fonts; logo and fonts live in `apps/health/src/health/static/` |

Open it at <http://superset.localhost:8080/superset/dashboard/product-scores/> (login: `admin` and the
contents of `secrets/superset_admin_password`).

## What the dashboards show

| Dashboard | Question | Charts | Filters |
| --- | --- | --- | --- |
| Product scores | Which product do people like, and would they buy it? | Mean liking, top-2-box, score distribution, liking against purchase intent, splits by sample source and respondent group | Product, sample source |
| JAR penalty | What should change in each product? | Radar and heatmap of attribute ratings, just-about-right shares, liking lost | Product, attribute |
| Fieldwork | Is fieldwork on track? | Screened, completes and incidence by week, quota progress | Study |
| Response quality | Can we trust the answers? | Reportable share, flags by week, answers per question | Survey |

The marts store only counts and sums; Superset computes means and spreads from them, so a mean is never an
average of means. A weekly chart needs 30 respondents a week, so a narrow filter can empty it: that is the
suppression rule at work.

## The look

- **One colour per product**, on every chart and under every filter (`label_colors()`, in the order of the survey
  config). Splits that are not products use the `panelo_segments` scheme, so teal never means two things there.
- **Chart details** (rounded bars, tooltips, legends) are in `_chart_overrides()` in `superset_config.py`, once for
  light and once for dark mode.
- **HTML stays sanitized.** The banner and section titles are markdown with CSS classes; only `class` on `div` and
  `span` is allowed on top of Superset's defaults. Chart types that need `unsafe-eval` in the content security policy,
  such as Handlebars, are not used.

## The rules it enforces

- **Small-cell suppression.** Every dataset metric is generated as
  `case when sum(<n>) >= 30 then <metric> end`, with the threshold taken from the survey config
  (`reporting.min_cell_size`, never under 30 for a regulated study). A chart cell with fewer respondents
  shows nothing. A test fails if any metric lacks the wrapper, and another computes the metrics on a 1,000
  response run and checks that a small cell comes back empty.
- **Saved metrics only.** A chart that used an ad-hoc `sum(...)` would skip the wrapper, so a test rejects
  any chart that does.
- **Read-only, marts only.** The connection is the `bi_ro` role, which can read the `marts` schema and
  nothing else (not `core`, `raw`, `meta` or `privacy`). SQL Lab is off for the connection and no
  dataset uses custom SQL.
- **No credentials in git.** The committed connection has a masked password. `bootstrap.sh` puts the real
  `bi_ro` password (from its secret file) into the import bundle only; a test fails if a real password
  appears in `assets/`.

## Changing the dashboards

Edit `metrics.yml` or `build_assets.py`, run `make superset-assets`, review the YAML diff, commit, then
`docker compose up -d superset-init` re-imports it. Charts are not edited in the Superset UI: a change made
there is overwritten by the next import. A chart removed from the code disappears from its dashboard, but stays in
the chart list of an existing Superset until someone deletes it.

## Not here yet

The `client_viewer` and `analyst` roles.
