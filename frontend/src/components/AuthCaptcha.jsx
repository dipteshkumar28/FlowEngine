import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import ReCAPTCHA from "react-google-recaptcha";

const normalWidth = 304;
const scriptTimeout = 15000;

export default function AuthCaptcha({ siteKey, theme, widgetRef, onChange }) {
  const container = useRef(null);
  const activeWidget = useRef(null);
  const [size, setSize] = useState(null);
  const [systemDark, setSystemDark] = useState(
    () => window.matchMedia?.("(prefers-color-scheme: dark)")?.matches ?? false,
  );
  const [scriptStatus, setScriptStatus] = useState("loading");
  const [widgetError, setWidgetError] = useState("");
  const dark = theme === "dark" || (theme === "system" && systemDark);
  const widgetKey = JSON.stringify([siteKey, size, dark]);
  const widgetInstance = useMemo(() => ({ key: widgetKey }), [widgetKey]);

  useLayoutEffect(() => {
    const element = container.current;
    function measure() {
      setSize(
        element.getBoundingClientRect().width >= normalWidth
          ? "normal"
          : "compact",
      );
    }
    measure();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (theme !== "system") return undefined;
    const media = window.matchMedia?.("(prefers-color-scheme: dark)");
    if (!media) return undefined;
    const update = () => setSystemDark(media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, [theme]);

  useLayoutEffect(() => {
    activeWidget.current = widgetInstance;
    onChange("");
    setWidgetError("");
    const widget = widgetRef.current;
    return () => {
      activeWidget.current = null;
      widget?.reset();
    };
  }, [widgetInstance, widgetRef, onChange]);

  useEffect(() => {
    if (!size || scriptStatus !== "loading") return undefined;
    const timer = window.setTimeout(
      () => setScriptStatus("timeout"),
      scriptTimeout,
    );
    return () => window.clearTimeout(timer);
  }, [size, scriptStatus]);

  function resetWithMessage(message) {
    if (activeWidget.current !== widgetInstance) return;
    onChange("");
    widgetRef.current?.reset();
    setWidgetError(message);
  }

  const scriptFailed = scriptStatus === "failed" || scriptStatus === "timeout";
  return (
    <div className="auth-captcha-slot" ref={container}>
      {size && (
        <ReCAPTCHA
          key={widgetInstance.key}
          ref={widgetRef}
          className="auth-captcha"
          data-compact={size === "compact"}
          sitekey={siteKey}
          size={size}
          theme={dark ? "dark" : "light"}
          asyncScriptOnLoad={({ loaded, errored }) => {
            if (errored) {
              onChange("");
              setScriptStatus("failed");
            } else if (loaded) {
              setScriptStatus("ready");
            }
          }}
          onChange={(value) => {
            if (activeWidget.current !== widgetInstance) return;
            onChange(value || "");
            if (value) setWidgetError("");
          }}
          onExpired={() =>
            resetWithMessage(
              "The reCAPTCHA challenge expired. Check the box again.",
            )
          }
          onErrored={() =>
            resetWithMessage(
              "reCAPTCHA could not verify your response. Check your connection and try the checkbox again.",
            )
          }
        />
      )}
      {scriptFailed && (
        <>
          <p role="alert" className="error">
            reCAPTCHA couldn’t load. Check your connection and make sure your
            browser allows Google reCAPTCHA.
          </p>
          <button
            type="button"
            className="button"
            onClick={() => window.location.reload()}
          >
            Reload and try again
          </button>
        </>
      )}
      {widgetError && (
        <p role="alert" className="error">
          {widgetError}
        </p>
      )}
    </div>
  );
}
