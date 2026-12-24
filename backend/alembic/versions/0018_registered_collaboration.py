"""Bind in-app invitations and enforce the project assignment cap."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "workspace_invitations", sa.Column("recipient_id", postgresql.UUID(as_uuid=True))
    )
    op.create_foreign_key(
        "fk_invitation_recipient", "workspace_invitations", "users",
        ["recipient_id"], ["id"], ondelete="SET NULL",
    )
    op.create_index(
        "uq_open_invitation_recipient", "workspace_invitations",
        ["workspace_id", "recipient_id"], unique=True,
        postgresql_where=sa.text("recipient_id IS NOT NULL AND status IN ('PENDING', 'SENT', 'FAILED')"),
    )
    op.execute("""
        CREATE FUNCTION flowengine_limit_project_assignments() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.revoked_at IS NOT NULL THEN
                RETURN NEW;
            END IF;
            IF TG_OP = 'UPDATE' THEN
                IF OLD.revoked_at IS NULL AND
                   (OLD.workspace_id, OLD.user_id, OLD.project_id) =
                   (NEW.workspace_id, NEW.user_id, NEW.project_id) THEN
                    RETURN NEW;
                END IF;
            END IF;
            PERFORM id FROM workspaces WHERE id = NEW.workspace_id FOR UPDATE;
            IF (SELECT count(*) FROM project_grants g
                JOIN projects p ON p.id = g.project_id AND p.workspace_id = g.workspace_id
                WHERE g.workspace_id = NEW.workspace_id AND g.user_id = NEW.user_id
                  AND g.project_id <> NEW.project_id AND g.revoked_at IS NULL
                  AND p.deleted_at IS NULL) >= 10 THEN
                RAISE EXCEPTION 'Employees can have at most 10 project assignments'
                   USING ERRCODE = '23514', CONSTRAINT = 'ck_project_assignment_limit';
            END IF;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER project_assignment_limit
        BEFORE INSERT OR UPDATE ON project_grants
        FOR EACH ROW EXECUTE FUNCTION flowengine_limit_project_assignments()
    """)


def downgrade():
    op.execute("DROP TRIGGER project_assignment_limit ON project_grants")
    op.execute("DROP FUNCTION flowengine_limit_project_assignments()")
    op.drop_index("uq_open_invitation_recipient", table_name="workspace_invitations")
    op.drop_constraint("fk_invitation_recipient", "workspace_invitations", type_="foreignkey")
    op.drop_column("workspace_invitations", "recipient_id")
