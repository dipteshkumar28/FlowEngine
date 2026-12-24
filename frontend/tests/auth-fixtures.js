const { execFileSync } = require("node:child_process");
const path = require("node:path");

function trustBrowserFixture(email) {
  const backend = path.resolve(__dirname, "../../backend");
  const python =
    process.platform === "win32"
      ? path.join(backend, ".venv", "Scripts", "python.exe")
      : path.join(backend, ".venv", "bin", "python");
  execFileSync(
    python,
    [
      "-c",
      "import runpy; runpy.run_path('tests/browser_accounts.py', run_name='__main__')",
    ],
    {
      cwd: backend,
      input: email,
      env: { ...process.env, APP_ENV: "test" },
      timeout: 15000,
    },
  );
}

module.exports = { trustBrowserFixture };
