const { expect, test } = require("@playwright/test");
const { randomUUID } = require("node:crypto");
const { trustBrowserFixture } = require("./auth-fixtures");

test("frontend pages and editable fields fit mobile, tablet and desktop", async ({
  page,
  baseURL,
}) => {
  test.setTimeout(120000);
  const api =
    process.env.FLOWENGINE_TEST_API_URL || "http://localhost:8100/api/v1";
  const origin = new URL(baseURL).origin;
  const context = page.context();
  const email = "owner-" + randomUUID() + "@example.com";
  const password = "local responsive test password";
  async function post(path, data) {
    const config = await context.request.get(api + "/auth/csrf");
    expect(config.ok()).toBeTruthy();
    const reply = await context.request.post(api + path, {
      data,
      headers: { Origin: origin, "X-CSRF-Token": (await config.json()).token },
    });
    expect(reply.ok(), path).toBeTruthy();
    return reply.json();
  }

  const token = "a".repeat(43);
  const publicPages = [
    ["/", /Build workflows/],
    ["/login", "Sign in"],
    ["/signup", "Create an account"],
    ["/forgot-password", "Reset Password"],
    ["/reset-password#token=" + token, "Reset Password"],
    ["/confirm-email-change#token=" + token, "Confirm email change"],
    ["/invitation", "Workspace invitation"],
    ["/privacy-policy", "Privacy Policy"],
    ["/candidate-privacy-policy", "Candidate Privacy Policy"],
    ["/terms-of-service", "Terms of Service"],
    ["/code-of-conduct", "Code of Conduct"],
    ["/cookie-policy", "Cookie Policy"],
    ["/sitemap", "Sitemap"],
  ];
  async function layout(path, heading) {
    await page.goto(path);
    await expect(
      page.getByRole("heading", { name: heading, level: 1 }),
    ).toBeVisible();
    await expect
      .poll(
        () =>
          page.locator("html").evaluate((root) => root.scrollWidth - innerWidth),
        {
          message: path + " horizontal overflow",
        },
      )
      .toBeLessThanOrEqual(1);
    const missing = await page
      .locator(
        "textarea:visible:not([readonly]), input:visible:not([readonly]):is(:not([type]), [type=text], [type=email], [type=password], [type=search], [type=number], [type=url], [type=tel])",
      )
      .evaluateAll((fields) =>
        fields
          .filter((field) => !field.placeholder.trim())
          .map((field) => field.labels?.[0]?.textContent.trim() || field.name),
      );
    expect(missing, path + " editable fields without placeholders").toEqual([]);
  }

  for (const width of [320, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    for (const [path, heading] of publicPages) await layout(path, heading);
  }

  await post("/auth/signup", { name: "Layout reviewer", email, password });
  await post("/auth/login", { email, password });
  const configPattern = "**/auth/csrf";
  const showGoogle = async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), google_enabled: true },
    });
  };
  await page.route(configPattern, showGoogle);
  for (const width of [320, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const colorScheme = width === 768 ? "light" : "dark";
    await page.emulateMedia({ colorScheme });
    await layout("/settings", "Settings");
    if (colorScheme === "dark") {
      await expect(page.locator("html")).toHaveClass(/\bdark\b/);
    } else {
      await expect(page.locator("html")).not.toHaveClass(/\bdark\b/);
    }
    const provider = page.getByRole("region", { name: "Google sign-in" });
    const passwordField = provider.getByLabel("Current FlowEngine password", { exact: true });
    const linkButton = provider.getByRole("button", { name: "Link Google" });
    await expect(passwordField).toHaveAttribute(
      "placeholder",
      "Enter your current password",
    );
    await expect(linkButton).toBeDisabled();
    await passwordField.fill(password);
    await expect(linkButton).toBeEnabled();
    await provider.getByRole("button", { name: "Show current flowengine password" }).click();
    await expect(passwordField).toHaveAttribute("type", "text");
    await expect(page.getByLabel("Password for recovery key", { exact: true })).toHaveAttribute("type", "password");
    await provider.getByRole("button", { name: "Hide current flowengine password" }).click();
    await expect(passwordField).toHaveAttribute("type", "password");
    await expect(passwordField).toHaveValue(password);
    const fieldBounds = await passwordField.boundingBox();
    const buttonBounds = await linkButton.boundingBox();
    if (width === 320) {
      expect(buttonBounds.y).toBeGreaterThan(fieldBounds.y);
      expect(buttonBounds.width).toBeCloseTo(fieldBounds.width, 0);
    } else {
      expect(buttonBounds.y).toBeCloseTo(fieldBounds.y, 0);
    }
  }
  await page.unroute(configPattern, showGoogle);

  trustBrowserFixture(email);
  const workspace = await post("/workspaces", {
    name: "Layout review",
    kind: "COMPANY",
  });
  const workspacePath = "/workspaces/" + workspace.id;
  const workflow = await post(workspacePath + "/workflows", {
    name: "Responsive workflow",
  });
  const privatePages = [
    ["/dashboard", "Dashboard"],
    ["/profile", "Profile"],
    ["/workspaces/new", "New workspace"],
    [workspacePath, workspace.name],
    [workspacePath + "/people", workspace.name],
    [workspacePath + "/settings", workspace.name],
    [workspacePath + "/activity", workspace.name],
    [workspacePath + "/executions", "Execution history"],
    [workspacePath + "/audit", "Audit log"],
    [workspacePath + "/workflow/" + workflow.id, workflow.name],
  ];

  for (const width of [320, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    for (const [path, heading] of privatePages) await layout(path, heading);
    await page.getByRole("button", { name: "Automation" }).click();
    await page.getByRole("button", { name: "New schedule" }).click();
    await expect(page.getByPlaceholder("Daily report")).toBeVisible();
    await page.getByRole("button", { name: "Webhooks", exact: true }).click();
    await page.getByRole("button", { name: "New webhook" }).click();
    await expect(page.getByPlaceholder("Order updates")).toBeVisible();
  }
});
