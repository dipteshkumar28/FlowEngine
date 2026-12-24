import { useState } from "react";
import { Link } from "react-router-dom";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { errorMessage } from "../services/api";
import { useTenantQuery } from "../services/workspaces";

export default function DashboardAnalytics({ account, spaces }) {
  const [chosen, setChosen] = useState("");
  const [days, setDays] = useState("14");
  const workspace = spaces.some((space) => space.id === chosen)
    ? chosen
    : spaces[0]?.id;
  const base = workspace ? "/workspaces/" + workspace : null;
  const report = useTenantQuery(
    account,
    base && base + "/analytics?days=" + days,
    30000,
  );
  if (!workspace) return null;
  const data = report.data;

  return (
    <section
      className="panel dashboard-analytics"
      aria-labelledby="analytics-heading"
    >
      <div className="section-heading">
        <h2 id="analytics-heading">Workflow analytics</h2>
        <Link className="button" to={base + "/executions"}>
          Execution history
        </Link>
      </div>
      <div className="monitor-filters">
        <label>
          Analytics workspace{" "}
          <select
            value={workspace}
            onChange={(event) => setChosen(event.target.value)}
          >
            {spaces.map((space) => (
              <option key={space.id} value={space.id}>
                {space.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Analytics period{" "}
          <select
            value={days}
            onChange={(event) => setDays(event.target.value)}
          >
            <option value="7">Last 7 days</option>
            <option value="14">Last 14 days</option>
            <option value="30">Last 30 days</option>
          </select>
        </label>
      </div>
      {report.isPending && <p role="status">Loading analytics…</p>}
      {report.isError && (
        <p className="error" role="alert">
          {errorMessage(report.error)}
        </p>
      )}
      {data && (
        <>
          <dl className="monitor-metrics">
            {[
              ["Workflows", data.workflows],
              ["Executions", data.executions],
              [
                "Success rate",
                data.success_rate == null ? "—" : data.success_rate + "%",
              ],
              ["Failures", data.failed],
              [
                "Mean duration",
                data.mean_seconds == null ? "—" : data.mean_seconds + " s",
              ],
              ["Retries", data.retries],
              ["Active schedules", data.active_schedules],
              ["Pending approvals", data.pending_approvals],
            ].map(([title, value]) => (
              <div key={title}>
                <dt>{title}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          {data.daily.length === 0 ? (
            <p>No executions in this period.</p>
          ) : (
            <figure aria-label="Daily execution outcomes">
              <figcaption>Daily executions by outcome</figcaption>
              <ResponsiveContainer width="100%" height={250}>
                <LineChart data={data.daily} accessibilityLayer>
                  <CartesianGrid stroke="var(--stroke)" vertical={false} />
                  <XAxis
                    dataKey="date"
                    fontSize={12}
                    tickFormatter={(day) => day.slice(5)}
                  />
                  <YAxis allowDecimals={false} fontSize={12} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: "var(--surface)",
                      color: "var(--ink)",
                    }}
                  />
                  <Line
                    name="Executions"
                    type="monotone"
                    dataKey="executions"
                    stroke="#6386e5"
                    isAnimationActive={false}
                  />
                  <Line
                    name="Succeeded"
                    type="monotone"
                    dataKey="succeeded"
                    stroke="#369565"
                    isAnimationActive={false}
                  />
                  <Line
                    name="Failed"
                    type="monotone"
                    dataKey="failed"
                    stroke="#dd5e62"
                    isAnimationActive={false}
                  />
                </LineChart>
              </ResponsiveContainer>
              <details>
                <summary>Daily data table</summary>
                <table className="monitor-table">
                  <thead>
                    <tr>
                      <th scope="col">Date</th>
                      <th scope="col">Executions</th>
                      <th scope="col">Succeeded</th>
                      <th scope="col">Failed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.daily.map((day) => (
                      <tr key={day.date}>
                        <td>{day.date}</td>
                        <td>{day.executions}</td>
                        <td>{day.succeeded}</td>
                        <td>{day.failed}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </details>
            </figure>
          )}
        </>
      )}
    </section>
  );
}
