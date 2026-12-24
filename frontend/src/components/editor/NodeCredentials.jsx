import { useState } from "react";
import { useTenantQuery } from "../../services/workspaces";

export default function NodeCredentials({ account, route, workspaceRoute, node, allowedKinds, update, onClose }) {
  const credentials = useTenantQuery(account,
    workspaceRoute + "/credentials?workflow_id=" + route.split("/").at(-1));
  const [error, setError] = useState("");
  function submit(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      update({
        credential_test_id: form.get("TEST") || null,
        credential_production_id: form.get("PRODUCTION") || null,
        mock_response: JSON.parse(form.get("mock") || "null"),
      });
      onClose();
    } catch {
      setError("Enter a valid JSON test response");
    }
  }
  return <form className="stack" onSubmit={submit}>
    {["TEST", "PRODUCTION"].map((mode) => (
      <label key={mode}>{mode === "TEST" ? "Test credential" : "Production credential"}
        <select name={mode} defaultValue={node[mode === "TEST" ? "credential_test_id" : "credential_production_id"] || ""}>
          <option value="">No credential</option>
          {credentials.data?.filter((row) => row.mode === mode && (allowedKinds?.length ? allowedKinds : ["API_KEY", "BEARER", "BASIC", "OAUTH"]).includes(row.kind))
            .map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}
        </select>
      </label>
    ))}
    <label>
      Mock response JSON
      <textarea
        name="mock"
        placeholder={'{"status": "ok"}'}
        defaultValue={JSON.stringify(node.mock_response ?? null, null, 2)}
      />
    </label>
    {error && <p role="alert">{error}</p>}
    <button className="button primary">Save node settings</button>
  </form>;
}
