const { expect, test } = require("@playwright/test");
const { randomUUID } = require("node:crypto");

const password = "local browser test password";

async function signIn(page, email) {
  if (new URL(page.url()).pathname !== "/login") await page.goto("/login");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
}

test("opens a personal workspace after mobile demo signup", async ({ page }) => {
  const email = "browser-" + randomUUID() + "@recruiter-demo.test";
  await page.setViewportSize({ width: 320, height: 852 });
  await page.goto("/signup");
  await expect(page.getByPlaceholder("Enter Your Password", { exact: true })).toHaveAttribute(
    "autocomplete",
    "new-password",
  );
  await page.getByLabel("Name", { exact: true }).fill("Demo recruiter");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Create an account" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByText(/^Account created\./)).toBeVisible();
  await signIn(page, email);
  await page.getByRole("region", { name: "Workspaces", exact: true })
    .getByRole("link", { name: /Personal workspace/ }).click();
  await expect(page.getByRole("heading", { name: "Personal workspace" })).toBeVisible();
  await expect(page.getByRole("button", { name: "New workflow" })).toBeVisible();
});

test("signs up without an inbox, edits profile, persists theme, and revokes a remote session", async ({
  page,
  browser,
}) => {
  const email = "browser-" + randomUUID() + "@recruiter-demo.test";
  const anonymousAuth = [];
  page.on("request", (req) => {
    if (/\/auth\/(me|refresh)$/.test(req.url())) anonymousAuth.push(req.url());
  });
  await page.goto("/");
  await page.getByRole("link", { name: "Get started" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Ada");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password", { exact: true }).fill(password);
  await page
    .getByRole("button", { name: "Create an account", exact: true })
    .click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByText(/^Account created\./)).toBeVisible();
  expect(anonymousAuth).toEqual([]);
  await expect(
    page.getByRole("button", { name: "Continue with Google" }),
  ).toHaveCount(0);
  await signIn(page, email);

  await page.getByRole("link", { name: "Profile", exact: true }).click();
  await page.getByLabel("Name", { exact: true }).fill("Ada Lovelace");
  await page.getByRole("button", { name: "Save profile" }).click();
  await expect(page.getByRole("link", { name: "Your profile" })).toContainText(
    "Ada Lovelace",
  );
  await page.getByRole("button", { name: "Ocean", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Ocean", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await page
    .getByRole("button", { name: "Remove picture and reset to initial" })
    .click();
  await expect(
    page.getByRole("button", { name: "Ocean", exact: true }),
  ).toHaveAttribute("aria-pressed", "false");

  const profileImage = await page
    .locator(".avatar-options .avatar")
    .screenshot();
  await page.getByLabel("Upload from this device").setInputFiles({
    name: "avatar.png",
    mimeType: "image/png",
    buffer: profileImage,
  });
  await expect(page.getByRole("dialog", { name: "Crop avatar" })).toBeVisible();
  await page.getByRole("button", { name: "Save avatar" }).click();
  await expect(page.locator(".avatar-options img")).toBeVisible();

  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await expect(page.getByText("Email ownership: Unverified")).toBeVisible();
  await page.getByLabel("Theme").selectOption("dark");
  await expect(page.locator("html")).toHaveClass("dark");
  await page.reload();
  await expect(page.getByLabel("Theme")).toHaveValue("dark");
  await expect(page.locator("html")).toHaveClass("dark");

  const device = await browser.newContext({
    userAgent: "Mozilla/5.0 (Linux; Android 14) Chrome/134.0.0.0",
  });
  try {
    const remote = await device.newPage();
    await signIn(remote, email);
    await expect(remote.locator("html")).toHaveClass("dark");
    await page.reload();
    const deviceRow = page
      .getByRole("listitem")
      .filter({ hasText: "Chrome on Android" });
    await deviceRow
      .getByRole("button", { name: "Sign out", exact: true })
      .click();
    await expect(deviceRow).toHaveCount(0);
    // The original tab may already be redirecting after session revocation.
    // Exercise the revoked browser session on a fresh protected navigation.
    const api = process.env.FLOWENGINE_TEST_API_URL || "http://localhost:8100/api/v1";
    expect((await device.request.get(api + "/auth/me")).status()).toBe(401);
    const reopened = await device.newPage();
    await reopened.goto("/dashboard");
    await expect(reopened).toHaveURL(/\/login$/);
  } finally {
    await device.close();
  }

  await page
    .getByRole("button", { name: "Sign out", exact: true })
    .first()
    .click();
  await expect(page).toHaveURL(/\/login$/);
  await signIn(page, email);
  await expect(page.locator("html")).toHaveClass("dark");
});



test("email check keeps unregistered addresses private outside development", async ({ page }) => {
  await page.goto("/forgot-password");
  await expect(page.getByRole("heading", { name: "Reset Password" })).toBeVisible();
  await page.getByLabel("Email", { exact: true }).fill("invalid-address");
  const submit = page.getByRole("button", { name: "Continue", exact: true });
  await expect(submit).toBeDisabled();
  await page.getByLabel("Email", { exact: true }).fill("unknown@example.test");
  await submit.click();
  await expect(page.getByRole("status").filter({ hasText: "If the address is eligible" })).toBeVisible();
});

test("email reset links require verification before showing a password form", async ({ page }) => {
  await page.goto("/reset-password#token=" + "a".repeat(43));
  await expect(page.getByRole("button", { name: "Verify reset link" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Reset Password" })).toBeVisible();
  await expect(page.getByLabel("Create New Password")).toHaveCount(0);
});

for (const demo of [true, false]) {
  test(`resets a ${demo ? "demo" : "password"} account from a new browser without email`, async ({
    browser,
  }) => {
    const email = demo
      ? process.env.FLOWENGINE_TEST_DISPOSABLE_DEMO_EMAIL
      : `recovery-${randomUUID()}@example.com`;
    test.skip(!email, "Requires an isolated designated demo address");
    const keyLabel = demo ? "Demo recovery key" : "Recovery key";
    const owner = await browser.newPage();
    const fresh = await browser.newPage();
    try {
      await owner.goto("/signup");
      await owner
        .getByLabel("Name", { exact: true })
        .fill("Disposable sandbox");
      await owner.getByLabel("Email", { exact: true }).fill(email);
      await owner.getByLabel("Password", { exact: true }).fill(password);
      await owner
        .getByLabel("Confirm password", { exact: true })
        .fill(password);
      await owner.getByRole("button", { name: "Create an account" }).click();
      await expect(owner.getByText(/^Account created\./)).toBeVisible();
      await signIn(owner, email);
      await owner.getByRole("heading", { name: "Dashboard" }).waitFor();
      await owner.goto("/settings");
      const recoveryForm = owner.getByRole("form", { name: "Recovery key" });
      await expect(recoveryForm.getByRole("heading", { name: "Recovery key" })).toBeVisible();
      await expect(owner.getByRole("button", { name: "Change password", exact: true })).toHaveCount(0);
      await expect(owner.getByText("Generate and save this recovery key", { exact: false })).toBeVisible();
      await owner
        .getByLabel(`Password for ${keyLabel.toLowerCase()}`, { exact: true })
        .fill(password);
      await owner
        .getByRole("button", { name: "Generate recovery key" })
        .click();
      const key = await recoveryForm.locator("code").textContent();

      await fresh.goto("/forgot-password");
      await fresh.getByLabel("Email", { exact: true }).fill(email);
      await fresh
        .getByRole("button", { name: "Continue", exact: true })
        .click();
      await expect(
        fresh.getByText(
          demo
            ? "Demo account. Enter the recovery key you saved from Settings."
            : "Enter the recovery key you saved from Settings to set a new password.",
        ),
      ).toBeVisible();
      const replacement = "new isolated replacement password";
      await fresh
        .getByLabel("Create New Password", { exact: true })
        .fill(replacement);
      await fresh
        .getByLabel("Confirm New Password", { exact: true })
        .fill(replacement);
      const reset = fresh.getByRole("button", {
        name: "Reset Password",
        exact: true,
      });
      await expect(fresh).toHaveURL(/forgot-password$/);
      await expect(reset).toBeDisabled();
      await fresh.getByLabel(keyLabel, { exact: true }).fill(key);
      await reset.click();
      await expect(
        fresh
          .getByRole("status")
          .filter({ hasText: "Password reset successfully" }),
      ).toBeVisible();
      await fresh.getByLabel("Email", { exact: true }).fill(email);
      await fresh.getByLabel("Password", { exact: true }).fill(replacement);
      await fresh.getByRole("button", { name: "Sign in", exact: true }).click();
      await expect(fresh).toHaveURL(/dashboard$/);
    } finally {
      await owner.close();
      await fresh.close();
    }
  });
}
