import {
  ArrowRight,
  GitBranch,
  History,
  Moon,
  ShieldCheck,
  Sun,
} from "lucide-react";
import { useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import Brand from "../components/Brand";
import WorkflowPreview from "../components/WorkflowPreview";

const runStages = [
  [
    "FastAPI",
    "Receive an event",
    "A manual trigger, schedule, or webhook starts a run.",
  ],
  [
    "PostgreSQL",
    "Save the state",
    "The transactional outbox records tasks alongside execution state.",
  ],
  [
    "Redis Streams",
    "Dispatch a task",
    "The dispatcher publishes ready tasks for the worker group.",
  ],
  [
    "AsyncIO workers",
    "Run and recover",
    "Workers report attempts, retry eligible failures, and resume durable waits.",
  ],
];

const capabilities = [
  [
    GitBranch,
    "Build visually",
    "Connect triggers and actions on a canvas. Use conditions to route work and approvals to bring people into the process.",
  ],
  [
    History,
    "Follow every run",
    "Inspect execution history, node inputs and outputs, and retry attempts. Scheduled runs and durable waits resume through distributed workers.",
  ],
  [
    ShieldCheck,
    "Release with control",
    "Test drafts separately from production. Review workflow versions and manage who can edit, approve, and publish in team workspaces.",
  ],
];

const darkPreference = "(prefers-color-scheme: dark)";

function subscribeToColorScheme(update) {
  const media = window.matchMedia(darkPreference);
  media.addEventListener("change", update);
  return () => media.removeEventListener("change", update);
}

function systemIsDark() {
  return window.matchMedia(darkPreference).matches;
}

export default function Landing({ account, theme, setTheme }) {
  const prefersDark = useSyncExternalStore(
    subscribeToColorScheme,
    systemIsDark,
  );
  const dark = theme === "dark" || (theme === "system" && prefersDark);
  const label = dark ? "Switch to light mode" : "Switch to dark mode";

  return (
    <div className="landing">
      <header className="public-nav">
        <Brand />
        <div className="actions">
          <button
            type="button"
            className="button"
            aria-label={label}
            title={label}
            onClick={() => setTheme(dark ? "light" : "dark")}
          >
            {dark ? (
              <Sun size={18} aria-hidden="true" />
            ) : (
              <Moon size={18} aria-hidden="true" />
            )}
          </button>
          <Link className="button" to={account ? "/dashboard" : "/login"}>
            {account ? "Dashboard" : "Sign in"}
          </Link>
        </div>
      </header>
      <main className="landing-main">
        <div className="landing-hero">
          <section className="landing-intro">
            <h1>
              Build workflows.
              <br />
              See every step.
            </h1>
            <p>
              Connect tools, automate work, and follow each run from trigger to
              result in a shared workspace.
            </p>
            <div className="actions">
              <Link
                className="button primary"
                to={account ? "/dashboard" : "/signup"}
              >
                {account ? "Open workspace" : "Get started"}{" "}
                <ArrowRight size={16} aria-hidden="true" />
              </Link>
              <a className="button" href="#workflow-demo">
                Explore the demo
              </a>
            </div>
          </section>
          <WorkflowPreview />
        </div>
        <section className="landing-run-flow" aria-labelledby="run-flow-title">
          <h2 id="run-flow-title">How a run moves through FlowEngine</h2>
          <p>
            The API records a run. The dispatcher publishes ready work. Workers
            execute tasks and save their results.
          </p>
          <ol className="landing-run-stages">
            {runStages.map(([technology, title, description]) => (
              <li key={technology}>
                <span>{technology}</span>
                <h3>{title}</h3>
                <p>{description}</p>
              </li>
            ))}
          </ol>
        </section>
        <section
          className="landing-capabilities"
          aria-labelledby="capabilities-title"
        >
          <h2 id="capabilities-title">From first draft to production</h2>
          <div className="landing-capability-grid">
            {capabilities.map(([Icon, title, copy]) => (
              <article key={title}>
                <Icon size={21} aria-hidden="true" />
                <h3>{title}</h3>
                <p>{copy}</p>
              </article>
            ))}
          </div>
        </section>
      </main>
    </div>
  );
}
