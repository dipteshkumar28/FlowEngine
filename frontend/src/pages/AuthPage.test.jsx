import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { authConfig, write } from "../services/api";
import AuthPage from "./AuthPage";

jest.mock("react-router-dom", () => ({
  Link: ({ children }) => children,
  useLocation: () => ({ search: "", hash: "" }),
  useNavigate: () => jest.fn(),
}));

jest.mock("../services/api", () => ({
  authConfig: jest.fn(),
  write: jest.fn(),
  errorMessage: (error) => error.message,
}));

jest.mock("react-google-recaptcha", () => {
  const React = require("react");
  return React.forwardRef(({ onChange, onExpired }, ref) => {
    const [checked, setChecked] = React.useState(false);
    React.useImperativeHandle(ref, () => ({ reset: () => setChecked(false) }));
    return (
      <>
        <label>
          CAPTCHA
          <input
            type="checkbox"
            checked={checked}
            onChange={() => {
              setChecked(true);
              onChange("mock-proof");
            }}
          />
        </label>
        <button type="button" onClick={onExpired}>
          Expire CAPTCHA
        </button>
      </>
    );
  });
});

function renderAuth(status, mode = "signup", googleEnabled = false) {
  authConfig.mockResolvedValue({
    recaptcha_status: status,
    recaptcha_site_key: status === "ready" ? "public-mock" : "",
    google_enabled: googleEnabled,
  });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AuthPage mode={mode} theme="light" />
    </QueryClientProvider>,
  );
}

test.each([
  ["login", "Sign in", "ready"],
  ["signup", "Create an account", "unavailable"],
])("enables Google on %s without CAPTCHA", async (mode, submitLabel, status) => {
  renderAuth(status, mode, true);
  expect(await screen.findByRole("button", { name: "Continue with Google" })).toBeEnabled();
  expect(screen.getByRole("button", { name: submitLabel, exact: true })).toBeDisabled();
});

test("requires a fresh checkbox after expiration and after server rejection", async () => {
  write.mockRejectedValue(new Error("Complete a new reCAPTCHA challenge"));
  renderAuth("ready");
  const checkbox = await screen.findByRole("checkbox");
  const submit = screen.getByRole("button", { name: "Create an account" });
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Ada" } });
  fireEvent.change(screen.getByLabelText("Email"), {
    target: { value: "ada@example.com" },
  });
  fireEvent.change(screen.getByLabelText("Password"), {
    target: { value: "long local password" },
  });
  fireEvent.change(screen.getByLabelText("Confirm password"), { target: { value: "long local password" } });
  expect(submit).toBeDisabled();
  fireEvent.click(checkbox);
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Expire CAPTCHA" }));
  expect(checkbox).not.toBeChecked();
  expect(submit).toBeDisabled();
  fireEvent.click(checkbox);
  fireEvent.click(submit);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Complete a new reCAPTCHA challenge",
  );
  await waitFor(() => expect(submit).toBeDisabled());
  expect(checkbox).not.toBeChecked();
  expect(write).toHaveBeenCalledTimes(1);
});

test("makes missing CAPTCHA configuration explicit", async () => {
  renderAuth("unavailable");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "reCAPTCHA is unavailable",
  );
  expect(
    screen.getByRole("button", { name: "Create an account" }),
  ).toBeDisabled();
  expect(
    screen.queryByRole("button", { name: "Continue with Google" }),
  ).toBeNull();
});

test("renders the local missing-account response as a recovery error", async () => {
  write.mockRejectedValue(new Error("Email does not exist"));
  renderAuth("ready", "forgot-password");
  fireEvent.change(screen.getByLabelText("Email"), {
    target: { value: "unknown@example.com" },
  });
  fireEvent.click(await screen.findByRole("checkbox"));
  const button = screen.getByRole("button", { name: "Continue" });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  expect(await screen.findByRole("alert")).toHaveClass("error");
  expect(screen.getByRole("alert")).toHaveTextContent("Email does not exist");
});

test("shows instructions without a reset form until recovery is authorized", async () => {
  write.mockResolvedValue({ message: "Check your email for a reset link." });
  renderAuth("test-disabled", "forgot-password");
  fireEvent.change(await screen.findByLabelText("Email"), {
    target: { value: "owner@example.com" },
  });
  const button = screen.getByRole("button", { name: "Continue" });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  expect(await screen.findByText("Check your email for a reset link.")).toBeVisible();
  expect(screen.queryByLabelText("Create New Password")).not.toBeInTheDocument();
});

test("adds the password fields below Email and submits with the same button after CAPTCHA", async () => {
  write.mockResolvedValueOnce({ message: "Email exists", email: "demo@example.com", reset_ready: true });
  write.mockResolvedValueOnce({ message: "Password reset successfully." });
  renderAuth("ready", "forgot-password");
  const email = await screen.findByLabelText("Email");
  fireEvent.change(email, { target: { value: "demo@example.com" } });
  fireEvent.click(await screen.findByRole("checkbox"));
  const submit = screen.getByRole("button", { name: "Continue" });
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);

  const password = await screen.findByLabelText("Create New Password");
  const confirmation = screen.getByLabelText("Confirm New Password");
  expect([...email.form.querySelectorAll("input")]).toEqual([email, password, confirmation]);
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Reset Password" })).toBe(submit);
  expect(submit).toBeDisabled();
  fireEvent.change(password, { target: { value: "a replacement password" } });
  fireEvent.change(confirmation, { target: { value: "a replacement password" } });
  expect(password).toHaveAttribute("type", "password");
  expect(confirmation).toHaveAttribute("type", "password");
  fireEvent.click(screen.getByRole("button", { name: "Show new password", exact: true }));
  expect(password).toHaveAttribute("type", "text");
  expect(confirmation).toHaveAttribute("type", "password");
  fireEvent.click(screen.getByRole("button", { name: "Show new password confirmation" }));
  expect(confirmation).toHaveAttribute("type", "text");
  fireEvent.click(screen.getByRole("button", { name: "Hide new password", exact: true }));
  fireEvent.click(screen.getByRole("button", { name: "Hide new password confirmation" }));
  expect(password).toHaveAttribute("type", "password");
  expect(confirmation).toHaveAttribute("type", "password");
  expect(write).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(submit).toBeEnabled());
  fireEvent.click(submit);
  await waitFor(() => expect(write).toHaveBeenLastCalledWith("POST", "/auth/reset-password", {
    password: "a replacement password",
    confirmation: "a replacement password",
  }));
});
