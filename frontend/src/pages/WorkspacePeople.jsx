import { MailPlus, Shield, UserRound } from "lucide-react";
import { useState } from "react";
import { Modal, RoleOptions, values } from "../components/TenantControls";
import { errorMessage } from "../services/api";
import { useTenantAction, useTenantQuery } from "../services/workspaces";

const activeStatuses = ["PENDING", "SENT", "FAILED"];
const emailStatus = {
  PENDING: "Email delivery pending",
  SENT: "Accepted by email provider",
  FAILED: "Email failed",
  UNCERTAIN: "Email delivery unconfirmed",
  DISABLED: "Email delivery unavailable",
};

function canSendEmail(account) {
  return account.verified && !account.is_demo && !account.email_verification_pending;
}

function InvitationForm({ space, path, action, onClose, account }) {
  const emailAllowed = canSendEmail(account);
  const gmail = useTenantQuery(account, emailAllowed ? "/gmail" : null);
  const [scope, setScope] = useState("WORKSPACE");
  const [targetError, setTargetError] = useState("");
  const resources = scope === "PROJECT" ? space.projects : space.workflows;
  return (
    <form
      className="stack"
      onSubmit={(event) => {
        const data = values(event);
        const targets = [
          ...event.currentTarget.querySelectorAll("[name=target]:checked"),
        ].map((input) => input.value);
        if (
          scope === "PROJECT" &&
          (targets.length < 1 || targets.length > 10)
        ) {
          setTargetError("Select between 1 and 10 projects.");
          return;
        }
        setTargetError("");
        action.mutate(
          {
            method: "POST",
            route: path + "/invitations",
            data: {
              email: data.email,
              role: data.role,
              scope,
              target_ids: targets,
              delivery: data.delivery || "IN_APP",
            },
          },
          { onSuccess: onClose },
        );
      }}
    >
      <label>
        Recipient email
        <input placeholder="teammate@example.com" name="email" type="email" required />
      </label>
      <label>
        Access scope
        <select
          value={scope}
          onChange={(event) => {
            setScope(event.target.value);
            setTargetError("");
          }}
        >
          <option value="WORKSPACE">Entire workspace</option>
          <option value="PROJECT">Selected projects</option>
          <option value="WORKFLOW">One workflow</option>
        </select>
      </label>
      <label>
        Role
        <select key={scope} name="role" defaultValue="VIEWER">
          <RoleOptions
            admin={scope === "WORKSPACE" && space.role === "OWNER"}
          />
        </select>
      </label>
      {scope !== "WORKSPACE" && (
        <fieldset
          className="target-options"
          key={scope}
          onChange={() => setTargetError("")}
        >
          <legend>
            {scope === "PROJECT" ? "Projects (up to 10)" : "Workflow"}
          </legend>
          {resources.map((item) => (
            <label className="check" key={item.id}>
              <input
                name="target"
                type={scope === "PROJECT" ? "checkbox" : "radio"}
                required={scope === "WORKFLOW"}
                value={item.id}
              />{" "}
              {item.name}
            </label>
          ))}
          {resources.length === 0 && (
            <p>Create a resource to invite someone to it.</p>
          )}
          {targetError && (
            <p role="alert" className="error">
              {targetError}
            </p>
          )}
        </fieldset>
      )}
      {emailAllowed ? (
        <label>
          Delivery
          <select name="delivery" defaultValue="IN_APP">
            <option value="IN_APP">FlowEngine notification</option>
            <option value="SYSTEM" disabled={!account.transactional_email_available}>FlowEngine Gmail</option>
            {gmail.data?.connected && <option value="GMAIL">{gmail.data.email}</option>}
          </select>
        </label>
      ) : (
        <p>Share an in-app invitation link. Email delivery requires a verified account.</p>
      )}
      <button
        className="button primary"
        disabled={
          action.isPending || (scope !== "WORKSPACE" && !resources.length)
        }
      >
        Send invitation
      </button>
    </form>
  );
}

function GrantEditor({ title, items, assigned, base, action }) {
  const [resource, setResource] = useState("");
  return (
    <div className="permission-section">
      <h3>{title}</h3>
      <ul className="grant-list">
        {items
          .filter((item) => assigned[item.id])
          .map((item) => (
            <li key={item.id}>
              <span>
                {item.name} · {assigned[item.id]}
              </span>
              <button
                type="button"
                className="button"
                disabled={action.isPending}
                onClick={() =>
                  action.mutate({
                    method: "DELETE",
                    route: base + "/" + item.id,
                  })
                }
              >
                Remove access to {item.name}
              </button>
            </li>
          ))}
      </ul>
      {items.length > 0 && (
        <form
          className="stack"
          onSubmit={(event) => {
            const data = values(event);
            action.mutate(
              { method: "PUT", route: base + "/" + resource, data },
              { onSuccess: () => setResource("") },
            );
          }}
        >
          <label>
            Resource
            <select
              required
              value={resource}
              onChange={(event) => setResource(event.target.value)}
            >
              <option value="">Choose a resource</option>
              {items.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Permission
            <select
              key={resource}
              name="role"
              defaultValue={assigned[resource] || "VIEWER"}
            >
              <RoleOptions />
            </select>
          </label>
          <button className="button" disabled={action.isPending || !resource}>
            Save permission
          </button>
        </form>
      )}
    </div>
  );
}

function EditMember({ member, space, path, action, onClose }) {
  const base = path + "/members/" + member.id;
  return (
    <div className="stack">
      <p>{member.email}</p>
      <form
        className="stack"
        onSubmit={(event) => {
          const data = values(event);
          action.mutate({
            method: "PATCH",
            route: base,
            data: { role: data.role || null },
          });
        }}
      >
        <label>
          Workspace role
          <select name="role" defaultValue={member.role || ""}>
            <RoleOptions admin={space.role === "OWNER"} restricted />
          </select>
        </label>
        <button className="button" disabled={action.isPending}>
          Save role
        </button>
      </form>
      <GrantEditor
        title="Project permissions"
        items={space.projects}
        assigned={member.projects}
        base={base + "/projects"}
        action={action}
      />
      <GrantEditor
        title="Workflow permissions"
        items={space.workflows}
        assigned={member.workflows}
        base={base + "/workflows"}
        action={action}
      />
      <button
        className="button danger"
        type="button"
        disabled={action.isPending}
        onClick={() => {
          if (window.confirm("Revoke all access for " + member.name + "?"))
            action.mutate(
              { method: "DELETE", route: base },
              { onSuccess: onClose },
            );
        }}
      >
        Revoke employee access
      </button>
    </div>
  );
}

export default function WorkspacePeople({ account, space, path }) {
  const members = useTenantQuery(account, path + "/members", 5000);
  const invites = useTenantQuery(account, path + "/invitations", 5000);
  const action = useTenantAction(account);
  const [dialog, setDialog] = useState(null);
  const [delivery, setDelivery] = useState(null);
  function showDelivery(result) {
    setDelivery(result);
    setDialog(null);
  }
  const member = members.data?.find((entry) => entry.id === dialog);
  return (
    <>
      <section className="panel people-panel" aria-labelledby="employees-heading">
        <div className="section-heading people-heading">
          <h2 id="employees-heading">Employees</h2>
          <button
            type="button"
            className="button primary"
            onClick={() => setDialog("invite")}
          >
            <MailPlus size={16} /> Invite employee
          </button>
        </div>
        {members.isError && (
          <p role="alert" className="error">
            {errorMessage(members.error)}
          </p>
        )}
        <ul className="tenant-rows">
          {members.data?.map((entry) => (
            <li className="activity-row people-row" key={entry.id}>
              <UserRound size={18} />
              <div>
                <strong>{entry.name}</strong>
                <small>{entry.email}</small>
                <small>Active{Object.keys(entry.projects ?? {}).length > 0 && ` · ${Object.keys(entry.projects).length} assigned projects`}</small>
              </div>
              <small>{entry.role || "Restricted"}</small>
              {entry.id !== account.id &&
                entry.role !== "OWNER" &&
                (space.role === "OWNER" || entry.role !== "ADMIN") && (
                  <button
                    className="button"
                    type="button"
                    onClick={() => setDialog(entry.id)}
                  >
                    Manage {entry.name}
                  </button>
                )}
            </li>
          ))}
        </ul>
      </section>
      <section className="panel people-panel" aria-labelledby="invitations-heading">
        <h2 id="invitations-heading">Invitations</h2>
        {delivery?.delivery_message && <p role="status">{delivery.delivery_message}</p>}
        {delivery?.invitation_url && (
          <label>
            Share this invitation link with the recipient
            <input readOnly value={delivery.invitation_url} onFocus={(event) => event.target.select()} />
          </label>
        )}
        {invites.isError && (
          <p role="alert" className="error">
            {errorMessage(invites.error)}
          </p>
        )}
        {invites.data?.length === 0 && <p>No invitations yet.</p>}
        <ul className="tenant-rows">
          {invites.data?.map((invite) => (
            <li className="activity-row people-row" key={invite.id}>
              <Shield size={18} />
              <div>
                <strong>{invite.email}</strong>
                <small>
                  {invite.scope} · {invite.role} · Expires{" "}
                  {new Date(invite.expires_at).toLocaleDateString()}
                </small>
              </div>
              <div>
                <small>{invite.status}</small>
                {emailStatus[invite.email_delivery] && <small>{emailStatus[invite.email_delivery]}</small>}
              </div>
              <div className="actions">
                {(activeStatuses.includes(invite.status) ||
                  invite.status === "EXPIRED") && (
                  <button
                    className="button"
                    type="button"
                    disabled={action.isPending}
                    onClick={() =>
                      action.mutate({
                        method: "POST",
                        route: path + "/invitations/" + invite.id + "/resend" +
                          (!canSendEmail(account) || invite.email_delivery === "NOT_REQUESTED" ? "?delivery=IN_APP" : ""),
                      }, { onSuccess: showDelivery })
                    }
                  >
                    Resend
                  </button>
                )}
                {activeStatuses.includes(invite.status) && (
                  <button
                    className="button danger"
                    type="button"
                    disabled={action.isPending}
                    onClick={() =>
                      action.mutate({
                        method: "DELETE",
                        route: path + "/invitations/" + invite.id,
                      })
                    }
                  >
                    Revoke
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      </section>
      {dialog === "invite" && (
        <Modal title="Invite employee" onClose={() => setDialog(null)}>
          <InvitationForm
            account={account}
            space={space}
            path={path}
            action={action}
            onClose={showDelivery}
          />
        </Modal>
      )}
      {member && (
        <Modal
          title={"Permissions for " + member.name}
          onClose={() => setDialog(null)}
        >
          <EditMember
            key={member.id}
            member={member}
            space={space}
            path={path}
            action={action}
            onClose={() => setDialog(null)}
          />
        </Modal>
      )}
    </>
  );
}
