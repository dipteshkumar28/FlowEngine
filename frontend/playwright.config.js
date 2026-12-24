const path = require("node:path");
const { defineConfig, devices } = require("@playwright/test");
const api = new URL(
  process.env.FLOWENGINE_TEST_API_URL || "http://localhost:8100/api/v1",
);
const frontend = new URL(
  process.env.FLOWENGINE_TEST_FRONTEND_URL || "http://localhost:3100",
);

const python =
  process.platform === "win32"
    ? ".\\.venv\\Scripts\\python.exe"
    : ".venv/bin/python";
module.exports = defineConfig({
  testDir: "./tests",
  use: { ...devices["Desktop Chrome"], baseURL: frontend.origin },
  reporter: "list",
  workers: 1,
  webServer: [
    {
      command: python + " scripts/test_server.py",
      cwd: path.resolve(__dirname, "../backend"),
      url: api.origin + "/health/ready",
      env: {
        APP_ENV: "test",
        FLOWENGINE_TEST_API_PORT: api.port,
        FRONTEND_ORIGIN: frontend.origin,
        GOOGLE_CLIENT_ID: "",
        GOOGLE_CLIENT_SECRET: "",
        GMAIL_CLIENT_ID: "",
        GMAIL_CLIENT_SECRET: "",
        GMAIL_REFRESH_TOKEN: "",
        GMAIL_SENDER_EMAIL: "",
        RECAPTCHA_SITE_KEY: "",
        RECAPTCHA_SECRET_KEY: "",
      },
      reuseExistingServer: !process.env.CI,
    },
    {
      command: "npm start",
      cwd: __dirname,
      env: {
        BROWSER: "none",
        PORT: frontend.port,
        REACT_APP_API_URL: api.href,
      },
      url: frontend.origin + "/",
      reuseExistingServer: !process.env.CI,
      timeout: 120000,
    },
  ],
});
