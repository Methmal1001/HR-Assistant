# Workflow automation with n8n

The HR AI Assistant can hand repetitive HR jobs to **n8n** (self-hosted Community edition): attendance
monitoring, scheduled Excel reports, leave and onboarding notifications and periodic HR summaries.
n8n is **optional**. When it is off or not running, the rest of the app works exactly as before.

## 1. Architecture

```
┌──────────────────────────── Windows PC ────────────────────────────┐
│                                                                     │
│  Streamlit app (app.py) ──── Workflow Automation page               │
│     │  services/automation_service.py  (status, history, triggers)  │
│     │  services/n8n_client.py  (async HTTPX, retries, Pydantic)     │
│     │        │  POST /webhook/hr-assistant-*  + X-HR-Webhook-Secret  │
│     │        ▼                                                      │
│     │   ┌───────── Docker ─────────┐                                │
│     │   │ n8n  (schedules,         │  GET /api/v1/workflows|executions│
│     │   │  e-mail, conditions)     │  ◄── X-N8N-API-KEY             │
│     │   └──────────┬───────────────┘                                │
│     │              │ http://host.docker.internal:8765/api/automation/*│
│     │              │ Authorization: Bearer AUTOMATION_API_TOKEN      │
│     │              ▼                                                │
│     │   Automation API (python -m services.automation_api)          │
│     │      services/automation_tasks.py ── existing services:       │
│     │      AttendanceService · ReportService (Pandas + OpenPyXL)    │
│     │      LeaveService · EmployeeService · OllamaService            │
│     │              │                                                │
│     ▼              ▼                                                │
│  repositories (json demo data  OR  HR API with the user's /         │
│  the service account's session)  ──►  ASP.NET Core HR API ─► SQL Server│
│                                                                     │
│  automation_state/automation_<demo|live>.db  (run log, events,      │
│  onboarding tasks - no employee records)                            │
└─────────────────────────────────────────────────────────────────────┘
```

| Direction | How | Security |
|---|---|---|
| App → n8n | `POST {N8N_BASE_URL}/webhook/hr-assistant-<workflow>` | `X-HR-Webhook-Secret` (n8n *Header Auth* credential), `X-Request-Id` / `Idempotency-Key`; role checked before sending; body has no employee data |
| App → n8n API | `GET /api/v1/workflows`, `/api/v1/executions` | `X-N8N-API-KEY`, kept in `.env` on the server |
| n8n → app | `http://host.docker.internal:8765/api/automation/...` | `Authorization: Bearer AUTOMATION_API_TOKEN` (constant-time check), `X-HR-Expected-Mode`, Pydantic validation, 64 KB body limit |
| n8n → HR API | not needed by these workflows | the automation API reads the HR API through the existing repositories, with a normal HR-staff login |

* **No direct database access.** n8n never connects to SQL Server or to the HR API. All HR data goes through
  the existing repositories and services. There is no second data-access layer.
* **Python does the calculations.** n8n only schedules, branches and sends e-mail. The figures come from
  the same services as the Dashboard and Reports. The local AI model may *explain* a summary; it never
  calculates or changes figures, and the e-mail says so.
* **Demo and live data are never mixed.** The automation API serves the app's data source
  (`DATA_SOURCE=json` → demo, `api` → live). Every data request names the mode it expects
  (`HR_ASSISTANT_DATA_MODE` in n8n) and a mismatch is refused with HTTP 409. Demo results are labelled
  **[DEMO - simulated data]**. Live mode never falls back to demo data. Each mode has its own run log.
* **Human approval stays.** No workflow approves or rejects leave, creates employees or changes HR
  records. Leave e-mails are notifications only. Onboarding creates checklist tasks in the app's own store
  only; HR ticks them off on the Workflow Automation page.

### Automation API endpoints (all under `/api/automation`)

| Method + path | Used by | What it does |
|---|---|---|
| `GET /health` | monitoring | Liveness. No token needed and no data returned |
| `GET /ping` | connectivity check | Token check (n8n → app) |
| `POST /runs/start` | every workflow | Registers the run; `duplicate: true` if the request id already ran |
| `POST /runs/finish` | every workflow | Records success / failed / skipped + short summary (e-mail addresses removed) |
| `POST /attendance/monitor` | 1 | Today's attendance check (late, not checked in, absent) from `AttendanceService` |
| `POST /reports/attendance` | 2 | `{period: daily\|weekly\|monthly, days_back}`: Excel report via `ReportService.to_excel` |
| `GET /reports/files/<name>` | 2 | Downloads the generated report (only from `exports/automation/<mode>/`) |
| `POST /leave/notifications` | 3 | `{mode: scan}` or `{mode: event, event: {leave_id}}`. Each request is notified once |
| `POST /onboarding` | 4 | `{mode: scan}` or `{mode: event, event: {employee_id}}`. Checklist and due reminders |
| `POST /summary` | 5 | `{kind: daily\|weekly\|monthly\|leave, explain}` |
| `POST /events/release` | 3, 4 | n8n failed to deliver, so the events become due again |

## 2. The workflows (`automation/n8n/workflows/`)

| File | Workflow | Trigger (Asia/Colombo) |
|---|---|---|
| `01_attendance_monitor.json` | Daily Attendance Monitoring | weekdays 10:00 + manual |
| `02_attendance_report.json` | Attendance Report Generation | daily 18:30, weekly Fri 18:45, monthly 1st 07:00 (previous month) + manual |
| `03_leave_notifications.json` | Leave Request Notifications | event webhook `leave.submitted` + every 15 min (weekdays 08-19) + manual |
| `04_onboarding.json` | Employee Onboarding Notifications | event webhook `employee.onboarding` + weekdays 09:00 + manual |
| `05_hr_summary.json` | HR Summary Notifications | daily 17:45 (with AI note), weekly Fri 17:00, monthly 1st 07:30, leave Mon 09:00 + manual |
| `06_connectivity_check.json` | Connectivity Check | the app's "Test webhook" button |

Every HR workflow follows the same pattern:

```
Schedule / Webhook ─► Prepare run ─► Register run ─► Already started? ─yes─► stop (duplicate)
                                                          │no
                                         Ask the HR Assistant (data + ready e-mail texts)
                                                          │
                                   Anything to send? ─yes─► Split / download ─► Send e-mail
                                          │no                                   │
                                          └──────────────► Collect result ◄─────┘ ─► Record result
any step fails ─► Describe failure ─► Record failure (─► release events) ─► Stop and mark as failed
```

The files are generated from `services/automation_catalog.py` (the same definitions the app shows). After
changing a schedule or a workflow there, run `.venv\Scripts\python.exe automation\build_workflows.py` and
import the files again. A test fails if the files are out of date.

Privacy settings in every workflow:
* n8n does **not store successful executions** (`saveDataSuccessExecution: none`), because they contain
  e-mail texts with employee names. The app's run log has the result.
* Failed executions are kept for troubleshooting and deleted after 14 days (`EXECUTIONS_DATA_MAX_AGE`).
* The run log only holds counts, short summaries and cleaned error texts.

**Event sources.** The current HR API does not send events. The leave and onboarding workflows therefore
also check for new items on a schedule. An HR system that can call webhooks later posts to the same
webhook with the webhook secret header:

```json
POST /webhook/hr-assistant-leave-notifications   {"event_type": "leave.submitted", "leave_id": "LV0107"}
POST /webhook/hr-assistant-onboarding            {"event_type": "employee.onboarding", "employee_id": "EMP0051", "start_date": "2027-01-05"}
```

Only the id is trusted: the details are read from the HR data, unknown ids are refused (404), and nothing
is created.

## 3. Install and start

Requirements: Docker Desktop for Windows (WSL 2), and the HR AI Assistant installed as in the main README.

### 3.1 Secrets in the app's `.env` (project root)

```ini
N8N_ENABLED=true
N8N_BASE_URL=http://localhost:5678
N8N_ENVIRONMENT=development
N8N_REQUEST_TIMEOUT=10
N8N_WEBHOOK_SECRET=<random, 32+ characters>
N8N_API_KEY=<created in n8n, step 3.4>
AUTOMATION_API_HOST=127.0.0.1
AUTOMATION_API_PORT=8765
AUTOMATION_API_TOKEN=<random, 32+ characters>
AUTOMATION_NOTIFY_TO=hr-team@your-company.lk
# AUTOMATION_NOTIFY_BY_DEPARTMENT=Finance=finance.hr@your-company.lk;Information Technology=it.hr@your-company.lk
# live mode only (DATA_SOURCE=api): an HR staff account used by scheduled workflows
# AUTOMATION_HR_USERNAME=hr.automation
# AUTOMATION_HR_PASSWORD=...
```

Random values (PowerShell): `-join ((48..57)+(65..90)+(97..122) | Get-Random -Count 40 | % {[char]$_})`

`.env` is git-ignored. These values are read only by the Python processes on this computer. The browser
never receives them.

### 3.2 Start the automation API

```powershell
run_automation_api.bat            # or: .venv\Scripts\python.exe -m services.automation_api
```

It refuses to start without `AUTOMATION_API_TOKEN`. Check it with
`curl http://127.0.0.1:8765/api/automation/health`. Keep the window open. Close it, or press Ctrl+C,
to stop the API.

### 3.3 Start n8n

```powershell
cd automation
copy .env.example .env      # set N8N_ENCRYPTION_KEY, HR_ASSISTANT_DATA_MODE (demo|live), HR_NOTIFY_FROM
docker compose up -d        # first start downloads the image
docker compose ps           # STATUS should become "healthy"
```

Open http://localhost:5678 and create the n8n owner account (n8n's own login, for n8n administrators only;
HR users keep signing in to the HR AI Assistant with their HR system accounts).

Stop: `docker compose down`. The data is kept in the `n8n_data` volume. Update: `docker compose pull` then
`docker compose up -d`.

### 3.3a Without Docker (local n8n, as set up on this PC)

n8n 1.x runs directly on Windows with Node.js 20/22 (n8n 2.x needs Visual Studio build tools to install).

```powershell
mkdir "$env:LOCALAPPDATA\HR-Assistant\n8n"; cd "$env:LOCALAPPDATA\HR-Assistant\n8n"
npm install n8n@1
```

`run_n8n.bat` (project root) starts it with the same settings as `docker-compose.yml`: it reads
`N8N_ENCRYPTION_KEY` from `automation/.env`, takes the data mode from the app's `DATA_SOURCE`
(`api` → live, `json` → demo), calls the automation API at `http://127.0.0.1:8765` and keeps its data in
`%LOCALAPPDATA%\HR-Assistant\n8n-data`. n8n listens on 127.0.0.1 only.

The desktop shortcut (`scripts/launch_desktop.ps1`) starts the automation API and n8n automatically,
each in its own minimised window, when `N8N_ENABLED=true`. Close those windows to stop them.

CLI commands use the same script, e.g. importing the workflows again after a change:

```powershell
run_n8n.bat import:workflow --separate --input=automation\n8n\workflows
run_n8n.bat update:workflow --all --active=true
```

### 3.4 n8n API key

n8n → **Settings → n8n API → Create an API key** → copy it to `N8N_API_KEY` in the app's `.env`.

### 3.5 Credentials in n8n (Overview → Credentials → Create)

| Name (exactly) | Type | Values |
|---|---|---|
| `HR Assistant Automation API` | Header Auth | Name `Authorization`, Value `Bearer <AUTOMATION_API_TOKEN>` |
| `HR Assistant Webhook Secret` | Header Auth | Name `X-HR-Webhook-Secret`, Value `<N8N_WEBHOOK_SECRET>` |
| `HR Assistant SMTP` | SMTP | your mail server (e.g. Microsoft 365: smtp.office365.com, 587, STARTTLS) |

The workflow files refer to these names. If n8n shows a credential warning on a node after the import,
open the node and pick the credential from the list.

### 3.6 Import the workflows

Either in the n8n editor: **Overview → Create → Import from file** for each file in
`automation/n8n/workflows/`, or all at once with the CLI (the folder is mounted read-only in the container):

```powershell
docker compose exec n8n n8n import:workflow --separate --input=/import/workflows
```

Then open each workflow, check the credentials and switch it **Active** (top right). Only active workflows run
on schedule and accept webhooks.

### 3.7 Restart the app and test

Restart the Streamlit app (run.bat). In **Workflow Automation → Integration Settings**:
* **Test connection**: n8n is reachable and the API key is accepted.
* **Test webhook**: the app calls n8n and n8n calls the automation API back. Both directions work.

Then **Workflows → Run now** on *Daily Attendance Monitoring*. The run appears in the execution history as
*Queued*, then *Success* with a summary. The e-mail arrives at `AUTOMATION_NOTIFY_TO`.

### 3.8 Networking notes

* Inside the n8n container `localhost` is the container. n8n therefore calls the automation API at
  `http://host.docker.internal:8765` (set in `automation/.env`).
* Docker Desktop forwards `host.docker.internal` to services that listen on the Windows host's
  127.0.0.1, so the API can stay on `127.0.0.1`. If the webhook test reports that n8n cannot reach the
  automation API, set `AUTOMATION_API_HOST=0.0.0.0` and allow only Docker's network in the Windows firewall,
  for example:
  `New-NetFirewallRule -DisplayName "HR Assistant automation API (Docker only)" -Direction Inbound -Protocol TCP -LocalPort 8765 -RemoteAddress 172.16.0.0/12,192.168.65.0/24 -Action Allow`
* Ollama is called by the Python services on Windows (`OLLAMA_BASE_URL=http://localhost:11434`), not by n8n.
  If you build your own n8n workflow that calls Ollama directly, use `http://host.docker.internal:11434`.
* n8n listens on `127.0.0.1:5678` only. To give other computers access, put a reverse proxy with HTTPS
  in front (and set `N8N_ENVIRONMENT=production`, `N8N_PROTOCOL=https`, `N8N_SECURE_COOKIE=true`,
  `N8N_WEBHOOK_URL=https://...`). Never publish port 5678 or 8765 directly.

## 4. Demo mode and live mode

| | Demo (`DATA_SOURCE=json`) | Live (`DATA_SOURCE=api`) |
|---|---|---|
| n8n `HR_ASSISTANT_DATA_MODE` | `demo` | `live` |
| Data | fictional JSON data | HR API, signed in as `AUTOMATION_HR_USERNAME` (must be HR staff; the HR API's roles apply) |
| E-mails | subject starts with `[DEMO - simulated data]` | normal |
| Run log | `automation_state/automation_demo.db` | `automation_state/automation_live.db` |
| Manual runs | anyone using the demo app | signed-in HR staff, per workflow role (Workflow Details shows them) |

**Test demo mode:** keep `DATA_SOURCE=json`, set `HR_ASSISTANT_DATA_MODE=demo`. Start the automation
API, n8n and the app, then run each workflow from the Workflows tab. To test without a mail server, set
`AUTOMATION_NOTIFY_TO=` (empty). The runs then finish as *Skipped* with the warning "No recipients
configured".

**Test live mode:**
1. Set `DATA_SOURCE=api` plus `HR_API_*` and `AUTOMATION_HR_USERNAME` / `AUTOMATION_HR_PASSWORD` (for the
   sample backend e.g. `emp0005`, HR Portal Operating Officer).
2. Restart the automation API and set `HR_ASSISTANT_DATA_MODE=live`, then run `docker compose up -d`.
3. Sign in to the app and run *Daily Attendance Monitoring*.
4. If either side is still in demo mode, the run fails with "Demo and live data are never mixed".

**Automated tests** (no n8n needed; n8n and the HR API are mocked):

```powershell
.venv\Scripts\python.exe -m pytest tests\test_n8n_client.py tests\test_automation_service.py tests\test_automation_api.py tests\test_workflow_definitions.py tests\test_workflow_page.py
```

## 5. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Page shows *Disabled* | `N8N_ENABLED=true` in `.env`, restart the app |
| *Offline* | n8n not running (`docker compose ps`) or wrong `N8N_BASE_URL` |
| "n8n refused the API key" | create a new key in n8n, update `N8N_API_KEY` |
| "webhook is not registered" | workflow not imported or not **Active** |
| "n8n refused the webhook secret" | `N8N_WEBHOOK_SECRET` differs from the *HR Assistant Webhook Secret* credential |
| Run stays *Queued*, after 30 min *Failed* | n8n received the trigger but the first step failed: open the execution in n8n |
| Webhook test: "could not reach the automation API" | start `run_automation_api.bat`; check `HR_ASSISTANT_API_URL`; see 3.8 |
| HTTP 409 "never mixed" | `HR_ASSISTANT_DATA_MODE` (n8n) and `DATA_SOURCE` (app) do not match |
| HTTP 503 "Live mode needs AUTOMATION_HR_USERNAME" | set the service account (an HR staff account) |
| Runs *Skipped* "No recipients configured" | set `AUTOMATION_NOTIFY_TO` |
| Missed schedules while the PC was off | n8n does not repeat missed runs; use **Run now** |
