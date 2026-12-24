import { Check, X } from "lucide-react";
import { useRef, useState } from "react";
import { Link, Outlet } from "react-router-dom";
import { PRODUCT_NAME } from "../constants/branding";
import { publicPolicies } from "../pages/PolicyPage";

const preferenceKey = "flowengine-cookie-choice-v1";

function savedChoice() {
  try {
    const value = localStorage.getItem(preferenceKey);
    return ["accepted", "declined"].includes(value) ? value : null;
  } catch {
    return null;
  }
}

export default function PublicLayout() {
  const dialog = useRef(null);
  const [choice, setChoice] = useState(savedChoice);
  const [announcement, setAnnouncement] = useState("");

  function choose(value) {
    try {
      localStorage.setItem(preferenceKey, value);
      setAnnouncement("Your cookie preference was saved.");
    } catch {
      setAnnouncement(
        "Your browser could not store this preference for future visits.",
      );
    }
    setChoice(value);
    dialog.current.close();
  }

  return (
    <div className="public-layout">
      <div className="public-content">
        <Outlet />
      </div>
      <footer className="public-footer">
        <small>© {new Date().getFullYear()} {PRODUCT_NAME}</small>
        <nav aria-label="Footer">
          {publicPolicies.map(([path, label]) => (
            <Link key={path} to={path}>
              {label}
            </Link>
          ))}
          <button
            type="button"
            className="privacy-trigger"
            onClick={() => dialog.current.showModal()}
          >
            <span className="privacy-mark" aria-hidden="true">
              <Check size={12} />
              <X size={12} />
            </span>
            Your Privacy Choices
          </button>
        </nav>
      </footer>
      <span className="sr-only" role="status">
        {announcement}
      </span>
      <dialog
        className="privacy-dialog"
        ref={dialog}
        aria-labelledby="privacy-title"
        aria-describedby="privacy-description"
      >
        <div className="privacy-dialog-header">
          <h2 id="privacy-title">Cookie policy</h2>
          <button
            type="button"
            className="privacy-close"
            autoFocus
            aria-label="Close privacy choices"
            onClick={() => dialog.current.close()}
          >
            <X size={19} aria-hidden="true" />
          </button>
        </div>
        <p id="privacy-description">
          FlowEngine uses cookies for sign-in and security, and browser storage
          to remember preferences. This version uses no optional analytics or
          marketing cookies. You can save your preference here and change it
          anytime. See the{" "}
          <Link to="/cookie-policy" onClick={() => dialog.current.close()}>
            Cookie Policy
          </Link>
          .
        </p>
        {choice && (
          <p className="privacy-current">
            Saved choice: optional cookies {choice}.
          </p>
        )}
        <div className="privacy-actions">
          <button type="button" onClick={() => choose("accepted")}>
            Accept
          </button>
          <button type="button" onClick={() => choose("declined")}>
            Decline
          </button>
        </div>
      </dialog>
    </div>
  );
}
