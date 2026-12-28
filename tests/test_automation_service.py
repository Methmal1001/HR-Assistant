"""Workflow automation service (app -> n8n): disabled mode, authorised triggers, history, schedules."""

import datetime as dt

import httpx
import pytest

from config.settings import Settings
from fake_n8n import API_KEY, WEBHOOK_SECRET, FakeN8n
from models.automation import RunFinishRequest, RunStartRequest
from repositories.automation_repository import AutomationRepository
from services import automation_catalog as catalog
from services.automation_service import AutomationError, AutomationPermissionError, AutomationService
from services.n8n_client import N8nClient

NOW = dt.datetime(2026, 12, 28, 9, 30, tzinfo=catalog.TZ)


def make(tmp_path, fake=None, enabled=True, mode="json", **kw):
    settings = Settings(data_source=mode, n8n_enabled=enabled, n8n_base_url="http://n8n.test",
                        n8n_api_key=API_KEY, n8n_webhook_secret=WEBHOOK_SECRET, automation_state_dir=tmp_path, **kw)
    repo = AutomationRepository(tmp_path, settings.data_mode)
    client = N8nClient("http://n8n.test", api_key=API_KEY, webhook_secret=WEBHOOK_SECRET, backoff=0,
                       transport=httpx.MockTransport(fake or FakeN8n()))
    return AutomationService(settings, repo, client, clock=lambda: NOW), repo


def test_disabled_integration_makes_no_calls(tmp_path):
    fake = FakeN8n()
    svc, _ = make(tmp_path, fake, enabled=False)
    snap = svc.snapshot()
    assert not svc.enabled and snap.status.label == "Disabled" and fake.requests == []
    assert all(v.status_label == "Unknown" for v in snap.workflows)
    with pytest.raises(AutomationError, match="turned off"):
        svc.trigger("attendance_monitor", "Tester", None)


def test_snapshot_reads_status_and_workflows(tmp_path):
    svc, _ = make(tmp_path, FakeN8n(imported=["attendance_monitor", "attendance_report", "hr_summary"],
                                    inactive=("hr_summary",)))
    snap = svc.snapshot()
    assert snap.status.reachable and snap.status.api_key_ok and snap.status.label == "Connected"
    labels = {v.definition.key: v.status_label for v in snap.workflows}
    assert labels["attendance_monitor"] == "Active" and labels["hr_summary"] == "Inactive"
    assert labels["onboarding"] == "Not imported"
    k = svc.kpis(snap)
    assert k == {"total": 5, "active": 2, "inactive": 3, "success": 0, "failed": 0, "last": None}
    assert snap.status.last_success == NOW


def test_n8n_offline_does_not_break(tmp_path):
    svc, repo = make(tmp_path, FakeN8n(down=True))
    snap = svc.snapshot()
    assert snap.status.label == "Offline" and snap.status.errors
    assert len(snap.workflows) == len(catalog.WORKFLOWS)
    assert repo.get_value("n8n_last_error")


def test_authorised_manual_run_is_queued_and_sent(tmp_path):
    fake = FakeN8n()
    svc, repo = make(tmp_path, fake)
    run = svc.trigger("attendance_report", "Sanduni (emp0002)", ["Employee", "HR Manager"], {"period": "weekly"})
    assert run.status == "queued" and repo.get_run(run.request_id).triggered_by == "Sanduni (emp0002)"
    [hook] = fake.webhooks
    assert hook["path"] == "hr-assistant-attendance-report" and hook["request_id"] == run.request_id
    body = hook["body"]
    assert body["params"] == {"period": "weekly"} and body["data_mode"] == "demo"
    assert set(body) == {"request_id", "workflow", "trigger", "triggered_by", "data_mode", "environment", "params",
                         "sent_at"}  # no employee data


def test_event_workflows_are_only_asked_to_scan(tmp_path):
    fake = FakeN8n()
    svc, _ = make(tmp_path, fake)
    svc.trigger("leave_notifications", "HR", ["HR Officer"], {"event": {"leave_id": "LV0001"}})
    assert fake.webhooks[-1]["body"]["params"] == {"mode": "scan"}  # the app never invents events


@pytest.mark.parametrize("key,roles", [
    ("onboarding", ["HR Portal Operating Officer"]),
    ("attendance_monitor", ["Employee"]),
])
def test_roles_are_checked_before_anything_is_sent(tmp_path, key, roles):
    fake = FakeN8n()
    svc, repo = make(tmp_path, fake)
    with pytest.raises(AutomationPermissionError):
        svc.trigger(key, "Someone", roles)
    assert fake.webhooks == [] and repo.list_runs() == []


def test_invalid_option_and_system_workflow_are_refused(tmp_path):
    svc, _ = make(tmp_path)
    with pytest.raises(AutomationError, match="Invalid option"):
        svc.trigger("attendance_report", "HR", None, {"period": "yearly"})
    with pytest.raises(AutomationError, match="cannot be started"):
        svc.trigger("connectivity_check", "HR", None)


def test_trigger_failure_is_recorded(tmp_path):
    svc, repo = make(tmp_path, FakeN8n(down=True))
    with pytest.raises(AutomationError, match="not reachable"):
        svc.trigger("attendance_monitor", "HR", None)
    [run] = repo.list_runs()
    assert run.status == "failed" and "not reachable" in run.error


def test_history_merges_results_and_marks_stale_runs(tmp_path):
    executions = [
        {"id": "41", "workflowId": "wf1", "status": "error", "finished": True, "mode": "trigger",
         "startedAt": "2026-12-28T02:00:00.000Z", "stoppedAt": "2026-12-28T02:00:05.000Z"},
        {"id": "42", "workflowId": "wf1", "status": "success", "finished": True, "mode": "trigger",
         "startedAt": "2026-12-28T03:00:00.000Z", "stoppedAt": "2026-12-28T03:00:02.000Z"},
    ]
    svc, repo = make(tmp_path, FakeN8n(executions=executions))
    repo.start_run(RunStartRequest(request_id="sched-attendance_monitor-42", workflow="attendance_monitor",
                                   n8n_execution_id="42"), NOW - dt.timedelta(minutes=5))
    repo.finish_run(RunFinishRequest(request_id="sched-attendance_monitor-42", workflow="attendance_monitor",
                                     status="success", summary="3 late"), NOW - dt.timedelta(minutes=4))
    svc.trigger("hr_summary", "HR", None)
    repo._db  # noqa: B018
    with repo._db() as con:  # a trigger n8n never picked up, 2 hours ago
        con.execute("UPDATE runs SET started_at = ? WHERE workflow = 'hr_summary'",
                    ((NOW - dt.timedelta(hours=2)).isoformat(),))
    runs = svc.snapshot().runs
    by_exec = {r.n8n_execution_id: r for r in runs}
    assert by_exec["41"].source == "n8n" and by_exec["41"].status == "failed"  # never reported back
    assert by_exec["42"].source == "app" and by_exec["42"].summary == "3 late"  # not listed twice
    stale = next(r for r in runs if r.workflow == "hr_summary")
    assert stale.status == "failed" and "did not start" in stale.error

    df = svc.history_frame(runs)
    assert set(df["Status"]) == {"Success", "Failed"}
    only_failed = svc.filter_history(df, statuses=["Failed"])
    assert len(only_failed) == 2
    assert len(svc.filter_history(df, workflows=["hr_summary"])) == 1
    assert svc.filter_history(df, start=dt.date(2026, 12, 29)).empty


def test_webhook_round_trip(tmp_path):
    svc, _ = make(tmp_path, FakeN8n())
    answer, seconds = svc.test_webhook("HR")
    assert answer.ok and answer.n8n_to_app and seconds >= 0
    svc2, _ = make(tmp_path, FakeN8n(ping_reaches_app=False))
    assert svc2.test_webhook("HR")[0].n8n_to_app is False


def test_onboarding_tasks_can_be_completed_by_hr_only(tmp_path):
    svc, repo = make(tmp_path)
    repo.add_tasks("EMP0001", [("Collect documents", "HR", dt.date(2026, 12, 28))])
    [task] = svc.onboarding_tasks()
    with pytest.raises(AutomationPermissionError):
        svc.set_task_done(task.id, True, "Op", ["HR Portal Operating Officer"])
    svc.set_task_done(task.id, True, "Sanduni", ["HR Manager"])
    assert svc.onboarding_tasks()[0].done and svc.onboarding_tasks(pending_only=True) == []


def test_errors_are_cleaned_for_display(tmp_path):
    from services.automation_service import clean_text

    text = clean_text("SMTP refused for kasun@company.lk with token " + "x" * 40)
    assert "kasun@company.lk" not in text and "x" * 40 not in text


@pytest.mark.parametrize("cron,after,expected", [
    ("0 10 * * 1-5", "2026-12-26T12:00", "2026-12-28T10:00"),  # Saturday -> Monday
    ("0 10 * * 1-5", "2026-12-28T09:59", "2026-12-28T10:00"),
    ("0 10 * * 1-5", "2026-12-28T10:00", "2026-12-29T10:00"),
    ("*/15 8-18 * * 1-5", "2026-12-28T18:50", "2026-12-29T08:00"),
    ("0 7 1 * *", "2026-12-28T09:00", "2027-01-01T07:00"),
    ("45 18 * * 5", "2026-12-28T09:00", "2027-01-01T18:45"),
])
def test_next_run(cron, after, expected):
    nxt = catalog.next_run(cron, dt.datetime.fromisoformat(after).replace(tzinfo=catalog.TZ))
    assert nxt.replace(tzinfo=None) == dt.datetime.fromisoformat(expected)


def test_catalog_is_consistent():
    keys = [w.key for w in catalog.WORKFLOWS]
    assert len(set(keys)) == len(keys) == 6
    assert len({w.webhook_path for w in catalog.WORKFLOWS}) == 6
    for wf in catalog.WORKFLOWS:
        for s in wf.schedules:
            catalog.next_run(s.cron, NOW)
        if wf.manual_option:
            assert wf.manual_option.options
