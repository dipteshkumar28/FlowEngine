import { useState } from "react";
import { useLocation } from "react-router-dom";
import { errorMessage, write } from "../services/api";
import { useTenantQuery } from "../services/workspaces";

export default function GmailSettings({ account }) {
  const location = useLocation();
  const gmail = useTenantQuery(account, "/gmail");
  const deliveries = useTenantQuery(account, "/gmail/deliveries");
  const [working, setWorking] = useState(false);
  const [message, setMessage] = useState("");
  const status = new URLSearchParams(location.search).get("gmail");
  async function connect() {
    setWorking(true);
    setMessage("");
    try {
      if (gmail.data?.connected) {
        const result = await write("DELETE", "/gmail", undefined, { private: true });
        setMessage(result.provider_revoked ? "Gmail disconnected" : "Gmail disconnected in FlowEngine");
        await gmail.refetch();
      } else {
        const { url } = await write("POST", "/gmail/authorize", {}, { private: true });
        window.location.assign(url);
      }
    } catch (error) {
      setMessage(errorMessage(error));
    } finally {
      setWorking(false);
    }
  }
  return (
    <section className="stack">
      <h2>Gmail delivery</h2>
      {status === "failed" && <p role="alert">Gmail authorization failed. Use your verified FlowEngine email.</p>}
      {message && <p role="status">{message}</p>}
      {gmail.data?.connected && <p>Sending from {gmail.data.email}</p>}
      {gmail.data && !gmail.data.enabled && <p>Gmail authorization is unavailable.</p>}
      {gmail.data?.enabled && (
        <button className="button" disabled={working} onClick={connect}>
          {gmail.data.connected ? "Disconnect Gmail" : "Authorize Gmail sending"}
        </button>
      )}
      {!!deliveries.data?.length && <ul>{deliveries.data.map((delivery) => (
        <li key={delivery.id}>{delivery.recipient} · {delivery.state} · {delivery.attempts} attempts</li>
      ))}</ul>}
    </section>
  );
}
