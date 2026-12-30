"""Redacted free text.

Revision ID: 0007
Revises: 0006

privacy.text_redaction holds the redacted version of every free-text answer that passed the age and consent
gate. The gate (privacy_admin) writes it; dbt (transform_rw) only reads it to build core.fact_answer_text. A
row is keyed by the answer's source ids plus the md5 of the text it was made from, so an answer that is edited
later simply gets a second row and the model joins on the text it currently sees. The original text stays in
raw only until retention tokenization replaces it with this redacted version.
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table privacy.text_redaction (
          source_system      text not null,
          source_instance    text not null,
          source_survey_id   text not null,
          source_response_id text not null,
          source_field_id    text not null,
          text_md5           text not null,
          redacted_text      text not null,
          entity_counts      jsonb not null default '{}'::jsonb,
          engine             text not null,
          redacted_at        timestamptz not null default now(),
          primary key (source_system, source_instance, source_survey_id,
                       source_response_id, source_field_id, text_md5)
        )
        """
    )
    op.execute("revoke all on privacy.text_redaction from public")
    op.execute("grant select, insert, delete on privacy.text_redaction to privacy_admin")
    # dbt reads it through the default privileges of migration 0001 (transform_rw selects on privacy);
    # bi_ro has no access to the privacy schema at all
    op.execute("grant select on privacy.text_redaction to transform_rw")


def downgrade() -> None:
    op.execute("drop table if exists privacy.text_redaction")
