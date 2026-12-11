"""HR API gateway, AI look-up tools and the "add manual attendance" chat action, against a fake HR API."""

import datetime as dt
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

import repositories.api_repository as api
from config.settings import Settings
from fake_hr_api import PASSWORD, FakeApi
from services.api_tools import detect_tools, flatten
from services.attendance_action import is_cancel, parse_any_date, parse_remarks, parse_times, wants_add_attendance
from services.auth_service import sign_in
from services.container import build_container
from services.hr_api_service import AttendanceEntry, PermissionDeniedError, ValidationFailedError

ROOT = Path(__file__).resolve().parent.parent
TODAY = dt.date(2026, 12, 11)


@pytest.fixture
def fake(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(api, "DEFAULT_TRANSPORT", httpx.MockTransport(fake))
    for store in (api._cache, api._raw):
        store.clear()
    yield fake
    for store in (api._cache, api._raw):
        store.clear()


def _settings(tmp_path):
    return Settings(data_source="api", hr_api_base_url="https://hr.test", chat_history_dir=tmp_path / "chats",
                    demo_data_auto_refresh=False, ollama_base_url="http://127.0.0.1:9")


def _svc(tmp_path, username="emp0002"):
    settings = _settings(tmp_path)
    return build_container(settings, user=sign_in(settings, username, PASSWORD))


# --------------------------------------------------------------------------------------- parsing
@pytest.mark.parametrize("text,cin,cout", [
    ("in 08:30 out 17:30", "08:30", "17:30"),
    ("from 8.15 to 5.40", "08:15", "17:40"),
    ("clocked in at 9:05am and left at 6pm", "09:05", "18:00"),
    ("arrived 08:45", "08:45", None),
    ("out time 17:10", None, "17:10"),
    ("on 11 Dec for 3 days", None, None),  # bare numbers are not times
])
def test_parse_times(text, cin, cout):
    got = parse_times(text)
    assert [t.strftime("%H:%M") if t else None for t in got] == [cin, cout]


@pytest.mark.parametrize("text,expected", [
    ("today", TODAY),
    ("yesterday", TODAY - dt.timedelta(days=1)),
    ("tomorrow", TODAY + dt.timedelta(days=1)),
    ("on 10 Dec", dt.date(2026, 12, 10)),
    ("Dec 9th 2026", dt.date(2026, 12, 9)),
    ("08/12/2026", dt.date(2026, 12, 8)),  # day first
])
def test_parse_any_date(text, expected):
    assert parse_any_date(text, TODAY) == expected


def test_request_detection():
    assert wants_add_attendance("Add attendance for EMP0012 today in 08:30")
    assert wants_add_attendance("please record a manual entry for Kasun")
    assert wants_add_attendance("mark Nimal present yesterday from 8:30 to 17:00")
    assert not wants_add_attendance("Who is absent today?")
    assert not wants_add_attendance("Show attendance for December")
    assert is_cancel("cancel") and is_cancel("No, forget it") and not is_cancel("in 08:30")
    assert parse_remarks("in 8:30 remarks: forgot the card") == "forgot the card"


# --------------------------------------------------------------------------------------- gateway
def test_preview_saves_nothing_and_create_saves_once(fake, tmp_path):
    svc = _svc(tmp_path)
    entry = AttendanceEntry("EMP0002", dt.date(2026, 12, 10), dt.time(9, 20), dt.time(18, 0), "Card reader down")
    preview = svc.api.preview_attendance(entry)
    assert preview.ok and preview.status == "Late" and preview.employee_code == "EMP0002"
    assert ("Clock-in", "09:20 AM") in preview.rows() and ("Work time", "7h 40m") in preview.rows()
    assert fake.created == []

    record = svc.api.create_attendance(entry)
    assert record["id"] and len(fake.created) == 1 and fake.created[0]["remarks"] == "Card reader down"

    with pytest.raises(ValidationFailedError, match="already has an attendance record"):
        svc.api.create_attendance(entry)  # the API refuses a second record for the same day
    assert len(fake.created) == 1


def test_preview_reports_api_rules(fake, tmp_path):
    svc = _svc(tmp_path)
    preview = svc.api.preview_attendance(AttendanceEntry("EMP0001", dt.date(2099, 1, 1), dt.time(9), dt.time(8)))
    assert not preview.ok
    assert "The date is in the future." in preview.errors
    assert "The out-time must be after the in-time." in preview.errors


def test_admin_endpoints_need_system_administrator(fake, tmp_path):
    hr = _svc(tmp_path)
    assert "users" not in {e.key for e in hr.api.available()}
    with pytest.raises(PermissionDeniedError):
        hr.api.read("users")
    admin = _svc(tmp_path, "sysadmin")
    assert {e.key for e in admin.api.available()} >= {"users", "roles", "audit", "settings"}
    assert {r["username"] for r in admin.api.read("users")} >= {"sysadmin", "emp0002"}


# --------------------------------------------------------------------------------------- AI tools
def test_detect_tools():
    assert detect_tools("What is the net salary of Kasun?") == ["payroll"]
    assert "policies" in detect_tools("What does the leave policy say?")
    assert "users" not in detect_tools("Which users are absent today?")  # "users" alone is too vague
    assert detect_tools("Who is absent today?") == []


def test_flatten_nested_employee_and_dates():
    df = flatten([{"id": 1, "employee": {"code": "EMP0001", "name": "Kasun", "department": "IT"},
                   "startDate": "2026-12-01", "roles": ["A", "B"]}])
    assert list(df.columns) == ["Employee", "Code", "Department", "Start Date", "Roles"]
    assert df.iloc[0]["Start Date"] == "01 Dec 2026" and df.iloc[0]["Roles"] == "A, B"


def test_tools_read_payroll_and_only_quote_approved_policies(fake, tmp_path):
    svc = _svc(tmp_path)
    [payroll] = svc.ai.api_tools.run("Show the payroll net salary")
    assert "total net LKR 451,400.00" in payroll.facts and list(payroll.table["Code"]) == ["EMP0001", "EMP0002"]

    [leave] = svc.ai.api_tools.run("What does the leave policy say?")
    assert "14 days of annual leave" in leave.facts
    [draft] = svc.ai.api_tools.run("Explain the remote work policy")
    assert "SECRET DRAFT TEXT" not in draft.facts and "not approved" in draft.facts


def test_tools_report_missing_permission(fake, tmp_path):
    svc = _svc(tmp_path)
    [result] = svc.ai.api_tools.run("List the locked user accounts")
    assert result.facts.startswith("ACCESS:")


def test_context_includes_live_api_facts(fake, tmp_path):
    svc = _svc(tmp_path)
    context = svc.ai.build_context("What is the net salary of Kasun Perera?")
    text = context if isinstance(context, str) else str(context)
    assert "326,000" in text or "326000" in text


# --------------------------------------------------------------------------------------- action plan
def test_plan_complete_request_is_previewed(fake, tmp_path):
    svc = _svc(tmp_path)
    plan = svc.actions.plan("Add attendance for EMP0002 on 10 Dec 2026 in 08:45 out 17:30 remarks: forgot card")
    assert plan.ready and plan.entry.employee == "EMP0002"
    assert plan.entry.in_time == dt.time(8, 45) and plan.entry.out_time == dt.time(17, 30)
    assert plan.entry.remarks == "forgot card" and "not saved" in plan.message
    assert fake.created == []


def test_plan_asks_for_missing_times_and_never_invents_them(fake, tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    # a model that makes values up: they must not be used
    monkeypatch.setattr(svc.actions, "_llm_extract", lambda text: {
        "employee": "Kasun Perera", "date": "2026-12-03", "clock_in": "08:00", "clock_out": "17:00", "remarks": "x"})
    plan = svc.actions.plan("add attendance for Kasun Perera")
    assert not plan.ready and plan.preview is None
    assert "clock-in and/or clock-out time" in plan.message


def test_plan_unknown_employee_and_future_date(fake, tmp_path):
    svc = _svc(tmp_path)
    assert "couldn't find employee EMP0999" in svc.actions.plan("add attendance for EMP0999 in 08:30").message
    plan = svc.actions.plan("Add attendance for EMP0002 tomorrow in 8:30")
    assert not plan.ready and "future" in plan.message


# --------------------------------------------------------------------------------------- chat (app)
def _chat_script(root):
    import sys

    sys.path.insert(0, root)
    from frontend.ai_assistant import render_ai_assistant

    render_ai_assistant()


@pytest.fixture
def chat_app(fake, monkeypatch, tmp_path):
    from config.settings import get_settings

    monkeypatch.setenv("DATA_SOURCE", "api")
    monkeypatch.setenv("HR_API_BASE_URL", "https://hr.test")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("CHAT_HISTORY_DIR", str(tmp_path / "chats"))
    get_settings.cache_clear()
    at = AppTest.from_function(_chat_script, args=(str(ROOT),), default_timeout=90)
    at.session_state["auth_user"] = sign_in(get_settings(), "emp0002", PASSWORD)
    yield at.run()
    get_settings.cache_clear()


def _ask(at, text):
    at.chat_input[0].set_value(text).run()
    assert not at.exception, at.exception


def _buttons(at, prefix):
    return [b for b in at.button if (b.key or "").startswith(prefix)]


def test_chat_adds_attendance_only_after_confirmation(chat_app, fake):
    at = chat_app
    _ask(at, "Add attendance for EMP0002 on 10 Dec 2026 in 08:45 out 17:30")
    assert fake.created == []  # nothing saved yet
    assert len(_buttons(at, "act_ok_")) == 1
    _buttons(at, "act_ok_")[0].click().run()
    assert not at.exception, at.exception
    assert len(fake.created) == 1 and fake.created[0]["employee"]["code"] == "EMP0002"
    assert not _buttons(at, "act_ok_")  # one use only
    conv = at.session_state["chat_active_conversation"]
    assert conv.messages[1].action.status == "saved"
    assert conv.messages[-1].content.startswith("Saved.")


def test_chat_cancel_saves_nothing(chat_app, fake):
    at = chat_app
    _ask(at, "Add attendance for EMP0002 on 10 Dec 2026 in 08:45 out 17:30")
    _buttons(at, "act_no_")[0].click().run()
    assert not at.exception
    assert fake.created == [] and not _buttons(at, "act_ok_")
    assert at.session_state["chat_active_conversation"].messages[1].action.status == "cancelled"


def test_chat_asks_for_missing_details_then_continues(chat_app, fake):
    at = chat_app
    _ask(at, "Add attendance for EMP0002 on 10 Dec 2026")
    assert "clock-in and/or clock-out" in at.session_state["chat_active_conversation"].messages[-1].content
    _ask(at, "in 08:30 out 17:15")
    assert len(_buttons(at, "act_ok_")) == 1
    assert fake.created == []


# --------------------------------------------------------------------------------------- pages (app)
def _page_script(root, target):
    import importlib
    import sys

    sys.path.insert(0, root)
    module, func = target.split(":")
    getattr(importlib.import_module(module), func)()


def _page(target, username="emp0002"):
    from config.settings import get_settings

    at = AppTest.from_function(_page_script, args=(str(ROOT), target), default_timeout=90)
    at.session_state["auth_user"] = sign_in(get_settings(), username, PASSWORD)
    return at.run()


@pytest.fixture
def api_pages(fake, monkeypatch, tmp_path):
    from config.settings import get_settings

    monkeypatch.setenv("DATA_SOURCE", "api")
    monkeypatch.setenv("HR_API_BASE_URL", "https://hr.test")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("CHAT_HISTORY_DIR", str(tmp_path / "chats"))
    get_settings.cache_clear()
    yield fake
    get_settings.cache_clear()


def test_attendance_page_manual_entry_preview_then_save(api_pages):
    fake = api_pages
    at = _page("frontend.attendance:render_attendance")
    assert not at.exception, at.exception
    at.selectbox(key="att_entry_emp").select("EMP0002")
    at.date_input(key="att_entry_day").set_value(dt.date(2026, 12, 10))
    at.time_input(key="att_entry_in").set_value(dt.time(8, 30))
    at.time_input(key="att_entry_out").set_value(dt.time(17, 15))
    next(b for b in at.button if b.label == "Check entry").click().run()
    assert not at.exception, at.exception
    assert fake.created == []  # preview only
    at.button(key="att_entry_save").click().run()
    assert not at.exception, at.exception
    assert len(fake.created) == 1 and fake.created[0]["inTime"] == "08:30:00"
    assert at.success and "Saved attendance record" in at.success[0].value


def test_attendance_page_refused_entry_cannot_be_saved(api_pages):
    at = _page("frontend.attendance:render_attendance")
    at.selectbox(key="att_entry_emp").select("EMP0001")
    at.date_input(key="att_entry_day").set_value(dt.date(2026, 12, 8))  # already has a record
    at.time_input(key="att_entry_in").set_value(dt.time(8, 30))
    next(b for b in at.button if b.label == "Check entry").click().run()
    assert not at.exception
    assert not [b for b in at.button if b.key == "att_entry_save"]
    assert any("already has an attendance record" in m.value for m in at.markdown)


def test_hr_system_page_lists_data_and_hides_admin_areas(api_pages):
    at = _page("frontend.hr_system:render_hr_system")
    assert not at.exception, at.exception
    assert "Administration" not in at.selectbox(key="hrs_group").options
    at.selectbox(key="hrs_group").select("Policies").run()
    assert not at.exception
    assert list(at.dataframe[0].value["Title"]) == ["Leave Policy", "Remote Work Policy"]

    admin = _page("frontend.hr_system:render_hr_system", "sysadmin")
    assert "Administration" in admin.selectbox(key="hrs_group").options


def test_leave_page_has_no_demo_buttons_in_api_mode(api_pages):
    at = _page("frontend.leave_management:render_leave")
    assert not at.exception, at.exception
    assert not [b for b in at.button if "(demo)" in b.label]
