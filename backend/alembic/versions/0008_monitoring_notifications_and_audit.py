"""monitoring notifications and audit

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


EVENT_TABLES = (
    "executions",
    "task_results",
    "task_attempts",
    "execution_events",
    "notifications",
    "workspace_events",
    "credential_events",
    "workflow_review_events",
    "workflow_assignments",
    "workspace_invitations",
    "device_sessions",
)


def install_events():
    op.execute("""
    CREATE FUNCTION flowengine_enqueue_notice(recipient uuid, category text, space uuid,
        resource uuid, workflow uuid, allow_email boolean DEFAULT true)
    RETURNS void LANGUAGE plpgsql AS $$
    DECLARE show_inbox boolean := true; send_email boolean := false;
    BEGIN
        IF recipient IS NULL OR NOT EXISTS (SELECT 1 FROM users WHERE id = recipient) THEN
            RETURN;
        END IF;
        SELECT p.in_app, p.email INTO show_inbox, send_email
        FROM notification_preferences p WHERE p.user_id = recipient AND p.category = category;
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
    op.execute("""
    CREATE FUNCTION flowengine_monitor_event() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        rid uuid; wid uuid; aid uuid; fid uuid; recipient uuid;
        event_name text; category text; safe_meta jsonb := '{}'::jsonb;
    BEGIN
        CASE TG_TABLE_NAME
        WHEN 'notifications' THEN
            PERFORM pg_notify('flowengine_live', 'inbox:' || NEW.user_id::text);
            RETURN NEW;
        WHEN 'task_results', 'task_attempts' THEN
            PERFORM pg_notify('flowengine_live', 'execution:' || NEW.execution_id::text);
            RETURN NEW;
        WHEN 'execution_events' THEN
            rid := NEW.execution_id;
            SELECT workspace_id, actor_id, workflow_id INTO wid, aid, fid FROM executions WHERE id = rid;
            PERFORM pg_notify('flowengine_live', 'execution:' || rid::text);
            event_name := left(NEW.kind, 96);
        WHEN 'executions' THEN
            IF TG_OP = 'UPDATE' AND OLD.status IS NOT DISTINCT FROM NEW.status
                AND OLD.revision IS NOT DISTINCT FROM NEW.revision THEN
                RETURN NEW;
            END IF;
            rid := NEW.id; wid := NEW.workspace_id; aid := NEW.actor_id; fid := NEW.workflow_id;
            PERFORM pg_notify('flowengine_live', 'execution:' || rid::text);
            PERFORM pg_notify('flowengine_live', 'workflow:' || fid::text);
            IF TG_OP = 'UPDATE' AND OLD.status IS DISTINCT FROM NEW.status
                AND NEW.status IN ('SUCCEEDED', 'FAILED', 'TIMED_OUT', 'CANCELLED') THEN
                category := CASE WHEN NEW.status IN ('FAILED', 'TIMED_OUT') THEN 'failure' ELSE 'execution' END;
                PERFORM flowengine_enqueue_notice(aid, category, wid, rid, fid);
            END IF;
            event_name := 'execution.state';
            safe_meta := jsonb_build_object('status', NEW.status, 'mode', NEW.mode);
        WHEN 'workspace_events' THEN
            rid := NEW.resource_id; wid := NEW.workspace_id; aid := NEW.actor_id;
            event_name := left(NEW.action, 96);
            safe_meta := jsonb_build_object('category', NEW.category);
        WHEN 'credential_events' THEN
            rid := NEW.credential_id; aid := NEW.actor_id;
            SELECT workspace_id INTO wid FROM credentials WHERE id = rid;
            event_name := 'credential.' || lower(NEW.action);
            safe_meta := jsonb_build_object('result', NEW.result);
        WHEN 'workflow_assignments' THEN
            rid := NEW.workflow_id; fid := rid; aid := NEW.assigned_by;
            SELECT workspace_id INTO wid FROM workflows WHERE id = fid;
            PERFORM flowengine_enqueue_notice(NEW.assignee_id, 'assignment', wid, rid, fid);
            event_name := 'workflow.assigned';
        WHEN 'workflow_review_events' THEN
            fid := NEW.workflow_id; rid := COALESCE(NEW.review_id, fid); aid := NEW.actor_id;
            SELECT workspace_id INTO wid FROM workflows WHERE id = fid;
            IF NEW.action = 'SUBMIT' THEN
                FOR recipient IN
                    SELECT owner_id FROM workspaces WHERE id = wid
                    UNION
                    SELECT user_id FROM workspace_members WHERE workspace_id = wid AND role = 'ADMIN' AND revoked_at IS NULL
                LOOP
                    IF recipient IS DISTINCT FROM aid THEN
                        PERFORM flowengine_enqueue_notice(recipient, 'approval', wid, rid, fid);
                    END IF;
                END LOOP;
            ELSIF NEW.action IN ('APPROVE', 'REJECT', 'PUBLISH') THEN
                SELECT author_id INTO recipient FROM workflow_reviews WHERE id = NEW.review_id;
                IF recipient IS DISTINCT FROM aid THEN
                    PERFORM flowengine_enqueue_notice(recipient, 'approval', wid, rid, fid);
                END IF;
            END IF;
            event_name := 'publication.' || lower(NEW.action);
        WHEN 'workspace_invitations' THEN
            IF TG_OP = 'UPDATE' AND OLD.status IS NOT DISTINCT FROM NEW.status THEN
                RETURN NEW;
            END IF;
            rid := NEW.id; wid := NEW.workspace_id; aid := NEW.inviter_id;
            IF NEW.status = 'SENT' THEN
                SELECT id INTO recipient FROM users WHERE email = NEW.email AND verified;
                PERFORM flowengine_enqueue_notice(recipient, 'invitation', wid, rid, NULL, false);
            ELSIF NEW.status IN ('ACCEPTED', 'DECLINED') THEN
                PERFORM flowengine_enqueue_notice(aid, 'invitation', wid, rid, NULL);
            END IF;
            event_name := 'invitation.state';
            safe_meta := jsonb_build_object('status', NEW.status);
        WHEN 'device_sessions' THEN
            IF TG_OP = 'UPDATE' AND OLD.revoked_at IS NOT DISTINCT FROM NEW.revoked_at THEN
                RETURN NEW;
            END IF;
            rid := NEW.id; aid := NEW.user_id;
            event_name := CASE WHEN TG_OP = 'INSERT' THEN 'session.created' ELSE 'session.revoked' END;
            PERFORM flowengine_enqueue_notice(aid, 'security', NULL, rid, NULL);
        END CASE;
        IF event_name IS NOT NULL THEN
            INSERT INTO audit_events(id, workspace_id, actor_id, resource_id, action, correlation_id, details, created_at)
            VALUES(gen_random_uuid(), wid, aid, rid, event_name,
                COALESCE(NULLIF(current_setting('flowengine.request_id', true), ''),
                         CASE WHEN TG_TABLE_NAME IN ('executions', 'execution_events') THEN rid::text END),
                safe_meta, now());
        END IF;
        RETURN NEW;
    END
    $$;
    """)
    for table in EVENT_TABLES:
        actions = (
            "INSERT OR UPDATE"
            if table
            in {
                "executions",
                "task_results",
                "task_attempts",
                "notifications",
                "workspace_invitations",
                "device_sessions",
            }
            else "INSERT"
        )
        op.execute(
            f"CREATE TRIGGER flowengine_monitor AFTER {actions} ON {table} FOR EACH ROW EXECUTE FUNCTION flowengine_monitor_event()"
        )
    op.execute("""
    CREATE FUNCTION flowengine_preserve_audit() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'audit events are append-only' USING ERRCODE = '55000';
    END
    $$;
    """)
    op.execute(
        "CREATE TRIGGER flowengine_audit_immutable BEFORE UPDATE OR DELETE ON audit_events FOR EACH ROW EXECUTE FUNCTION flowengine_preserve_audit()"
    )


def remove_events():
    op.execute("DROP TRIGGER flowengine_audit_immutable ON audit_events")
    op.execute("DROP FUNCTION flowengine_preserve_audit()")
    for table in EVENT_TABLES:
        op.execute(f"DROP TRIGGER flowengine_monitor ON {table}")
    op.execute("DROP FUNCTION flowengine_monitor_event()")
    op.execute("DROP FUNCTION flowengine_enqueue_notice(uuid, text, uuid, uuid, uuid, boolean)")


def upgrade():
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=True),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("resource_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=96), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_audit_actor_history", "audit_events", ["actor_id", "created_at", "id"], unique=False
    )
    op.create_index(
        "ix_audit_workspace_history",
        "audit_events",
        ["workspace_id", "created_at", "id"],
        unique=False,
    )
    op.create_table(
        "notification_preferences",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("category", sa.String(length=24), nullable=False),
        sa.Column("in_app", sa.Boolean(), nullable=False),
        sa.Column("email", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "category"),
    )
    op.create_table(
        "notifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=True),
        sa.Column("resource_id", sa.Uuid(), nullable=True),
        sa.Column("workflow_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("visible", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email_state", sa.String(length=12), server_default="DISABLED", nullable=False),
        sa.Column("email_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notifications_email_pending",
        "notifications",
        ["email_due_at"],
        unique=False,
        postgresql_where=sa.text("email_state = 'PENDING'"),
    )
    op.create_index(
        "ix_notifications_inbox", "notifications", ["user_id", "created_at", "id"], unique=False
    )
    op.create_index(op.f("ix_notifications_user_id"), "notifications", ["user_id"], unique=False)
    op.create_index(
        "ix_execution_monitoring",
        "executions",
        ["workspace_id", "created_at", "status"],
        unique=False,
    )
    install_events()
    # ### end Alembic commands ###


def downgrade():
    remove_events()
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index("ix_execution_monitoring", table_name="executions")
    op.drop_index(op.f("ix_notifications_user_id"), table_name="notifications")
    op.drop_index("ix_notifications_inbox", table_name="notifications")
    op.drop_index(
        "ix_notifications_email_pending",
        table_name="notifications",
        postgresql_where=sa.text("email_state = 'PENDING'"),
    )
    op.drop_table("notifications")
    op.drop_table("notification_preferences")
    op.drop_index("ix_audit_workspace_history", table_name="audit_events")
    op.drop_index("ix_audit_actor_history", table_name="audit_events")
    op.drop_table("audit_events")
    # ### end Alembic commands ###
