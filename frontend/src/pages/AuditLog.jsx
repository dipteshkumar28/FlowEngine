import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useTenantQuery } from "../services/workspaces";
import { errorMessage } from "../services/api";

export default function AuditLog({ account }) {
  const { workspaceId } = useParams();
  const [page, setPage] = useState(1);
  const base = "/workspaces/" + workspaceId;
  const audit = useTenantQuery(account, base + "/audit-log?page=" + page);
  return (
    <>
      <header className="section-heading">
        <div>
          <Link to={base}>Back to workspace</Link>
          <h1>Audit log</h1>
        </div>
      </header>
      <section className="panel">
        {audit.isPending && <p role="status">Loading audit events…</p>}
        {audit.isError && (
          <p role="alert" className="error">
            {errorMessage(audit.error)}
          </p>
        )}
        {audit.data?.items.length === 0 && <p>No audit events yet.</p>}
        {!!audit.data?.items.length && (
          <>
            <div className="monitor-scroll">
              <table className="monitor-table">
                <thead>
                  <tr>
                    <th scope="col">Action</th>
                    <th scope="col">Time</th>
                    <th scope="col">Actor</th>
                    <th scope="col">Resource</th>
                    <th scope="col">Correlation</th>
                    <th scope="col">Details</th>
                  </tr>
                </thead>
                <tbody>
                  {audit.data.items.map((item) => (
                    <tr key={item.id}>
                      <td>{item.action}</td>
                      <td>{new Date(item.created_at).toLocaleString()}</td>
                      <td>
                        <code>{item.actor_id || "System"}</code>
                      </td>
                      <td>
                        <code>{item.resource_id || "—"}</code>
                      </td>
                      <td>
                        <code>{item.correlation_id || "—"}</code>
                      </td>
                      <td>
                        <code>{JSON.stringify(item.details)}</code>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <nav className="audit-pagination" aria-label="Audit log pages">
              <button
                className="button"
                type="button"
                disabled={page === 1}
                onClick={() => setPage(page - 1)}
              >
                Previous
              </button>
              <span>Page {page}</span>
              <button
                className="button"
                type="button"
                disabled={page * audit.data.size >= audit.data.total}
                onClick={() => setPage(page + 1)}
              >
                Next
              </button>
            </nav>
          </>
        )}
      </section>
    </>
  );
}
