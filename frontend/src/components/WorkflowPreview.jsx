import {
  Bell,
  CalendarClock,
  Check,
  ClipboardCheck,
  Database,
  FileText,
  GitBranch,
  Minus,
  Terminal,
  Webhook,
} from "lucide-react";
import { useEffect, useState } from "react";

const examples = [
  {
    name: "Order review",
    log: [
      [0, "Succeeded", "Webhook accepted the sample order."],
      [1, "Succeeded", "Order total matched the approval rule."],
      [3, "Skipped", "The approval branch was selected instead."],
      [2, "Waiting", "Checkpoint saved. Waiting for an approval signal."],
      [2, "Succeeded", "Sample approval received. Workflow resumed."],
      [4, "Running", "Preparing the order update."],
      [4, "Succeeded", "Sample update prepared. Run complete."],
    ],
    nodes: [
      [
        Webhook,
        "Order received",
        "A webhook starts the workflow with the order payload.",
      ],
      [
        GitBranch,
        "Check order total",
        "A condition routes orders above the review threshold to a person.",
      ],
      [
        ClipboardCheck,
        "Human approval",
        "The run waits for a decision and resumes when the approval signal arrives.",
      ],
      [
        FileText,
        "Prepare order",
        "Orders within the threshold take the direct processing branch.",
      ],
      [
        Bell,
        "Send update",
        "Send the outcome to the team using a configured notification or messaging node.",
      ],
    ],
  },
  {
    name: "Daily report",
    log: [
      [0, "Succeeded", "Scheduled run started."],
      [1, "Running", "Reading the sample records."],
      [1, "Retrying", "Simulated timeout. A retry was scheduled."],
      [1, "Succeeded", "Attempt 2 returned 24 sample records."],
      [
        2,
        "Skipped",
        "Records were found, so no missing-data alert was needed.",
      ],
      [3, "Succeeded", "Report built from the returned records."],
      [4, "Succeeded", "Sample summary prepared. Run complete."],
    ],
    nodes: [
      [
        CalendarClock,
        "Daily schedule",
        "A scheduled trigger starts the report in the configured time zone.",
      ],
      [
        Database,
        "Read records",
        "Read the day’s records from a configured source.",
      ],
      [
        Bell,
        "Flag missing data",
        "Notify the team if the source has no records.",
      ],
      [FileText, "Build report", "Turn the records into a readable report."],
      [
        Bell,
        "Send summary",
        "Publish the result through a configured delivery node.",
      ],
    ],
  },
];

const connections = [
  ["M26 50 H37", 0, 1],
  ["M50 38 V29", 1, 2],
  ["M50 62 V71", 1, 3],
  ["M63 16.7 C70 16.7 66 50 74 50", 2, 4],
  ["M63 83.3 C70 83.3 66 50 74 50", 3, 4],
];

const eventInterval = 1050;

function ExecutionLog({ events, nodes, finished }) {
  return (
    <section
      className="workflow-demo-log"
      aria-labelledby="workflow-demo-log-title"
    >
      <header>
        <h3 id="workflow-demo-log-title">Execution log</h3>
        <span role="status">
          {finished ? "Demo complete" : "Simulated run"}
        </span>
      </header>
      <ol role="log" aria-label="Simulated execution events">
        {events.map(([node, status, message], index) => (
          <li key={message}>
            <span className="workflow-log-time">
              +{((index * eventInterval) / 1000).toFixed(2)}s
            </span>
            <strong data-state={status}>{status}</strong>
            <span>
              <strong>{nodes[node][1]}</strong> {message}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}

export default function WorkflowPreview() {
  const [example, setExample] = useState(0);
  const [selected, setSelected] = useState(0);
  const [logsOpen, setLogsOpen] = useState(false);
  const [visible, setVisible] = useState(1);
  const { nodes, log } = examples[example];
  const events = logsOpen ? log.slice(0, visible) : [];
  const [active, status] = events.at(-1) ?? [];
  const inProgress = status !== "Succeeded" && status !== "Skipped";
  const completed = new Set(
    events.filter(([, state]) => state === "Succeeded").map(([node]) => node),
  );
  const skipped = new Set(
    events.filter(([, state]) => state === "Skipped").map(([node]) => node),
  );
  const finished = visible === log.length;

  useEffect(() => {
    if (!logsOpen || finished) return undefined;
    const timer = window.setTimeout(
      () => setVisible(visible + 1),
      eventInterval,
    );
    return () => window.clearTimeout(timer);
  }, [example, finished, logsOpen, visible]);

  return (
    <section
      id="workflow-demo"
      className="workflow-preview"
      aria-labelledby="workflow-demo-title"
    >
      <div className="workflow-preview-card" data-logs-open={logsOpen}>
        <header className="workflow-preview-header">
          <div>
            <h2 id="workflow-demo-title">Explore a workflow</h2>
            <p>Choose an example and select a node to see what it does.</p>
          </div>
          <div
            className="workflow-examples"
            role="group"
            aria-label="Workflow examples"
          >
            {examples.map(({ name }, index) => (
              <button
                key={name}
                type="button"
                aria-pressed={example === index}
                onClick={() => {
                  setExample(index);
                  setSelected(0);
                  setVisible(1);
                }}
              >
                {name}
              </button>
            ))}
          </div>
        </header>
        <div className="workflow-preview-canvas">
          <div
            className="workflow-preview-graph"
            role="group"
            aria-label={examples[example].name + " workflow"}
          >
            <svg
              className="workflow-preview-connections"
              viewBox="0 0 100 100"
              preserveAspectRatio="none"
              aria-hidden="true"
            >
              {connections.map(([line, from, to]) => (
                <path
                  key={line}
                  d={line}
                  vectorEffect="non-scaling-stroke"
                  data-complete={completed.has(from) && completed.has(to)}
                  data-active={
                    completed.has(from) && to === active && inProgress
                  }
                />
              ))}
            </svg>
            {nodes.map(([Icon, title], index) => (
              <button
                key={index}
                type="button"
                className="workflow-preview-node"
                data-node={index}
                aria-pressed={selected === index}
                data-active={index === active && inProgress}
                data-skipped={skipped.has(index)}
                onClick={() => setSelected(index)}
              >
                <span className="workflow-preview-node-icon">
                  {completed.has(index) ? (
                    <Check size={17} aria-hidden="true" />
                  ) : skipped.has(index) ? (
                    <Minus size={17} aria-hidden="true" />
                  ) : (
                    <Icon size={17} aria-hidden="true" />
                  )}
                </span>
                <span>
                  {title}
                  {skipped.has(index) && <small>Skipped</small>}
                </span>
              </button>
            ))}
          </div>
        </div>
        <div className="workflow-preview-controls">
          <div role="status">
            <strong>{nodes[selected][1]}</strong>
            <p>{nodes[selected][2]}</p>
          </div>
          <button
            className="button"
            type="button"
            aria-expanded={logsOpen}
            aria-controls="workflow-log-panel"
            onKeyDown={(event) => {
              if (event.key === "Escape" && logsOpen) {
                event.preventDefault();
                setLogsOpen(false);
              }
            }}
            onClick={() => {
              setVisible(1);
              setLogsOpen(!logsOpen);
            }}
          >
            <Terminal size={16} aria-hidden="true" /> Execution logs
          </button>
        </div>
      </div>
      <div id="workflow-log-panel" hidden={!logsOpen}>
        {logsOpen && (
          <ExecutionLog
            events={events}
            nodes={nodes}
            finished={finished}
            key={example}
          />
        )}
      </div>
    </section>
  );
}
