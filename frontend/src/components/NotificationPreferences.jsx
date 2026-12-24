import { useTenantAction, useTenantQuery } from "../services/workspaces";
import { errorMessage } from "../services/api";

export default function NotificationPreferences({ account }) {
  const preferences = useTenantQuery(account, "/notifications/preferences");
  const action = useTenantAction(account);

  function update(item, name, checked) {
    action.mutate({
      method: "PUT",
      route: "/notifications/preferences",
      data: { ...item, [name]: checked },
    });
  }

  return (
    <section className="panel">
      <h2>Workflow notification preferences</h2>
      {preferences.isPending && <p role="status">Loading preferences…</p>}
      {preferences.isError && (
        <p role="alert" className="error">
          {errorMessage(preferences.error)}
        </p>
      )}
      <div className="monitor-scroll">
        <table className="monitor-table">
          <thead>
            <tr>
              <th scope="col">Category</th>
              <th scope="col">In-app</th>
              <th scope="col">Email</th>
            </tr>
          </thead>
          <tbody>
            {preferences.data?.map((item) => (
              <tr key={item.category}>
                <th scope="row">{item.category}</th>
                {["in_app", "email"].map((name) => (
                  <td key={name}>
                    <input
                      type="checkbox"
                      aria-label={
                        item.category +
                        " " +
                        (name === "in_app" ? "in-app" : "email")
                      }
                      disabled={action.isPending}
                      checked={item[name]}
                      onChange={(event) =>
                        update(item, name, event.target.checked)
                      }
                    />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
