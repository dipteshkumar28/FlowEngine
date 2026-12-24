"""Allow an account to own multiple personal workspaces."""

import sqlalchemy as sa

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_index("uq_personal_workspace_owner", table_name="workspaces")


def downgrade():
    op.create_index(
        "uq_personal_workspace_owner",
        "workspaces",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'PERSONAL' AND deleted_at IS NULL"),
    )
