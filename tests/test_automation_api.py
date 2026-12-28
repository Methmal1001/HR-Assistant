"""Automation API (n8n -> Python): authentication, validation, data modes and the HR operations,
which must reuse the existing services (demo data and a fake HR API)."""

import datetime as dt
import json
import threading

import httpx
import pytest

import repositories.api_repository as api
from config.settings import Settings
from fake_hr_api import PASSWORD, FakeApi
from services.automation_api import AutomationApp, create_server
from services.ollama_service import OllamaConnectionError

TOKEN = "automation-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def settings(tmp_path, data_dir=None, **kw):
    base = dict(data_source="json", automation_api_token=TOKEN, automation_state_dir=tmp_path / "state",
                export_dir=tmp_path / "exports", automation_notify_to="hr@demo.test", demo_data_auto_refresh=False,
                ollama_base_url="http://127.0.0.1:9", chat_history_dir=tmp_path / "chats")
    if data_dir:
        base["data_dir"] = data_dir
    return Settings(**(base | kw))


@pytest.fixture
def demo(tmp_path, data_dir):
    return AutomationApp(settings(tmp_path, data_dir))


def call(app, method, path, body=None, headers=None, mode="demo"):
    h = dict(AUTH) | ({"X-HR-Expected-Mode": mode} if mode else {}) | (headers or {})
    raw = json.dumps(body).encode() if body is not None else b""
    status, resp_headers, data = app.handle(method, f"/api/automation{path}", h, raw)
    if resp_headers.get("Content-Type", "").startswith("application/json"):
        return status, json.loads(data)
    return status, data


# ------------------------------------------------------------------------------------------- security
def test_health_needs_no_token_and_reveals_nothing(demo):
    status, _, data = demo.handle("GET", "/api/automation/health", {}, b"")
    assert status == 200 and set(json.loads(data)) == {"status", "service", "data_mode", "time"}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}])
def test_protected_endpoints_need_the_token(demo, headers):
    status, _, data = demo.handle("GET", "/api/automation/ping", headers, b"")
    assert status == 401 and TOKEN not in data.decode()


def test_no_token_configured_refuses_everything(tmp_path, data_dir):
    app = AutomationApp(settings(tmp_path, data_dir, automation_api_token=None))
    assert app.handle("GET", "/api/automation/ping", AUTH, b"")[0] == 503


def test_data_mode_header_is_required_and_must_match(demo):
    assert call(demo, "POST", "/attendance/monitor", {}, mode=None)[0] == 400
    status, data = call(demo, "POST", "/attendance/monitor", {}, mode="live")
    assert status == 409 and "never mixed" in data["error"]


@pytest.mark.parametrize("body", [
    {"request_id": "x", "workflow": "attendance_monitor"},  # too short
    {"request_id": "sched-ok-123", "workflow": "attendance_monitor", "extra": 1},  # unknown field
    {"request_id": "sched-ok-123", "workflow": "Not A Key"},
    {"request_id": "sched-ok-123", "workflow": "attendance_monitor", "trigger": "hack"},
])
def test_invalid_payloads_are_rejected(demo, body):
    status, data = call(demo, "POST", "/runs/start", body)
    assert status == 422 and data["details"]


def test_invalid_json_and_large_bodies(demo):
    assert demo.handle("POST", "/api/automation/runs/start", AUTH, b"{not json")[0] == 400
    assert demo.handle("POST", "/api/automation/runs/start", AUTH, b"x" * 70000)[0] == 413


def test_unknown_routes(demo):
    assert call(demo, "GET", "/nothing")[0] == 404
    assert demo.handle("GET", "/other", AUTH, b"")[0] == 404


# ------------------------------------------------------------------------------------------- run log
def test_run_registration_prevents_duplicates(demo):
    body = {"request_id": "sched-attendance_monitor-17", "workflow": "attendance_monitor", "n8n_execution_id": "17"}
    assert call(demo, "POST", "/runs/start", body)[1]["duplicate"] is False
    assert call(demo, "POST", "/runs/start", body)[1]["duplicate"] is True  # retried webhook / second run
    finish = {"request_id": body["request_id"], "workflow": "attendance_monitor", "status": "success",
              "summary": "Sent to kasun@company.lk", "error": None}
    assert call(demo, "POST", "/runs/finish", finish)[0] == 200
    run = demo.repo.get_run(body["request_id"])
    assert run.status == "success" and "@" not in run.summary and run.duration_seconds is not None


def test_app_trigger_for_other_data_mode_is_refused(demo):
    body = {"request_id": "app-attendance_monitor-1", "workflow": "attendance_monitor", "trigger": "manual",
            "data_mode": "live"}
    assert call(demo, "POST", "/runs/start", body)[0] == 409


def test_demo_and_live_logs_are_separate(tmp_path, data_dir):
    demo_app = AutomationApp(settings(tmp_path, data_dir))
    live_app = AutomationApp(settings(tmp_path, data_dir, data_source="api", hr_api_base_url="https://hr.test"))
    assert demo_app.repo.path != live_app.repo.path


# ------------------------------------------------------------------------------------------- operations
def test_attendance_monitor_reuses_the_attendance_service(demo):
    status, data = call(demo, "POST", "/attendance/monitor", {})
    assert status == 200 and data["simulated"] is True and data["data_mode"] == "demo"
    svc = demo.container()
    s = svc.attendance.daily_summary(svc.attendance.reference_date())
    assert data["counts"]["late"] == s.late and data["counts"]["scheduled"] == s.scheduled
    if data["messages"]:
        msg = data["messages"][0]
        assert msg["to"] == "hr@demo.test" and msg["subject"].startswith("[DEMO - simulated data]")
        assert "SIMULATED" in msg["text"]
    assert "@" not in data["summary"]


def test_attendance_report_uses_the_existing_excel_generator(demo):
    status, data = call(demo, "POST", "/reports/attendance", {"period": "monthly", "days_back": 1})
    assert status == 200 and data["rows"] > 0 and data["file_name"].startswith("monthly_attendance_report_")
    status, xlsx = call(demo, "GET", data["download_path"].removeprefix("/api/automation"))
    assert status == 200 and xlsx[:2] == b"PK"  # an .xlsx (zip) file
    from openpyxl import load_workbook
    import io

    wb = load_workbook(io.BytesIO(xlsx))
    assert "Monthly Attendance Report" in str(wb.active["A1"].value)


@pytest.mark.parametrize("name", ["..%2F..%2F.env", "../secrets.xlsx", "report.txt", "a.xlsx"])
def test_report_download_cannot_escape_the_folder(demo, name):
    status, _ = call(demo, "GET", f"/reports/files/{name}")
    assert status in (400, 404)


def test_leave_notifications_are_sent_once_and_released_on_failure(demo):
    status, first = call(demo, "POST", "/leave/notifications", {"mode": "scan"})
    assert status == 200 and first["new_requests"] > 0 and first["messages"]
    assert all("approved or rejected in the HR system" in m["text"] for m in first["messages"])
    second = call(demo, "POST", "/leave/notifications", {})[1]
    assert second["new_requests"] == 0 and second["messages"] == []
    # delivery failed in n8n: the requests are released and notified again by the next run
    released = call(demo, "POST", "/events/release", {"keys": first["event_keys"] + ["bad key"]})[1]
    assert released["released"] == len(first["event_keys"])
    assert call(demo, "POST", "/leave/notifications", {})[1]["new_requests"] == first["new_requests"]


def test_leave_event_is_validated_against_the_hr_data(demo):
    svc = demo.container()
    pending = svc.leave.dataframe().query("status == 'Pending'").iloc[0]["leave_id"]
    ok = call(demo, "POST", "/leave/notifications", {"mode": "event", "event": {"leave_id": pending}})[1]
    assert ok["new_requests"] == 1
    again = call(demo, "POST", "/leave/notifications", {"mode": "event", "event": {"leave_id": pending}})[1]
    assert again["duplicate"] is True and again["messages"] == []
    assert call(demo, "POST", "/leave/notifications", {"mode": "event", "event": {"leave_id": "LV9999"}})[0] == 404
    assert call(demo, "POST", "/leave/notifications", {"mode": "event",
                                                        "event": {"leave_id": "DROP TABLE"}})[0] == 422
    before = svc.leave.summary()
    assert svc.leave.summary() == before  # notifications never approve or reject


def test_onboarding_event_creates_tasks_once_and_no_employee(demo):
    svc = demo.container()
    emp = svc.employees.all()[0]
    count = len(svc.employees.all())
    body = {"mode": "event", "event": {"employee_id": emp.employee_id, "start_date": "2026-12-28"}}
    first = call(demo, "POST", "/onboarding", body)[1]
    assert first["new_joiners"] == 1 and first["messages"]
    tasks = demo.repo.tasks(employee_id=emp.employee_id)
    assert len(tasks) == 5
    again = call(demo, "POST", "/onboarding", body)[1]
    assert again["duplicate"] is True and len(demo.repo.tasks(employee_id=emp.employee_id)) == 5
    assert len(demo.container().employees.all()) == count
    assert call(demo, "POST", "/onboarding", {"mode": "event", "event": {"employee_id": "EMP9999"}})[0] == 404


@pytest.mark.parametrize("kind", ["daily", "weekly", "monthly", "leave"])
def test_summaries_use_python_figures(demo, kind):
    status, data = call(demo, "POST", "/summary", {"kind": kind})
    assert status == 200 and data["facts"] and data["explained"] is False
    if kind == "daily":
        svc = demo.container()
        s = svc.attendance.daily_summary(svc.attendance.reference_date())
        assert f"Late: {s.late}" in data["facts"]


def test_ai_may_explain_but_not_change_the_figures(demo, monkeypatch):
    svc = demo.container()
    monkeypatch.setattr(svc.ollama, "chat", lambda messages: "Attendance was steady today.")
    data = call(demo, "POST", "/summary", {"kind": "daily", "explain": True})[1]
    assert data["explained"] and "did not calculate" in data["messages"][0]["text"]
    plain = call(demo, "POST", "/summary", {"kind": "daily"})[1]
    assert data["facts"] == plain["facts"]

    def offline(messages):
        raise OllamaConnectionError("offline")

    monkeypatch.setattr(svc.ollama, "chat", offline)
    data = call(demo, "POST", "/summary", {"kind": "daily", "explain": True})[1]
    assert data["explained"] is False and data["messages"]  # the summary is still sent


def test_no_recipients_is_a_clean_success(tmp_path, data_dir):
    # E-mail is optional: with no recipients the run still computes its figures, sends nothing,
    # and records no warning (the n8n "Collect result" node marks it success, not skipped).
    app = AutomationApp(settings(tmp_path, data_dir, automation_notify_to=""))
    data = call(app, "POST", "/summary", {"kind": "leave"})[1]
    assert data["messages"] == [] and data["warnings"] == [] and data["summary"]


def test_department_recipients(tmp_path, data_dir):
    app = AutomationApp(settings(tmp_path, data_dir, automation_notify_by_department="Finance=fin@demo.test"))
    tasks = app.tasks()
    assert tasks.recipients("Finance") == ["fin@demo.test"] and tasks.recipients("Operations") == ["hr@demo.test"]


# ------------------------------------------------------------------------------------------- live mode
@pytest.fixture
def fake_hr(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(api, "DEFAULT_TRANSPORT", httpx.MockTransport(fake))
    for store in (api._cache, api._raw):
        store.clear()
    yield fake
    for store in (api._cache, api._raw):
        store.clear()


def test_live_mode_needs_a_service_account_and_never_uses_demo_data(tmp_path, data_dir, fake_hr):
    app = AutomationApp(settings(tmp_path, data_dir, data_source="api", hr_api_base_url="https://hr.test"))
    status, data = call(app, "POST", "/attendance/monitor", {}, mode="live")
    assert status == 503 and "AUTOMATION_HR_USERNAME" in data["error"]
    assert fake_hr.calls == []


def test_live_mode_reads_the_hr_api_with_the_service_account(tmp_path, data_dir, fake_hr):
    app = AutomationApp(settings(tmp_path, data_dir, data_source="api", hr_api_base_url="https://hr.test",
                                 automation_hr_username="emp0002", automation_hr_password=PASSWORD))
    status, data = call(app, "POST", "/attendance/monitor", {}, mode="live")
    assert status == 200 and data["data_mode"] == "live" and data["simulated"] is False
    assert fake_hr.logins == ["emp0002"]  # the normal HR login, with its role check
    assert data["counts"]["scheduled"] <= 3  # the fake HR API's employees, not the demo data
    assert not data["messages"] or not data["messages"][0]["subject"].startswith("[DEMO")


def test_live_mode_refuses_non_hr_service_account(tmp_path, data_dir, fake_hr):
    app = AutomationApp(settings(tmp_path, data_dir, data_source="api", hr_api_base_url="https://hr.test",
                                 automation_hr_username="emp0001", automation_hr_password=PASSWORD))
    status, data = call(app, "POST", "/summary", {"kind": "daily"}, mode="live")
    assert status == 502 and "does not have access" in data["error"]


# ------------------------------------------------------------------------------------------- HTTP server
def test_real_http_server_round_trip(demo):
    server = create_server(demo, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}/api/automation"
        assert httpx.get(f"{base}/health").json()["status"] == "ok"
        assert httpx.get(f"{base}/ping").status_code == 401
        r = httpx.post(f"{base}/summary", json={"kind": "leave"},
                       headers=AUTH | {"X-HR-Expected-Mode": "demo"}, timeout=60)
        assert r.status_code == 200 and r.json()["facts"]
        assert r.headers["Cache-Control"] == "no-store"
    finally:
        server.shutdown()
        server.server_close()


def test_dates_with_days_back(demo):
    data = call(demo, "POST", "/reports/attendance", {"period": "daily", "date": "2026-12-10", "days_back": 1})[1]
    assert data["start"] == data["end"] == (dt.date(2026, 12, 10) - dt.timedelta(days=1)).isoformat()


@pytest.mark.parametrize("raw,expected", [
    ('404 - "{\\"error\\": \\"Leave request LV9999 was not found in the HR data.\\"}"',
     "HTTP 404: Leave request LV9999 was not found in the HR data."),
    ('502 - "Bad gateway"', "HTTP 502: Bad gateway"),
    ("SMTP refused for kasun@company.lk", "SMTP refused for [e-mail]"),
    (None, None),
])
def test_n8n_errors_are_made_readable(raw, expected):
    from services.automation_api import _clean_error

    assert _clean_error(raw) == expected
