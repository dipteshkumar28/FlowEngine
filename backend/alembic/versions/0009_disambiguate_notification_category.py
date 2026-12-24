"""Disambiguate the notification preference lookup."""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def declare_lookup(comparison):
    op.execute(f"""
    CREATE OR REPLACE FUNCTION flowengine_enqueue_notice(recipient uuid, category text, space uuid,
        resource uuid, workflow uuid, allow_email boolean DEFAULT true)
    RETURNS void LANGUAGE plpgsql AS $$
    DECLARE show_inbox boolean := true; send_email boolean := false;
    BEGIN
        IF recipient IS NULL OR NOT EXISTS (SELECT 1 FROM users WHERE id = recipient) THEN
            RETURN;
        END IF;
        SELECT p.in_app, p.email INTO show_inbox, send_email
        FROM notification_preferences p WHERE p.user_id = recipient AND p.category = {comparison};
        show_inbox := COALESCE(show_inbox, true);
        send_email := COALESCE(send_email, false) AND allow_email;
        IF show_inbox OR send_email THEN
            INSERT INTO notifications(id, user_id, kind, workspace_id, resource_id, workflow_id,
                created_at, visible, email_state, email_due_at, email_attempts)
            VALUES(gen_random_uuid(), recipient, category, space, resource, workflow, now(), show_inbox,
                CASE WHEN send_email THEN 'PENDING' ELSE 'DISABLED' END,
                CASE WHEN send_email THEN now() END, 0);
        END IF;
    END
    $$;
    """)


def upgrade():
    declare_lookup("$2")


def downgrade():
    declare_lookup("category")
