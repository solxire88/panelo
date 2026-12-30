"""Let the retention job tokenize raw payloads.

Revision ID: 0008
Revises: 0007

After `retention.raw_pii_days` the retention job replaces personal values inside a screened event's payload
with a keyed token (identity fields) or their redacted text (free text) and marks the row `tokenized`. For that
privacy_admin may update `payload`, `pii_state` and `pii_tokenized_at` of raw.response_event, on top of the two
screening columns it already had. Nobody else may; payload_sha256 keeps the hash of the payload as received.
It may also update the two staging tables that copy comments from raw, so the redacted text replaces them there.
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "grant update (payload, pii_state, pii_tokenized_at) on raw.response_event to privacy_admin"
    )
    # dbt creates the staging tables as transform_rw (and again on a full refresh): tables that exist now
    # and tables created later both get it
    op.execute("grant update on all tables in schema staging to privacy_admin")
    op.execute(
        "alter default privileges for role transform_rw in schema staging "
        "grant update on tables to privacy_admin"
    )


def downgrade() -> None:
    op.execute(
        "alter default privileges for role transform_rw in schema staging "
        "revoke update on tables from privacy_admin"
    )
    op.execute("revoke update on all tables in schema staging from privacy_admin")
    op.execute(
        "revoke update (payload, pii_state, pii_tokenized_at) on raw.response_event from privacy_admin"
    )
