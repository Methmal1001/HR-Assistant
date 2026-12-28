# HR AI Assistant — Phase 1

A standalone HR assistant web app built with **Python + Streamlit**. The AI runs **locally with Ollama** (`llama3.1:8b`).
It uses fictional demonstration data only. There are no cloud services, paid APIs or external databases.

| Page | What it does |
|---|---|
| **Dashboard** | KPIs for today (headcount, present, absent, late, on leave, attendance rate), monthly attendance chart, status mix, department distribution, monthly leave statistics, recent HR activities, items that need attention |
| **AI HR Assistant** | Chat in plain language. Figures are calculated in Python; the local LLM only explains them. It can generate Excel reports with a real download button, and shows the data behind each answer. Conversations are saved on this PC: **New chat**, a history list in the sidebar (Today / Yesterday / ...), re-open and delete |
| **Employee Management** | Search and filter the directory (department, status), with a detail panel showing contact details, tenure, attendance this month and recent leave |
| **Attendance Management** | Daily register with date and department filters, trend charts and per-employee history (check-in timeline) |
| **Leave Management** | Request list with filters, current and upcoming leave, analytics. Approve and reject are **demo actions** that only change the current session |
| **Reports & Analytics** | Daily, Monthly, Department-wise, Employee and Leave Summary reports, each with filters, a preview and a formatted Excel download. **Customise table** under the preview: click column names to hide/show them, filter rows by status or search text, **Reset** to undo. The Excel download and "Save to exports/" contain exactly the columns and rows shown in the preview |
| **Settings** | Ollama status, model check, connection and model tests, data source info, theme, chat history (count, delete all), app info |

---

## 1. Requirements

- Windows 10/11, **Python 3.12**
- **Ollama** installed and running, with the model pulled: `ollama pull llama3.1:8b`

## 2. Install and run (VS Code terminal, PowerShell)

**Quickest way:** double-click `run.bat`, or run `.\run.ps1` (`.\run.ps1 test` runs the tests).
On first run it creates `.venv`, installs the requirements, creates sample data if missing,
checks Ollama, then starts the app at http://localhost:8501.

**Desktop shortcut:** run once
`powershell -ExecutionPolicy Bypass -File scripts\create_desktop_shortcut.ps1`
to add an "HR AI Assistant" icon to the Desktop and Start menu. Opening it starts the server in a
minimised window (close that window to stop the app) and opens the app in its own Edge window.
If the app is already running, it just opens a new window.

Manual steps:

```powershell
cd E:\2026\Python\HR-Assistant

# one-time setup
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt

# optional: custom configuration
Copy-Item .env.example .env

# run the app (opens http://localhost:8501)
streamlit run app.py
```

If PowerShell blocks `Activate.ps1`, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.
You can also skip activation and run `.\.venv\Scripts\python.exe -m streamlit run app.py`.

In VS Code you can also press **F5** and choose *Run HR AI Assistant (Streamlit)*.

## 3. Tests

```powershell
python -m pytest -m "not live"     # 87 tests; no Ollama needed (HTTP is mocked)
python -m pytest -m live           # optional: checks the real local Ollama + model
```

The tests cover:
- data consistency
- repositories with invalid or missing data
- employee search and filters
- attendance, leave and dashboard calculations
- every report type and its Excel output
- the Ollama client: ready, model missing, offline, timeout and streaming
- AI intent detection and the facts given to the model
- app startup, every page rendering, and chat when Ollama is offline

## 4. Regenerate the demonstration data

```powershell
python scripts/generate_sample_data.py                  # reference date = latest working day (today)
python scripts/generate_sample_data.py --as-of 2027-01-15
```

You rarely need to run this yourself: **the app refreshes the demo data automatically each day**
(`DEMO_DATA_AUTO_REFRESH=true`), so it always runs up to today. It only ever replaces files marked as
fictional demonstration data. The tests use a fixed copy dated 10 Dec 2026.

The generator is deterministic (fixed seed) and keeps the data consistent:

- 56 employees in 7 departments (53 current, 3 resigned).
- Attendance for every weekday from the 1st of the month two months back up to the reference date.
- 101 leave requests.
- Every **approved** leave day is an *On Leave* attendance record, and no other record is.
- Pending requests are always in the future, and no employee's leave requests overlap.

---

## 5. Architecture

```
app.py                     Entry point: page config, navigation, startup error handling
config/                    settings.py (.env → validated Settings), constants.py (business rules, palette)
models/                    Pydantic models: Employee, AttendanceRecord, LeaveRequest (snake_case + camelCase)
repositories/              Data access. base.py = interfaces; json_* = Phase 1 implementations; factory.py picks one
services/                  Business logic (no UI code)
  employee_service.py      directory, search, headcount
  attendance_service.py    summaries, trends, department/employee stats (pandas)
  leave_service.py         filters, on-leave, analytics, demo approve/reject
  dashboard_service.py     KPIs + activity feed
  report_service.py        report builders + formatted Excel export (OpenPyXL)
  ollama_service.py        local Ollama HTTP client (status, chat, streaming, errors)
  hr_ai_service.py         question → computed facts → LLM prompt (+ data-only fallback)
  container.py             wires everything together (composition root)
frontend/                  Streamlit pages + components.py, charts.py, theme.py, state.py
assets/css/style.css       custom styling (light + dark tokens injected by theme.py)
data/                      demonstration JSON
scripts/                   sample-data generator
tests/                     pytest suite
exports/                   Excel files saved via "Save to exports/"
```

How a chat question is answered:

1. `HRAIService.build_context` detects what is being asked: intents, dates, months, departments, employee names or IDs.
2. The services calculate the exact figures with pandas, and generate the Excel report if one was requested.
3. Those facts, a strict system prompt and recent chat history go to `llama3.1:8b`. The model is told to use only these facts, never invent data, and never claim an action that the facts don't confirm.
4. The answer streams into the chat. If Ollama is offline or fails, the app shows the calculated figures directly with a clear notice.

## 6. Design decisions

- **"Today" = the real current date.** The demo data is refreshed each day to end on the latest working day (on weekends that is the previous Friday). Every page shows "As of …" with the current date and time.
- **Today's attendance follows the clock.** The demo data plans the whole day, and the app hides anything later than now: an employee whose check-in time has not arrived yet is **Not Checked In**, someone still at work has no check-out, and nobody counts as **Absent** before 12:00 noon. Figures refresh every minute while the app is open. Past days never change.
- **Date/time format:** `11 Dec 2026, 09:45 AM` (12-hour clock times, e.g. check-in `08:42 AM`).
- **AI chat header stays pinned** at the top while a long conversation scrolls.
- **Attendance rate** = (Present + Late) ÷ (Scheduled − On approved leave). Approved leave does not count as poor attendance.
- **Late** = check-in after 08:45 (the shift starts at 08:30). The rules live in `config/constants.py`.
- **"Present Today"** on the dashboard counts everyone who attended, on time or late. The card shows the split.
- **Demo leave approvals** change only the current browser session's in-memory copy. The JSON files are never modified, and the actions are labelled as demonstrations.
- **Theme:** light and dark are both defined in `.streamlit/config.toml`. Switch with the ⋮ menu → *System* / *Light* / *Dark*. Custom colours use CSS `light-dark()` so they follow the switch instantly; a small hidden watcher (`frontend/theme.py`) reruns the page so charts are redrawn too.
- **Chat history:** each conversation is a JSON file in `chat_history/` (set `CHAT_HISTORY_DIR` to move it). It stays on this computer and is excluded from git. Generated Excel reports are stored with the chat so they can be downloaded again.
- **Charts** use a colour-blind-validated palette, fixed status colours with legends, a single y-axis, and no donut charts.
- **No tracebacks in the UI.** Every page runs inside an error boundary, and `showErrorDetails = "none"`. Errors are logged to the terminal.
- **Performance:** the model is warmed up in the background when the app starts. On a CPU-only PC (as on the development machine), expect roughly 30–120 s per answer. Answers stream as they are generated.

## 7. HR API data source (test mode)

Instead of the built-in demo data, the app can read live data from the ASP.NET Core **HRManagement.API**
(currently the test backend in `E:\2026\AI-HR-Management\backend`). Every page, report and the AI assistant then
work on the API's data. The connector reads every HR-staff endpoint of the API, and it makes **one kind of
change**: adding a manual attendance record, which is the only write operation the API offers. Every addition
is checked by the API and confirmed by the user first (see *Changing data* below).

**Setup:** start the API (`cd ...\backend\HRManagement.API; dotnet run --launch-profile https`), then in `.env`:

```ini
DATA_SOURCE=api
HR_API_BASE_URL=https://localhost:7180      # https: the sign-in cookie is Secure
HR_API_VERIFY_TLS=false                     # ONLY for the local dev certificate; true for a real server
HR_API_CACHE_SECONDS=300                    # data is downloaded again after this (or with Settings > Reload data)
```

Restart the app. Set `DATA_SOURCE=json` to go back to the demo data (no login). The tests always use the demo data.

### Login (existing HR system users)

With `DATA_SOURCE=api` the app opens on a **login page**. Users sign in with their existing HR system account
(the same username and password as the HR portal):

- The credentials are checked by the API (`POST /api/auth/login`): hashed passwords, disabled accounts refused,
  **lockout for 30 minutes after 5 wrong passwords**, and `LOGIN_SUCCESS` / `LOGIN_FAILED` / `LOGOUT` entries in
  the API's audit log.
- Only **HR staff** may use the assistant - the roles the API requires for company-wide HR data: System
  Administrator, HR Manager, HR Officer, HR Portal Operating Officer. An Employee-only account is told it has no
  access (and its API session is closed again).
- The password is never stored by this app. Each browser session keeps only the API's session cookie, and **all
  data is read with the signed-in user's own session**, so the API's permissions apply.
- The sidebar shows the user's name and role with **Sign out** (`POST /api/auth/logout`). When the API session
  expires (8 h, sliding) the user is returned to the login page.
- Each user has their own AI chat history (`chat_history/users/<username>/`).
- Opening a page link (e.g. `/settings`) while signed out shows the login page and then that page.
- Reloading the browser tab starts a new session, so the user signs in again.

Test accounts in the sample backend (password `Sample@HR2026`, from the backend's development settings):

| Username | Name | Role | Can sign in |
|---|---|---|---|
| `sysadmin` | - | System Administrator | yes |
| `emp0002` | Sanduni Karunaratne | HR Manager | yes |
| `emp0003`, `emp0004`, `emp0006`, `emp0007` | | HR Officer | yes |
| `emp0005` | Ruwan Weerasinghe | HR Portal Operating Officer | yes |
| `emp0014`, `emp0017`, `emp0020` | | System Administrator | yes |
| other `emp00xx` | | Employee | no - "does not have access" |
| `hr.temp` | | disabled account | no - "Invalid username or password" |

### Connected endpoints

| Used for | Endpoints |
|---|---|
| Sign-in | `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me` |
| Dashboards, pages, reports (downloaded and cached) | `/api/employees` (+ `/{id}`), `/api/shifts`, `/api/attendance/summary`, `/api/attendance`, `/api/leave/applications`, `/api/holidays` |
| AI answers and the **HR System** page (read when needed) | `/api/departments`, `/api/designations`, `/api/employee-documents`, `/api/leave/balances`, `/api/leave/summary`, `/api/payroll` (+ `/summary`), `/api/policies` (+ `/{id}`), `/api/performance-reviews`, `/api/training`, `/api/disciplinary`, `/api/reports/late-arrivals`, `/leave-usage`, `/headcount`, `/attendance-monthly` |
| System Administrators only | `/api/users`, `/api/roles`, `/api/audit-logs`, `/api/settings` |
| Changing data | `POST /api/attendance/preview` (check, nothing saved), `POST /api/attendance` (save) |

Code: `repositories/api_repository.py` (download and mapping), `services/hr_api_service.py` (all other endpoints),
`services/api_tools.py` (which look-ups the AI runs for a question), `services/attendance_action.py`.

The backend's own `/api/ai/*` endpoints are not used; the local Ollama model answers instead.

**AI look-ups:** questions about payroll, leave balances, policies, holidays, shifts, performance, training,
disciplinary cases, documents, headcount and (for administrators) users, roles and the audit log make the assistant
read that data live from the API with the user's session. The API's permissions apply. If a role cannot see
something, the assistant says so. Only **approved** policies are quoted; drafts are named but not quoted.

The **HR System** page (sidebar > System) lists the same data as tables with a CSV download. The Administration
area appears only for System Administrators.

### Changing data: manual attendance

In the AI chat, for example: *"Add attendance for EMP0012 today, in 08:30 out 17:30, remarks: card reader
down"*. Names work too (*"Nimal Perera yesterday from 8.15 to 5.40"*). The same can be done on **Attendance
Management > Add Manual Entry**.

1. The assistant reads employee, date, times and remarks from the message. If something is missing it asks for it;
   reply with the details, or **cancel**. Times are only taken from the user's words, never guessed by the model.
2. The HR API checks the entry (`/api/attendance/preview`): no future date, not older than 90 days, an in- or
   out-time, out after in, and no existing record for that employee and day. It also works out the status
   (Present, Late, Half Day, Missing Out-Time, Weekend Work ...).
3. The user sees exactly what will be stored and clicks **Confirm and save** (or **Cancel**). The confirmation is
   valid for 15 minutes and can be used only once.
4. `POST /api/attendance` saves it. The API checks again and writes an `ATTENDANCE_MANUAL_ENTRY` audit entry under
   the user's account. The data is then downloaded again, so dashboards and answers include the new record.

**What the API cannot do (yet):** it has **no endpoint to edit or delete** an attendance record, and none to
create or change employees, approve or reject leave, or change payroll, policies or other records. The assistant
says so when asked, and approve / reject on the Leave page is replaced by a note in API mode. When the real HR API
offers such endpoints, each becomes a new action like `services/attendance_action.py` with the same
preview, confirm and save steps.

**How the API data is mapped:**

| API | App |
|---|---|
| `EMP0001` codes, first/last name, phone, joining date, reporting manager | Employee (Resigned/Terminated -> Resigned, Contract type -> Contract) |
| Attendance `PRESENT` `LATE` `ABSENT` `LEAVE` | Present, Late, Absent, On Leave |
| `HALF_DAY`, `WEEKEND`, `MISSING_IN`, `MISSING_OUT` | Present (the API's own status name is kept as detail) |
| `HOLIDAY` | skipped (not a working day) |
| Two punches for one employee on one day | merged: earliest check-in, latest check-out |
| Minutes late | from the employee's shift start + grace (`/api/shifts`) |
| Leave applications (`Medical`, `Maternity`, `Paternity` ... ) | leave requests `LV0032` ...; Cancelled requests are left out |

**"Today" is the real current date** of this computer (with the live time in the header). Employees expected at
work today who have no record yet - weekdays that are not holidays, not on approved leave - are shown as
**Not Checked In** and counted as absent until a punch or a manual entry arrives.

**Rate limit:** the API allows 200 requests a minute per client. The first download takes about 90 requests (one per
employee for the details); later downloads reuse employee details and older attendance and take about 10 (full
download again every hour). On HTTP 429 the app waits as the API asks and retries.

**For the real HR API later:** if its endpoints or fields differ, only `repositories/api_repository.py` (the
`map_*` functions and `fetch_snapshot`), `services/hr_api_service.py` (other endpoints and the write) and, for
sign-in, `services/auth_service.py` need changing.

## 8. Troubleshooting

| Symptom | Fix |
|---|---|
| "Ollama offline" in the sidebar | Start the Ollama app or run `ollama serve`, then click **Settings → Test connection** |
| "Model not installed" | `ollama pull llama3.1:8b`, or set `OLLAMA_MODEL` in `.env` |
| Answers time out | Increase `OLLAMA_TIMEOUT` in `.env`. The first answer after a restart is slowest |
| "HR data could not be loaded" | Run `python scripts/generate_sample_data.py` |
| Port 8501 busy | `streamlit run app.py --server.port 8502` |

## 9. Workflow automation (n8n, optional)

The **Workflow Automation** page (sidebar > Insights) connects the app to a self-hosted **n8n** for scheduled
and event-driven HR jobs:
- daily attendance monitoring;
- daily, weekly and monthly attendance Excel reports;
- leave request and onboarding notifications;
- periodic HR summaries.

It is off by default (`N8N_ENABLED=false`). The app works the same without it, and when n8n is not running.

- **App → n8n:** authenticated webhooks (`services/n8n_client.py`, async HTTPX with retries and request ids).
  The page shows the status, workflows, execution history and schedules. HR staff can run the workflows
  their role allows.
- **n8n → app:** the automation API (`run_automation_api.bat` / `python -m services.automation_api`) exposes
  token-protected endpoints. These reuse the existing services, so all figures and Excel files are made by
  the same Python code as the Dashboard and Reports. n8n never touches the database or HR records.
- **Demo vs live:** demo data gives results marked *simulated*. Live data is read through the HR API with
  an HR-staff service account. The two are never mixed.
- **Setup, Docker Compose, credentials, workflow import, testing:** see [automation/README.md](automation/README.md).
- **Workflow files:** `automation/n8n/workflows/*.json`, generated by `automation/build_workflows.py` from
  `services/automation_catalog.py`.
