"""Remove obsolete recovery-code storage and retire prior reset grants."""

import sqlalchemy as sa

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_column("users", "recovery_code_hashes")
    op.execute(
        "UPDATE action_tokens SET used_at = CURRENT_TIMESTAMP "
        "WHERE purpose = 'recovery_reset' AND used_at IS NULL"
    )


def downgrade():
    op.add_column("users", sa.Column("recovery_code_hashes", sa.JSON(), nullable=True))
