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
| **Reports & Analytics** | Daily, Monthly, Department-wise, Employee and Leave Summary reports, each with filters, a preview and a formatted Excel download |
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

## 7. Phase 2: connecting the ASP.NET Core HR API

The UI and services depend only on the repository interfaces in `repositories/base.py`. To switch to the real API:

1. Add `repositories/api_*.py` classes that implement `EmployeeRepository`, `AttendanceRepository` and `LeaveRepository` (use `httpx`).
   The Pydantic models already accept camelCase JSON, such as `employeeId` and `joiningDate`.
2. Return them from the `data_source == "api"` branch in `repositories/factory.py`.
3. Set `DATA_SOURCE=api` and `HR_API_BASE_URL=...` in `.env`. Keep credentials in `.env`, never in code.

No changes are needed in `frontend/` or the services.

## 8. Troubleshooting

| Symptom | Fix |
|---|---|
| "Ollama offline" in the sidebar | Start the Ollama app or run `ollama serve`, then click **Settings → Test connection** |
| "Model not installed" | `ollama pull llama3.1:8b`, or set `OLLAMA_MODEL` in `.env` |
| Answers time out | Increase `OLLAMA_TIMEOUT` in `.env`. The first answer after a restart is slowest |
| "HR data could not be loaded" | Run `python scripts/generate_sample_data.py` |
| Port 8501 busy | `streamlit run app.py --server.port 8502` |
