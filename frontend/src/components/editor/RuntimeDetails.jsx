import { useState } from "react";
import { errorMessage, write } from "../../services/api";
import { useTenantQuery } from "../../services/workspaces";
import { JsonInput } from "./EditorPanels";

export default function RuntimeDetails({
  account,
  route,
  run,
  editable,
  manager,
  refreshExecution,
}) {
  const runtime = useTenantQuery(account, route + "/runtime", 1200);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [variables, setVariables] = useState(null);
  const [payload, setPayload] = useState({});
  const [valid, setValid] = useState(true);
  const data = runtime.data;
  const active = ["QUEUED", "RUNNING", "WAITING", "PAUSED", "PAUSING"].includes(
    run.status,
  );
  const failed = data?.attempts.filter(
    (item) => item.state === "FAILED" || item.state === "EXPIRED",
  );
  async function request(method, path, value) {
    setError("");
    setBusy(true);
    try {
      await write(method, route + path, value, { private: true });
      setVariables(null);
      await Promise.all([runtime.refetch(), refreshExecution()]);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  }
  return (
    <details
      className="panel runtime-details"
      open={run.status === "WAITING" || undefined}
    >
      <summary>Waiting steps, attempts and recovery events</summary>
      {runtime.isError && (
        <p className="error" role="alert">
          {errorMessage(runtime.error)}
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {data?.waits
        .filter((item) => item.status === "WAITING")
        .map((item) => (
          <section key={item.node_id}>
            <strong>
              {item.kind} · {item.node_id}
            </strong>
            {item.due_at && (
              <p>Next check {new Date(item.due_at).toLocaleString()}</p>
            )}
            {active &&
              item.kind === "approval" &&
              manager &&
              [true, false].map((approved) => (
                <button
                  key={String(approved)}
                  className="button"
                  disabled={busy}
                  onClick={() =>
                    request("POST", "/signals", {
                      name: item.parameters.signal,
                      key: crypto.randomUUID(),
                      data: { approved },
                    })
                  }
                >
                  {approved ? "Approve" : "Decline"}
                </button>
              ))}
            {active && editable && item.kind === "wait-condition" && (
              <>
                <JsonInput
                  label="Signal data"
                  value={payload}
                  onChange={setPayload}
                  onValidity={setValid}
                />
                <button
                  className="button"
                  disabled={!valid || busy}
                  onClick={() =>
                    request("POST", "/signals", {
                      name: item.parameters.signal,
                      key: crypto.randomUUID(),
                      data: payload,
                    })
                  }
                >
                  Send {item.parameters.signal} signal
                </button>
              </>
            )}
          </section>
        ))}
      {active && editable && data && (
        <section>
          <JsonInput
            label="Runtime variables"
            value={variables ?? data.variables}
            onChange={setVariables}
          />
          <button
            className="button"
            disabled={variables === null || busy}
            onClick={() =>
              request("PUT", "/runtime", { variables, revision: data.revision })
            }
          >
            Update variables
          </button>
        </section>
      )}
      <h3>Task attempts</h3>
      <ul>
        {data?.attempts.map((item) => (
          <li key={item.node_id + ":" + item.fence}>
            {item.node_id} · Attempt {item.fence} · {item.state}
            {item.error && " · " + item.error}
          </li>
        ))}
      </ul>
      {manager &&
        run.status === "FAILED" &&
        [...new Set(failed?.map((item) => item.node_id))].map(
          (id) =>
            run.tasks.some(
              (task) => task.node_id === id && task.status === "FAILED",
            ) && (
              <button
                key={id}
                className="button"
                disabled={busy}
                onClick={() => {
                  if (
                    window.confirm(
                      "Redrive this failed task? Review any external operation before repeating it.",
                    )
                  ) {
                    request("POST", "/redrive", {
                      node_id: id,
                      confirm_side_effect: true,
                    });
                  }
                }}
              >
                Redrive {id}
              </button>
            ),
        )}
      <h3>Execution events</h3>
      <ul>
        {data?.events.map((event) => (
          <li key={event.id}>
            {new Date(event.created_at).toLocaleTimeString()} · {event.kind}
            {event.node_id && " · " + event.node_id}
          </li>
        ))}
      </ul>
    </details>
  );
}
