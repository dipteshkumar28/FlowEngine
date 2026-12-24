"""Record invitation email delivery separately from recipient decisions."""

import sqlalchemy as sa

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("workspace_invitations", sa.Column("email_delivery", sa.String(16)))


def downgrade():
    op.drop_column("workspace_invitations", "email_delivery")
