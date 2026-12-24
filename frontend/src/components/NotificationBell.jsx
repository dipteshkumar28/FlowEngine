import { Bell } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useLocation } from "react-router-dom";
import { useLive } from "../hooks/useLive";
import { errorMessage, write } from "../services/api";
import { useTenantQuery } from "../services/workspaces";

const noticeLabel = {
  invitation: "Workspace invitation update",
  assignment: "Workflow assigned",
  approval: "Workflow approval update",
  execution: "Workflow execution completed",
  failure: "Workflow execution needs attention",
  security: "Device session changed",
  welcome: "Welcome to FlowEngine",
  password_changed: "Password changed",
  invitation_accepted: "Workspace invitation accepted",
  permission_changed: "Workspace permissions changed",
  member_removed: "Workspace access removed",
};

function destination(item) {
  if (item.kind === "security") return "/settings";
  if (item.kind === "invitation" && !item.workspace_id && item.resource_id) {
    return "/invitation?id=" + item.resource_id;
  }
  if (!item.workspace_id) return null;
  const workspace = "/workspaces/" + item.workspace_id;
  if (!item.workflow_id) return workspace;
  const workflow = workspace + "/workflow/" + item.workflow_id;
  return ["execution", "failure"].includes(item.kind)
    ? workflow + "?execution=" + item.resource_id
    : workflow;
}

export default function NotificationBell({ account }) {
  const [offset, setOffset] = useState(0);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const route = "/notifications?offset=" + offset;
  const connection = useLive(account, "/inbox", [
    route,
    "/notifications?offset=0",
    "/workspaces",
  ]);
  const badge = useTenantQuery(
    account,
    "/notifications?offset=0",
    connection === "live" ? false : 15000,
  );
  const inbox = useTenantQuery(
    account,
    route,
    connection === "live" ? false : 15000,
  );
  const client = useQueryClient();
  const disclosure = useRef(null);
  const location = useLocation();

  useEffect(() => {
    const panel = disclosure.current;
    panel.open = false;
    function dismiss(event) {
      if (!panel.open) return;
      if (event.type === "keydown") {
        if (event.key !== "Escape") return;
        panel.querySelector("summary").focus();
      } else if (panel.contains(event.target)) return;
      panel.open = false;
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    document.addEventListener("keydown", dismiss);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
      document.removeEventListener("keydown", dismiss);
    };
  }, [location.key]);

  async function mark(item) {
    setBusy(true);
    setFailure("");
    try {
      if (item)
        await write(
          "PATCH",
          "/notifications/" + item.id,
          { read: !item.read_at },
          { private: true },
        );
      else
        await write("POST", "/notifications/read-all", {}, { private: true });
      await client.invalidateQueries({
        predicate: (query) =>
          query.queryKey[0] === "tenant" &&
          query.queryKey[1] === account.id &&
          query.queryKey[2]?.startsWith("/notifications?"),
      });
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  const unread = badge.data?.unread || 0;
  return (
    <details className="notification-bell" ref={disclosure}>
      <summary
        className="icon-button"
        aria-label={"Notifications, " + unread + " unread"}
        title="Notifications"
      >
        <Bell aria-hidden="true" size={19} />
        {unread > 0 && (
          <span aria-hidden="true">{unread > 99 ? "99+" : unread}</span>
        )}
      </summary>
      <section className="notification-popover" aria-label="Notification inbox">
        <header>
          <h2>Notifications</h2>
          <button
            type="button"
            className="button"
            disabled={busy || !unread}
            onClick={() => mark(null)}
          >
            Mark all read
          </button>
        </header>
        {inbox.isPending && <p role="status">Loading notifications…</p>}
        {(inbox.isError || failure) && (
          <p className="error" role="alert">
            {failure || errorMessage(inbox.error)}
          </p>
        )}
        {inbox.data?.items.length === 0 && <p>No notifications yet.</p>}
        <ul>
          {inbox.data?.items.map((item) => {
            const href = destination(item);
            const label = noticeLabel[item.kind] || "Workspace update";
            return (
              <li key={item.id} data-unread={!item.read_at}>
                <div>
                  {href ? <Link to={href}>{label}</Link> : <span>{label}</span>}
                  {item.invitation && (
                    <small>{item.invitation.workspace} · {item.invitation.inviter} · {item.invitation.role} · {item.invitation.status.toLowerCase()}</small>
                  )}
                  <time dateTime={item.created_at}>
                    {new Date(item.created_at).toLocaleString()}
                  </time>
                </div>
                <button
                  className="button"
                  type="button"
                  disabled={busy}
                  onClick={() => mark(item)}
                >
                  {item.read_at ? "Mark unread" : "Mark read"}
                </button>
              </li>
            );
          })}
        </ul>
        {(offset > 0 || inbox.data?.has_more) && (
          <div className="editor-tabs">
            <button
              type="button"
              className="button"
              disabled={!offset}
              onClick={() => setOffset(Math.max(0, offset - 25))}
            >
              Previous
            </button>
            <button
              type="button"
              className="button"
              disabled={!inbox.data?.has_more}
              onClick={() => setOffset(offset + 25)}
            >
              Next
            </button>
          </div>
        )}
      </section>
    </details>
  );
}
