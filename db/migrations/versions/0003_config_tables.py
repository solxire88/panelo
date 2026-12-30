"""meta tables the config loader fills: config history, question versions, field map, label map.

Revision ID: 0003
Revises: 0002

survey_config_version is an append-only history (one row per distinct config). The other three are
derived: the loader rebuilds them from the latest config of each survey in one transaction, so the
pipeline role may delete from them (and only from them).
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table meta.survey_config_version (
          config_version_id bigint generated always as identity primary key,
          survey_key        text not null,
          config_sha256     text not null,
          config            jsonb not null,
          git_commit        text,
          loaded_at         timestamptz not null default now(),
          unique (survey_key, config_sha256)
        )
        """
    )
    op.execute(
        """
        create table meta.question_version (
          survey_key          text not null,
          question_key        text not null,
          version_no          int not null,
          effective_from      date not null,
          effective_to        date,
          question_type       text not null,
          metric              text not null,
          scale_key           text,
          attribute           text,
          position            int not null,
          is_conditional      boolean not null,
          label_en            text,
          label_fr            text,
          comparability_group text,
          primary key (survey_key, question_key, version_no)
        )
        """
    )
    op.execute(
        """
        create table meta.field_map (
          survey_key       text not null,
          source_survey_id text not null,
          source_field_id  text not null,
          question_key     text not null,
          role             text not null check (role in ('answer', 'hidden', 'pii', 'ignore')),
          effective_from   date not null default '-infinity',
          effective_to     date,
          primary key (survey_key, source_survey_id, source_field_id, effective_from)
        )
        """
    )
    op.execute(
        """
        create table meta.scale_label_map (
          scale_key        text not null,
          label_normalized text not null,
          value            numeric not null,
          primary key (scale_key, label_normalized)
        )
        """
    )
    derived = "meta.question_version, meta.field_map, meta.scale_label_map"
    op.execute(f"grant delete on {derived} to transform_rw")


def downgrade() -> None:
    for table in ("scale_label_map", "field_map", "question_version", "survey_config_version"):
        op.execute(f"drop table if exists meta.{table}")
