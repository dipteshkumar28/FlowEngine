import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, EyeOff, Monitor, ShieldCheck } from "lucide-react";
import { useId, useState } from "react";
import toast from "react-hot-toast";
import { useLocation } from "react-router-dom";
import { authConfig, errorMessage, getPrivate, write } from "../services/api";
import GmailSettings from "../components/GmailSettings";
import NotificationPreferences from "../components/NotificationPreferences";

const privateRequest = { private: true };
const googleStatus = {
  failed: "Google identity confirmation failed.",
  linked: "Your Google account is linked.",
  confirmed: "Identity confirmed for five minutes.",
};

function SettingsPasswordField({ label, toggleLabel = label, ...inputProps }) {
  const id = useId();
  const [visible, setVisible] = useState(false);
  const Icon = visible ? EyeOff : Eye;

  return (
    <div className="auth-field">
      <label htmlFor={id}>{label}</label>
      <div className="auth-input">
        <input
          {...inputProps}
          id={id}
          type={visible ? "text" : "password"}
          spellCheck={false}
          autoCapitalize="none"
        />
        <button
          type="button"
          className="auth-password-toggle"
          aria-label={`${visible ? "Hide" : "Show"} ${toggleLabel.toLowerCase()}`}
          aria-controls={id}
          onClick={() => setVisible((previous) => !previous)}
        >
          <Icon size={18} aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}

function formatDate(value) {
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

function deviceLabel(agent) {
  const browser =
    [
      [/Edg\//, "Edge"],
      [/Firefox\//, "Firefox"],
      [/Chrome\//, "Chrome"],
      [/Safari\//, "Safari"],
    ].find(([pattern]) => pattern.test(agent))?.[1] || "Browser";
  const os = [
    [/Android/, "Android"],
    [/iPhone|iPad/, "iOS"],
    [/Windows/, "Windows"],
    [/Macintosh/, "macOS"],
    [/Linux/, "Linux"],
  ].find(([pattern]) => pattern.test(agent))?.[1];
  return os ? browser + " on " + os : browser;
}

export default function Settings({ account, onAccount, onSignedOut, theme, onThemePreference }) {
  const queryClient = useQueryClient();
  const location = useLocation();
  const config = useQuery({ queryKey: ["auth-config"], queryFn: authConfig });
  const sessions = useQuery({
    queryKey: ["sessions", account.id],
    queryFn: () => getPrivate("/auth/sessions"),
  });
  const [busy, setBusy] = useState(false);
  const [emailChanges, setEmailChanges] = useState("");
  const [emailPassword, setEmailPassword] = useState("");
  const [demoKeyPassword, setDemoKeyPassword] = useState("");
  const [demoKey, setDemoKey] = useState("");
  const [linkPassword, setLinkPassword] = useState("");
  const [unlinkPassword, setUnlinkPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [deletePassword, setDeletePassword] = useState("");
  const [showDelete, setShowDelete] = useState(false);
  const showRecoveryKey = config.data?.local_recovery_keys && account.has_password && !account.trusted_google;
  const recoveryKeyLabel = account.is_demo ? "demo recovery key" : "recovery key";
  const status =
    googleStatus[new URLSearchParams(location.search).get("google")];

  async function action(request, success) {
    setBusy(true);
    try {
      const result = await request();
      if (success) success(result);
    } catch (error) {
      toast.error(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  function updatePreferences(changes) {
    action(
      () =>
        write(
          "PUT",
          "/profile/preferences",
          {
            theme: account.theme,
            notify_security: account.notify_security,
            notify_product: account.notify_product,
            ...changes,
          },
          privateRequest,
        ),
      (updated) => {
        if (changes.theme) onThemePreference(updated.theme);
        onAccount(updated);
      },
    );
  }

  function invalidateDevices() {
    queryClient.invalidateQueries({ queryKey: ["sessions", account.id] });
  }

  function google(intent) {
    const payload =
      intent === "link"
        ? { intent, flowengine_password: linkPassword }
        : { intent };
    setLinkPassword("");
    action(
      () => write("POST", "/auth/google/start", payload, privateRequest),
      ({ url }) => window.location.assign(url),
    );
  }

  return (
    <>
      <h1>Settings</h1>
      <p className="intro">
        Manage your account, appearance, and signed-in devices.
      </p>
      {status && (
        <p className="notice" role="status">
          {status}
        </p>
      )}
      <section className="panel">
        <h2>Appearance</h2>
        <label className="form-width">
          Theme
          <select
            value={theme}
            disabled={busy}
            onChange={(e) => updatePreferences({ theme: e.target.value })}
          >
            <option value="system">System</option>
            <option value="light">Light</option>
            <option value="dark">Dark</option>
          </select>
        </label>
      </section>
      <section className="panel">
        <h2>Notifications</h2>
        <div className="stack">
          <label className="check">
            <input
              type="checkbox"
              checked={account.notify_security}
              disabled={busy}
              onChange={(e) =>
                updatePreferences({ notify_security: e.target.checked })
              }
            />{" "}
            Security emails
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={account.notify_product}
              disabled={busy}
              onChange={(e) =>
                updatePreferences({ notify_product: e.target.checked })
              }
            />{" "}
            Product updates
          </label>
        </div>
      </section>
      <section className="panel">
        <h2>Account email</h2>
        <p>
          Your current email is <strong>{account.email}</strong>.
        </p>
        <p>Email ownership: {account.is_demo ? "Local demo" : account.verified ? "Verified" : "Unverified"}</p>
        <p>
          Sign-in methods: {account.has_password ? "FlowEngine password" : ""}
          {account.has_password && account.google_linked ? " and " : ""}
          {account.google_linked ? "Google" : ""}.
        </p>
        {!account.trusted_google && (
          <p>
            A verified Google account is required for external credentials and production runs.
          </p>
        )}
        <form
          className="stack form-width"
          onSubmit={(e) => {
            e.preventDefault();
            action(
              () =>
                write(
                  "POST",
                  "/profile/email",
                  { email: emailChanges, password: emailPassword || null },
                  privateRequest,
                ),
              ({ message }) => {
                setEmailPassword("");
                setEmailChanges("");
                toast.success(message);
              },
            );
          }}
        >
          <label>
            New email
            <input
              placeholder="you@example.com"
              type="email"
              value={emailChanges}
              required
              onChange={(e) => setEmailChanges(e.target.value)}
            />
          </label>
          {account.has_password && (
            <SettingsPasswordField
              label="Confirm with your password"
              toggleLabel="password for email confirmation"
              placeholder="Enter your current password"
              autoComplete="current-password"
              value={emailPassword}
              onChange={(e) => setEmailPassword(e.target.value)}
            />
          )}
          <div>
            <button className="button" disabled={busy}>
              Confirm new email address
            </button>
          </div>
        </form>
      </section>
      <section className="panel">
        <h2>Security</h2>
        {showRecoveryKey && (
          <form
            className="stack form-width"
            aria-labelledby="recovery-key-heading"
            onSubmit={(event) => {
              event.preventDefault();
              action(
                () => write("POST", "/profile/recovery-key", { password: demoKeyPassword }, privateRequest),
                ({ key }) => { setDemoKey(key); setDemoKeyPassword(""); },
              );
            }}
          >
            <h3 id="recovery-key-heading">Recovery key</h3>
            <p>Generate and save this recovery key so you can reset your password later using Forgot Password.</p>
            <SettingsPasswordField label={`Password for ${recoveryKeyLabel}`} placeholder="Enter your current password"
              autoComplete="current-password" required value={demoKeyPassword}
              onChange={(event) => setDemoKeyPassword(event.target.value)} />
            <button className="button" disabled={busy}>Generate recovery key</button>
            {demoKey && <p role="status" className="break-all">Save this single-use key privately. It expires in 30 days. <code>{demoKey}</code></p>}
          </form>
        )}
        {(config.data?.google_enabled ||
          (account.google_linked && account.has_password)) && (
          <section className="security-provider" aria-labelledby="google-sign-in">
            <h3 id="google-sign-in">
              <ShieldCheck size={18} aria-hidden="true" />
              Google sign-in
            </h3>
            {account.google_linked && <p className="security-provider-status">Google account linked</p>}
            {config.data?.google_enabled &&
              (account.google_linked ? (
                <button
                  type="button"
                  className="button"
                  disabled={busy}
                  onClick={() => google("reauth")}
                >
                  Confirm identity with Google
                </button>
              ) : (
                account.has_password && (
                  <form
                    className="security-provider-form"
                    onSubmit={(event) => {
                      event.preventDefault();
                      google("link");
                    }}
                  >
                    <SettingsPasswordField
                      label="Current FlowEngine password"
                      autoComplete="current-password"
                      placeholder="Enter your current password"
                      value={linkPassword}
                      onChange={(event) => setLinkPassword(event.target.value)}
                      required
                    />
                    <button className="button primary" disabled={busy || !linkPassword}>
                      Link Google
                    </button>
                  </form>
                )
              ))}
            {account.google_linked && account.has_password && (
              <form
                className="security-provider-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (busy) return;
                  const payload = { flowengine_password: unlinkPassword };
                  setUnlinkPassword("");
                  action(
                    () => write("POST", "/auth/google/unlink", payload, privateRequest),
                    () => {
                      onSignedOut();
                      toast.success("Google sign-in unlinked. Sign in with your FlowEngine password.");
                    },
                  );
                }}
              >
                <p>Unlinking Google signs out all devices and removes access to features that require verified Google sign-in.</p>
                <SettingsPasswordField
                  label="Current FlowEngine password to unlink Google"
                  autoComplete="current-password"
                  placeholder="Enter your current password"
                  value={unlinkPassword}
                  onChange={(event) => setUnlinkPassword(event.target.value)}
                  required
                />
                <button className="button" disabled={busy || !unlinkPassword}>
                  Unlink Google
                </button>
              </form>
            )}
          </section>
        )}
      </section>
      <section className="panel">
        <div className="section-heading">
          <h2>Active devices</h2>
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() => {
              if (
                window.confirm("Sign out of all devices, including this one?")
              ) {
                action(
                  () =>
                    write(
                      "POST",
                      "/auth/sessions/logout-all",
                      undefined,
                      privateRequest,
                    ),
                  onSignedOut,
                );
              }
            }}
          >
            Sign out all devices
          </button>
        </div>
        {sessions.isLoading && <p>Loading sessions…</p>}
        {sessions.isError && (
          <p className="error" role="alert">
            {errorMessage(sessions.error)}
          </p>
        )}
        <ul className="devices">
          {sessions.data?.map((device) => (
            <li key={device.id}>
              <Monitor size={20} aria-hidden="true" />
              <div className="device-information">
                <strong>
                  {deviceLabel(device.user_agent)}
                  {device.current && " · This device"}
                </strong>
                <small>
                  {device.ip} · Session refreshed{" "}
                  {formatDate(device.last_seen_at)}
                </small>
              </div>
              <button
                className="button"
                type="button"
                disabled={busy}
                onClick={() =>
                  action(
                    () =>
                      write(
                        "DELETE",
                        "/auth/sessions/" + device.id,
                        undefined,
                        privateRequest,
                      ),
                    device.current ? onSignedOut : invalidateDevices,
                  )
                }
              >
                Sign out
              </button>
            </li>
          ))}
        </ul>
      </section>
      <NotificationPreferences account={account} />
      {account.trusted_google && <GmailSettings account={account} />}
      <section className="panel danger-zone">
        <h2>Delete your account</h2>
        <p>Permanently delete your profile and sign out all devices.</p>
        {!showDelete ? (
          <button
            className="button danger"
            type="button"
            onClick={() => setShowDelete(true)}
          >
            Delete account
          </button>
        ) : (
          <form
            className="stack form-width"
            onSubmit={(e) => {
              e.preventDefault();
              action(
                () =>
                  write(
                    "DELETE",
                    "/profile",
                    { confirmation, password: deletePassword || null },
                    privateRequest,
                  ),
                onSignedOut,
              );
            }}
          >
            {account.has_password && (
              <SettingsPasswordField
                label="Confirm with your password"
                toggleLabel="password for account deletion"
                placeholder="Enter your current password"
                autoComplete="current-password"
                value={deletePassword}
                onChange={(e) => setDeletePassword(e.target.value)}
              />
            )}
            <label>
              Type DELETE to confirm
              <input
                placeholder="DELETE"
                value={confirmation}
                onChange={(e) => setConfirmation(e.target.value)}
              />
            </label>
            <div className="actions">
              <button
                className="button"
                type="button"
                onClick={() => {
                  setShowDelete(false);
                  setDeletePassword("");
                  setConfirmation("");
                }}
              >
                Cancel
              </button>
              <button
                className="button danger"
                disabled={busy || confirmation !== "DELETE"}
              >
                Permanently delete account
              </button>
            </div>
          </form>
        )}
      </section>
    </>
  );
}
