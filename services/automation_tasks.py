"""The HR operations n8n workflows ask for. Every figure comes from the existing services in the
``ServiceContainer`` (attendance rules, report generator, leave and employee data) - nothing is recalculated
here and nothing in the HR data is changed.

Each operation returns ``messages`` ready for n8n's e-mail node (recipients chosen here, by the app's own
rules), a ``summary`` with counts only (stored in the run log), and ``event_keys`` that n8n hands back if
the delivery fails, so the next run tries again.

Demo mode: every result is marked as simulated (fictional demonstration data).
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import replace
from pathlib import Path

from config.constants import NOT_CHECKED_IN
from config.settings import Settings
from models.automation import AttendanceReportRequest, LeaveRequestEvent, OnboardingEvent, SummaryRequest
from repositories.automation_repository import AutomationRepository
from services import automation_catalog as catalog
from services.ollama_service import OllamaError
from services.report_service import ReportRequest, ReportType
from utils.formatters import fmt_date, fmt_pct, fmt_time

logger = logging.getLogger(__name__)

DEMO_SUBJECT = "[DEMO - simulated data] "
DEMO_NOTICE = ("SIMULATED RESULT - fictional demonstration data, not real HR records.\n\n")
REPORT_DIR_NAME = "automation"
SAFE_FILE = re.compile(r"^[a-z0-9_.-]{5,120}\.xlsx$")
LEAVE_WINDOW_DAYS = 14  # pending requests applied in the last 14 days are checked for notification
ONBOARDING_WINDOW = (-7, 14)  # joiners from 7 days ago to 14 days ahead
# (title, owner, days relative to the joining date)
ONBOARDING_CHECKLIST = (
    ("Prepare workstation, e-mail and system accounts", "IT", -2),
    ("Collect employee documents (NIC, certificates, bank details)", "HR", 0),
    ("Company orientation and HR policy briefing", "HR", 0),
    ("EPF / ETF registration and payroll set-up", "Payroll", 3),
    ("Probation objectives agreed with the manager", "Manager", 7),
)


class TaskError(Exception):
    """Safe to show to n8n; ``status`` is the HTTP status the automation API answers with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class AutomationTasks:
    def __init__(self, svc, repo: AutomationRepository, settings: Settings, clock=catalog.now):
        self.svc = svc
        self.repo = repo
        self.settings = settings
        self.clock = clock

    # ------------------------------------------------------------------------------------------ helpers
    @property
    def demo(self) -> bool:
        return self.settings.data_mode == "demo"

    def today(self) -> dt.date:
        return self.svc.attendance.reference_date()

    def recipients(self, department: str | None = None) -> list[str]:
        """HR notification recipients: the department's HR contact if configured, otherwise the HR team."""
        if department:
            for part in self.settings.automation_notify_by_department.split(";"):
                name, _, emails = part.partition("=")
                if name.strip().lower() == department.lower() and emails.strip():
                    return _emails(emails)
        return _emails(self.settings.automation_notify_to)

    def _message(self, subject: str, text: str, department: str | None = None) -> list[dict]:
        to = self.recipients(department)
        if not to:
            return []
        footer = (f"\n\n--\nSent by the HR AI Assistant automation ({self.settings.company_name}). Figures are "
                  f"calculated by the HR Assistant from {'demonstration' if self.demo else 'HR system'} data at "
                  f"{self.clock():%d %b %Y, %I:%M %p}.")
        return [{"to": ", ".join(to), "subject": (DEMO_SUBJECT if self.demo else "") + subject,
                 "text": (DEMO_NOTICE if self.demo else "") + text + footer}]

    def _result(self, summary: str, messages: list[dict], **extra) -> dict:
        # E-mail is optional: when no recipients are configured, the run still succeeds and is recorded
        # in the app (the figures are in the summary). Only warn if sending was expected but misconfigured.
        warnings = list(extra.pop("warnings", []))
        extra.pop("wanted_message", None)
        return {"data_mode": self.settings.data_mode, "simulated": self.demo, "summary": summary,
                "messages": messages, "message_count": len(messages), "warnings": warnings,
                "generated_at": self.clock().isoformat(), **extra}

    # ------------------------------------------------------------------------------------------ 1 monitoring
    def attendance_monitor(self, day: dt.date | None = None) -> dict:
        att = self.svc.attendance
        day = day or self.today()
        s = att.daily_summary(day)
        late = att.records(day, day, statuses=["Late"]).sort_values("minutes_late", ascending=False)
        missing = att.records(day, day, statuses=[NOT_CHECKED_IN, "Absent"]).sort_values(["department", "employee_name"])
        counts = {"scheduled": s.scheduled, "present": s.present, "late": s.late, "absent": s.absent,
                  "not_checked_in": s.not_checked_in, "on_leave": s.on_leave, "attendance_rate": s.rate}
        summary = (f"{fmt_date(day)}: {s.late} late, {s.not_checked_in} not checked in, {s.absent} absent, "
                   f"{s.on_leave} on leave of {s.scheduled} scheduled ({fmt_pct(s.rate)}).")
        has_issues = bool(len(late) or len(missing))
        lines = [f"Attendance check for {fmt_date(day, long=True)} at {self.clock():%I:%M %p}", "",
                 f"Scheduled: {s.scheduled} | Present on time: {s.present} | Late: {s.late} | "
                 f"Not checked in: {s.not_checked_in} | Absent: {s.absent} | On leave: {s.on_leave}",
                 f"Attendance rate: {fmt_pct(s.rate)}", ""]
        if len(late):
            lines.append(f"LATE ARRIVALS ({len(late)})")
            lines += [f"- {r.employee_name} ({r.employee_id}, {r.department}) - in {fmt_time(r.check_in)}, "
                      f"{int(r.minutes_late)} min late" for r in late.itertuples()]
            lines.append("")
        if len(missing):
            lines.append(f"NO ATTENDANCE RECORD YET ({len(missing)})")
            lines += [f"- {r.employee_name} ({r.employee_id}, {r.department}) - {r.status}"
                      for r in missing.itertuples()]
        if not has_issues:
            lines.append("Everyone scheduled has checked in on time.")
        messages = self._message(f"Attendance check {fmt_date(day)}: {s.late} late, "
                                 f"{s.not_checked_in + s.absent} without a record", "\n".join(lines)) if has_issues else []
        return self._result(summary, messages, date=day.isoformat(), counts=counts, has_issues=has_issues,
                            wanted_message=has_issues)

    # ------------------------------------------------------------------------------------------ 2 reports
    def _end(self, date: dt.date | None, days_back: int) -> dt.date:
        return (date or self.today()) - dt.timedelta(days=days_back)

    def _period(self, req: AttendanceReportRequest) -> tuple[dt.date, dt.date, str]:
        end = self._end(req.date, req.days_back)
        if req.period == "daily":
            return end, end, "Daily"
        if req.period == "weekly":
            return end - dt.timedelta(days=end.weekday()), end, "Weekly"
        return end.replace(day=1), end, "Monthly"

    def report_dir(self) -> Path:
        return self.settings.export_dir / REPORT_DIR_NAME / self.settings.data_mode

    def attendance_report(self, req: AttendanceReportRequest) -> dict:
        start, end, label = self._period(req)
        rtype = ReportType.DAILY if req.period == "daily" else ReportType.MONTHLY
        report = self.svc.reports.generate(ReportRequest(rtype, start, end))
        if req.period == "weekly":
            report = replace(report, title="Weekly Attendance Report")  # same per-employee builder
        report.notes.append("Generated automatically by the HR Assistant workflow automation (n8n).")
        if self.demo:
            report.notes.insert(0, "SIMULATED - fictional demonstration data, not real HR records.")
        directory = self.report_dir()
        directory.mkdir(parents=True, exist_ok=True)
        name = (report.filename if req.period == "daily" else
                f"{label.lower()}_attendance_report_{start.isoformat()}_to_{end.isoformat()}.xlsx")
        path = directory / name
        path.write_bytes(self.svc.reports.to_excel(report))  # the existing OpenPyXL report layout
        period = fmt_date(start) if start == end else f"{fmt_date(start)} - {fmt_date(end)}"
        summary = f"{label} report {period}: {report.row_count} rows ({path.name})."
        text = "\n".join([f"{report.title} - {period}", "",
                          *[f"{k}: {v}" for k, v in report.summary.items()], "",
                          f"The Excel report is attached ({path.name}, {report.row_count} rows)."])
        return self._result(summary, self._message(f"{report.title} - {period}", text), file_name=path.name,
                            download_path=f"/api/automation/reports/files/{path.name}", rows=report.row_count,
                            period=req.period, start=start.isoformat(), end=end.isoformat())

    def report_file(self, name: str) -> Path:
        if not SAFE_FILE.match(name):
            raise TaskError("Invalid report file name.", 400)
        path = (self.report_dir() / name).resolve()
        if path.parent != self.report_dir().resolve() or not path.is_file():
            raise TaskError("Report file not found.", 404)
        return path

    # ------------------------------------------------------------------------------------------ 3 leave
    def _leave_message(self, rows: list) -> list[dict]:
        by_dept: dict[str, list] = {}
        for r in rows:
            by_dept.setdefault(r.department, []).append(r)
        messages = []
        for dept, items in sorted(by_dept.items()):
            lines = [f"New leave request(s) waiting for review - {dept}", ""]
            lines += [f"- {r.leave_id}: {r.employee_name} ({r.employee_id}) - {r.leave_type}, "
                      f"{fmt_date(r.start_date)} to {fmt_date(r.end_date)} ({r.days:g} day(s)), applied "
                      f"{fmt_date(r.applied_on)}" for r in items]
            lines += ["", "Please review the request(s) in the HR system. This message is a notification only: "
                          "leave is approved or rejected in the HR system, never by the automation."]
            messages += self._message(f"{len(items)} new leave request(s) - {dept}", "\n".join(lines), dept)
        return messages

    def leave_notifications(self, event: LeaveRequestEvent | None = None) -> dict:
        """event=None: scan for pending requests that were not notified yet."""
        df = self.svc.leave.dataframe()
        now = self.clock()
        if event is not None:
            row = df[df["leave_id"] == event.leave_id]
            if row.empty:
                raise TaskError(f"Leave request {event.leave_id} was not found in the HR data.", 404)
            candidates = row
        else:
            since = self.today() - dt.timedelta(days=LEAVE_WINDOW_DAYS)
            candidates = df[(df["status"] == "Pending") & (df["applied_on"] >= _ts(since))]
        new, duplicates = [], 0
        for r in candidates.itertuples():
            if r.status != "Pending":
                continue  # decided already: nothing to notify
            if self.repo.mark_event(f"leave:{r.leave_id}", "leave_notifications", now):
                new.append(r)
            else:
                duplicates += 1
        messages = self._leave_message(new)
        keys = [f"leave:{r.leave_id}" for r in new]
        if new and not messages:
            for k in keys:  # nobody to tell: keep them for a later run
                self.repo.unmark_event(k)
            keys = []
        summary = (f"{len(new)} new leave request(s) notified, {duplicates} already notified."
                   if event is None else
                   ("Leave request notified." if new else
                    "Leave request already notified or no longer pending - nothing sent."))
        return self._result(summary, messages, event_keys=keys, new_requests=len(new), duplicates=duplicates,
                            duplicate=event is not None and not new, wanted_message=bool(new))

    def release_events(self, keys: list[str]) -> int:
        n = 0
        for k in keys[:200]:
            if re.match(r"^(leave|onboarding):[A-Z0-9]{3,20}$", k):
                self.repo.unmark_event(k)
                n += 1
        return n

    # ------------------------------------------------------------------------------------------ 4 onboarding
    def _start_onboarding(self, emp, start: dt.date) -> int:
        tasks = [(title, owner, start + dt.timedelta(days=offset)) for title, owner, offset in ONBOARDING_CHECKLIST]
        return self.repo.add_tasks(emp.employee_id, tasks)

    def onboarding(self, event: OnboardingEvent | None = None) -> dict:
        today, now = self.today(), self.clock()
        if event is not None:
            emp = self.svc.employees.get(event.employee_id)
            if emp is None:
                raise TaskError(f"Employee {event.employee_id} was not found in the HR data. Onboarding events "
                                "must refer to an existing employee record (no employee is created).", 404)
            candidates = [(emp, event.start_date or emp.joining_date)]
        else:
            lo, hi = (today + dt.timedelta(days=d) for d in ONBOARDING_WINDOW)
            candidates = [(e, e.joining_date) for e in self.svc.employees.all()
                          if e.is_current and lo <= e.joining_date <= hi]
        joiners, keys = [], []
        for emp, start in candidates:
            key = f"onboarding:{emp.employee_id}"
            if self.repo.mark_event(key, "onboarding", now):
                created = self._start_onboarding(emp, start)
                joiners.append((emp, start, created))
                keys.append(key)
        due = [t for t in self.repo.tasks(pending_only=True) if t.due_date <= today + dt.timedelta(days=1)]
        names = {e.employee_id: e for e in self.svc.employees.all()}
        lines: list[str] = []
        if joiners:
            lines.append(f"NEW JOINERS ({len(joiners)}) - onboarding checklist created")
            lines += [f"- {e.full_name} ({e.employee_id}), {e.designation}, {e.department} - starts "
                      f"{fmt_date(start)} ({created} task(s))" for e, start, created in joiners]
            lines.append("")
        if due:
            lines.append(f"ONBOARDING TASKS DUE ({len(due)})")
            for t in due:
                emp = names.get(t.employee_id)
                who = f"{emp.full_name} ({t.employee_id})" if emp else t.employee_id
                state = "OVERDUE" if t.due_date < today else "due"
                lines.append(f"- {who}: {t.title} [{t.owner}] - {state} {fmt_date(t.due_date)}")
            lines += ["", "Mark tasks as done on the Workflow Automation page of the HR AI Assistant."]
        messages = self._message(f"Onboarding: {len(joiners)} new joiner(s), {len(due)} task(s) due",
                                 "\n".join(lines)) if lines else []
        if joiners and not messages:
            for k in keys:
                self.repo.unmark_event(k)
            keys = []
        summary = f"{len(joiners)} new joiner(s), {len(due)} onboarding task(s) due."
        return self._result(summary, messages, event_keys=keys, new_joiners=len(joiners), tasks_due=len(due),
                            duplicate=event is not None and not joiners, wanted_message=bool(lines))

    # ------------------------------------------------------------------------------------------ 5 summaries
    def _facts(self, req: SummaryRequest) -> tuple[str, list[str]]:
        att, leave, emps = self.svc.attendance, self.svc.leave, self.svc.employees
        end = self._end(req.date, req.days_back)
        if req.kind == "daily":
            s = att.daily_summary(end)
            return f"Daily attendance summary - {fmt_date(end)}", [
                f"Scheduled employees: {s.scheduled}", f"Present on time: {s.present}", f"Late: {s.late}",
                f"Absent: {s.absent}", f"Not checked in yet: {s.not_checked_in}", f"On leave: {s.on_leave}",
                f"Attendance rate: {fmt_pct(s.rate)}"]
        if req.kind == "weekly":
            start = end - dt.timedelta(days=end.weekday())
            s = att.summary(start, end)
            top = att.top_late(start, end, limit=3)
            lines = [f"Working days recorded: {s.working_days}", f"Attendance rate: {fmt_pct(s.rate)}",
                     f"Late arrivals: {s.late}", f"Absences: {s.absent}", f"Leave days: {s.on_leave}"]
            lines += [f"Most late: {r.employee_name} ({r.department}) - {r.late_days} day(s)" for r in top.itertuples()]
            return f"Weekly attendance overview - {fmt_date(start)} to {fmt_date(end)}", lines
        if req.kind == "monthly":
            start = end.replace(day=1)
            s = att.summary(start, end)
            head = emps.headcount()
            dept = emps.department_distribution()
            joined = [e for e in emps.all() if start <= e.joining_date <= end]
            lines = [f"Current employees: {head['current']}", f"Resigned (all time): {head['resigned']}",
                     f"Joined this month: {len(joined)}", f"Attendance rate: {fmt_pct(s.rate)}",
                     f"Late arrivals: {s.late}", f"Absences: {s.absent}", f"Leave days: {s.on_leave}"]
            lines += [f"{r.department}: {r.employees} employee(s)" for r in dept.itertuples()]
            return f"Monthly employee statistics - {end:%B %Y}", lines
        ls = leave.summary()
        upcoming = leave.upcoming(days=14)
        return f"Leave request summary - {fmt_date(end)}", [
            f"Pending requests: {ls['pending']}", f"Approved: {ls['approved']}", f"Rejected: {ls['rejected']}",
            f"Approved leave days: {ls['approved_days']:g}", f"On leave today: {ls['on_leave_today']}",
            f"Leave starting in the next 14 days: {len(upcoming)}"]

    def _explain(self, title: str, facts: list[str]) -> str | None:
        messages = [
            {"role": "system", "content": "You write a short (3-4 sentences) plain-English note for HR managers "
                                          "about the figures given. Use ONLY these figures; do not calculate new "
                                          "numbers, do not guess causes, do not name employees."},
            {"role": "user", "content": title + "\n" + "\n".join(facts)},
        ]
        try:
            return self.svc.ollama.chat(messages).strip() or None
        except OllamaError as exc:
            logger.info("No AI explanation for the summary: %s", exc)
            return None

    def summary(self, req: SummaryRequest) -> dict:
        title, facts = self._facts(req)
        explanation = self._explain(title, facts) if req.explain else None
        text = "\n".join([title, "", *facts])
        if explanation:
            text += ("\n\nNote from the local AI assistant (explains the figures above; it did not calculate "
                     "them):\n" + explanation)
        return self._result(f"{title}: {len(facts)} figure(s){' + AI note' if explanation else ''}.",
                            self._message(title, text), kind=req.kind, facts=facts, explained=bool(explanation))


def _emails(value: str) -> list[str]:
    return [e for e in (x.strip() for x in re.split(r"[,;\s]+", value or "")) if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", e)]


def _ts(day: dt.date):
    import pandas as pd

    return pd.Timestamp(day)
