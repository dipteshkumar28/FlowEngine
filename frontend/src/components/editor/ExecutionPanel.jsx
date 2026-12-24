import { useEffect, useState } from "react";
import { useTenantQuery } from "../../services/workspaces";
import { errorMessage, write } from "../../services/api";
import RuntimeDetails from "./RuntimeDetails";
import { useLive } from "../../hooks/useLive";
import { DataView, JsonInput } from "./EditorPanels";

const settled = new Set(["SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"]);
const finishedTasks = new Set([
  "SUCCEEDED",
  "FAILED",
  "FAILED_CONTINUED",
  "SKIPPED",
  "CANCELLED",
]);

export function useExecution(account, route, id) {
  const path = id ? route + "/executions/" + id : null;
  const connection = useLive(account, path, [
    path,
    path && path + "/runtime",
    route + "/executions",
  ]);
  const query = useTenantQuery(account, path, (entry) =>
    settled.has(entry.state.data?.status) || connection === "live"
      ? false
      : 2000,
  );
  return { ...query, connection };
}

export default function ExecutionPanel({
  account,
  route,
  editable,
  manager,
  executionId,
  execution,
  selectExecution,
  selectNode,
  selectedNode,
  testResult,
  input,
  setInput,
  trigger,
  setTrigger,
  mode,
  setMode,
  triggerNode,
  setTriggerNode,
  triggerNodes,
  onClose,
  sampleValid,
  setSampleValid,
}) {
  const history = useTenantQuery(account, route + "/executions", 3000);
  const [controlError, setControlError] = useState("");
  const [busy, setBusy] = useState(false);
  const [port, setPort] = useState("");
  const run = execution.data;
  const tasks = run?.tasks || [];
  const visible = tasks.find((task) => task.node_id === selectedNode);
  const result = testResult?.nodeId === selectedNode ? testResult : visible;
  const outputKeys = Object.keys(result?.outputs || {});
  const viewPort = outputKeys.includes(port) ? port : outputKeys[0];
  const done = tasks.filter((task) => finishedTasks.has(task.status)).length;
  const triggers = triggerNodes.filter((node) => node.spec.trigger === trigger);
  const chosenForm =
    trigger === "FORM" &&
    (triggers.find((node) => node.id === triggerNode) || triggers[0]);
  const fields =
    chosenForm && Array.isArray(chosenForm.parameters.required_fields)
      ? [...new Set(chosenForm.parameters.required_fields)].filter(
          (name) => typeof name === "string" && /^[a-zA-Z0-9_-]+$/.test(name),
        )
      : [];

  useEffect(() => {
    setControlError("");
  }, [executionId]);

  async function command(action) {
    setBusy(true);
    setControlError("");
    try {
      await write(
        "POST",
        route + "/executions/" + executionId + "/control",
        { action },
        { private: true },
      );
      await execution.refetch();
    } catch (error) {
      setControlError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="execution-panel" aria-label="Execution inspector">
      <header>
        <h2>Executions</h2>
        {executionId && (
          <span className="execution-connection" role="status">
            {execution.connection === "live"
              ? "Live updates"
              : "Syncing execution"}
          </span>
        )}
        {run && (
          <>
            <span role="status" className="execution-status">
              {run.status} · {done}/{tasks.length} nodes
            </span>
            <progress
              aria-label="Execution progress"
              max={tasks.length || 1}
              value={done}
            />
          </>
        )}
        <div className="actions">
          {editable &&
            ["QUEUED", "RUNNING", "WAITING"].includes(run?.status) && (
              <button
                className="button"
                disabled={busy}
                onClick={() => command("PAUSE")}
              >
                Pause
              </button>
            )}
          {editable && run?.status === "PAUSED" && (
            <button
              className="button"
              disabled={busy}
              onClick={() => command("RESUME")}
            >
              Resume
            </button>
          )}
          {editable &&
            ["QUEUED", "RUNNING", "WAITING", "PAUSING", "PAUSED"].includes(
              run?.status,
            ) && (
              <button
                className="button danger"
                disabled={busy}
                onClick={() => command("CANCEL")}
              >
                Cancel run
              </button>
            )}
          <button className="button" type="button" onClick={onClose}>
            Close
          </button>
        </div>
      </header>
      {(controlError || run?.error || execution.isError || history.isError) && (
        <p role="alert" className="error">
          {controlError ||
            run?.error ||
            errorMessage(execution.error || history.error)}
        </p>
      )}
      <div className="execution-grid">
        <section className="stack">
          <label>
            Execution
            <select
              value={executionId || ""}
              onChange={(event) => selectExecution(event.target.value)}
            >
              <option value="">Choose an execution</option>
              {history.data?.map((item) => (
                <option key={item.id} value={item.id}>
                  {new Date(item.created_at).toLocaleString()} · {item.mode} ·{" "}
                  {item.status} · v{item.version}
                </option>
              ))}
            </select>
          </label>
          {editable && (
            <>
              <label>
                Execution environment
                <select
                  value={mode}
                  onChange={(event) => setMode(event.target.value)}
                >
                  <option value="TEST">Test · saved draft</option>
                  <option value="PRODUCTION">
                    Production · active version
                  </option>
                </select>
              </label>
              <label>
                Trigger
                <select
                  value={trigger}
                  onChange={(event) => {
                    setTrigger(event.target.value);
                    setTriggerNode("");
                  }}
                >
                  <option value="MANUAL">Manual</option>
                  <option value="FORM">Form</option>
                  <option value="EVENT">Event</option>
                  <option value="ERROR">Error</option>
                </select>
              </label>
              {triggers.length > 0 && (
                <label>
                  Entry node
                  <select
                    value={triggerNode}
                    onChange={(event) => setTriggerNode(event.target.value)}
                  >
                    <option value="">All matching triggers</option>
                    {triggers.map((node) => (
                      <option key={node.id} value={node.id}>
                        {node.label || node.spec.label}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {fields.length > 0 && (
                <fieldset className="target-options">
                  <legend>Form fields</legend>
                  {fields.map((name) => (
                    <label key={name}>
                      {name}
                      <input
                        placeholder={`Enter ${name.replaceAll("_", " ")}`}
                        value={
                          typeof input?.[name] === "string" ? input[name] : ""
                        }
                        onChange={(event) => {
                          const current =
                            input &&
                            typeof input === "object" &&
                            !Array.isArray(input)
                              ? input
                              : {};
                          setInput({ ...current, [name]: event.target.value });
                        }}
                      />
                    </label>
                  ))}
                </fieldset>
              )}
              <JsonInput
                label="Test or trigger input"
                value={input}
                onChange={setInput}
                onValidity={setSampleValid}
              />
              {!sampleValid && (
                <p>Fix the sample input before testing or running.</p>
              )}
            </>
          )}
          {tasks.length > 0 && (
            <ul className="editor-task-list">
              {tasks.map((task) => (
                <li key={task.node_id}>
                  <button
                    type="button"
                    aria-pressed={selectedNode === task.node_id}
                    onClick={() => selectNode(task.node_id)}
                  >
                    <span>{task.label}</span>
                    <small>{task.status}</small>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
        <DataView
          title="Input"
          value={result?.input === undefined ? run?.input : result.input}
        />
        <div>
          {outputKeys.length > 1 && (
            <label>
              Output port
              <select
                value={viewPort}
                onChange={(event) => setPort(event.target.value)}
              >
                {outputKeys.map((key) => (
                  <option key={key} value={key}>
                    {key}
                  </option>
                ))}
              </select>
            </label>
          )}
          <DataView title="Output" value={result?.outputs?.[viewPort]} />
          {result?.error && (
            <p role="alert" className="error">
              {result.error}
            </p>
          )}
          {result?.logs?.length > 0 && (
            <section className="editor-logs">
              <h3>Logs</h3>
              <ul>
                {result.logs.map((message, index) => (
                  <li key={index}>{message}</li>
                ))}
              </ul>
            </section>
          )}
        </div>
      </div>
      {run && (
        <RuntimeDetails
          key={run.id}
          account={account}
          route={route + "/executions/" + run.id}
          run={run}
          editable={editable}
          manager={manager}
          refreshExecution={execution.refetch}
        />
      )}
    </section>
  );
}
