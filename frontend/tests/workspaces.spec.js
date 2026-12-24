const { expect, test } = require("@playwright/test");
const { randomUUID } = require("node:crypto");
const { trustBrowserFixture } = require("./auth-fixtures");

const password = "local workspace browser password";
async function signup(page, name, email, verify = true) {
  await page.goto("/signup");
  await page.getByLabel("Name", { exact: true }).fill(name);
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password", { exact: true }).fill(password);
  await page
    .getByRole("button", { name: "Create an account", exact: true })
    .click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByText(/^Account created\./)).toBeVisible();
  if (verify) trustBrowserFixture(email);
}

async function signIn(page, email) {
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

for (const demo of [false, true]) {
  test(`creates a personal workspace after ${demo ? "demo" : "unverified"} signup`, async ({ page }) => {
    const email = demo
      ? process.env.FLOWENGINE_TEST_WORKSPACE_DEMO_EMAIL
      : `workspace-${randomUUID()}@example.com`;
    test.skip(!email, "Requires an isolated designated demo address");
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/");
    await page.evaluate(() => localStorage.setItem("flowengine-theme", "dark"));
    await signup(page, "Workspace creator", email, false);
    await signIn(page, email);
    await expect(page).toHaveURL(/\/dashboard$/);
    await expect(page.locator("html")).toHaveClass("dark");
    const createPersonal = page.getByRole("link", { name: "Create Personal workspace" });
    await expect(createPersonal).toBeVisible();
    await page.getByRole("link", { name: "Create Company workspace" }).click();
    await expect(page.getByLabel("Workspace type")).toHaveValue("COMPANY");
    await page.getByRole("link", { name: "Dashboard", exact: true }).click();
    await expect(page).toHaveURL(/\/dashboard$/);
    if (!demo) {
      const api = process.env.FLOWENGINE_TEST_API_URL || "http://localhost:8100/api/v1";
      const origin = new URL(page.url()).origin;
      const spaces = await page.request.get(api + "/workspaces");
      expect(spaces.ok()).toBe(true);
      const [starter] = await spaces.json();
      expect(starter.kind).toBe("PERSONAL");
      const csrf = await page.request.get(api + "/auth/csrf");
      const { token } = await csrf.json();
      const deletion = await page.request.delete(api + "/workspaces/" + starter.id, {
        headers: { Origin: origin, "X-CSRF-Token": token },
      });
      expect(deletion.status()).toBe(204);
      await page.reload();
      await expect(page.getByText("You have no workspaces yet.")).toBeVisible();
    }
    await createPersonal.click();
    const kind = page.getByLabel("Workspace type");
    await expect(kind).toHaveValue("PERSONAL");
    await expect(kind.locator("option")).toHaveText(["Personal", "Company"]);
    await expect(kind.getByRole("option", { name: "Company" })).toBeEnabled();
    await page.getByLabel("Name", { exact: true }).fill("Personal lab");
    const create = page.getByRole("button", { name: "Create workspace" });
    let submissions = 0;
    const trackCreation = (request) => {
      if (request.method() === "POST" && new URL(request.url()).pathname === "/api/v1/workspaces") {
        submissions += 1;
        expect(request.postDataJSON()).toEqual({
          kind: "PERSONAL",
          name: "Personal lab",
          description: "",
        });
        expect(request.headers()["idempotency-key"]).toMatch(/^[a-f0-9-]{36}$/);
      }
    };
    page.on("request", trackCreation);
    if (demo) {
      await create.evaluate((button) => {
        button.form.requestSubmit();
        button.form.requestSubmit();
      });
    } else {
      await create.click();
    }
    await expect(page.getByRole("heading", { name: "Personal lab" })).toBeVisible();
    expect(submissions).toBe(1);
    page.off("request", trackCreation);
    const sidebar = page.getByLabel("Switch workspace");
    await expect(sidebar.locator("option").filter({ hasText: "Personal lab" })).toHaveCount(1);
    if (demo) {
      await expect(sidebar.locator("option").filter({ hasText: "Personal workspace" })).toHaveCount(1);
      await page.getByRole("link", { name: "Create a Company workspace" }).click();
      await expect(page.getByLabel("Workspace type")).toHaveValue("COMPANY");
      await page.getByLabel("Name", { exact: true }).fill("Demo company");
      await page.getByRole("button", { name: "Create workspace" }).click();
      await expect(page.getByRole("heading", { name: "Demo company" })).toBeVisible();
      await expect(page).toHaveURL(/\/people$/);
      await expect(page.locator("html")).toHaveClass("dark");
      await page.getByRole("button", { name: "Invite employee" }).click();
      await expect(page.getByText("Share an in-app invitation link. Email delivery requires a verified account.")).toBeVisible();
      await expect(page.getByLabel("Delivery", { exact: true })).toHaveCount(0);
    } else {
      await page.getByRole("button", { name: "Sign out", exact: true }).click();
      await expect(page).toHaveURL(/\/login$/);
      await signIn(page, email);
      await expect(page).toHaveURL(/\/dashboard$/);
      await expect(sidebar.locator("option").filter({ hasText: "Personal lab" })).toHaveCount(1);
      await page.getByRole("link", { name: "New workspace", exact: true }).click();
      await kind.selectOption("COMPANY");
      await page.getByLabel("Name", { exact: true }).fill("Returning user company");
      await create.click();
      await expect(page.getByRole("heading", { name: "Returning user company" })).toBeVisible();
      await page.getByRole("navigation", { name: "Workspace", exact: true }).getByRole("link", { name: "People", exact: true }).click();
      await expect(page.getByRole("heading", { name: "Employees" })).toBeVisible();
      await expect(page.getByText("Workspace creator", { exact: true }).last()).toBeVisible();
      await expect(page.getByRole("button", { name: "Invite employee" })).toBeEnabled();
    }
  });
}

test("shares one workflow through an in-app invitation link with a separate employee browser", async ({
  page,
  browser,
}) => {
  test.setTimeout(60000);
  const ownerEmail = "owner-" + randomUUID() + "@example.com";
  const employeeEmail = "employee-" + randomUUID() + "@example.com";
  const employeeContext = await browser.newContext();
  try {
    const employee = await employeeContext.newPage();
    await signup(employee, "Employee", employeeEmail, false);
    await signup(page, "Owner", ownerEmail, false);
    await signIn(employee, employeeEmail);
    await expect(employee).toHaveURL(/\/dashboard$/);
    const notificationBell = employee.getByLabel(/Notifications, \d+ unread/);
    await notificationBell.click();
    await employee.getByRole("button", { name: "Mark all read" }).click();
    await expect(notificationBell).toHaveAccessibleName("Notifications, 0 unread");
    await signIn(page, ownerEmail);
    await expect(page).toHaveURL(/\/dashboard$/);
    await page
      .getByRole("link", { name: "New workspace", exact: true })
      .last()
      .click();
    await page.getByLabel("Name", { exact: true }).fill("Papertrail company");
    await expect(page.getByLabel("Workspace type")).toHaveValue("PERSONAL");
    await page.getByLabel("Workspace type").selectOption("COMPANY");
    await page.getByRole("button", { name: "Create workspace" }).click();
    await expect(
      page.getByRole("heading", { name: "Papertrail company" }),
    ).toBeVisible();
    const company = page.url();

    await page.getByRole("button", { name: "New project" }).click();
    await page
      .getByRole("dialog")
      .getByLabel("Name", { exact: true })
      .fill("Private project");
    await page.getByRole("button", { name: "Create", exact: true }).click();
    await page.getByRole("button", { name: /Private project/ }).click();
    for (const name of ["Internal workflow", "Draft to review"]) {
      await page.getByRole("button", { name: "New workflow" }).click();
      await page
        .getByRole("dialog")
        .getByLabel("Name", { exact: true })
        .fill(name);
      await page.getByRole("button", { name: "Create", exact: true }).click();
      await expect(
        page.getByRole("link", { name: new RegExp(name) }),
      ).toBeVisible();
    }
    const hidden = await page
      .getByRole("link", { name: /Internal workflow/ })
      .getAttribute("href");
    await page.getByRole("navigation", { name: "Workspace", exact: true }).getByRole("link", { name: "People", exact: true }).click();
    const employees = page.getByRole("region", { name: "Employees" });
    const invitations = page.getByRole("region", { name: "Invitations" });
    await expect(employees.getByText("OWNER", { exact: true })).toBeVisible();
    await expect(invitations.getByRole("heading", { name: "Invitations" })).toBeVisible();
    await page.getByRole("button", { name: "Invite employee" }).click();
    await page.getByLabel("Recipient email").fill(employeeEmail);
    await page.getByLabel("Access scope").selectOption("WORKFLOW");
    const workflowChoice = page.getByRole("radio", { name: "Draft to review" });
    const control = await workflowChoice.boundingBox();
    expect(control?.width).toBe(16);
    expect(control?.height).toBe(16);
    await workflowChoice.check();
    await page.getByRole("button", { name: "Send invitation" }).click();
    const share = page.getByLabel("Share this invitation link with the recipient");
    await expect(share).toBeVisible();
    await expect(notificationBell).toHaveAccessibleName("Notifications, 1 unread", { timeout: 20000 });
    const inboxInvitation = employee.getByRole("link", { name: "Workspace invitation update" });
    if (!(await inboxInvitation.isVisible())) await notificationBell.click();
    await inboxInvitation.click();
    await expect(employee.getByText("Invited by Owner")).toBeVisible();
    await employee.getByRole("button", { name: "Accept invitation" }).click();
    await expect(employee).toHaveURL(company);
    await expect(employee.getByLabel("Switch workspace").getByRole("option", { name: "Papertrail company" })).toHaveCount(1);
    await expect(
      employee.getByRole("link", { name: /Draft to review/ }),
    ).toBeVisible();
    await expect(
      employee.getByText("Private project", { exact: true }),
    ).toHaveCount(0);
    await expect(
      employee.getByText("Internal workflow", { exact: true }),
    ).toHaveCount(0);
    await expect(
      employee.getByRole("link", { name: "People", exact: true }),
    ).toHaveCount(0);
    await employee.goto(hidden);
    await expect(employee.getByRole("alert")).toContainText(
      "resource is unavailable",
    );

    await page.bringToFront();
    await expect(page.getByText("ACCEPTED", { exact: true })).toBeVisible({
      timeout: 12000,
    });
    await page.getByRole("button", { name: "Manage Employee" }).click();
    await page
      .getByRole("button", { name: "Remove access to Draft to review" })
      .click();
    await expect(
      page.getByRole("button", { name: "Remove access to Draft to review" }),
    ).toHaveCount(0);
    await employee.goto(company);
    await expect(employee.getByRole("alert")).toContainText(
      "resource is unavailable",
    );
    await expect(
      employee
        .getByLabel("Switch workspace")
        .getByRole("option", { name: "Papertrail company" }),
    ).toHaveCount(0);
  } finally {
    await employeeContext.close();
  }
});
