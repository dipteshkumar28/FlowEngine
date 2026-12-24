"""Notify workspace managers when a runtime approval becomes pending."""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION flowengine_notify_runtime_approval() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE space uuid; workflow uuid; recipient uuid;
    BEGIN
        IF NEW.kind <> 'approval' OR NEW.status <> 'WAITING' THEN
            RETURN NEW;
        END IF;
        IF TG_OP = 'UPDATE' AND OLD.status = 'WAITING' THEN
            RETURN NEW;
        END IF;
        SELECT workspace_id, workflow_id INTO space, workflow FROM executions
        WHERE id = NEW.execution_id;
        FOR recipient IN
            SELECT owner_id FROM workspaces WHERE id = space
            UNION
            SELECT user_id FROM workspace_members
            WHERE workspace_id = space AND role = 'ADMIN' AND revoked_at IS NULL
        LOOP
            PERFORM flowengine_enqueue_notice(recipient, 'approval', space, NEW.execution_id, workflow);
        END LOOP;
        RETURN NEW;
    END
    $$;
    """)
    op.execute("""
    CREATE TRIGGER flowengine_runtime_approval AFTER INSERT OR UPDATE OF status ON workflow_waits
    FOR EACH ROW EXECUTE FUNCTION flowengine_notify_runtime_approval();
    """)


def downgrade():
    op.execute("DROP TRIGGER flowengine_runtime_approval ON workflow_waits")
    op.execute("DROP FUNCTION flowengine_notify_runtime_approval()")
