import { useState } from "react";
import { useTenantAction, useTenantQuery } from "../../services/workspaces";
import { errorMessage, write } from "../../services/api";

const modes = ["ONCE", "DAILY", "WEEKLY", "MONTHLY", "INTERVAL", "CRON"];
const sources = ["EMAIL", "FILE", "DATABASE", "POLLING", "GITHUB"];
const apiOrigin = new URL(
  process.env.REACT_APP_API_URL || "http://localhost:8100/api/v1",
).origin;

function selectOptions(values) {
  return values.map((value) => <option key={value}>{value}</option>);
}

function datetime(value) {
  return value ? new Date(value).toLocaleString() : "—";
}

function toLocalDate(value, timeZone) {
  if (!value) return "";
  const parts = new Intl.DateTimeFormat("en", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(value));
  const fields = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  return `${fields.year}-${fields.month}-${fields.day}T${fields.hour}:${fields.minute}`;
}

function TriggerChoice({ nodes, choice }) {
  return (
    <label>
      Trigger node
      <select name="trigger_node" defaultValue={choice || ""}>
        <option value="">All event triggers</option>
        {nodes
          .filter((node) => node.spec.trigger === "EVENT")
          .map((node) => (
            <option key={node.id} value={node.id}>
              {node.label || node.spec.label}
            </option>
          ))}
      </select>
    </label>
  );
}

function ScheduleForm({ item, nodes, save, busy }) {
  const [mode, setMode] = useState(item?.mode || "INTERVAL");
  const [provider, setProvider] = useState(item?.provider || "");
  const [preview, setPreview] = useState([]);
  const [error, setError] = useState("");
  async function submit(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setError("");
    try {
      const value = {
        name: form.get("name"),
        mode,
        environment: form.get("environment"),
        timezone: form.get("timezone"),
        starts_at: form.get("starts_at") || null,
        time: form.get("time") || "09:00",
        weekday: Number(form.get("weekday") || 0),
        day: Number(form.get("day") || 1),
        interval: Number(form.get("interval") || 300),
        cron: form.get("cron") || "0 9 * * *",
        missed: form.get("missed"),
        overlap: form.get("overlap"),
        enabled: form.has("enabled"),
        trigger_node: form.get("trigger_node") || null,
        input: JSON.parse(form.get("input") || "null"),
        provider: mode === "INTERVAL" ? provider || null : null,
        provider_config: JSON.parse(form.get("provider_config") || "{}"),
      };
      const result = await save(
        value,
        event.nativeEvent.submitter?.value === "preview",
      );
      if (result?.occurrences) setPreview(result.occurrences);
    } catch (failure) {
      setError(
        failure instanceof SyntaxError
          ? "Enter valid JSON"
          : errorMessage(failure),
      );
    }
  }
  const calendar = ["DAILY", "WEEKLY", "MONTHLY"].includes(mode);
  return (
    <form className="stack" onSubmit={submit}>
      <label>
        Name
        <input
          name="name"
          placeholder="Daily report"
          required
          maxLength={100}
          defaultValue={item?.name}
        />
      </label>
      <label>
        Recurrence
        <select value={mode} onChange={(event) => setMode(event.target.value)}>
          {selectOptions(modes)}
        </select>
      </label>
      <label>Execution environment
        <select name="environment" defaultValue={item?.environment || "TEST"}>
          <option>TEST</option>
          <option>PRODUCTION</option>
        </select>
      </label>
      <label>
        Time zone
        <input
          placeholder="America/New_York"
          name="timezone"
          required
          defaultValue={
            item?.timezone ||
            Intl.DateTimeFormat().resolvedOptions().timeZone ||
            "UTC"
          }
        />
      </label>
      {["ONCE", "INTERVAL"].includes(mode) && (
        <label>
          Start datetime
          <input
            name="starts_at"
            type="datetime-local"
            required={mode === "ONCE"}
            defaultValue={toLocalDate(item?.starts_at, item?.timezone)}
          />
        </label>
      )}
      {calendar && (
        <label>
          Local time
          <input
            name="time"
            type="time"
            required
            defaultValue={item?.time || "09:00"}
          />
        </label>
      )}
      {mode === "WEEKLY" && (
        <label>
          Day of week
          <select name="weekday" defaultValue={item?.weekday ?? 1}>
            {[
              "Sunday",
              "Monday",
              "Tuesday",
              "Wednesday",
              "Thursday",
              "Friday",
              "Saturday",
            ].map((name, index) => (
              <option key={name} value={index}>
                {name}
              </option>
            ))}
          </select>
        </label>
      )}
      {mode === "MONTHLY" && (
        <label>
          Day of month
          <input
            placeholder="1"
            name="day"
            type="number"
            min={1}
            max={31}
            defaultValue={item?.day || 1}
          />
        </label>
      )}
      {mode === "CRON" && (
        <label>
          Cron expression
          <input
            placeholder="0 9 * * 1-5"
            name="cron"
            required
            defaultValue={item?.cron || "0 9 * * *"}
          />
        </label>
      )}
      {mode === "INTERVAL" && (
        <>
          <label>
            Interval in seconds
            <input
              placeholder="300"
              name="interval"
              type="number"
              min={provider ? 30 : 10}
              defaultValue={item?.interval || 300}
            />
          </label>
          <label>
            Polling provider
            <select
              value={provider}
              onChange={(event) => setProvider(event.target.value)}
            >
              <option value="">Timed execution</option>
              {selectOptions(sources)}
            </select>
          </label>
          {provider && (
            <label>
              Provider configuration JSON
              <textarea
                placeholder={JSON.stringify(
                  provider === "FILE"
                    ? { path: "incoming/orders.json" }
                    : provider === "POLLING"
                      ? { url: "https://api.example.com/status" }
                      : {},
                )}
                name="provider_config"
                rows={3}
                defaultValue={JSON.stringify(
                  item?.provider_config ||
                    (provider === "FILE"
                      ? { path: "" }
                      : provider === "POLLING"
                        ? { url: "" }
                        : provider === "GITHUB"
                          ? { repository: "" }
                          : {}),
                  null,
                  2,
                )}
              />
            </label>
          )}
        </>
      )}
      <TriggerChoice nodes={nodes} choice={item?.trigger_node} />
      <label>
        Missed runs
        <select name="missed" defaultValue={item?.missed || "LATEST"}>
          {selectOptions(["LATEST", "CATCH_UP", "SKIP"])}
        </select>
      </label>
      <label>
        Overlap policy
        <select name="overlap" defaultValue={item?.overlap || "SKIP"}>
          {selectOptions(["SKIP", "QUEUE", "ALLOW"])}
        </select>
      </label>
      <label>
        Trigger input JSON
        <textarea
          placeholder={'{"source": "schedule"}'}
          name="input"
          rows={3}
          defaultValue={JSON.stringify(item?.input ?? {}, null, 2)}
        />
      </label>
      <label className="check">
        <input
          name="enabled"
          type="checkbox"
          defaultChecked={item?.enabled ?? true}
        />
        Enabled
      </label>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {preview.length > 0 && (
        <ul>
          {preview.map((value) => (
            <li key={value}>{datetime(value)}</li>
          ))}
        </ul>
      )}
      <div className="actions">
        <button className="button" value="preview" disabled={busy}>
          Preview next runs
        </button>
        <button className="button primary" value="save" disabled={busy}>
          Save schedule
        </button>
      </div>
    </form>
  );
}

function WebhookForm({ item, nodes, save, busy }) {
  return (
    <form
      className="stack"
      onSubmit={(event) => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        save({
          name: form.get("name"),
          auth: form.get("auth"),
          trigger_node: form.get("trigger_node") || null,
          test: form.has("test"),
          production: form.has("production"),
          response_seconds: Number(form.get("response_seconds")),
          required_fields: form
            .get("required_fields")
            .split(",")
            .map((value) => value.trim())
            .filter(Boolean),
        });
      }}
    >
      <label>
        Name
        <input
          name="name"
          placeholder="Order updates"
          required
          maxLength={100}
          defaultValue={item?.name}
        />
      </label>
      <TriggerChoice nodes={nodes} choice={item?.trigger_node} />
      <label>
        Authentication
        <select name="auth" defaultValue={item?.auth || "HMAC"}>
          {selectOptions(["HMAC", "BEARER", "GITHUB"])}
        </select>
      </label>
      <label>
        Required JSON fields, comma separated
        <input
          placeholder="order_id, status"
          name="required_fields"
          defaultValue={item?.required_fields?.join(", ")}
        />
      </label>
      <label>
        Wait for response in seconds
        <input
          placeholder="0"
          name="response_seconds"
          type="number"
          min={0}
          max={5}
          defaultValue={item?.response_seconds || 0}
        />
      </label>
      <label className="check">
        <input
          name="test"
          type="checkbox"
          defaultChecked={item?.test ?? true}
        />
        Arm a test delivery
      </label>
      <label className="check">
        <input
          name="production"
          type="checkbox"
          defaultChecked={item?.production ?? false}
        />
        Enable production URL
      </label>
      <button className="button primary" disabled={busy}>
        Save webhook
      </button>
    </form>
  );
}

export default function Automation({ account, route, nodes }) {
  const [tab, setTab] = useState("schedules");
  const [item, setItem] = useState(null);
  const [credentials, setCredentials] = useState(null);
  const [history, setHistory] = useState("");
  const action = useTenantAction(account);
  const collection = useTenantQuery(account, route + "/" + tab, 4000);
  const events = useTenantQuery(
    account,
    history ? route + "/schedules/" + history + "/history" : null,
  );
  function select(value) {
    setTab(value);
    setItem(null);
    setCredentials(null);
    setHistory("");
  }
  async function save(value, justPreview) {
    if (justPreview)
      return write("POST", route + "/schedules/preview", value, {
        private: true,
      });
    const suffix = item?.id ? "/" + item.id : "";
    const saved = await action.mutateAsync({
      method: suffix ? "PUT" : "POST",
      route: route + "/" + tab + suffix,
      data: value,
    });
    setCredentials(saved.secrets || null);
    setItem(saved);
    return saved;
  }
  return (
    <div className="stack">
      <nav className="editor-tabs" aria-label="Automation settings">
        <button
          type="button"
          aria-pressed={tab === "schedules"}
          onClick={() => select("schedules")}
        >
          Schedules
        </button>
        <button
          type="button"
          aria-pressed={tab === "webhooks"}
          onClick={() => select("webhooks")}
        >
          Webhooks
        </button>
      </nav>
      {collection.isError && (
        <p role="alert" className="error">
          {errorMessage(collection.error)}
        </p>
      )}
      <ul className="editor-dialog-list">
        {collection.data?.map((entry) => (
          <li key={entry.id}>
            <button
              className="button"
              onClick={() => {
                setItem(entry);
                setCredentials(null);
                setHistory("");
              }}
            >
              {entry.name}
            </button>
            {tab === "schedules" && (
              <>
                <small>
                  {entry.enabled ? datetime(entry.next_at) : "Disabled"}
                </small>
                <button className="button" onClick={() => setHistory(entry.id)}>
                  History
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
      <button
        className="button"
        type="button"
        onClick={() => {
          setItem({});
          setCredentials(null);
          setHistory("");
        }}
      >
        {tab === "schedules" ? "New schedule" : "New webhook"}
      </button>
      {history && (
        <ul className="editor-dialog-list">
          {events.data?.map((row) => (
            <li key={row.scheduled_at}>
              <time>{datetime(row.scheduled_at)}</time>
              <strong>{row.status}</strong>
              <small>{row.execution_id}</small>
            </li>
          ))}
        </ul>
      )}
      {item && tab === "schedules" && (
        <ScheduleForm
          key={item.id || "new"}
          item={item}
          nodes={nodes}
          save={save}
          busy={action.isPending}
        />
      )}
      {item && tab === "webhooks" && (
        <>
          <WebhookForm
            key={item.id || "new"}
            item={item}
            nodes={nodes}
            save={(value) => save(value).catch(() => {})}
            busy={action.isPending}
          />
          {item.id && (
            <>
              <label>
                Test URL
                <input readOnly value={apiOrigin + item.test_path} />
              </label>
              <label>
                Production URL
                <input readOnly value={apiOrigin + item.production_path} />
              </label>
              <button
                className="button"
                disabled={action.isPending}
                onClick={() =>
                  action.mutate(
                    {
                      method: "POST",
                      route: route + "/webhooks/" + item.id + "/rotate",
                    },
                    { onSuccess: (data) => setCredentials(data.secrets) },
                  )
                }
              >
                Rotate secrets
              </button>
            </>
          )}
          {credentials && (
            <div className="stack">
              <p>
                Copy these secrets now. The server only reveals them when
                created or rotated.
              </p>
              <label>
                Test secret
                <input readOnly value={credentials.test} />
              </label>
              <label>
                Production secret
                <input readOnly value={credentials.production} />
              </label>
            </div>
          )}
        </>
      )}
    </div>
  );
}
