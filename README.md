# FlowEngine – Distributed Workflow Automation Platform

FlowEngine is a workflow automation platform built in phases. FlowEngine provides authentication, personal and company workspaces, scoped collaboration, a visual editor, and PostgreSQL-backed workflow execution. Independent workers, scheduler, outbox dispatcher, and recovery processes run the distributed execution engine.

## Run locally

Start only the isolated development dependencies from the repository root.

```powershell
docker compose up -d --wait postgres redis
Copy-Item backend/.env.example backend/.env
Copy-Item frontend/.env.example frontend/.env
```

For first-time setup, generate a random JWT signing value and set `JWT_SECRET` in `backend/.env`. Preserve the value on subsequent starts and keep both local environment files out of version control.

```powershell
Set-Location backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe scripts/test_server.py
```

From a second terminal at the repository root, start the Create React App development server.

```powershell
Set-Location frontend
npm ci
npm start
```

Open the [workspace](http://localhost:3100/), [API docs](http://localhost:8100/docs). The [readiness endpoint](http://localhost:8100/health/ready) checks PostgreSQL and Redis and reports application email availability separately. PostgreSQL listens on 25432 and Redis on 26379. Use `localhost` consistently in the browser so cookies are sent to the API. To run the API and frontend in Docker too, use `docker compose --profile app up -d --build` after creating both environment files.

If the Docker builder cannot reach PyPI, the backend Dockerfile accepts a local `python_wheels` build context with Python 3.11 Linux wheels for `backend/requirements.txt`. Build it with `docker buildx build --load --build-context "python_wheels=PATH" -t flowengine-dev-backend ./backend`, then start the app profile with `--no-build`. [Docker build contexts](https://docs.docker.com/reference/cli/docker/buildx/build/#build-context)

## Native Windows sign-in

With native PostgreSQL and Memurai running, use your existing `backend/.env`. Set the Redis host to `127.0.0.1` when Memurai listens on IPv4. Apply the current schema before starting the API from the repository root.

```powershell
Set-Location backend
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8100
```

Run migrations after pulling changes that include a new Alembic revision. The readiness probe checks that the user columns required by the API exist. System email is disabled pending a provider. In-app invitations use scoped links, and linked Google accounts can recover through Google.

## Local sign-in

Create a local demo account with an address in `DISPOSABLE_DEMO_EMAILS`, complete reCAPTCHA, and sign in with the password you chose. Registration opens a personal workspace for local sandbox workflows. External credentials and production execution still require an authoritative Google sign-in and the appropriate workspace permissions.

## Account verification and recovery

Email-and-password signup creates a personal account with an unverified address. New accounts created through **Continue with Google** receive an expiring email link after Google confirms address ownership. Open the link to finish verification, then sign in with Google. **Forgot Password** sends a single-use reset link to an already verified real address, including Google-linked accounts. A successful reset revokes prior sessions and refresh tokens. Public recovery responses keep account existence private.

Set `DISPOSABLE_DEMO_EMAILS` to exact comma-separated addresses on a loopback development installation. Demo signup records simulated delivery and creates an in-app notice. On localhost, password accounts without a verified Google identity can save a single-use recovery key in Settings by confirming their current password. Forgot Password shows the new password fields and accepts that key in the same form. Keys last 30 days. Verified Google accounts receive an email link after the lookup. Remote requests keep the standard email recovery response.

## Dedicated Gmail sender

In Google Cloud, enable the Gmail API and create a separate **Desktop app** OAuth client. Set `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_SENDER_EMAIL`, and `GMAIL_SENDER_NAME` in `backend/.env`. Use the dedicated inbox as the consent account. Keep `GOOGLE_*` for sign-in and `FLOWENGINE_GMAIL_*` for user-authorized workflow delivery. The sender uses Gmail’s send-only scope. External apps in Testing can receive refresh tokens that expire after seven days. See [Google’s desktop OAuth setup](https://developers.google.com/identity/protocols/oauth2/native-app) and [refresh-token expiry rules](https://developers.google.com/identity/protocols/oauth2#expiration).

From `backend` in PowerShell, run the commands below. Authorization verifies the selected Google account and writes `GMAIL_REFRESH_TOKEN` directly to `backend/.env`. The test sends one message to the dedicated sender’s own inbox. Use the existing vault key ring to encrypt queued messages. Keep the `.env` and vault keys private.

```powershell
.\.venv\Scripts\python.exe -m scripts.authorize_transactional_gmail
.\.venv\Scripts\python.exe -m scripts.authorize_transactional_gmail --send-test
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.email.notifications
```

Docker Compose already runs the notification worker as `notifier`. For a native installation run the worker alongside FastAPI. PostgreSQL tracks queued, sent, simulated, failed, and uncertain deliveries. An uncertain send is left for review to avoid a duplicate. See [Gmail API message sending](https://developers.google.com/workspace/gmail/api/guides/sending).

## Google authentication

Google sign-in is optional. To enable it, set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `backend/.env` and register the exact `GOOGLE_REDIRECT_URI` with your Google web client. **Continue with Google** starts OAuth without FlowEngine’s checkbox. Password authentication uses a separate **reCAPTCHA v2 checkbox** key pair. Set `RECAPTCHA_SITE_KEY`, `RECAPTCHA_SECRET_KEY`, and `RECAPTCHA_HOSTNAME=localhost` for local use, then restart the backend. The API sends only the public site key to the browser. Google decides when to display an image challenge. Missing or public test keys block CAPTCHA-protected forms in development and production. Automated tests use explicit test configuration or mock Google verification responses.

Swagger at `http://localhost:8100/docs` uses the API origin. Signup is protected by the trusted frontend origin `http://localhost:3100`, a browser cookie, and an `X-CSRF-Token` issued by `GET /api/v1/auth/csrf`. Use the frontend to sign up, or use the existing API test client to exercise that sequence.

The backend finds `backend/.env` independently of the terminal's working directory. In development, a complete CAPTCHA pair in that file takes precedence over inherited CAPTCHA variables. The development Google callback comes from the same file and defaults to `http://localhost:8100/api/v1/auth/google/callback`. Production can configure its HTTPS callback through the environment. Restart the backend after changing these settings.

Existing password accounts link Google from Settings after signing in. Google-only accounts can confirm their identity from Settings before sensitive changes. System email invitations and email-change confirmation are unavailable until a provider is configured.

## Workspaces and invitations

Every account starts with a personal workspace. Create a company workspace from Dashboard, add projects and empty workflows, then invite employees from People. Workspace-wide invitations grant access across the company. Project invitations grant access to selected project folders and their workflows. Individual workflow invitations grant access only to the named workflow. System email uses the dedicated sender when configured. Designated local demo recipients receive in-app invitations. Acceptance requires the matching verified account or designated local demo identity.

The Owner assigns Admin roles and transfers ownership to a workspace-wide member. Admins manage projects, scoped permissions, and Editor or Viewer memberships. Restricted employees can hold up to ten active project grants per workspace. Workspace and project deletion revoke access while keeping historical records. Transfer or delete any company workspaces you own before deleting your account.

## Build and run a workflow

Open a workspace, create a workflow, and add a Manual trigger and a node from the library. Use a connection handle or the plus button on an output to connect them. Set node inputs from the Parameters panel. The editor saves changes as new versions. The Versions menu can load an earlier version as a draft.

Open Executions to set the trigger or sample input. Select a node and choose **Test node** for an individual preview, or choose **Run workflow** to run a saved version. Execution history shows inputs, outputs, logs, and errors per node. Pause stops new claims and lets active tasks finish. Cancellation invalidates active task leases and stops downstream scheduling. Inspect task attempts, recovery events, and durable waits from the execution detail.

Expressions use `input`, `item`, `index`, `inputs`, and `vars`. Use `{{ input["amount"] * vars["taxRate"] }}` inside a parameter or enter an expression directly in a field such as the Math node's Expression. The Loop node applies a bounded expression repeatedly. Use Parallel to fan out and Merge to join completed branches.

The HTTP, REST, and GraphQL nodes accept public HTTP and HTTPS destinations with default ports. DNS is checked before connecting and requests use the checked IP with the original host for TLS verification. The nodes reject redirects and cap response sizes. For local collaboration, Form and Event executions use the same authenticated workflow API. [OWASP SSRF prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)

## Distributed execution and automation

Compose runs two worker replicas by default. Scale them with `docker compose --profile app up -d --scale worker=4`. The independent backend entry points are `app.workers`, `app.scheduler`, `app.outbox`, and `app.recovery`. Configure per-worker, workspace, and global task capacity in `backend/.env`. Workers heartbeat every five seconds by default and expire after 15 seconds. PostgreSQL holds task leases, recovery history, retry schedules, and checkpoints. Redis delivers runnable tasks through a consumer group. Workers acknowledge messages after the associated PostgreSQL transaction commits.

Duplicate deliveries are fenced in PostgreSQL. Retrying an ambiguous external mutation can repeat a side effect. FlowEngine sends uncertain writes to dead-letter history for review and requires explicit confirmation for manual redrive. Use provider idempotency keys for integrations that support them.

Open **Automation** in the workflow editor to manage schedules and webhooks. Schedules support one-time, daily, weekly, monthly, interval, and cron rules, with time zone and next-run preview. A webhook has independent test and production secrets. Arm the test URL for one delivery, or enable the production URL for ongoing traffic. A Webhook Response node can return a bounded synchronous response within five seconds. When the response is still pending, the endpoint returns HTTP 202 with an execution ID.

For FlowEngine HMAC webhooks, send a stable `Idempotency-Key`, a Unix timestamp in seconds in `X-FlowEngine-Timestamp`, and `X-FlowEngine-Signature` set to `sha256=` followed by the HMAC-SHA256 hex digest of `<timestamp>.<idempotency-key>.<raw-body>`, keyed by the mode's secret. GitHub mode accepts the native delivery ID and signature headers. Bearer mode uses the mode's secret as its token and also requires an idempotency key.

Polling uses public URLs or a public GitHub repository. Configure managed file, IMAP, and read-only PostgreSQL sources with the `FLOWENGINE_POLL_*` settings in `backend/.env.example`. Set `FLOWENGINE_POLL_WORKSPACES` to the comma-separated UUIDs of workspaces permitted to read these backend-managed sources. In Compose, a file source needs a read-only mount at the scheduler's configured file root. The email adapter reads inbox headers and the database adapter reads snapshots of a backend-selected view. Child workflows use the Sub-workflow trigger.

## Workflow publication and integrations

Test runs use the saved draft, mock connector responses, and optional Test credentials. In a company workspace, the owner can assign an empty workflow to an employee. The employee must complete a successful test for the exact version before submitting it. Another Owner or Admin can review, approve, publish, and activate that version. The production environment starts only the active immutable version. Deactivation prevents new production runs and redrives. Runtime approvals remain part of workflow execution.

Set a backend-only credential key ring with `FLOWENGINE_VAULT_KEYS` and select its active key using `FLOWENGINE_VAULT_ACTIVE_KEY`. Each key is 32 random bytes encoded in base64. Add a new key, make it active, and re-encrypt credentials before removing the old key. Use the creator's credential permissions and a dedicated provider sandbox where possible.

Configure the separate Gmail OAuth client and callback via the `FLOWENGINE_GMAIL_*` settings, then authorize sending in Settings using the registered verified email. Email-change confirmation and security mail require a configured application email provider. For managed protocol destinations use `FLOWENGINE_RESOURCE_ORIGINS`, the SQL Server CA file and the SFTP known-hosts file where applicable. The local file root is configured with `FLOWENGINE_FILE_ROOT`. [Gmail server-side authorization](https://developers.google.com/workspace/gmail/api/auth/web-server)

The backend can register custom HTTPS operations with `FLOWENGINE_CUSTOM_NODES`, a JSON array of objects containing a `custom-` slug, label, integer version, fixed HTTPS origin, and named operations with method and path. Preserve old definitions for versions used by saved workflows. Python and JavaScript execution nodes remain unavailable until a genuinely isolated sandbox exists.

## Verify

Run the backend suite with PostgreSQL and Redis active after applying migrations. The backend execution tests claim their own jobs, so use a database without an application worker or scheduler connected when running that suite. Tests create uniquely named local accounts, workspaces, and mail.

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check app alembic tests
.\.venv\Scripts\alembic.exe current
.\.venv\Scripts\alembic.exe check
```

To include the Redis restart and hard worker-exit test, use a dedicated Redis container. The test restarts only this named container.

```powershell
docker run --detach --rm --name flowengine-phase4-redis-test --label com.flowengine.purpose=phase4-restart-test --publish 127.0.0.1:27379:6379 --tmpfs /data:rw redis:7.4-alpine
$env:FLOWENGINE_PHASE4_DISPOSABLE_REDIS = '127.0.0.1:27379'
.\.venv\Scripts\python.exe -m pytest -q
docker stop flowengine-phase4-redis-test
```

From the frontend directory:

```powershell
npm test -- --watchAll=false --runInBand
npm run lint
npm run build
$env:PLAYWRIGHT_BROWSERS_PATH = '0'
npx playwright install chromium
npm run test:e2e
```

For native Windows development with Memurai listening on IPv4, set the Redis URL host in `backend/.env` to `127.0.0.1`, keeping the configured port and database. Continue using `localhost` for the frontend and API URLs in your browser.

Run the local integration suites against a disposable PostgreSQL database whose name ends in `_test` and an isolated Redis database. If FlowEngine is already running on the default ports, set `FLOWENGINE_TEST_API_URL` and `FLOWENGINE_TEST_FRONTEND_URL` to unused loopback ports before starting Playwright. The Playwright-managed API clears live Google, Gmail, and reCAPTCHA settings. The backend provider tests use test substitutes.


## Local operations and Phase 6 checks

From the repository root in Windows PowerShell, use the existing local environment files.

~~~powershell
.\backend\.venv\Scripts\python.exe backend\scripts\configure_monitoring.py
docker compose --profile app --profile monitoring up -d --build --wait
~~~

Open FlowEngine at [localhost:3100](http://localhost:3100), API readiness at [localhost:8100](http://localhost:8100/health/ready), Prometheus at [localhost:29090](http://localhost:29090), and Grafana at [localhost:23000](http://localhost:23000). Use the operator login and the service-specific password files in the ignored backend/infrastructure/local directory.

Run the backend tests with the application workers stopped, then restart them before browser tests. The worker crash test restarts a separately named disposable Redis container.

~~~powershell
docker compose --profile app --profile monitoring stop worker outbox scheduler recovery notifier
docker run --detach --rm --name flowengine-phase4-redis-test --label com.flowengine.purpose=phase4-restart-test --publish 127.0.0.1:27379:6379 --tmpfs /data:rw redis:7.4-alpine
$env:FLOWENGINE_PHASE4_DISPOSABLE_REDIS = '127.0.0.1:27379'
Push-Location backend
.\.venv\Scripts\alembic.exe check
.\.venv\Scripts\ruff.exe check app alembic tests scripts
.\.venv\Scripts\python.exe -m pytest -q
Pop-Location
docker stop flowengine-phase4-redis-test
docker compose --profile app --profile monitoring up -d --wait
Push-Location frontend
npm.cmd run lint
npm.cmd test -- --watchAll=false --runInBand
npm.cmd run build
$env:PLAYWRIGHT_BROWSERS_PATH = '0'
npx.cmd playwright install chromium
npm.cmd run test:e2e
Pop-Location
~~~

Run the local Locust comparison and backup/restore on disposable PostgreSQL and Redis instances.

~~~powershell
& backend/scripts/run_benchmark.ps1 -DurationSeconds 40 -Users 8
~~~

To verify crash recovery separately, keep the main application running and start the disposable crash worker. This test sends a hard kill to the crash worker in the benchmark project and verifies recovery through the API.

~~~powershell
.\backend\.venv\Scripts\python.exe backend\scripts\seed_benchmark.py --prepare
docker compose -f backend/infrastructure/benchmark/compose.yml --profile crash up -d --wait backend outbox recovery crash-worker
try {
    .\backend\.venv\Scripts\python.exe backend\scripts\seed_benchmark.py
    $env:PLAYWRIGHT_BROWSERS_PATH = '0'
    $env:FLOWENGINE_DISPOSABLE_CRASH = '1'
    npm.cmd --prefix frontend run test:e2e -- tests/recovery.spec.js
} finally {
    $env:FLOWENGINE_DISPOSABLE_CRASH = '0'
    docker compose -f backend/infrastructure/benchmark/compose.yml --profile crash stop
}
~~~

Stop the application while retaining the Compose volumes.

~~~powershell
docker compose --profile app --profile monitoring stop
~~~
#   f l o w e n g i n e - - - D i s t r i b u t e d - W o r k f l o w - A u t o m a t i o n - P l a t f o r m  
 