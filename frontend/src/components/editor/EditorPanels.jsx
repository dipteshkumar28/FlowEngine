import { useEffect, useState } from "react";
import { NodeIcon } from "./NodeCard";

export function NodeLibrary({ specs, onAdd, onClose }) {
  const [search, setSearch] = useState("");
  const query = search.toLowerCase().trim();
  const groups = {};
  for (const spec of specs) {
    if ((spec.label + " " + spec.category + " " + spec.type).toLowerCase().includes(query)) {
      (groups[spec.category] ||= []).push(spec);
    }
  }
  return (
    <aside className="editor-library" aria-label="Node library">
      <header>
        <h2>Nodes</h2>
        <button type="button" className="button" onClick={onClose}>
          Close
        </button>
      </header>
      <label className="sr-only" htmlFor="node-search">
        Search nodes
      </label>
      <input
        id="node-search"
        placeholder="Search nodes"
        value={search}
        onChange={(event) => setSearch(event.target.value)}
      />
      {Object.keys(groups).length === 0 && (
        <p>{/python|javascript/.test(query) ? "Code execution requires an isolated sandbox and is unavailable." : "No matching nodes."}</p>
      )}
      {Object.entries(groups).map(([category, nodes]) => (
        <section key={category}>
          <h3>{category}</h3>
          {nodes.map((spec) => (
            <button
              type="button"
              className="editor-library-item"
              key={spec.type + ":" + spec.version}
              draggable
              onDragStart={(event) => {
                event.dataTransfer.setData(
                  "application/flowengine-node",
                  spec.type + ":" + spec.version,
                );
                event.dataTransfer.effectAllowed = "copy";
              }}
              onClick={() => onAdd(spec)}
            >
              <NodeIcon spec={spec} size={17} />
              <span>{spec.label}{spec.version > 1 && " · v" + spec.version}</span>
            </button>
          ))}
        </section>
      ))}
    </aside>
  );
}

export function JsonInput({
  value,
  onChange,
  onValidity,
  disabled,
  label,
  rows = 4,
  placeholder = "{}",
}) {
  const serialized = JSON.stringify(value, null, 2) ?? "null";
  const [source, setSource] = useState(serialized);
  const [invalid, setInvalid] = useState(false);
  useEffect(() => {
    setSource(serialized);
    setInvalid(false);
  }, [serialized]);
  return (
    <label>
      {label}
      <textarea
        placeholder={placeholder}
        className="editor-code"
        value={source}
        rows={rows}
        disabled={disabled}
        aria-invalid={invalid}
        spellCheck={false}
        onChange={(event) => {
          const next = event.target.value;
          setSource(next);
          try {
            const parsed = JSON.parse(next);
            onChange(parsed);
            setInvalid(false);
            onValidity?.(true);
          } catch {
            setInvalid(true);
            onValidity?.(false);
          }
        }}
      />
      {invalid && <small className="error">Enter valid JSON.</small>}
    </label>
  );
}

function ParameterField({
  name,
  descriptor,
  value,
  update,
  disabled,
  onValidity,
}) {
  const label = name.replaceAll("_", " ");
  const current = value ?? descriptor.default;
  if (descriptor.kind === "json")
    return (
      <JsonInput
        label={label}
        value={value === undefined ? descriptor.default : value}
        onChange={update}
        onValidity={onValidity}
        disabled={disabled}
      />
    );
  if (descriptor.kind === "boolean")
    return (
      <label className="check">
        <input
          type="checkbox"
          checked={current}
          disabled={disabled}
          onChange={(event) => update(event.target.checked)}
        />
        {label}
      </label>
    );
  if (descriptor.kind === "select")
    return (
      <label>
        {label}
        <select
          value={current}
          disabled={disabled}
          onChange={(event) => update(event.target.value)}
        >
          {descriptor.options.map((option) => (
            <option key={option} value={option}>
              {option}
            </option>
          ))}
        </select>
      </label>
    );
  if (descriptor.kind === "expression" || name === "query")
    return (
      <label>
        {label}
        <textarea
          placeholder={name === "query" ? "Enter a query" : "Enter an expression"}
          className="editor-code"
          value={current}
          rows={3}
          disabled={disabled}
          onChange={(event) => update(event.target.value)}
        />
      </label>
    );
  return (
    <label>
      {label}
      <input
        placeholder={descriptor.kind === "integer" ? "Enter a number" : `Enter ${label}`}
        type={descriptor.kind === "integer" ? "number" : "text"}
        value={current}
        disabled={disabled}
        onChange={(event) =>
          update(
            descriptor.kind === "integer"
              ? Number(event.target.value)
              : event.target.value,
          )
        }
      />
    </label>
  );
}

export function NodeInspector({
  node,
  spec,
  editable,
  update,
  onTest,
  testing,
  onClose,
  onValidity,
}) {
  const [tab, setTab] = useState("Parameters");
  const disabled = !editable;
  const settings = node.settings || {};
  return (
    <aside className="editor-inspector" aria-label="Node configuration">
      <header>
        <h2>
          <NodeIcon spec={spec} size={17} />
          {node.label || spec.label}
        </h2>
        <button type="button" className="button" onClick={onClose}>
          Close
        </button>
      </header>
      <nav className="editor-tabs" aria-label="Node options">
        {["Parameters", "Settings"].map((name) => (
          <button
            type="button"
            aria-pressed={tab === name}
            key={name}
            onClick={() => setTab(name)}
          >
            {name}
          </button>
        ))}
      </nav>
      <div className="stack">
        {tab === "Parameters" ? (
          Object.keys(spec.configuration_schema).length ? (
            Object.entries(spec.configuration_schema).map(
              ([name, descriptor]) => (
                <ParameterField
                  key={name}
                  name={name}
                  descriptor={descriptor}
                  disabled={disabled}
                  value={node.parameters[name]}
                  update={(value) =>
                    update({
                      parameters: { ...node.parameters, [name]: value },
                    })
                  }
                  onValidity={(valid) =>
                    onValidity(node.id + ":" + name, valid)
                  }
                />
              ),
            )
          ) : (
            <p>This node has no parameters.</p>
          )
        ) : (
          <>
            <label>
              Node label
              <input
                placeholder={spec.label}
                maxLength={100}
                value={node.label}
                disabled={disabled}
                onChange={(event) => update({ label: event.target.value })}
              />
            </label>
            <label>
              Timeout in seconds
              <input
                type="number"
                min="1"
                max="30"
                placeholder={String(spec.timeout)}
                value={settings.timeout ?? ""}
                disabled={disabled}
                onChange={(event) =>
                  update({
                    settings: {
                      ...settings,
                      timeout: event.target.value
                        ? Number(event.target.value)
                        : null,
                    },
                  })
                }
              />
            </label>
            <label>
              Retries
              <input
                placeholder="0"
                type="number"
                min="0"
                max={spec.retry_policy.max_retries}
                value={settings.retries || 0}
                disabled={disabled || !spec.retry_policy.max_retries}
                onChange={(event) =>
                  update({
                    settings: {
                      ...settings,
                      retries: Number(event.target.value),
                    },
                  })
                }
              />
            </label>
            <label>
              On error
              <select
                value={settings.on_error || "FAIL"}
                disabled={disabled}
                onChange={(event) =>
                  update({
                    settings: { ...settings, on_error: event.target.value },
                  })
                }
              >
                <option value="FAIL">Fail execution</option>
                <option value="CONTINUE">Continue with error output</option>
              </select>
            </label>
          </>
        )}
        {editable && (
          <button
            type="button"
            className="button primary"
            disabled={testing}
            onClick={onTest}
          >
            Test node
          </button>
        )}
        {editable && spec.test_behavior === "outbound request" && (
          <small>Testing sends the configured request.</small>
        )}
      </div>
    </aside>
  );
}

export function DataView({ title, value }) {
  const [mode, setMode] = useState("JSON");
  const records = (Array.isArray(value) ? value.slice(0, 100) : [value]).map(
    (item) =>
      item && typeof item === "object" && !Array.isArray(item)
        ? item
        : { value: item },
  );
  const columns = Array.from(new Set(records.flatMap(Object.keys))).slice(
    0,
    20,
  );
  return (
    <section className="editor-data" aria-label={title}>
      <header>
        <h3>{title}</h3>
        <nav className="editor-tabs" aria-label={title + " view"}>
          {["JSON", "Table"].map((option) => (
            <button
              type="button"
              key={option}
              aria-pressed={mode === option}
              onClick={() => setMode(option)}
            >
              {option}
            </button>
          ))}
        </nav>
      </header>
      {value === undefined ? (
        <p>No data yet.</p>
      ) : mode === "JSON" ? (
        <pre>{JSON.stringify(value, null, 2)}</pre>
      ) : (
        <div className="editor-table">
          <table>
            <thead>
              <tr>
                {columns.map((key) => (
                  <th key={key}>{key}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {records.map((record, index) => (
                <tr key={index}>
                  {columns.map((key) => (
                    <td key={key}>
                      {typeof record[key] === "object"
                        ? JSON.stringify(record[key])
                        : String(record[key] ?? "")}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
