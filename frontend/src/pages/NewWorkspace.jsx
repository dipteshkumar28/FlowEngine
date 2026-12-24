import { useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { Fields, values } from "../components/TenantControls";
import { useTenantAction } from "../services/workspaces";

export default function NewWorkspace({ account }) {
  const navigate = useNavigate();
  const action = useTenantAction(account);
  const [params] = useSearchParams();
  const submission = useRef(null);
  const submitting = useRef(false);
  const companySetup = params.get("kind") === "company";
  const [kind, setKind] = useState(companySetup ? "COMPANY" : "PERSONAL");
  return (
    <>
      <h1>New workspace</h1>
      <section className="panel">
        <form
          className="stack form-width"
          onSubmit={(event) => {
            const data = values(event);
            if (submitting.current) return;
            const fields = JSON.stringify(data);
            if (submission.current?.fields !== fields) {
              submission.current = { fields, id: crypto.randomUUID() };
            }
            submitting.current = true;
            action.mutate(
              {
                method: "POST",
                route: "/workspaces",
                data,
                headers: { "Idempotency-Key": submission.current.id },
              },
              {
                onSuccess: (workspace) =>
                  navigate("/workspaces/" + workspace.id + (companySetup && workspace.kind === "COMPANY" ? "/people" : "")),
                onSettled: () => { submitting.current = false; },
              },
            );
          }}
        >
          <label>
            Workspace type
            <select
              name="kind"
              value={kind}
              onChange={(event) => setKind(event.target.value)}
            >
              <option value="PERSONAL">Personal</option>
              <option value="COMPANY">
                Company
              </option>
            </select>
          </label>
          <Fields />
          <button
            className="button primary"
            disabled={action.isPending}
          >
            Create workspace
          </button>
        </form>
      </section>
    </>
  );
}
