import { ChevronRight, Folder, GitBranch, Plus } from "lucide-react";
import { useState } from "react";
import { Link, NavLink, useNavigate, useParams } from "react-router-dom";
import {
  ConfirmDelete,
  Fields,
  Modal,
  values,
} from "../components/TenantControls";
import { errorMessage } from "../services/api";
import { useTenantAction, useTenantQuery } from "../services/workspaces";
import WorkspacePeople from "./WorkspacePeople";

function WorkspaceOverview({ space, path, manager, account }) {
  const [edit, setEdit] = useState(null);
  const [projectFilter, setProjectFilter] = useState("");
  const [search, setSearch] = useState("");
  const action = useTenantAction(account);
  const term = search.trim().toLowerCase();
  const filtered = space.workflows.filter(
    (flow) =>
      (!projectFilter || flow.project_id === projectFilter) &&
      (flow.name + " " + flow.description).toLowerCase().includes(term),
  );
  const project = space.projects.find(({ id }) => id === projectFilter);
  function open(kind, item) {
    setEdit({ kind, item });
  }

  function save(event) {
    const data = values(event);
    if (data.project_id === "") data.project_id = null;
    action.mutate(
      {
        method: edit.item ? "PATCH" : "POST",
        route: path + "/" + edit.kind + (edit.item ? "/" + edit.item.id : ""),
        data,
      },
      { onSuccess: () => setEdit(null) },
    );
  }

  return (
    <>
      <section className="panel">
        <div className="section-heading">
          <h2>Projects</h2>
          {manager && (
            <button
              type="button"
              className="button"
              onClick={() => open("projects")}
            >
              <Plus size={15} /> New project
            </button>
          )}
        </div>
        {space.projects.length === 0 ? (
          <p>No projects available.</p>
        ) : (
          <ul className="tenant-rows">
            {space.projects.map((entry) => (
              <li key={entry.id}>
                <button
                  type="button"
                  className="row-button"
                  aria-pressed={projectFilter === entry.id}
                  onClick={() => setProjectFilter(entry.id)}
                >
                  <Folder size={17} />
                  <strong>{entry.name}</strong>
                  <small>{entry.role}</small>
                  <ChevronRight size={16} />
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section className="panel">
        <div className="section-heading">
          <h2>{project ? project.name + " workflows" : "Workflows"}</h2>
          <div className="actions">
            {project && (
              <button
                type="button"
                className="button"
                onClick={() => setProjectFilter("")}
              >
                All workflows
              </button>
            )}
            {project && manager && (
              <button
                type="button"
                className="button"
                onClick={() => open("projects", project)}
              >
                Manage project
              </button>
            )}
            {manager && (
              <button
                type="button"
                className="button primary"
                onClick={() => open("workflows")}
              >
                <Plus size={15} /> New workflow
              </button>
            )}
          </div>
        </div>
        {project?.description && <p>{project.description}</p>}
        <label>
          Search workflows
          <input
            placeholder="Search by workflow name"
            type="search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
        {filtered.length === 0 && <p>No workflows available.</p>}
        <ul className="tenant-rows">
          {filtered.map((flow) => (
            <li key={flow.id}>
              <Link to={path + "/workflow/" + flow.id}>
                <GitBranch size={17} />
                <strong>{flow.name}</strong>
                <small>{flow.role}</small>
                <ChevronRight size={16} />
              </Link>
            </li>
          ))}
        </ul>
      </section>
      {edit && (
        <Modal
          title={
            edit.item
              ? "Manage project"
              : edit.kind === "projects"
                ? "New project"
                : "New workflow"
          }
          onClose={() => setEdit(null)}
        >
          <form className="stack" onSubmit={save}>
            <Fields item={edit.item} />
            {edit.kind === "workflows" && !edit.item && (
              <label>
                Project
                <select name="project_id" defaultValue={projectFilter}>
                  <option value="">Workspace root</option>
                  {space.projects.map((entry) => (
                    <option key={entry.id} value={entry.id}>
                      {entry.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button className="button primary" disabled={action.isPending}>
              {edit.item ? "Save project" : "Create"}
            </button>
          </form>
          {edit.kind === "projects" && edit.item && (
            <div className="tenant-danger">
              <p>Deleting the project removes access to its workflows.</p>
              <ConfirmDelete
                name={edit.item.name}
                pending={action.isPending}
                onDelete={() =>
                  action.mutate(
                    {
                      method: "DELETE",
                      route: path + "/projects/" + edit.item.id,
                    },
                    {
                      onSuccess: () => {
                        setEdit(null);
                        setProjectFilter("");
                      },
                    },
                  )
                }
              />
            </div>
          )}
        </Modal>
      )}
    </>
  );
}

function WorkspaceSettings({ space, account, path }) {
  const action = useTenantAction(account);
  const navigate = useNavigate();
  const owner = space.role === "OWNER";
  const members = useTenantQuery(
    account,
    owner && space.kind === "COMPANY" ? path + "/members" : null,
  );
  const candidates =
    members.data?.filter((member) => member.role && member.role !== "OWNER") ||
    [];
  return (
    <>
      <section className="panel">
        <h2>Workspace details</h2>
        <form
          className="stack form-width"
          onSubmit={(event) =>
            action.mutate({
              method: "PATCH",
              route: path,
              data: values(event),
            })
          }
        >
          <Fields item={space} />
          <button className="button primary" disabled={action.isPending}>
            Save workspace
          </button>
        </form>
      </section>
      {owner && space.kind === "COMPANY" && (
        <section className="panel">
          <h2>Transfer ownership</h2>
          <p>
            The selected member becomes Owner. Your access changes to Admin.
          </p>
          <form
            className="stack form-width"
            onSubmit={(event) => {
              const data = values(event);
              if (window.confirm("Transfer ownership of this workspace?"))
                action.mutate({
                  method: "POST",
                  route: path + "/ownership",
                  data,
                });
            }}
          >
            <label>
              New owner
              <select name="user_id" defaultValue="" required>
                <option value="">Choose a workspace member</option>
                {candidates.map((member) => (
                  <option key={member.id} value={member.id}>
                    {member.name} ({member.email})
                  </option>
                ))}
              </select>
            </label>
            <button
              className="button"
              disabled={action.isPending || !candidates.length}
            >
              Transfer ownership
            </button>
          </form>
        </section>
      )}
      {owner && (
        <section className="panel danger-zone">
          <h2>Delete workspace</h2>
          <p>Members lose access and outstanding invitations are revoked.</p>
          <ConfirmDelete
            name={space.name}
            pending={action.isPending}
            onDelete={() =>
              action.mutate(
                {
                  method: "DELETE",
                  route: path,
                },
                { onSuccess: () => navigate("/dashboard") },
              )
            }
          />
        </section>
      )}
    </>
  );
}

function Activity({ account, path }) {
  const activity = useTenantQuery(account, path + "/activity");
  return (
    <section className="panel">
      <h2>Activity and security events</h2>
      {activity.isPending && <p>Loading activity…</p>}
      {activity.isError && (
        <p className="error" role="alert">
          {errorMessage(activity.error)}
        </p>
      )}
      {activity.data?.length === 0 && <p>No activity yet.</p>}
      <ul className="tenant-rows">
        {activity.data?.map((event) => (
          <li className="activity-row" key={event.id}>
            <div>
              <strong>
                {event.action.replaceAll(".", " ").replaceAll("_", " ")}
              </strong>
              <small>
                {event.details?.operation || event.actor_id || "System"}
              </small>
            </div>
            <small>{event.category}</small>
            <time dateTime={event.created_at}>
              {new Date(event.created_at).toLocaleString()}
            </time>
          </li>
        ))}
      </ul>
    </section>
  );
}

export default function WorkspaceHome({ account }) {
  const { workspaceId, section } = useParams();
  const path = "/workspaces/" + workspaceId;
  const query = useTenantQuery(account, path);
  if (query.isPending) return <p role="status">Loading workspace…</p>;
  if (query.isError)
    return (
      <p role="alert" className="error">
        {errorMessage(query.error)}
      </p>
    );
  const space = query.data;
  const manager = ["OWNER", "ADMIN"].includes(space.role);
  const sections = manager
    ? [
        ["settings", "Workspace settings"],
        ["activity", "Activity"],
      ]
    : [];
  if (manager && space.kind === "COMPANY")
    sections.unshift(["people", "People"]);
  return (
    <>
      <h1>{space.name}</h1>
      {space.description && <p>{space.description}</p>}
      <nav className="tenant-tabs" aria-label="Workspace sections">
        <NavLink to={path} end>
          Overview
        </NavLink>
        <NavLink to={path + "/executions"}>Execution history</NavLink>
        {manager && <NavLink to={path + "/audit"}>Audit log</NavLink>}
        {sections.map(([route, title]) => (
          <NavLink key={route} to={path + "/" + route}>
            {title}
          </NavLink>
        ))}
      </nav>
      {!section && manager && space.kind === "PERSONAL" && (
        <section className="panel" aria-label="Workspace collaboration">
          <p>People and invitations are available in Company workspaces.</p>
          <Link to="/workspaces/new?kind=company">Create a Company workspace</Link>
        </section>
      )}
      {!section ? (
        <WorkspaceOverview
          key={space.id}
          account={account}
          space={space}
          path={path}
          manager={manager}
        />
      ) : section === "settings" && manager ? (
        <WorkspaceSettings
          key={space.id}
          account={account}
          space={space}
          path={path}
        />
      ) : section === "people" && manager && space.kind === "COMPANY" ? (
        <WorkspacePeople
          key={space.id}
          account={account}
          space={space}
          path={path}
        />
      ) : section === "activity" && manager ? (
        <Activity account={account} path={path} />
      ) : (
        <p className="error" role="alert">
          This workspace section is unavailable.
        </p>
      )}
    </>
  );
}
