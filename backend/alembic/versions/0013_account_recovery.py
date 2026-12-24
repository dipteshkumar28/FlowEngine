"""Store recovery code hashes and retire legacy email reset links."""

import sqlalchemy as sa

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("recovery_code_hashes", sa.JSON(), nullable=True))
    op.execute(
        "UPDATE action_tokens SET used_at = CURRENT_TIMESTAMP WHERE purpose = 'reset' AND used_at IS NULL"
    )


def downgrade():
    op.drop_column("users", "recovery_code_hashes")
