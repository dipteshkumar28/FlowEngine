const { expect, test } = require("@playwright/test");
const { randomUUID } = require("node:crypto");

const { trustBrowserFixture } = require("./auth-fixtures");
const password = "local workflow editor test password";

async function account(page) {
  const email = "editor-" + randomUUID() + "@example.com";
  await page.goto("/signup");
  await page.getByLabel("Name", { exact: true }).fill("Workflow author");
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Create an account" }).click();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByText(/^Account created\./)).toBeVisible();
  trustBrowserFixture(email);
  await page.getByLabel("Email", { exact: true }).fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

test("edits, tests, versions, and executes a workflow", async ({
  page,
  request,
}) => {
  test.setTimeout(90000);
  await account(page);
  await page.getByRole("region", { name: "Workspaces", exact: true })
    .getByRole("link", { name: /Personal workspace/ }).click();
  await page.getByRole("button", { name: "New workflow" }).click();
  await page
    .getByRole("dialog")
    .getByLabel("Name", { exact: true })
    .fill("Calculate total");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await page.getByLabel("Search workflows").fill("Calculate");
  await page.getByRole("link", { name: /Calculate total/ }).click();

  await expect(
    page.getByRole("heading", { name: "Calculate total" }),
  ).toBeVisible();
  await page.getByLabel("Search nodes").fill("Manual");
  await page.getByRole("button", { name: "Manual", exact: true }).click();
  await page.getByRole("button", { name: "Add node from Manual main" }).click();
  await page.getByLabel("Search nodes").fill("Math");
  await page.getByRole("button", { name: "Math", exact: true }).click();
  await expect(page.locator(".react-flow__edge")).toHaveCount(1);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect(page.locator(".react-flow__edge")).toHaveCount(0);
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await expect(page.locator(".react-flow__edge")).toHaveCount(1);
  await page
    .getByRole("textbox", { name: "expression", exact: true })
    .fill('input["value"] * 2');
  await expect(page.getByText(/^Version [2-9][0-9]*$/)).toBeVisible();
  await page.getByRole("button", { name: "Executions", exact: true }).click();
  await page
    .getByRole("textbox", { name: "Test or trigger input" })
    .fill('{"value":6}');
  await page.getByRole("button", { name: "Test node" }).click();
  const output = page.getByRole("region", { name: "Output", exact: true });
  await expect(output.locator("pre")).toHaveText("12");
  await output.getByRole("button", { name: "Table" }).click();
  await expect(output.getByRole("cell", { name: "12" })).toBeVisible();
  await page.getByRole("button", { name: "Run workflow" }).click();
  await expect(page.getByText("SUCCEEDED · 2/2 nodes")).toBeVisible();
  await expect(output.getByRole("cell", { name: "12" })).toBeVisible();

  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export" }).click();
  expect((await download).suggestedFilename()).toBe("Calculate-total.json");
  await page.getByRole("button", { name: "Versions" }).click();
  await expect(
    page
      .getByRole("dialog")
      .getByRole("button", { name: "Version 1", exact: true }),
  ).toBeVisible();
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Close", exact: true })
    .click();
  await page.reload();
  await expect(page.locator(".react-flow__node")).toHaveCount(2);
  await expect(page.locator(".react-flow__node").first()).toBeVisible();
  await expect(page.locator(".react-flow__edge")).toHaveCount(1);

  await page.getByRole("button", { name: "Fit View", exact: true }).click();
  await expect(page.getByRole("img", { name: "Mini Map" })).toBeVisible();
  await page.getByRole("button", { name: "Details", exact: true }).click();
  await page
    .getByRole("button", { name: "Duplicate workflow", exact: true })
    .click();
  await expect(
    page.getByRole("heading", { name: "Calculate total copy" }),
  ).toBeVisible();
  await expect(page.locator(".react-flow__node")).toHaveCount(2);

  await page.getByRole("button", { name: "Templates", exact: true }).click();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Normalize records" }).click();
  await expect(page.locator(".react-flow__node")).toHaveCount(3);

  page.once("dialog", (dialog) => dialog.accept());
  await page
    .locator('input[type="file"][accept=".json,application/json"]')
    .setInputFiles({
      name: "import.json",
      mimeType: "application/json",
      buffer: Buffer.from(
        JSON.stringify({
          format: "flowengine-1",
          graph: {
            nodes: [
              { id: "set", type: "set-fields", position: { x: 100, y: 100 } },
            ],
            edges: [],
            variables: {},
          },
        }),
      ),
    });
  await expect(page.locator(".react-flow__node")).toHaveCount(1);
  await page
    .locator(".editor-node-label")
    .getByText("Set Fields", { exact: true })
    .click();
  await page.getByRole("textbox", { name: "fields" }).fill("{");
  await page.getByRole("link", { name: "Back to workspace" }).click();
  await expect(
    page.getByRole("dialog", { name: "Unsaved workflow changes" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Leave workflow" }).click();
  await expect(
    page.getByRole("heading", { name: "Personal workspace" }),
  ).toBeVisible();
});

test("runs a signed automation through the distributed stack", async ({
  page,
  request,
}) => {
  test.setTimeout(60000);
  await account(page);
  await page.getByRole("region", { name: "Workspaces", exact: true })
    .getByRole("link", { name: /Personal workspace/ }).click();
  await page.getByRole("button", { name: "New workflow" }).click();
  await page
    .getByRole("dialog")
    .getByLabel("Name", { exact: true })
    .fill("Webhook responder");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await page.getByRole("link", { name: /Webhook responder/ }).click();
  await page.getByLabel("Search nodes").fill("Webhook");
  await page.getByRole("button", { name: "Webhook", exact: true }).click();
  await page
    .getByRole("button", { name: "Add node from Webhook main" })
    .click();
  await page.getByLabel("Search nodes").fill("Webhook Response");
  await page
    .getByRole("button", { name: "Webhook Response", exact: true })
    .click();
  await expect(page.getByText(/^Version [2-9][0-9]*$/)).toBeVisible();
  await page.getByRole("button", { name: "Automation", exact: true }).click();
  await page.getByRole("button", { name: "New schedule", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByLabel("Name", { exact: true })
    .fill("Hourly review");
  await page.getByLabel("Interval in seconds").fill("3600");
  await page.getByRole("button", { name: "Preview next runs" }).click();
  await expect(page.getByRole("dialog").getByRole("listitem")).toHaveCount(5);
  await page.getByRole("checkbox", { name: "Enabled", exact: true }).uncheck();
  await page.getByRole("button", { name: "Save schedule" }).click();
  await expect(
    page.getByRole("button", { name: "Hourly review", exact: true }),
  ).toBeVisible();

  await page.getByRole("button", { name: "Webhooks", exact: true }).click();
  await page.getByRole("button", { name: "New webhook", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByLabel("Name", { exact: true })
    .fill("Signed endpoint");
  await expect(page.getByLabel("Arm a test delivery")).toBeChecked();
  await page.getByLabel("Wait for response in seconds").fill("5");
  await page.getByRole("button", { name: "Save webhook" }).click();
  const url = await page
    .getByRole("textbox", { name: "Test URL", exact: true })
    .inputValue();
  const secret = await page
    .getByRole("textbox", { name: "Test secret", exact: true })
    .inputValue();
  const stamp = String(Math.floor(Date.now() / 1000));
  const key = randomUUID();
  const sample = { run: "distributed" };
  const raw = JSON.stringify(sample);
  const signature = require("node:crypto")
    .createHmac("sha256", secret)
    .update(stamp + "." + key + "." + raw)
    .digest("hex");
  const response = await request.post(url, {
    headers: {
      "Content-Type": "application/json",
      "Idempotency-Key": key,
      "X-FlowEngine-Timestamp": stamp,
      "X-FlowEngine-Signature": "sha256=" + signature,
    },
    data: raw,
  });
  expect(response.status()).toBe(200);
  expect(await response.json()).toEqual(sample);
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "Close", exact: true })
    .click();
  await page.getByRole("button", { name: "Executions", exact: true }).click();
  const execution = page.getByRole("combobox", {
    name: "Execution",
    exact: true,
  });
  await expect(execution.locator("option").nth(1)).toHaveText(/SUCCEEDED/);
  await execution.selectOption({ index: 1 });
  await expect(page.getByText("SUCCEEDED · 2/2 nodes")).toBeVisible();
});

test("creates a mock credential and activates an approved immutable version", async ({
  page,
  request,
}) => {
  test.setTimeout(75000);
  await account(page);
  await page.getByRole("region", { name: "Workspaces", exact: true })
    .getByRole("link", { name: /Personal workspace/ }).click();
  await page.getByRole("button", { name: "New workflow" }).click();
  await page
    .getByRole("dialog")
    .getByLabel("Name", { exact: true })
    .fill("Publish a workflow");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await page.getByRole("link", { name: /Publish a workflow/ }).click();
  await page.getByRole("button", { name: "Credentials", exact: true }).click();
  let dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "New credential" }).click();
  await dialog.getByLabel("Name", { exact: true }).fill("Mock bearer");
  await dialog.getByLabel("Destination origin").fill("https://example.com");
  await dialog.getByLabel("token", { exact: true }).fill(randomUUID());
  await dialog.getByRole("button", { name: "Save credential" }).click();
  await expect(
    dialog.getByRole("heading", { name: "Mock bearer" }),
  ).toBeVisible();
  await dialog.getByRole("button", { name: "Test connection" }).click();
  await expect(
    dialog.getByText("Test credential validated locally"),
  ).toBeVisible();
  await dialog.getByRole("button", { name: "Close", exact: true }).click();

  await page.getByLabel("Search nodes").fill("Manual");
  await page.getByRole("button", { name: "Manual", exact: true }).click();
  await expect(page.getByText("Version 2", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Run workflow" }).click();
  await expect(page.getByText("SUCCEEDED · 1/1 nodes")).toBeVisible();
  await page.getByRole("button", { name: "Publication", exact: true }).click();
  dialog = page.getByRole("dialog");
  await dialog.getByRole("button", { name: "Submit saved version 2" }).click();
  await dialog.getByRole("button", { name: "Approve", exact: true }).click();
  await dialog.getByRole("button", { name: "Publish", exact: true }).click();
  await dialog.getByRole("button", { name: "Activate production" }).click();
  await expect(
    dialog.getByText("Version 2 · Active", { exact: true }),
  ).toBeVisible();
  await dialog.getByRole("button", { name: "Close", exact: true }).click();

  await page
    .getByRole("combobox", { name: "Execution environment", exact: true })
    .selectOption("PRODUCTION");
  await page.getByRole("button", { name: "Run workflow" }).click();
  const executions = page.getByRole("combobox", {
    name: "Execution",
    exact: true,
  });
  await expect(executions.locator("option").nth(1)).toHaveText(
    /PRODUCTION.*SUCCEEDED/,
  );
});

test("streams a parallel run and shows durable history, analytics, and notifications", async ({
  browser,
  page,
  request,
}) => {
  test.setTimeout(75000);
  await page.addInitScript(() => {
    const Original = window.WebSocket;
    window.testSockets = [];
    window.WebSocket = class extends Original {
      constructor(...args) {
        super(...args);
        window.testSockets.push(this);
      }
    };
  });
  const updates = [];
  page.on("websocket", (socket) => {
    if (!socket.url().includes("/executions/")) return;
    socket.on("framereceived", ({ payload }) => {
      try {
        updates.push(JSON.parse(payload));
      } catch {}
    });
  });
  await account(page);
  await page
    .getByRole("region", { name: "Workspaces", exact: true })
    .getByRole("link", { name: /Personal workspace/ })
    .click();
  const workspace = new URL(page.url()).pathname;
  await page.getByRole("button", { name: "New workflow" }).click();
  await page
    .getByRole("dialog")
    .getByLabel("Name", { exact: true })
    .fill("Live parallel workflow");
  await page.getByRole("button", { name: "Create", exact: true }).click();
  await Promise.all([
    page.waitForEvent("request", {
      predicate: (req) => req.isNavigationRequest() && req.url().includes("/workflow/"),
    }),
    page.getByRole("link", { name: /Live parallel workflow/ }).click(),
  ]);
  await expect(page.getByRole("heading", { name: "Live parallel workflow" })).toBeVisible();
  const workflowId = new URL(page.url()).pathname.split("/").at(-1);
  const api =
    process.env.FLOWENGINE_TEST_API_URL || "http://localhost:8100/api/v1";
  const saved = await page.evaluate(
    async ({ api, workspace, workflowId }) => {
      const configuration = await fetch(api + "/auth/csrf", {
        credentials: "include",
      });
      const { token } = await configuration.json();
      const nodes = ["manual", "delay", "delay", "approval", "noop"].map(
        (type, index) => ({
          id: "node-" + index,
          type,
          position: { x: index * 230, y: index === 2 ? 130 : 0 },
          parameters: type === "delay" ? { seconds: index + 4 } : {},
        }),
      );
      const edges = [
        [0, 1],
        [0, 2],
        [1, 3],
        [2, 3],
        [3, 4],
      ].map(([source, target], index) => ({
        id: "edge-" + index,
        source: "node-" + source,
        target: "node-" + target,
        sourceHandle: "main",
      }));
      const response = await fetch(
        api + workspace + "/workflows/" + workflowId + "/versions",
        {
          method: "POST",
          credentials: "include",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": token,
          },
          body: JSON.stringify({ base_version: 1, graph: { nodes, edges } }),
        },
      );
      return response.status;
    },
    { api, workspace, workflowId },
  );
  expect(saved).toBe(200);
  await page.reload();
  await expect(page.getByText("Version 2", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Run workflow" }).click();
  await expect(page.getByText("Live updates", { exact: true })).toBeVisible();
  await expect
    .poll(() =>
      updates.some(
        ({ data }) =>
          data?.tasks?.filter((task) => task.status === "WAITING").length === 2,
      ),
    )
    .toBe(true);
  await expect(page.locator(".execution-edge-traversed").first()).toBeVisible();
  await page.evaluate(() =>
    window.testSockets
      .find(
        (item) => item.url.includes("/executions/") && item.readyState === 1,
      )
      ?.close(),
  );
  const approve = page.getByRole("button", { name: "Approve", exact: true });
  await expect(approve).toBeVisible({ timeout: 16000 });
  const pending = await page.evaluate(
    async (url) => {
      const response = await fetch(url, { credentials: "include" });
      return (await response.json()).pending_approvals;
    },
    api + workspace + "/analytics",
  );
  expect(pending).toBe(1);
  await approve.click();
  await expect(
    page.getByText("SUCCEEDED · 5/5 nodes", { exact: true }),
  ).toBeVisible({ timeout: 16000 });
  await expect
    .poll(() => updates.some(({ data }) => data?.status === "SUCCEEDED"))
    .toBe(true);
  const socketUrl = await page.evaluate(
    () =>
      window.testSockets.find((item) => item.url.includes("/executions/")).url,
  );
  const guest = await browser.newPage();
  try {
    await guest.goto("/");
    const connected = await guest.evaluate(
      (url) =>
        new Promise((resolve) => {
          const socket = new WebSocket(url);
          socket.onopen = () => {
            socket.close();
            resolve(true);
          };
          socket.onclose = () => resolve(false);
        }),
      socketUrl,
    );
    expect(connected).toBe(false);
  } finally {
    await guest.close();
  }
  await page.getByLabel(/Notifications, .* unread/).click();
  await expect(
    page.getByRole("link", { name: "Workflow execution completed" }).first(),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Workflow approval update" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Mark all read" }).click();
  await expect(page.getByLabel("Notifications, 0 unread")).toBeVisible();

  await page.getByRole("link", { name: "Dashboard", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Notifications" }),
  ).toBeHidden();
  await expect(
    page.getByRole("heading", { name: "Workflow analytics" }),
  ).toBeVisible();
  await expect(
    page.getByRole("figure", { name: "Daily execution outcomes" }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Execution history" }).click();
  await page.getByRole("textbox", { name: "Search" }).fill("Live parallel");
  await page
    .getByRole("combobox", { name: "Status" })
    .selectOption("SUCCEEDED");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(
    page.getByRole("link", { name: "Live parallel workflow" }),
  ).toBeVisible();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export JSON" }).click();
  expect((await download).suggestedFilename()).toBe(
    "flowengine-executions.json",
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(
    page.getByRole("heading", { name: "Execution history" }),
  ).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
});
