"""The automation workflows: one definition used by the app (page, triggers, permissions) and by
``automation/build_workflows.py`` (the importable n8n workflow files), so both always agree.

All times are Asia/Colombo (UTC+05:30, no daylight saving time).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from services.auth_service import HR_STAFF_ROLES

TIMEZONE_NAME = "Asia/Colombo"
TZ = ZoneInfo(TIMEZONE_NAME)
NAME_PREFIX = "HR Assistant - "
WEBHOOK_PREFIX = "hr-assistant-"


def now() -> dt.datetime:
    return dt.datetime.now(TZ)


@dataclass(frozen=True)
class Schedule:
    cron: str  # minute hour day-of-month month day-of-week (n8n Schedule Trigger, Asia/Colombo)
    description: str
    params: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ManualOption:
    """A choice offered when an HR user runs the workflow manually (e.g. report period)."""

    name: str
    label: str
    options: tuple[tuple[str, str], ...]  # (value, label)


@dataclass(frozen=True)
class WorkflowDef:
    key: str
    title: str
    category: str
    description: str
    purpose: str
    steps: tuple[str, ...]
    schedules: tuple[Schedule, ...] = ()
    webhook: bool = True  # can be started by the app (manual run) or an external event
    event_driven: bool = False  # the webhook also accepts events from other systems
    manual_roles: tuple[str, ...] = HR_STAFF_ROLES
    manual_option: ManualOption | None = None
    notifies: bool = True
    system: bool = False  # technical workflow (connectivity check), not counted as an HR workflow

    @property
    def n8n_name(self) -> str:
        return NAME_PREFIX + self.title

    @property
    def webhook_path(self) -> str:
        return WEBHOOK_PREFIX + self.key.replace("_", "-")

    @property
    def trigger_label(self) -> str:
        kinds = []
        if self.schedules:
            kinds.append("Schedule")
        if self.event_driven:
            kinds.append("Event webhook")
        if self.webhook:
            kinds.append("Manual (app)")
        return " + ".join(kinds)

    def can_run(self, roles: list[str] | None) -> bool:
        """roles=None: demo mode without login (simulated data only)."""
        return roles is None or bool(set(roles) & set(self.manual_roles))


WORKFLOWS: tuple[WorkflowDef, ...] = (
    WorkflowDef(
        key="attendance_monitor",
        title="Daily Attendance Monitoring",
        category="Attendance",
        description="Checks today's attendance and e-mails the HR team the late arrivals and the employees "
                    "who have not checked in.",
        purpose="Spot late arrivals and missing attendance early in the day, using the application's own "
                "attendance rules (the same figures as the Dashboard).",
        steps=("Schedule Trigger (weekdays 10:00) or manual run", "Register the run (duplicate check)",
               "Get today's attendance check from the HR Assistant", "Only if there is something to report",
               "E-mail the HR team", "Record the result"),
        schedules=(Schedule("0 10 * * 1-5", "Weekdays at 10:00"),),
    ),
    WorkflowDef(
        key="attendance_report",
        title="Attendance Report Generation",
        category="Reports",
        description="Builds the daily, weekly or monthly attendance Excel report with the existing report "
                    "generator and e-mails it to the HR team.",
        purpose="Deliver the standard attendance reports without anyone having to open the app.",
        steps=("Schedule Trigger or manual run", "Register the run (duplicate check)",
               "Generate the Excel report in the HR Assistant (Pandas + OpenPyXL)", "Download the file",
               "E-mail it with the report attached", "Record the result"),
        schedules=(Schedule("30 18 * * 1-5", "Daily report - weekdays at 18:30", {"period": "daily"}),
                   Schedule("45 18 * * 5", "Weekly report - Fridays at 18:45", {"period": "weekly"}),
                   Schedule("0 7 1 * *", "Monthly report (previous month) - 1st of the month at 07:00",
                            {"period": "monthly", "days_back": 1})),
        manual_option=ManualOption("period", "Report period",
                                   (("daily", "Daily (today)"), ("weekly", "Weekly (this week)"),
                                    ("monthly", "Monthly (this month)"))),
    ),
    WorkflowDef(
        key="leave_notifications",
        title="Leave Request Notifications",
        category="Leave",
        description="Tells the responsible HR officers about newly submitted leave requests. It only "
                    "notifies - approving or rejecting stays in the HR system.",
        purpose="Make sure new leave requests are seen quickly. Each request is notified once.",
        steps=("Event webhook (leave.submitted) or a check every 15 minutes", "Register the run",
               "Validate the event and read the request from the HR data", "Skip requests already notified",
               "E-mail the responsible HR officers", "Record the result"),
        schedules=(Schedule("*/15 8-18 * * 1-5", "Every 15 minutes, weekdays 08:00-18:59",
                            {"mode": "scan"}),),
        event_driven=True,
        manual_roles=("System Administrator", "HR Manager", "HR Officer", "HR Portal Operating Officer"),
    ),
    WorkflowDef(
        key="onboarding",
        title="Employee Onboarding Notifications",
        category="Onboarding",
        description="Creates the onboarding checklist for new employees, notifies HR and sends reminders for "
                    "tasks that are due. Employee records are never created or changed.",
        purpose="Nobody forgets the first-week tasks for a new joiner.",
        steps=("Event webhook (employee.onboarding) or a daily check", "Register the run",
               "Validate the employee in the HR data", "Create the onboarding tasks once",
               "E-mail HR about new joiners and due tasks", "Record the result"),
        schedules=(Schedule("0 9 * * 1-5", "Weekdays at 09:00 (new joiners and reminders)", {"mode": "scan"}),),
        event_driven=True,
        manual_roles=("System Administrator", "HR Manager", "HR Officer"),
    ),
    WorkflowDef(
        key="hr_summary",
        title="HR Summary Notifications",
        category="Summaries",
        description="Sends periodic HR summaries: daily attendance, weekly overview, monthly employee "
                    "statistics and leave requests. Every figure is calculated in Python; the local AI model "
                    "may add a short explanation.",
        purpose="Keep HR management informed with the same numbers the application shows.",
        steps=("Schedule Trigger or manual run", "Register the run",
               "Calculate the summary in the HR Assistant (optional AI explanation)", "E-mail HR management",
               "Record the result"),
        schedules=(Schedule("45 17 * * 1-5", "Daily attendance summary - weekdays at 17:45",
                            {"kind": "daily", "explain": True}),
                   Schedule("0 17 * * 5", "Weekly attendance overview - Fridays at 17:00", {"kind": "weekly"}),
                   Schedule("30 7 1 * *", "Monthly employee statistics (previous month) - 1st at 07:30",
                            {"kind": "monthly", "days_back": 1}),
                   Schedule("0 9 * * 1", "Leave request summary - Mondays at 09:00", {"kind": "leave"})),
        manual_option=ManualOption("kind", "Summary",
                                   (("daily", "Daily attendance"), ("weekly", "Weekly overview"),
                                    ("monthly", "Monthly statistics"), ("leave", "Leave requests"))),
    ),
    WorkflowDef(
        key="connectivity_check",
        title="Connectivity Check",
        category="System",
        description="Answers the app's webhook test and calls the automation API back, proving both "
                    "directions work. Sends no e-mail and touches no HR data.",
        purpose="Used by Settings > Test webhook.",
        steps=("Webhook from the app", "Call the automation API (/ping)", "Answer the app"),
        notifies=False,
        system=True,
    ),
)
WORKFLOW_BY_KEY = {w.key: w for w in WORKFLOWS}
WORKFLOW_BY_NAME = {w.n8n_name: w for w in WORKFLOWS}


# --------------------------------------------------------------------------- cron (next run)
def _field(spec: str, lo: int, hi: int) -> set[int]:
    values: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = int(step_s)
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = b = int(part)
        values.update(range(a, b + 1, step))
    return values


def next_run(cron: str, after: dt.datetime) -> dt.datetime | None:
    """Next time a five-field cron expression fires after ``after`` (Asia/Colombo)."""
    minute, hour, dom, month, dow = cron.split()
    mins, hours = _field(minute, 0, 59), _field(hour, 0, 23)
    doms, months = _field(dom, 1, 31), _field(month, 1, 12)
    dows = {d % 7 for d in _field(dow, 0, 7)}  # 0 and 7 = Sunday
    t = after.astimezone(TZ).replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    for _ in range(400):  # days
        cron_dow = (t.weekday() + 1) % 7
        if dom != "*" and dow != "*":  # standard cron: either field may match
            day_ok = t.month in months and (t.day in doms or cron_dow in dows)
        else:
            day_ok = t.month in months and t.day in doms and cron_dow in dows
        if day_ok:
            for h in sorted(hours):
                if h < t.hour:
                    continue
                for m in sorted(mins):
                    if h == t.hour and m < t.minute:
                        continue
                    return t.replace(hour=h, minute=m)
        t = (t + dt.timedelta(days=1)).replace(hour=0, minute=0)
    return None


def next_scheduled(wf: WorkflowDef, after: dt.datetime | None = None) -> tuple[dt.datetime, Schedule] | None:
    after = after or now()
    times = [(next_run(s.cron, after), s) for s in wf.schedules]
    times = [(t, s) for t, s in times if t]
    return min(times, key=lambda x: x[0]) if times else None
