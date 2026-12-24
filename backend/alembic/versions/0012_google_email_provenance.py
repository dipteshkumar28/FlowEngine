"""Track which address Google attests and retire signup verification tokens."""

import sqlalchemy as sa

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("google_verified_email", sa.String(length=254)))
    op.execute(
        "UPDATE action_tokens SET used_at = CURRENT_TIMESTAMP "
        "WHERE purpose = 'verify' AND used_at IS NULL"
    )


def downgrade():
    op.drop_column("users", "google_verified_email")
