"""Record account classification and transactional mail deliveries."""

import sqlalchemy as sa

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users", sa.Column("is_demo", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.add_column(
        "users",
        sa.Column(
            "email_verification_pending", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
    )
    op.create_table(
        "transactional_mail",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("encrypted_message", sa.LargeBinary()),
        sa.Column("token_digest", sa.String(64)),
        sa.Column("invitation_id", sa.Uuid()),
        sa.Column("provider_id", sa.String(128)),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_transactional_mail_due", "transactional_mail", ["state", "due_at"])


def downgrade():
    op.drop_index("ix_transactional_mail_due", table_name="transactional_mail")
    op.drop_table("transactional_mail")
    op.drop_column("users", "email_verification_pending")
    op.drop_column("users", "is_demo")
