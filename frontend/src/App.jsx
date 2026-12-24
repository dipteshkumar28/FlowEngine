import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import toast from "react-hot-toast";
import {
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { useTheme } from "./context/Theme";
import Workspace from "./layouts/Workspace";
import PublicLayout from "./layouts/PublicLayout";
import PolicyPage, { publicPolicies } from "./pages/PolicyPage";
import AuthPage from "./pages/AuthPage";
import Dashboard from "./pages/Dashboard";
import Landing from "./pages/Landing";
import Invitation from "./pages/Invitation";
import NewWorkspace from "./pages/NewWorkspace";
import WorkspaceHome from "./pages/WorkspaceHome";
import WorkflowDetails from "./pages/WorkflowDetails";
import ExecutionHistory from "./pages/ExecutionHistory";
import AuditLog from "./pages/AuditLog";
import Profile from "./pages/Profile";
import Settings from "./pages/Settings";
import {
  authConfig,
  errorMessage,
  isUnauthorized,
  refreshSession,
  write,
} from "./services/api";

const AUTH_ROUTES = [
  "login",
  "signup",
  "forgot-password",
  "reset-password",
  "verify-email",
  "confirm-email-change",
];
const ME = ["account"];

export default function App() {
  const client = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const previousPage = useRef(location.pathname);

  useEffect(() => {
    if (previousPage.current === location.pathname) return undefined;
    previousPage.current = location.pathname;
    // React Router commits the new path only after navigation guards allow it.
    const reload = window.setTimeout(() => window.location.reload(), 0);
    return () => window.clearTimeout(reload);
  }, [location.pathname]);

  const query = useQuery({
    queryKey: ME,
    queryFn: async () => {
      try {
        if (!(await authConfig()).has_session) return null;
        return await refreshSession();
      } catch (error) {
        if (!isUnauthorized(error)) throw error;
        return null;
      }
    },
    staleTime: 60_000,
  });
  const account = query.data;
  const [theme, setLocalTheme] = useTheme(account);
  const onAccount = (data) => client.setQueryData(ME, data);

  function onSignedOut() {
    client.setQueryData(ME, null);
    client.removeQueries({ queryKey: ["sessions"] });
    client.removeQueries({ queryKey: ["tenant"] });
    navigate("/login", { replace: true });
  }

  useEffect(() => {
    const clear = () => {
      client.setQueryData(ME, null);
      client.removeQueries({ queryKey: ["sessions"] });
      client.removeQueries({ queryKey: ["tenant"] });
    };
    window.addEventListener("flowengine-signed-out", clear);
    return () => window.removeEventListener("flowengine-signed-out", clear);
  }, [client]);

  async function signOut() {
    try {
      await write("POST", "/auth/logout");
      onSignedOut();
    } catch (error) {
      toast.error(errorMessage(error));
    }
  }

  async function setTheme(value) {
    if (!account) return setLocalTheme(value);
    try {
      const updated = await write(
        "PUT",
        "/profile/preferences",
        {
          theme: value,
          notify_security: account.notify_security,
          notify_product: account.notify_product,
        },
        { private: true },
      );
      setLocalTheme(value);
      onAccount(updated);
    } catch (error) {
      toast.error(errorMessage(error));
    }
  }

  let workspace;
  if (query.isLoading)
    workspace = (
      <main className="loading" role="status">
        Loading workspace…
      </main>
    );
  else if (query.isError && !account)
    workspace = (
      <main className="loading">
        <p role="alert">{errorMessage(query.error)}</p>
        <button className="button" onClick={() => query.refetch()}>
          Retry
        </button>
      </main>
    );
  else if (account)
    workspace = <Workspace account={account} signOut={signOut} />;
  else workspace = <Navigate replace to="/login" />;

  return (
    <Routes>
      <Route element={<PublicLayout />}>
        <Route
          path="/"
          element={
            <Landing account={account} theme={theme} setTheme={setTheme} />
          }
        />
        {AUTH_ROUTES.map((mode) => (
          <Route
            key={mode}
            path={"/" + mode}
            element={
              account && ["login", "signup"].includes(mode) ? (
                <Navigate replace to="/dashboard" />
              ) : (
                <AuthPage
                  key={mode}
                  mode={mode}
                  onAccount={onAccount}
                  theme={theme}
                />
              )
            }
          />
        ))}
        <Route
          path="/invitation"
          element={
            <Invitation
              key={location.key}
              account={account}
              loading={query.isLoading}
              onSwitchAccount={signOut}
            />
          }
        />
        {publicPolicies.map(([path]) => (
          <Route key={path} path={path} element={<PolicyPage path={path} />} />
        ))}
      </Route>
      <Route element={workspace}>
        <Route
          path="/workspaces/new"
          element={<NewWorkspace account={account} />}
        />
        <Route
          path="/workspaces/:workspaceId/:section?"
          element={<WorkspaceHome account={account} />}
        />
        <Route
          path="/workspaces/:workspaceId/workflow/:workflowId"
          element={<WorkflowDetails account={account} />}
        />
        <Route
          path="/workspaces/:workspaceId/executions"
          element={<ExecutionHistory account={account} />}
        />
        <Route
          path="/workspaces/:workspaceId/audit"
          element={<AuditLog account={account} />}
        />
        <Route path="/dashboard" element={<Dashboard account={account} />} />
        <Route
          path="/profile"
          element={
            <Profile
              key={account?.id}
              account={account}
              onAccount={onAccount}
            />
          }
        />
        <Route
          path="/settings"
          element={
            <Settings
              account={account}
              theme={theme}
              onThemePreference={setLocalTheme}
              onAccount={onAccount}
              onSignedOut={onSignedOut}
            />
          }
        />
      </Route>
      <Route path="*" element={<Navigate replace to="/" />} />
    </Routes>
  );
}
