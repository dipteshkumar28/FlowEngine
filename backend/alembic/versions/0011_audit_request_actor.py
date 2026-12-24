"""Attribute audit records to the authenticated caller of a mutation."""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE FUNCTION flowengine_audit_request_actor() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        NEW.actor_id := COALESCE(
            NULLIF(current_setting('flowengine.actor_id', true), '')::uuid, NEW.actor_id
        );
        RETURN NEW;
    END
    $$;
    """)
    op.execute("""
    CREATE TRIGGER flowengine_audit_actor BEFORE INSERT ON audit_events
    FOR EACH ROW EXECUTE FUNCTION flowengine_audit_request_actor();
    """)


def downgrade():
    op.execute("DROP TRIGGER flowengine_audit_actor ON audit_events")
    op.execute("DROP FUNCTION flowengine_audit_request_actor()")
