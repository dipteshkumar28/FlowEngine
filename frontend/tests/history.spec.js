const { expect, test } = require("@playwright/test");

test("execution history fits a narrow screen and only shows pagination when needed", async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url());
    let json = [];
    if (url.pathname.endsWith("/auth/csrf")) json = { has_session: true };
    if (url.pathname.endsWith("/auth/me"))
      json = { id: "owner", name: "Owner", theme: "dark" };
    if (url.pathname.endsWith("/notifications"))
      json = { items: [], unread: 0 };
    if (url.pathname.endsWith("/execution-history")) {
      const search = url.searchParams.get("search");
      json = {
        total: search === "many" ? 26 : 2,
        size: 25,
        items: [
          {
            id: "first-run",
            workflow_id: "workflow",
            workflow_name:
              url.searchParams.get("page") === "2"
                ? "Second page workflow"
                : "Long workflow name that should wrap on a narrow screen",
            status: "SUCCEEDED",
            mode: "TEST",
            created_at: "2026-12-01T12:00:00Z",
          },
        ],
      };
    }
    await route.fulfill({
      json,
      headers: {
        "Access-Control-Allow-Origin": new URL(baseURL).origin,
        "Access-Control-Allow-Credentials": "true",
      },
    });
  });

  await page.goto("/workspaces/example/executions");
  await expect(page.getByText("2 executions", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("navigation", { name: "Execution pages" }),
  ).toHaveCount(0);
  const table = page.getByRole("table", { name: "Execution results" });
  await expect(table.getByText("SUCCEEDED", { exact: true })).toBeVisible();
  await expect(table.getByText("TEST", { exact: true })).toBeVisible();
  expect(
    await table.evaluate((node) => node.scrollWidth <= node.clientWidth),
  ).toBe(true);

  await page.getByRole("textbox", { name: "Search" }).fill("many");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await page.getByRole("button", { name: "Next", exact: true }).click();
  await expect(
    table.getByRole("link", { name: "Second page workflow" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Previous", exact: true }).click();
  await expect(page.getByText(/Page 1 of 2/)).toBeVisible();
});
