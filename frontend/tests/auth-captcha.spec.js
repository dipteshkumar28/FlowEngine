const { expect, test } = require("@playwright/test");

const googleScript = "https://www.google.com/recaptcha/api.js?*";

async function mockAuthConfig(page, baseURL) {
  await page.route("**/auth/csrf", (route) =>
    route.fulfill({
      headers: {
        "Access-Control-Allow-Origin": new URL(baseURL).origin,
        "Access-Control-Allow-Credentials": "true",
      },
      json: {
        recaptcha_site_key: "test-only",
        recaptcha_status: "ready",
        google_enabled: true,
      },
    }),
  );
}

test("mocked CAPTCHA uses the form width and invalidates tokens when recreated", async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 320, height: 852 });
  await page.emulateMedia({ colorScheme: "light" });
  await mockAuthConfig(page, baseURL);
  await page.route(googleScript, (route) => {
    const callback = new URL(route.request().url()).searchParams.get("onload");
    return route.fulfill({
      contentType: "text/javascript",
      body: `
        const widgets = new Map();
        window.grecaptcha = {
          render(container, options) {
            const index = widgets.size;
            const widget = document.createElement("iframe");
            widget.title = "reCAPTCHA";
            widget.width = options.size === "compact" ? 164 : 304;
            widget.height = options.size === "compact" ? 144 : 78;
            widget.dataset.theme = options.theme;
            widget.srcdoc = '<button>Complete mock CAPTCHA</button><button>Expire mock CAPTCHA</button>';
            widget.addEventListener("load", () => {
              const [complete, expire] = widget.contentDocument.querySelectorAll("button");
              complete.onclick = () => options.callback("mock-proof");
              expire.onclick = () => options["expired-callback"]();
            });
            container.appendChild(widget);
            widgets.set(index, widget);
            return index;
          },
          reset() {}
        };
        document.currentScript.addEventListener("load", () => window[${JSON.stringify(callback)}]());
      `,
    });
  });
  await page.goto("/login");
  const iframe = page.locator('iframe[title="reCAPTCHA"]');
  const widget = page.frameLocator('iframe[title="reCAPTCHA"]');
  const submit = page.getByRole("button", { name: "Sign in", exact: true });
  await expect(page.getByRole("button", { name: "Continue with Google" })).toBeEnabled();
  await expect(iframe).toHaveAttribute("width", "164");
  await page.getByRole("textbox", { name: "Email" }).fill("test@example.com");
  await widget.getByRole("button", { name: "Complete mock CAPTCHA" }).click();
  await expect(submit).toBeDisabled();
  await expect(
    page.getByRole("button", { name: "Continue with Google" }),
  ).toBeEnabled();
  await page.getByLabel("Password", { exact: true }).fill("test-password");
  await expect(submit).toBeEnabled();
  await page.setViewportSize({ width: 360, height: 852 });
  await expect(iframe).toHaveAttribute("width", "304");
  await expect(submit).toBeDisabled();
  await widget.getByRole("button", { name: "Complete mock CAPTCHA" }).click();
  await page.setViewportSize({ width: 852, height: 393 });
  await expect(submit).toBeEnabled();
  // Narrow the form without changing the viewport.
  const card = page.locator(".auth-card");
  await card.evaluate((element) => {
    element.style.width = "300px";
  });
  await expect(iframe).toHaveAttribute("width", "164");
  await expect(submit).toBeDisabled();
  await card.evaluate((element) => {
    element.style.removeProperty("width");
  });
  await expect(iframe).toHaveAttribute("width", "304");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(iframe).toHaveAttribute("data-theme", "dark");
  await expect(submit).toBeDisabled();
  await widget.getByRole("button", { name: "Complete mock CAPTCHA" }).click();
  await expect(submit).toBeEnabled();
  await widget.getByRole("button", { name: "Expire mock CAPTCHA" }).click();
  await expect(submit).toBeDisabled();
  await expect(page.getByRole("alert")).toContainText("challenge expired");
});

test("blocked Google script gives an actionable error and keeps sign-in disabled", async ({
  page,
  baseURL,
}) => {
  await mockAuthConfig(page, baseURL);
  await page.route(googleScript, (route) => route.abort());
  await page.goto("/login");
  await expect(page.getByRole("alert")).toContainText(
    "reCAPTCHA couldn’t load",
  );
  await expect(
    page.getByRole("button", { name: "Reload and try again" }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Sign in", exact: true }),
  ).toBeDisabled();
  await expect(page.getByRole("button", { name: "Continue with Google" })).toBeEnabled();
});
