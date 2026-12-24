import { useState } from "react";
import { Download } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import { errorMessage, getPrivate } from "../services/api";
import { useTenantQuery } from "../services/workspaces";

const states = [
  "QUEUED",
  "RUNNING",
  "WAITING",
  "PAUSED",
  "SUCCEEDED",
  "FAILED",
  "TIMED_OUT",
  "CANCELLED",
];
const initial = { search: "", status: "", mode: "", days: "30" };

export default function ExecutionHistory({ account }) {
  const { workspaceId } = useParams();
  const [filters, setFilters] = useState(initial);
  const [page, setPage] = useState(1);
  const [exportError, setExportError] = useState("");
  const [busy, setBusy] = useState(false);
  const base = "/workspaces/" + workspaceId;
  const args = Object.fromEntries(
    Object.entries(filters).filter(([, value]) => value),
  );
  const path =
    base + "/execution-history?" + new URLSearchParams({ ...args, page });
  const history = useTenantQuery(account, path);
  const totalPages = history.data
    ? Math.ceil(history.data.total / history.data.size)
    : 0;

  async function exportHistory() {
    setBusy(true);
    setExportError("");
    try {
      const data = await getPrivate(
        base +
          "/execution-history?" +
          new URLSearchParams({ ...args, export: true }),
      );
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
      );
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "flowengine-executions.json";
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      setExportError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <header className="section-heading">
        <div>
          <Link to={base}>Back to workspace</Link>
          <h1>Execution history</h1>
        </div>
        <button
          type="button"
          className="button"
          onClick={exportHistory}
          disabled={busy || !history.data?.total}
        >
          <Download size={16} /> Export JSON
        </button>
      </header>
      <section className="panel">
        <form
          className="monitor-filters"
          onSubmit={(event) => {
            event.preventDefault();
            setFilters(Object.fromEntries(new FormData(event.currentTarget)));
            setPage(1);
          }}
        >
          <label>
            Search{" "}
            <input
              name="search"
              placeholder="Workflow name or execution ID"
              maxLength={100}
            />
          </label>
          <label>
            Status{" "}
            <select name="status">
              <option value="">All statuses</option>
              {states.map((state) => (
                <option key={state} value={state}>
                  {state}
                </option>
              ))}
            </select>
          </label>
          <label>
            Environment{" "}
            <select name="mode">
              <option value="">All environments</option>
              <option value="TEST">Test</option>
              <option value="PRODUCTION">Production</option>
            </select>
          </label>
          <label>
            Period{" "}
            <select name="days" defaultValue="30">
              <option value="7">Last 7 days</option>
              <option value="30">Last 30 days</option>
              <option value="90">Last 90 days</option>
            </select>
          </label>
          <button type="submit" className="button">
            Apply filters
          </button>
        </form>
        {history.isPending && <p role="status">Loading executions…</p>}
        {(history.isError || exportError) && (
          <p role="alert" className="error">
            {exportError || errorMessage(history.error)}
          </p>
        )}
        {history.data?.items.length === 0 && (
          <p>No executions match these filters.</p>
        )}
        {!!history.data?.items.length && (
          <>
            <div className="monitor-scroll">
              <table
                className="monitor-table execution-history-table"
                role="table"
                aria-label="Execution results"
              >
                <thead>
                  <tr>
                    <th scope="col">Workflow</th>
                    <th scope="col">Status</th>
                    <th scope="col">Environment</th>
                    <th scope="col">Started</th>
                  </tr>
                </thead>
                <tbody>
                  {history.data.items.map((item) => (
                    <tr key={item.id} role="row">
                      <td role="cell">
                        <span className="history-cell-label" aria-hidden="true">
                          Workflow
                        </span>
                        <Link
                          to={
                            base +
                            "/workflow/" +
                            item.workflow_id +
                            "?execution=" +
                            item.id
                          }
                        >
                          {item.workflow_name}
                        </Link>
                      </td>
                      <td role="cell">
                        <span className="history-cell-label" aria-hidden="true">
                          Status
                        </span>
                        <span>{item.status}</span>
                      </td>
                      <td role="cell">
                        <span className="history-cell-label" aria-hidden="true">
                          Environment
                        </span>
                        <span>{item.mode}</span>
                      </td>
                      <td role="cell">
                        <span className="history-cell-label" aria-hidden="true">
                          Started
                        </span>
                        <span>
                          {new Date(
                            item.started_at || item.created_at,
                          ).toLocaleString()}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
        {!!history.data?.total && (
          <div className="history-pagination">
            <p role="status">
              {history.data.total}{" "}
              {history.data.total === 1 ? "execution" : "executions"}
              {totalPages > 1 && ` · Page ${page} of ${totalPages}`}
            </p>
            {totalPages > 1 && (
              <nav className="actions" aria-label="Execution pages">
                <button
                  className="button"
                  type="button"
                  disabled={page === 1}
                  onClick={() => setPage(page - 1)}
                >
                  Previous
                </button>
                <button
                  className="button"
                  type="button"
                  disabled={page >= totalPages}
                  onClick={() => setPage(page + 1)}
                >
                  Next
                </button>
              </nav>
            )}
          </div>
        )}
      </section>
    </>
  );
}
