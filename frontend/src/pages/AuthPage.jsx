import { zodResolver } from "@hookform/resolvers/zod";
import { useQuery } from "@tanstack/react-query";
import { Eye, EyeOff } from "lucide-react";
import { useId, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { Link, useLocation, useNavigate } from "react-router-dom";
import Brand from "../components/Brand";
import AuthCaptcha from "../components/AuthCaptcha";
import { authSchemas, passwordHint } from "../schemas/auth";
import { authConfig, errorMessage, write } from "../services/api";
import { pendingEmailInvitation, rememberInvitation } from "./Invitation";

const titles = {
  login: "Sign in",
  signup: "Create an account",
  "forgot-password": "Reset Password",
  "reset-password": "Reset Password",
  "verify-email": "Verify your email",
  "confirm-email-change": "Confirm email change",
};
const captchaModes = new Set(["login", "signup", "forgot-password"]);
const googleErrors = {
  failed: "Google could not confirm your sign-in. Try again.",
  link_required:
    "This email already has a FlowEngine account. Sign in with your FlowEngine password, then link Google in Settings.",
  unsupported_email:
    "Google could not confirm ownership of this address. You can create a personal sandbox account with email and password.",
  email_mismatch: "Choose the Google account that matches the email you entered.",
  email_unavailable: "Google signup email is temporarily unavailable. Try again later.",
};

export default function AuthPage({ mode, onAccount, theme }) {
  const location = useLocation();
  const navigate = useNavigate();
  const config = useQuery({ queryKey: ["auth-config"], queryFn: authConfig });
  const recovering = mode === "forgot-password";
  const resetPage = mode === "reset-password";
  const params = new URLSearchParams(location.search);
  const initialError = googleErrors[params.get("google")];
  const [message, setMessage] = useState("");
  const [emailResult, setEmailResult] = useState(null);
  const [error, setError] = useState(typeof initialError === "string" ? initialError : "");
  const [captcha, setCaptcha] = useState("");
  const [googleBusy, setGoogleBusy] = useState(false);
  const [visiblePasswords, setVisiblePasswords] = useState({});
  const formId = useId();
  const widget = useRef(null);
  const submitting = useRef(false);
  const proof = new URLSearchParams(location.hash.slice(1));
  const token = proof.get("token");
  const googleVerification = mode === "verify-email" && proof.get("method") === "google";
  const demoKeyRequired = Boolean(emailResult?.demo_key_required);
  const keyRequired = Boolean(demoKeyRequired || emailResult?.recovery_key_required);
  const canReset = Boolean(keyRequired || emailResult?.reset_ready || (resetPage && !token && config.data?.can_reset_password));
  const verifyLink = resetPage && Boolean(token);
  const registrationMessage =
    mode === "login" && (
      params.get("google") === "check_email"
        ? "Check your email for a verification link before signing in with Google."
        : location.state?.registrationMessage
    );
  const {
    register,
    handleSubmit,
    unregister,
    watch,
    formState: { errors, isSubmitting, isValid },
  } = useForm({
    mode: "onChange",
    resolver: zodResolver(authSchemas[
      keyRequired ? "key-reset" : canReset ? "local-demo-reset" : googleVerification ? "verify-google-email" : mode
    ]),
  });
  const needsCaptcha = captchaModes.has(mode) && !emailResult;
  const key = needsCaptcha && config.data?.recaptcha_site_key;
  const captchaUnavailable =
    needsCaptcha && config.data?.recaptcha_status === "unavailable";
  const google = config.data?.google_enabled &&
    ["login", "signup"].includes(mode);
  const blocked =
    googleBusy ||
    config.isLoading ||
    config.isError ||
    captchaUnavailable ||
    (key && !captcha);
  const resetLocked = resetPage && !token && !canReset;
  const resetFieldsFilled = !canReset || Boolean(watch("password") && watch("confirmation"));
  const disabled = isSubmitting || blocked || resetLocked;
  const googleDisabled = isSubmitting || googleBusy;

  function resetCaptcha() {
    widget.current?.reset();
    setCaptcha("");
  }

  async function submit(values) {
    if (blocked || resetLocked || submitting.current) return;
    submitting.current = true;
    setError("");
    if (recovering && !emailResult) {
      setMessage("");
    }
    try {
      if (canReset) {
        const data = await write("POST", "/auth/reset-password", values);
        window.dispatchEvent(new Event("flowengine-signed-out"));
        navigate("/login", { replace: true, state: { registrationMessage: data.message } });
        return;
      }
      if (verifyLink) {
        await write("POST", "/auth/reset-password/verify", { token });
        await config.refetch();
        navigate("/reset-password", { replace: true });
        return;
      }
      const payload = ["confirm-email-change", "verify-email"].includes(mode) ? { ...values, token } : { ...values };
      const invitationToken = mode === "signup" && pendingEmailInvitation();
      if (invitationToken) payload.invitation_token = invitationToken;
      if (captchaModes.has(mode)) payload.captcha = captcha;
      const data = await write("POST", "/auth/" + mode, payload);
      if (recovering) {
        if (data.reset_ready || data.demo_key_required || data.recovery_key_required) {
          setEmailResult(data);
          if (data.reset_ready) setMessage("Demo account. Choose a new password.");
          else if (data.demo_key_required) setMessage("Demo account. Enter the recovery key you saved from Settings.");
          else setMessage("Enter the recovery key you saved from Settings to set a new password.");
        } else {
          setMessage(data.message || "");
        }
        return;
      }
      if (mode === "signup") {
        navigate("/login", { replace: true, state: { registrationMessage: data.message } });
        return;
      }
      if (mode === "login") {
        onAccount(data);
        navigate("/dashboard", { replace: true });
        return;
      }
      if (mode === "confirm-email-change" && token) {
        rememberInvitation(proof.get("invitation"), proof.get("accept") === "1");
      }
      if (["confirm-email-change", "verify-email"].includes(mode) && token)
        window.history.replaceState(null, "", location.pathname);
      setMessage(data.message);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      resetCaptcha();
      submitting.current = false;
    }
  }

  async function startGoogle() {
    if (!google || googleDisabled || submitting.current) return;
    submitting.current = true;
    setGoogleBusy(true);
    setError("");
    try {
      const email = mode === "signup" ? watch("email")?.trim() : "";
      const intent = mode === "signup" ? { intent: "signup", ...(email && { email }) } : {};
      const { url } = await write("POST", "/auth/google/start", intent);
      window.location.assign(url);
    } catch (failure) {
      setError(failure.response ? errorMessage(failure) : failure.message);
      setGoogleBusy(false);
      submitting.current = false;
    }
  }

  function changeRecoveryEmail() {
    if (emailResult) {
      unregister(["password", "confirmation", "recovery_key"]);
      setVisiblePasswords({});
    }
    setMessage("");
    setEmailResult(null);
    setError("");
  }

  const newPassword = mode === "signup" || canReset;
  const fields = [
    ...(mode === "signup"
      ? [
          {
            key: "name",
            label: "Name",
            autoComplete: "name",
            placeholder: "Enter your name",
          },
        ]
      : []),
    ...(captchaModes.has(mode)
      ? [
          {
            key: "email",
            label: "Email",
            type: "email",
            autoComplete: "email",
            placeholder: "you@example.com",
          },
        ]
      : []),
    ...(canReset ? [
      { key: "password", label: "Create New Password", type: "password", autoComplete: "new-password", placeholder: "Enter your new password" },
      { key: "confirmation", label: "Confirm New Password", type: "password", autoComplete: "new-password", placeholder: "Re-enter your new password" },
    ] : []),
    ...(keyRequired ? [{ key: "recovery_key", label: demoKeyRequired ? "Demo recovery key" : "Recovery key", type: "password", placeholder: "Enter your recovery key" }] : []),
    ...(["login", "signup", "verify-email"].includes(mode) && !googleVerification
      ? [
          {
            key: "password",
            label: mode === "verify-email" ? "Confirm your FlowEngine password" : "Password",
            type: "password",
            autoComplete: newPassword ? "new-password" : "current-password",
            placeholder: "Enter Your Password",
          },
        ]
      : []),
    ...(mode === "signup" ? [{ key: "confirmation", label: "Confirm password", type: "password", autoComplete: "new-password", placeholder: "Re-enter your password" }] : []),
  ];
  const missingToken = ["verify-email", "confirm-email-change"].includes(mode) && !token;

  return (
    <div className="auth-page">
      <header className="public-nav">
        <Brand />
      </header>
      <main className="auth-card">
        <h1>{titles[mode]}</h1>
        {registrationMessage && <p role="status">{registrationMessage}</p>}
        {message && recovering && <p role="status">{message}</p>}
        {message && !recovering ? (
          <div className="stack">
            <p role="status">{message}</p>
            <Link to="/login">Back to Sign In</Link>
          </div>
        ) : missingToken ? (
          <div className="stack">
            <p role="alert" className="error">Open the link from your email to continue.</p>
            {error && <p role="alert" className="error">{error}</p>}
            <Link to="/login">Back to sign in</Link>
          </div>
        ) : (
          <form className="stack" onSubmit={handleSubmit(submit)} noValidate>
            {fields.map(
              ({
                key: field,
                label,
                type = "text",
                autoComplete,
                placeholder,
              }) => {
                const id = formId + "-" + field;
                const canReveal = type === "password" && field !== "recovery_key";
                const visibilityLabel = canReset
                  ? field === "confirmation" ? "new password confirmation" : "new password"
                  : "password";
                const visible = Boolean(visiblePasswords[field]);
                const fieldLocked = type === "password" && resetLocked;
                return (
                  <div key={field} className="auth-field">
                    <label htmlFor={id}>{label}</label>
                    <div className="auth-input">
                      <input
                        id={id}
                        type={canReveal && visible ? "text" : type}
                        autoComplete={autoComplete}
                        placeholder={placeholder}
                        spellCheck={type === "password" ? false : undefined}
                        autoCapitalize={
                          type === "password" ? "none" : undefined
                        }
                        {...register(field, recovering && field === "email" ? { onChange: changeRecoveryEmail } : undefined)}
                        readOnly={recovering && (isSubmitting || googleBusy)}
                        disabled={fieldLocked}
                        aria-invalid={!!errors[field]}
                        aria-describedby={
                          errors[field] ? id + "-error" : undefined
                        }
                      />
                      {canReveal && (
                        <button
                          type="button"
                          className="auth-password-toggle"
                          aria-label={`${visible ? "Hide" : "Show"} ${visibilityLabel}`}
                          aria-controls={id}
                          onClick={() => setVisiblePasswords((previous) => ({ ...previous, [field]: !visible }))}
                        >
                          {visible ? (
                            <EyeOff size={18} aria-hidden="true" />
                          ) : (
                            <Eye size={18} aria-hidden="true" />
                          )}
                        </button>
                      )}
                    </div>
                    {errors[field] && (
                      <span id={id + "-error"} className="error">
                        {errors[field].message}
                      </span>
                    )}
                  </div>
                );
              },
            )}
            {newPassword && <small>{passwordHint}</small>}
            {key && (
              <AuthCaptcha
                siteKey={key}
                widgetRef={widget}
                theme={theme}
                onChange={setCaptcha}
              />
            )}
            {captchaUnavailable && (
              <p role="alert" className="error">
                reCAPTCHA is unavailable. Contact the administrator.
              </p>
            )}
            {(error || config.isError) && (
              <p role="alert" className="error">
                {error || errorMessage(config.error)}
              </p>
            )}
            <button className="button primary" disabled={disabled || !isValid || !resetFieldsFilled}>
              {isSubmitting ? "Please wait…" : verifyLink ? "Verify reset link" : recovering && !canReset ? "Continue" : titles[mode]}
            </button>
            {resetLocked && (
              <p><Link to="/forgot-password">Request a new reset link</Link></p>
            )}
            {google && (
              <button
                type="button"
                className="button auth-google"
                disabled={googleDisabled}
                onClick={startGoogle}
              >
                <img
                  src={process.env.PUBLIC_URL + "/google-g.png"}
                  width="20"
                  height="20"
                  alt=""
                />
                Continue with Google
              </button>
            )}
          </form>
        )}
        {(!message || mode === "forgot-password") && (
          <nav
            className={
              mode === "login" ? "auth-links login-links" : "auth-links"
            }
            aria-label="Account links"
          >
            {mode === "login" ? (
              <>
                <Link to="/signup">New User? Create Account</Link>
                <Link to="/forgot-password">Forgot Password?</Link>
              </>
            ) : (
              <Link to="/login">{mode === "signup" ? "Already have an account? Sign in" : "Back to Sign In"}</Link>
            )}
          </nav>
        )}
      </main>
    </div>
  );
}
