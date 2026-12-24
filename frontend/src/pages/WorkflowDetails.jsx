import { useParams } from "react-router-dom";
import WorkflowEditor from "../components/editor/WorkflowEditor";
import { errorMessage } from "../services/api";
import { useTenantQuery } from "../services/workspaces";

export default function WorkflowDetails({ account }) {
  const { workspaceId, workflowId } = useParams();
  const path = "/workspaces/" + workspaceId;
  const route = path + "/workflows/" + workflowId;
  const workflow = useTenantQuery(account, route);
  const graph = useTenantQuery(
    account,
    workflow.isSuccess ? route + "/graph" : null,
  );
  const library = useTenantQuery(
    account,
    workflow.isSuccess ? "/node-library" : null,
  );
  const error = workflow.error || graph.error || library.error;
  if (error)
    return (
      <p role="alert" className="error">
        {errorMessage(error)}
      </p>
    );
  if (!workflow.data || !graph.data || !library.data)
    return <p role="status">Loading workflow…</p>;
  return (
    <WorkflowEditor
      key={workflowId}
      account={account}
      flow={workflow.data}
      initial={graph.data}
      workspacePath={path}
      route={route}
      specs={library.data}
    />
  );
}
