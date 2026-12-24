const { expect, test } = require("@playwright/test");
const { execFileSync } = require("node:child_process");
const { readFileSync } = require("node:fs");
const path = require("node:path");

test("recovers a leased task after a disposable worker is killed", async ({
  request,
}) => {
  test.skip(
    process.env.FLOWENGINE_DISPOSABLE_CRASH !== "1",
    "Requires the isolated benchmark Compose project.",
  );
  test.setTimeout(55000);
  const infrastructure = path.resolve(
    __dirname,
    "../../backend/infrastructure",
  );
  const data = JSON.parse(
    readFileSync(
      path.join(infrastructure, "local/benchmark-session.json"),
      "utf8",
    ),
  );
  const compose = [
    "compose",
    "-f",
    path.join(infrastructure, "benchmark/compose.yml"),
    "--profile",
    "crash",
  ];
  const host = "http://localhost:18100";
  const headers = {
    Origin: host,
    "X-CSRF-Token": data.csrf,
    Cookie: Object.entries(data.cookies)
      .map(([name, value]) => name + "=" + value)
      .join("; "),
  };
  const endpoint = host + "/api/v1" + data.url + "/executions";
  const launch = await request.post(endpoint, {
    headers,
    data: { version: data.version, input: { crash: true } },
  });
  expect(launch.status()).toBe(202);
  const run = endpoint + "/" + (await launch.json()).id;

  async function status() {
    const response = await request.get(run, { headers });
    expect(response.ok()).toBeTruthy();
    return response.json();
  }

  await expect
    .poll(
      async () =>
        (await status()).tasks.some(
          (task) =>
            task.node_id.startsWith("branch-") && task.status === "RUNNING",
        ),
      { timeout: 12000 },
    )
    .toBe(true);
  execFileSync(
    "docker",
    [...compose, "kill", "-s", "SIGKILL", "crash-worker"],
    { windowsHide: true },
  );
  execFileSync(
    "docker",
    [...compose, "up", "-d", "--scale", "worker=1", "worker"],
    { windowsHide: true },
  );
  await expect
    .poll(async () => (await status()).status, { timeout: 36000 })
    .toBe("SUCCEEDED");
  const recovered = await status();
  expect(recovered.tasks.some((task) => task.attempts > 1)).toBe(true);
  expect(
    recovered.tasks.filter((task) => task.status === "SUCCEEDED"),
  ).toHaveLength(7);
});
