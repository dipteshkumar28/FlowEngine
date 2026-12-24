import { Building2, Plus } from "lucide-react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useTenantQuery } from "../services/workspaces";

export default function WorkspaceSwitch({ account, collapsed }) {
  const { workspaceId } = useParams();
  const navigate = useNavigate();
  const workspaces = useTenantQuery(account, "/workspaces");
  return (
    <div className="workspace-switch">
      {collapsed ? (
        <Link
          to="/dashboard"
          className="icon-button"
          title="Workspaces"
          aria-label="Workspaces"
        >
          <Building2 size={18} />
        </Link>
      ) : (
        <label>
          Workspace
          <select
            aria-label="Switch workspace"
            value={
              workspaces.data?.some((space) => space.id === workspaceId)
                ? workspaceId
                : ""
            }
            onChange={(event) =>
              navigate(
                event.target.value
                  ? "/workspaces/" + event.target.value
                  : "/dashboard",
              )
            }
          >
            <option value="">Workspaces</option>
            {workspaces.data?.map((space) => (
              <option key={space.id} value={space.id}>
                {space.name}
              </option>
            ))}
          </select>
        </label>
      )}
      <Link
        to="/workspaces/new"
        className="icon-button"
        title="New workspace"
        aria-label="New workspace"
      >
        <Plus size={17} />
      </Link>
    </div>
  );
}
