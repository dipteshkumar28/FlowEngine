import { useState } from "react";
import { errorMessage, write } from "../../services/api";
import { useTenantQuery } from "../../services/workspaces";

const fields = {
  API_KEY: ["header", "key"],
  BEARER: ["token"],
  BASIC: ["username", "password"],
  OAUTH: ["access_token"],
  SMTP: ["username", "password"],
  IMAP: ["username", "password"],
  FTP: ["username", "password"],
  SFTP: ["username", "password"],
  AWS: ["access_key", "secret_key", "session_token"],
  DATABASE: ["username", "password", "database"],
};

export default function Credentials({ account, route, workspaceRoute, manager, projectId }) {
  const base = workspaceRoute + "/credentials";
  const flowId = route.split("/").at(-1);
  const credentials = useTenantQuery(account, base + "?workflow_id=" + flowId);
  const [selected, setSelected] = useState(null);
  const [kind, setKind] = useState("BEARER");
  const [view, setView] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const history = useTenantQuery(account, selected && view === "history" ? base + "/" + selected.id + "/history" : null);

  async function action(method, path, data, form) {
    setBusy(true);
    setMessage("");
    try {
      const result = await write(method, path, data, { private: true });
      if (form) form.reset();
      setSelected((previous) => result?.id ? result : result?.deleted ? null : previous);
      if (result?.result) {
        setMessage(result.result === "MOCK" ? "Test credential validated locally" :
          result.connected ? "Destination accepted the connection" : "Connection failed");
      } else {
        setView("");
      }
      await credentials.refetch();
    } catch (error) {
      setMessage(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  function save(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const secrets = Object.fromEntries(fields[view === "rotate" ? selected.kind : kind]
      .map((key) => [key, data.get(key)]).filter(([key, value]) => key !== "session_token" || value));
    if (view === "rotate") {
      return action("POST", base + "/" + selected.id + "/rotate", { secrets }, form);
    }
    return action("POST", base, {
      name: data.get("name"), mode: data.get("mode"), destination: data.get("destination"),
      kind, secrets,
      ...(data.get("scope") === "PROJECT" ? { project_id: projectId } : { workflow_id: flowId }),
    }, form);
  }

  return (
    <div className="stack">
      {message && <p role="status">{message}</p>}
      {credentials.isError && <p role="alert">{errorMessage(credentials.error)}</p>}
      <ul>
        {credentials.data?.map((row) => <li key={row.id}>
          <button className="button" onClick={() => { setSelected(row); setView(""); }}>
            {row.name} · {row.mode} · {row.kind}
          </button>
        </li>)}
      </ul>
      {manager && <button className="button" onClick={() => { setSelected(null); setView("create"); }}>
        New credential
      </button>}
      {selected && (
        <section className="stack">
          <h3>{selected.name}</h3>
          <p>{selected.destination} · Revision {selected.revision}</p>
          <button className="button" onClick={() => setView("history")}>Usage history</button>
          {manager && (
            <div className="editor-tabs">
              <button className="button" disabled={busy} onClick={() => action("POST", base + "/" + selected.id + "/test", {})}>Test connection</button>
              <button className="button" disabled={busy} onClick={() => setView("rename")}>Rename</button>
              <button className="button" disabled={busy} onClick={() => setView("rotate")}>Rotate secret</button>
              <button className="button" disabled={busy} onClick={() => action("POST", base + "/" + selected.id + "/rotate", {})}>Re-encrypt</button>
              <button className="button danger" disabled={busy} onClick={() => setView("delete")}>Delete</button>
            </div>
          )}
        </section>
      )}
      {view === "history" && <ul>{history.data?.map((item) => <li key={item.id}>
        {item.action} · {item.result} · {new Date(item.created_at).toLocaleString()}
      </li>)}</ul>}
      {view === "delete" && <button className="button danger" disabled={busy}
        onClick={() => action("DELETE", base + "/" + selected.id)}>Confirm credential deletion</button>}
      {view === "rename" && (
        <form className="stack" onSubmit={(event) => {
          event.preventDefault();
          action("PATCH", base + "/" + selected.id, { name: new FormData(event.currentTarget).get("name") }, event.currentTarget);
        }}>
          <label>
            Name
            <input name="name" placeholder="Order API" defaultValue={selected.name} maxLength={100} required />
          </label>
          <button className="button" disabled={busy}>Save name</button>
        </form>
      )}
      {["create", "rotate"].includes(view) && (
        <form key={view} className="stack" onSubmit={save} autoComplete="off">
          {view === "create" && (
            <>
              <label>
                Name
                <input name="name" placeholder="Order API" maxLength={100} required />
              </label>
              <label>Environment<select name="mode"><option>TEST</option><option>PRODUCTION</option></select></label>
              <label>Type<select value={kind} onChange={(event) => setKind(event.target.value)}>
                {Object.keys(fields).map((key) => <option key={key}>{key}</option>)}
              </select></label>
              <label>Destination origin<input name="destination" maxLength={512} required placeholder="https://api.example.com" /></label>
              <label>Scope<select name="scope"><option value="WORKFLOW">Workflow</option>
                {projectId && <option value="PROJECT">Project</option>}
              </select></label>
            </>
          )}
          {fields[view === "rotate" ? selected.kind : kind].map((field) => (
            <label key={field}>{field.replaceAll("_", " ")}
              <input
                name={field}
                type={["header", "username", "database"].includes(field) ? "text" : "password"}
                placeholder={field === "session_token" ? "Optional session token" : `Enter ${field.replaceAll("_", " ")}`}
                autoComplete="off"
                maxLength={4096}
                required={field !== "session_token"}
              />
            </label>
          ))}
          <button className="button" disabled={busy}>Save credential</button>
        </form>
      )}
    </div>
  );
}
