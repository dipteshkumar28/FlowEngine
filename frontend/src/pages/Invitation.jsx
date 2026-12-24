import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import Brand from "../components/Brand";
import { errorMessage, write } from "../services/api";

const key = "flowengine-invitation";
const emailAcceptanceKey = "flowengine-email-invitation-accept";
export function pendingInvitation() {
  return sessionStorage.getItem(key);
}

export function pendingEmailInvitation() {
  const token = pendingInvitation();
  return token && sessionStorage.getItem(emailAcceptanceKey) === token ? token : null;
}

export function rememberInvitation(token, accept = false) {
  if (token && /^[\w-]{43}$/.test(token)) {
    sessionStorage.setItem(key, token);
    if (accept) sessionStorage.setItem(emailAcceptanceKey, token);
    return true;
  }
  return false;
}

const scopes = {
  WORKSPACE: "Workspace access",
  PROJECT: "Selected project access",
  WORKFLOW: "Individual workflow access",
};

export default function Invitation({ account, loading, onSwitchAccount }) {
  const location = useLocation();
  const navigate = useNavigate();
  const client = useQueryClient();
  const [declined, setDeclined] = useState(false);
  const [switching, setSwitching] = useState(false);
  const [token] = useState(() => {
    const fragment = new URLSearchParams(location.hash.slice(1));
    if (fragment.has("token")) {
      const value = fragment.get("token");
      if (!rememberInvitation(value, fragment.get("accept") === "1")) {
        sessionStorage.removeItem(key);
        return null;
      }
    }
    return pendingInvitation();
  });
  const invitationId = new URLSearchParams(location.search).get("id");
  const attempted = useRef(false);
  const proof = invitationId ? { invitation_id: invitationId } : { token };
  const preview = useQuery({
    queryKey: ["tenant", account?.id, "invitation", location.key],
    queryFn: () =>
      write("POST", "/invitations/preview", proof, { private: true }),
    enabled: Boolean(account && (token || invitationId) && !declined),
    staleTime: 0,
    retry: (count, error) =>
      count < 1 && (error.response?.status ?? 500) >= 500,
  });
  const decision = useMutation({
    mutationFn: (decision) =>
      write(
        "POST",
        "/invitations/decision",
        { ...proof, decision },
        { private: true },
      ),
    onSuccess: ({ status, workspace_id }) => {
      sessionStorage.removeItem(key);
      sessionStorage.removeItem(emailAcceptanceKey);
      client.invalidateQueries({
        queryKey: ["tenant", account.id, "/workspaces"],
        exact: true,
      });
      if (status === "ACCEPTED")
        navigate("/workspaces/" + workspace_id, { replace: true });
      else {
        setDeclined(true);
        window.history.replaceState(window.history.state, "", "/invitation");
      }
    },
  });
  const decide = decision.mutate;
  useEffect(() => {
    if (!attempted.current && !invitationId && token && preview.data?.email_invitation &&
        sessionStorage.getItem(emailAcceptanceKey) === token) {
      attempted.current = true;
      sessionStorage.removeItem(emailAcceptanceKey);
      decide("ACCEPT");
    }
  }, [decide, invitationId, preview.data, token]);
  function dismiss() {
    sessionStorage.removeItem(key);
    sessionStorage.removeItem(emailAcceptanceKey);
  }
  async function switchAccount() {
    setSwitching(true);
    try {
      await onSwitchAccount();
    } finally {
      setSwitching(false);
    }
  }
  return (
    <div className="auth-page">
      <header className="public-nav">
        <Brand />
      </header>
      <main className="auth-card">
        <h1>Workspace invitation</h1>
        {declined ? (
          <p role="status">Invitation declined.</p>
        ) : !token && !invitationId ? (
          <p>Open a shared invitation link or choose an invitation in your notification inbox.</p>
        ) : loading ? (
          <p role="status">Checking your session…</p>
        ) : !account ? (
          <div className="stack">
            <p>
              To accept this invitation, sign in with the account for the invited email address.
            </p>
            <Link className="button primary" to="/login">
              Sign in
            </Link>
            <Link className="button" to="/signup">
              Create an account
            </Link>
          </div>
        ) : preview.isPending ? (
          <p role="status">Checking invitation…</p>
        ) : preview.isError ? (
          <div className="stack">
            <p role="alert" className="error">
              {preview.error.response?.status === 404
                ? "This invitation can’t be opened with the current account or link."
                : errorMessage(preview.error)}
            </p>
            <p>
              Signed in as <strong>{account.email}</strong>. If the invitation
              was sent to a different address, switch to that account. If the
              address is correct, use the newest invitation email or ask the
              sender to resend it.
            </p>
            <button
              type="button"
              className="button primary"
              onClick={switchAccount}
              disabled={switching}
            >
              {switching ? "Signing out…" : "Sign in with another account"}
            </button>
            {preview.error.response?.status === 409 && (
              <button
                type="button"
                className="button"
                onClick={() => preview.refetch()}
                disabled={preview.isFetching}
              >
                Check again
              </button>
            )}
            <Link to="/profile" onClick={dismiss}>
              Return to your profile
            </Link>
          </div>
        ) : (
          <div className="stack">
            <p>
              <strong>{preview.data.workspace_name}</strong>
            </p>
            <p>Invited by {preview.data.inviter_name}</p>
            <p>
              {scopes[preview.data.scope]} · {preview.data.role}
            </p>
            {preview.data.targets?.length > 0 && (
              <ul>
                {preview.data.targets.map((name, index) => (
                  <li key={index}>{name}</li>
                ))}
              </ul>
            )}
            {decision.isError && (
              <p role="alert" className="error">
                {errorMessage(decision.error)}
              </p>
            )}
            <button
              className="button primary"
              disabled={decision.isPending}
              onClick={() => decision.mutate("ACCEPT")}
            >
              Accept invitation
            </button>
            <button
              className="button"
              disabled={decision.isPending}
              onClick={() => decision.mutate("DECLINE")}
            >
              Decline invitation
            </button>
          </div>
        )}
        {account && (
          <p className="invite-back">
            <Link to="/dashboard" onClick={dismiss}>
              Go to workspaces
            </Link>
          </p>
        )}
      </main>
    </div>
  );
}
