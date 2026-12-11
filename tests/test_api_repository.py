"""HR API data source (DATA_SOURCE=api), tested against a fake API - no network or backend needed."""

import datetime as dt

import httpx
import pytest

import repositories.api_repository as api
from config.settings import Settings
from fake_hr_api import PASSWORD, FakeApi
from models import AttendanceStatus, EmploymentStatus, LeaveStatus, LeaveType
from repositories.api_repository import (HRApiClient, HRApiError, SessionExpiredError, create_api_repositories,
                                         load_snapshot, new_client)
from services.container import build_container


def _settings(tmp_path, **kw):
    base = dict(data_source="api", hr_api_base_url="https://hr.test", hr_api_cache_seconds=300,
                chat_history_dir=tmp_path / "chats", demo_data_auto_refresh=False)
    return Settings(**(base | kw))


def _client(fake, username="sysadmin"):
    client = HRApiClient("https://hr.test", transport=httpx.MockTransport(fake))
    client.sign_in(username, PASSWORD)
    return client


@pytest.fixture(autouse=True)
def _clean_cache():
    for store in (api._cache, api._raw):
        store.clear()
    yield
    for store in (api._cache, api._raw):
        store.clear()


def test_api_data_is_mapped_to_app_models(tmp_path):
    fake = FakeApi()
    repos = create_api_repositories(_settings(tmp_path), _client(fake), "sysadmin")
    emps = {e.employee_id: e for e in repos.employees.get_all()}
    assert emps["EMP0001"].full_name == "Kasun Perera" and emps["EMP0001"].joining_date == dt.date(2015, 9, 23)
    assert emps["EMP0002"].employment_status == EmploymentStatus.CONTRACT and emps["EMP0002"].manager_id == "EMP0001"
    assert emps["EMP0003"].employment_status == EmploymentStatus.RESIGNED

    att = {(a.employee_id, a.date): a for a in repos.attendance.get_all()}
    assert ("EMP0001", dt.date(2026, 12, 9)) not in att  # holiday skipped
    late = att[("EMP0002", dt.date(2026, 12, 7))]
    assert late.status == AttendanceStatus.LATE and late.minutes_late == 25 and late.work_hours == pytest.approx(7.58)
    missing_out = att[("EMP0001", dt.date(2026, 12, 8))]
    assert missing_out.status == AttendanceStatus.PRESENT and missing_out.check_out is None
    assert missing_out.source_status == "Missing Out-Time"
    assert att[("EMP0002", dt.date(2026, 12, 9))].status == AttendanceStatus.ON_LEAVE
    # duplicate punch merged: earliest check-in, latest check-out
    merged = att[("EMP0001", dt.date(2026, 12, 7))]
    assert merged.check_in == dt.time(8, 40) and merged.check_out == dt.time(18, 10)
    assert sum(1 for a in repos.attendance.get_all() if a.date == dt.date(2026, 12, 7)) == 2

    leaves = {lv.leave_id: lv for lv in repos.leave.get_all()}
    assert set(leaves) == {"LV0005", "LV0006"}  # cancelled request left out
    assert leaves["LV0005"].leave_type == LeaveType.MEDICAL and leaves["LV0005"].reviewed_on == dt.date(2026, 12, 8)
    assert leaves["LV0006"].status == LeaveStatus.PENDING and leaves["LV0006"].reviewed_on is None
    assert fake.writes == 0  # read-only


def test_whole_app_runs_on_api_data(tmp_path):
    settings = _settings(tmp_path)
    repos = create_api_repositories(settings, _client(FakeApi()), "sysadmin")
    svc = build_container(settings, repositories=repos, clock=lambda: dt.datetime(2026, 12, 11, 10, 0))
    # live calendar: "today" is the real date; nobody has a record yet, so everyone is "Not Checked In"
    assert svc.attendance.reference_date() == dt.date(2026, 12, 11)
    today = svc.attendance.daily_summary(dt.date(2026, 12, 11))
    assert today.scheduled == 2 and today.not_checked_in == 2  # EMP0003 resigned
    assert svc.attendance.last_record_date == dt.date(2026, 12, 10)
    assert dt.date(2026, 12, 25) in svc.repositories.holidays
    assert svc.employees.headcount()["current"] == 2
    assert svc.ai.resolve_departments("Who works in the Sales and Marketing department?") == ["Sales and Marketing"]
    assert svc.ai.resolve_departments("Show the people in procurement") == ["Procurement"]
    assert svc.ai.resolve_departments("Open leave management") == []
    ctx = svc.ai.build_context("Give me today's attendance summary.")
    assert "come from the HR system" in ctx.facts and "11 December 2026 (the real current date)" in ctx.facts
    assert "not received any attendance punches for today" in ctx.facts
    from services.report_service import ReportRequest, ReportType
    report = svc.reports.generate(ReportRequest(ReportType.MONTHLY, dt.date(2026, 12, 1), dt.date(2026, 12, 10)))
    assert report.row_count == 3 and svc.reports.to_excel(report)[:2] == b"PK"
    svc.leave.demo_approve("LV0006")  # changes this session's copy only
    assert svc.leave.dataframe().set_index("leave_id").loc["LV0006", "status"] == "Approved"


def test_cache_is_per_user_and_checks_the_session(tmp_path):
    fake = FakeApi()
    client = _client(fake)
    first = load_snapshot(client, "sysadmin", 300)
    n = len(fake.calls)
    assert load_snapshot(client, "sysadmin", 300) is first
    assert fake.calls[n:] == ["GET /api/auth/me"]  # cached data, but the session is still checked
    # another user downloads with their own session
    other = _client(fake, "emp0002")
    assert load_snapshot(other, "emp0002", 300) is not first
    # an expired session never gets the cached data
    fake.expire_all()
    with pytest.raises(SessionExpiredError):
        load_snapshot(client, "sysadmin", 300)


def test_incremental_reload_reuses_details(tmp_path):
    fake = FakeApi()
    client = _client(fake)
    load_snapshot(client, "sysadmin", 300)
    n = len(fake.calls)
    load_snapshot(client, "sysadmin", 300, force=True)
    reload_calls = fake.calls[n:]
    assert not any(c.startswith("GET /api/employees/") for c in reload_calls)  # details reused
    assert len(reload_calls) < n


def test_requests_need_a_signed_in_session():
    client = HRApiClient("https://hr.test", transport=httpx.MockTransport(FakeApi()))
    with pytest.raises(SessionExpiredError):
        client.get("/api/shifts")


def test_missing_base_url(tmp_path):
    with pytest.raises(HRApiError, match="HR_API_BASE_URL"):
        new_client(_settings(tmp_path, hr_api_base_url=None))


def test_rate_limit_is_waited_out():
    fake = FakeApi()
    client = _client(fake)
    fake.rate_limit_left = 2
    waits = []
    client._sleep = waits.append
    assert client.get("/api/shifts")[0]["name"] == "Standard Day"
    assert waits == [1.0, 1.0]


def test_rate_limit_gives_up_with_message():
    fake = FakeApi()
    client = _client(fake)
    fake.rate_limit_left = 1000
    client._sleep = lambda s: None
    with pytest.raises(HRApiError, match="rate limit"):
        client.get("/api/shifts")


def test_unreachable_api():
    def refuse(request):
        raise httpx.ConnectError("refused")

    client = HRApiClient("https://hr.test", transport=httpx.MockTransport(refuse))
    with pytest.raises(HRApiError, match="Cannot connect"):
        client.sign_in("sysadmin", PASSWORD)
