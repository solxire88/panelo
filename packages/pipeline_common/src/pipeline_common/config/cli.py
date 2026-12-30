"""`pipeline config validate | load | schema` and `pipeline drift`."""

import argparse
import subprocess
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Connection

from pipeline_common.config.loader import load_configs, previous_configs
from pipeline_common.config.models import ConfigError, SurveyConfig, load_survey_file
from pipeline_common.config.schema import rendered
from pipeline_common.config.validate import validate_all
from pipeline_common.db import engine_from_env
from pipeline_common.replay import replay

DEFAULT_DIR = Path("config/surveys")
SCHEMA_PATH = Path("config/schema/survey.schema.json")

_DRIFT = text(
    """
    select survey_key, source_field_id, count(*) as answers,
           min(first_detected_at) as first_seen, max(first_detected_at) as last_seen
    from quarantine.rejected_records
    where rule_code = 'R010_unmapped_field'
    group by 1, 2
    order by 1, 2
    """
)


def drift(conn: Connection) -> list[str]:
    """Fields that arrive but no survey file maps (brief 3.7): field ids and counts, never values."""
    return [
        f"{row.survey_key}: field {row.source_field_id!r} unmapped in {row.answers} answer(s), "
        f"first {row.first_seen:%Y-%m-%d}, last {row.last_seen:%Y-%m-%d}"
        for row in conn.execute(_DRIFT)
    ]


def read_directory(directory: Path) -> dict[str, SurveyConfig]:
    files = [  # a leading underscore marks a template, not a survey
        f
        for f in sorted(directory.glob("*.yml")) + sorted(directory.glob("*.yaml"))
        if not f.name.startswith("_")
    ]
    if not files:
        raise ConfigError([f"{directory}: no survey files (*.yml) found"])
    configs: dict[str, SurveyConfig] = {}
    problems: list[str] = []
    for path in files:
        try:
            configs[path.name] = load_survey_file(path)
        except ConfigError as error:
            problems += error.problems
    if problems:
        raise ConfigError(problems)
    return configs


def _git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607 (git is on PATH wherever this runs)
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.strip() or None


def _replay(project_dir: Path) -> int:
    def full_refresh() -> None:
        subprocess.run(  # noqa: S603 (dbt with fixed arguments)
            ["dbt", "build", "--full-refresh", "--project-dir", str(project_dir)],  # noqa: S607
            check=True,
        )

    try:
        differences = replay(engine_from_env(), full_refresh)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"dbt failed: {error}", file=sys.stderr)
        return 1
    if differences:
        print("replay is NOT identical:", file=sys.stderr)
        for line in differences:
            print(f"  - {line}", file=sys.stderr)
        return 1
    print("replay is identical: every dbt table has the same rows and checksum")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pipeline")
    sub = parser.add_subparsers(dest="group", required=True)
    config = sub.add_parser("config", help="survey configuration")
    actions = config.add_subparsers(dest="action", required=True)
    for name, helptext in (
        (
            "validate",
            "check every survey file; with --against-db also compare to the stored config",
        ),
        ("load", "validate, then store versions and rebuild the meta tables"),
    ):
        action = actions.add_parser(name, help=helptext)
        action.add_argument(
            "--dir", type=Path, default=DEFAULT_DIR, help="survey files (default config/surveys)"
        )
        if name == "validate":
            action.add_argument(
                "--against-db", action="store_true", help="rules 6 and 8 against the database"
            )
    schema = actions.add_parser("schema", help="write the JSON Schema of a survey file")
    schema.add_argument("--out", type=Path, default=SCHEMA_PATH)
    sub.add_parser("drift", help="list fields that arrive but are not in any survey file (R010)")
    again = sub.add_parser(
        "replay", help="rebuild every dbt table from raw and compare checksums (stop Dagster first)"
    )
    again.add_argument("--project-dir", type=Path, default=Path("transform"))
    args = parser.parse_args(argv)

    if args.group == "replay":
        return _replay(args.project_dir)
    if args.group == "drift":
        with engine_from_env().connect() as conn:
            lines = drift(conn)
        print("\n".join(lines) if lines else "no unmapped fields")
        return 0
    if args.action == "schema":
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered(), encoding="utf-8")
        print(f"wrote {args.out}")
        return 0

    try:
        configs = read_directory(args.dir)
        if args.action == "validate":
            previous = None
            if args.against_db:
                with engine_from_env().connect() as conn:
                    previous = previous_configs(conn)
            problems = validate_all(configs, previous)
            if problems:
                raise ConfigError(problems)
            print(
                f"ok: {len(configs)} survey file(s) valid "
                f"({', '.join(c.survey_key for c in configs.values())})"
            )
        else:
            report = load_configs(engine_from_env(), configs, git_commit=_git_commit())
            print(
                f"loaded: new versions {report.new_versions or 'none'}, "
                f"unchanged {report.unchanged or 'none'}; "
                f"{report.question_versions} question versions, "
                f"{report.field_map_rows} field map rows, {report.scale_labels} scale labels"
            )
    except ConfigError as error:
        print("config problems:", file=sys.stderr)
        for problem in error.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    return 0
