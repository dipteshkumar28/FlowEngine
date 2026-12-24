const { expect, test } = require("@playwright/test");

const token = "i".repeat(43);
const password = "local test password only";
const authorizationURL =
  "https://accounts.google.com/o/oauth2/v2/auth?prompt=select_account";

async function mockFlows(context, origin, { emailInvitation = false } = {}) {
  let authenticated = false;
  let trustedGoogle = false;
  let googleSignup = false;
  await context.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    let json = {};
    if (path === "/auth/csrf") {
      json = {
        has_session: authenticated,
        google_enabled: true,
        recaptcha_status: "test-disabled",
      };
    } else if (path === "/auth/signup") {
      expect(request.postDataJSON()).toEqual(
        expect.objectContaining({ password, email: "invitee@example.com" }),
      );
      expect(request.postDataJSON()).not.toHaveProperty("invitation_token");
      json = {
        message: "Account created. Sign in to start exploring FlowEngine.",
      };
    } else if (path === "/auth/google/start") {
      const payload = request.postDataJSON();
      googleSignup = payload.intent === "signup";
      expect(payload).toEqual(googleSignup ? { intent: "signup", email: "invitee@example.com" } : {});
      json = { url: authorizationURL };
    } else if (path === "/auth/verify-email") {
      expect(request.postDataJSON()).toEqual({ token });
      json = { message: "Email verified. You can sign in now." };
    } else if (path === "/auth/me" || path === "/auth/login") {
      authenticated = true;
      json = {
        id: "recipient",
        name: "Invitee",
        email: "invitee@example.com",
        theme: "light",
        trusted_google: trustedGoogle,
      };
    } else if (path === "/invitations/preview") {
      expect(authenticated).toBe(true);
      expect(request.postDataJSON()).toEqual({ token });
      if (!trustedGoogle)
        return route.fulfill({
          status: 404,
          json: {
            detail: "This workspace or resource is unavailable",
          },
          headers: {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
          },
        });
      json = {
        workspace_name: "Invited workspace",
        email_invitation: emailInvitation,
        scope: "WORKFLOW",
        role: "VIEWER",
        targets: ["Assigned workflow"],
      };
    } else if (path === "/invitations/decision") {
      expect(emailInvitation).toBe(true);
      expect(request.postDataJSON()).toEqual({ token, decision: "ACCEPT" });
      json = { status: "ACCEPTED", workspace_id: "accepted-workspace" };
    } else if (path === "/workspaces") {
      json = [];
    } else if (path === "/notifications") {
      json = { items: [], unread: 0 };
    }
    await route.fulfill({
      json,
      headers: {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Credentials": "true",
      },
    });
  });
  await context.route(
    "https://accounts.google.com/o/oauth2/v2/auth?*",
    (route) => {
      expect(route.request().url()).toBe(authorizationURL);
      expect(route.request().method()).toBe("GET");
      authenticated = !googleSignup;
      trustedGoogle = authenticated;
      return route.fulfill({
        status: 302,
        headers: { location: origin + (googleSignup ? "/login?google=check_email" : "/dashboard") },
      });
    },
  );
}

test("the Gmail acceptance button joins after the matching Google sign-in", async ({ context, page, baseURL }) => {
  await mockFlows(context, new URL(baseURL).origin, { emailInvitation: true });
  await page.goto("/invitation#token=" + token + "&accept=1");
  await page.getByRole("link", { name: "Sign in", exact: true }).click();
  await page.getByRole("button", { name: "Continue with Google" }).click();
  await expect(page).toHaveURL(/\/workspaces\/accepted-workspace$/);
});

test("Google signup confirms the entered email and opens a passwordless verification link", async ({
  context,
  page,
  baseURL,
}) => {
  await mockFlows(context, new URL(baseURL).origin);
  await page.goto("/signup");
  await expect(page.getByText("Demo email addresses work.", { exact: true })).toHaveCount(0);
  await page.getByLabel("Email", { exact: true }).fill("invitee@example.com");
  await page.getByRole("button", { name: "Continue with Google" }).click();
  await expect(page.getByText("Check your email for a verification link", { exact: false })).toBeVisible();
  await page.goto("/verify-email#token=" + token + "&method=google");
  await expect(page.getByLabel("Confirm your FlowEngine password")).toHaveCount(0);
  await page.getByRole("button", { name: "Verify your email" }).click();
  await expect(page.getByText("Email verified. You can sign in now.", { exact: true })).toBeVisible();
});

test("manual signup returns to an external invitation without treating signup as mailbox proof", async ({
  context,
  page,
  baseURL,
}) => {
  await mockFlows(context, new URL(baseURL).origin);
  await page.setViewportSize({ width: 320, height: 852 });
  await page.goto("/invitation#token=" + token);
  await page.getByRole("link", { name: "Create an account" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Invitee");
  await page.getByLabel("Email", { exact: true }).fill("invitee@example.com");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Create an account" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByText(/^Account created\./)).toBeVisible();
  await page.getByLabel("Email", { exact: true }).fill("invitee@example.com");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText(
    "current account or link",
  );
  await expect(
    page.getByRole("button", { name: "Accept invitation" }),
  ).toHaveCount(0);
});

for (const width of [390, 768, 1440]) {
  test(
    "Google redirect preserves the scoped invitation at " + width + " px",
    async ({ context, page, baseURL }) => {
      await mockFlows(context, new URL(baseURL).origin);
      await page.setViewportSize({ width, height: 852 });
      await page.goto("/invitation#token=" + token);
      await page.getByRole("link", { name: "Sign in", exact: true }).click();
      const google = page.getByRole("button", { name: "Continue with Google" });
      const bounds = await google.boundingBox();
      expect(bounds.x).toBeGreaterThanOrEqual(0);
      expect(bounds.x + bounds.width).toBeLessThanOrEqual(width);
      await google.click();
      await expect(page.getByText("Assigned workflow")).toBeVisible();
      await expect(
        page.getByText("Individual workflow access · VIEWER"),
      ).toBeVisible();
    },
  );
}
