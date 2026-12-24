import { useState } from "react";
import { errorMessage, getPrivate, write } from "../../services/api";
import { useTenantQuery } from "../../services/workspaces";

export default function Publication({ account, route, workspaceRoute, version, manager, editable, dirty }) {
  const publication = useTenantQuery(account, route + "/publication");
  const members = useTenantQuery(account, manager ? workspaceRoute + "/members" : null);
  const gmail = useTenantQuery(account, "/gmail");
  const [notifyGmail, setNotifyGmail] = useState(false);
  const [message, setMessage] = useState("");
  const [comments, setComments] = useState({});
  const [comparison, setComparison] = useState(null);
  const [busy, setBusy] = useState(false);
  const active = publication.data?.publication;

  async function change(action, review, options = {}) {
    setBusy(true);
    setMessage("");
    try {
      await write("POST", route + "/publication", {
        action,
        ...(review ? { review_id: review.id, comment: comments[review.id] || "" } : {}),
        ...options,
      }, { private: true });
      await publication.refetch();
    } catch (error) {
      setMessage(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function assign(event) {
    event.preventDefault();
    setBusy(true);
    setMessage("");
    try {
      await write("PUT", route + "/assignment", {
        assignee_id: new FormData(event.currentTarget).get("assignee"),
        notify_gmail: notifyGmail,
      }, { private: true });
      await publication.refetch();
    } catch (error) {
      setMessage(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function compare(target) {
    setMessage("");
    try {
      setComparison(await getPrivate(
        route + "/publication/compare?base=" + (active?.version || 1) + "&target=" + target,
      ));
    } catch (error) {
      setMessage(errorMessage(error));
    }
  }

  if (publication.isPending) return <p role="status">Loading publication…</p>;
  if (publication.isError) return <p role="alert">{errorMessage(publication.error)}</p>;
  const data = publication.data;
  return (
    <div className="stack">
      <p>{active ? `Version ${active.version} · ${active.active ? "Active" : "Inactive"}` : "Draft"}</p>
      {message && <p className="error" role="alert">{message}</p>}
      {gmail.data?.connected && <label><input type="checkbox" checked={notifyGmail}
        onChange={(event) => setNotifyGmail(event.target.checked)} /> Notify via Gmail</label>}
      {manager && data.workspace_kind === "COMPANY" && !data.assignee_id && (
        <form className="stack" onSubmit={assign}>
          <label>
            Assign empty workflow
            <select required name="assignee" defaultValue="">
              <option value="">Choose an employee</option>
              {(Array.isArray(members.data) ? members.data : []).filter((member) => member.role !== "OWNER").map((member) => (
                <option key={member.user_id || member.id} value={member.user_id || member.id}>
                  {member.name || member.email}
                </option>
              ))}
            </select>
          </label>
          <button className="button" disabled={busy}>Assign</button>
        </form>
      )}
      {data.assignee_id && <p>Assigned to a company employee</p>}
      {editable && <button className="button" disabled={busy || dirty}
        onClick={() => change("SUBMIT", null, { version, notify_gmail: notifyGmail })}>Submit saved version {version}</button>}
      {manager && active && (
        <button className="button" disabled={busy} onClick={() => change(active.active ? "DEACTIVATE" : "ACTIVATE")}>
          {active.active ? "Deactivate production" : "Activate production"}
        </button>
      )}
      {data.reviews.map((review) => (
        <section className="stack" key={review.id}>
          <h3>Version {review.version} · {review.state}</h3>
          <button className="button" onClick={() => compare(review.version)}>Compare versions</button>
          {editable && (
            <label>Review comment
              <textarea placeholder="Summarize your review" maxLength={2000} value={comments[review.id] || ""}
                onChange={(event) => setComments({ ...comments, [review.id]: event.target.value })} />
            </label>
          )}
          <div className="editor-tabs">
            {editable && <button className="button" disabled={busy} onClick={() => change("COMMENT", review)}>Comment</button>}
            {manager && review.state === "SUBMITTED" && (
              <>
                <button className="button" disabled={busy} onClick={() => change("APPROVE", review)}>Approve</button>
                <button className="button" disabled={busy} onClick={() => change("REJECT", review)}>Reject</button>
              </>
            )}
            {manager && review.state === "APPROVED" && (
              <button className="button" disabled={busy} onClick={() => change("PUBLISH", review)}>Publish</button>
            )}
          </div>
        </section>
      ))}
      {comparison && (
        <section>
          <h3>Versions {comparison.base.number} and {comparison.target.number}</h3>
          <label>Previous graph<textarea readOnly value={JSON.stringify(comparison.base.graph, null, 2)} /></label>
          <label>Reviewed graph<textarea readOnly value={JSON.stringify(comparison.target.graph, null, 2)} /></label>
        </section>
      )}
      {!!data.events.length && (
        <section>
          <h3>Approval history</h3>
          <ul>{data.events.map((event) => <li key={event.id}>
            {event.action} · {new Date(event.created_at).toLocaleString()}{event.comment && " · " + event.comment}
          </li>)}</ul>
        </section>
      )}
    </div>
  );
}
