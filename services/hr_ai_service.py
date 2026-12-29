"""HR AI orchestration.

Flow for every question:
1. Detect what the user is asking about (intents, dates, departments, employees).
2. Calculate the relevant figures with pandas via the HR services.
3. Send those facts + the question to the local LLM, which only writes the
   natural-language explanation. The LLM never computes numbers itself.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass, field
from typing import Iterable, Iterator

import pandas as pd

from config.constants import (
    ABSENT_CUTOFF, ATTENDANCE_RATE_DEFINITION, DEPARTMENT_PATTERNS, LATE_AFTER, SHIFT_START,
)
from services.attendance_service import AttendanceService
from services.employee_service import EmployeeService
from services.leave_service import LeaveService
from services.ollama_service import OllamaService
from services.report_service import GeneratedReport, ReportError, ReportRequest, ReportService, ReportType
from utils.formatters import fmt_date, fmt_datetime, fmt_month, fmt_pct, fmt_time
from utils.helpers import month_bounds, parse_date, parse_month

logger = logging.getLogger(__name__)

MAX_TABLE_ROWS = 40
HISTORY_MESSAGES = 6

INTENT_PATTERNS: dict[str, str] = {
    "report": r"\breports?\b|\bexport\b|\bexcel\b|\bspreadsheet\b|\bxlsx\b",
    "headcount": r"how many (employees|people|staff)|head ?count|workforce|number of (employees|staff)"
                 r"|total (employees|staff)|staff (count|strength)|currently working|employee count",
    "absent": r"\babsent|\babsence|absentee|did not (come|attend)|didn'?t (come|attend)|not present|no[- ]show",
    "late": r"\blate\b|lateness|tardy|late arrivals?|came late|arrived late",
    "on_leave": r"\bon leave\b|currently away|out of office",
    "leave": r"\bleaves?\b|vacation|time off|holiday request",
    "attendance": r"attendance|\bpresent\b|presence|check[- ]?ins?|who (came|attended)",
    "monthly": r"\bmonthly\b|\bmonth\b",
    "departments": r"\bdepartments?\b|\bdept\b|\bteams?\b",
    "list": r"\b(show|list|who|which|names?|employees in|staff in|members|people in)\b",
}

# A modifier, not a data source: the user wants the per-employee breakdown (with check-in/out times),
# not the department summary. Matches "detailed", "per employee", "in/out times", "full/complete report", etc.
DETAIL_PATTERN = (r"\bdetail(s|ed)?\b|per[- ]?employee|each (employee|person|staff|one)|individual|"
                  r"every (employee|person|one)|everyone'?s|\bin[-/ ]?out\b|in[- ]?times?|out[- ]?times?|"
                  r"check[- ]?in|check[- ]?out|\btime ?sheet\b|\bfull\b|\bcomplete\b|"
                  r"times? (and|with|&|\+)|with (times?|check|hours)|name[- ]?wise|employee[- ]?wise")

# The HR system stores check-in/out TIMES and the source, but never where a punch happened.
LOCATION_PATTERN = r"\blocations?\b|\bgeo(location|graph)?|\bgps\b|\bwhere (did|were|was|do|does)\b|\bco-?ordinates?\b"


@dataclass
class DataTable:
    title: str
    data: pd.DataFrame


@dataclass
class Clarification:
    """A follow-up question to ask when the request is missing something needed to answer well."""
    question: str
    options: list[str] = field(default_factory=list)  # quick-reply suggestions the user can click


# A period is named when any of these appears (parse_date / parse_month cover dates and month names).
PERIOD_PATTERN = (r"\btoday\b|\byesterday\b|\bthis (week|month|year)\b|\blast (week|month|year)\b|"
                  r"\blast \d+ days?\b|\b(daily|weekly|monthly|yearly|annual)\b|\bthis morning\b|"
                  r"\bso far\b|\bbetween\b.+\band\b|\bfrom\b.+\bto\b|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}")


@dataclass
class QueryContext:
    question: str
    reference_date: dt.date
    intents: list[str]
    facts: str
    tables: list[DataTable] = field(default_factory=list)
    report: GeneratedReport | None = None
    report_bytes: bytes | None = None


def table_text(df: pd.DataFrame, max_rows: int = MAX_TABLE_ROWS) -> str:
    """Render a DataFrame as a compact markdown table (no extra dependencies)."""
    if df.empty:
        return "(no rows)"
    shown = df.head(max_rows)

    def cell(v: object) -> str:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return "-"
        if isinstance(v, pd.Timestamp):
            return v.strftime("%d %b %Y")
        if isinstance(v, dt.time):
            return v.strftime("%I:%M %p")
        if isinstance(v, float):
            return f"{v:g}"
        return str(v).replace("|", "/")

    lines = ["| " + " | ".join(str(c) for c in shown.columns) + " |",
             "|" + "---|" * len(shown.columns)]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in shown.itertuples(index=False)]
    if len(df) > max_rows:
        lines.append(f"(+{len(df) - max_rows} more rows not shown)")
    return "\n".join(lines)


# A line that is only a bracketed "download ..." placeholder, optionally a markdown link,
# e.g. "[Download button: report.xlsx]" or "[Download](#)". Small models sometimes invent these;
# the real download button is rendered by the application.
PLACEHOLDER_LINE = re.compile(r"^\[[^\]\n]*\b(download|click here)\b[^\]\n]*\](\([^)\n]*\))?\.?$", re.IGNORECASE)


def strip_placeholders(chunks: Iterable[str]) -> Iterator[str]:
    """Pass streamed text through, dropping whole lines that are fake download buttons/links.

    Only lines starting with "[" are held back until complete, so normal text still streams smoothly.
    """
    held = ""
    holding = False
    at_line_start = True
    for chunk in chunks:
        out: list[str] = []
        for ch in chunk:
            if holding:
                held += ch
                if ch == "\n":
                    if not PLACEHOLDER_LINE.match(held.strip()):
                        out.append(held)
                    held, holding, at_line_start = "", False, True
                continue
            if at_line_start and ch == "[":
                holding, held = True, ch
                continue
            out.append(ch)
            if ch == "\n":
                at_line_start = True
            elif ch not in " \t":
                at_line_start = False
        if out:
            yield "".join(out)
    if held and not PLACEHOLDER_LINE.match(held.strip()):
        yield held


class HRAIService:
    def __init__(
        self,
        ollama: OllamaService,
        employees: EmployeeService,
        attendance: AttendanceService,
        leave: LeaveService,
        reports: ReportService,
        app_name: str = "HR AI Assistant",
        company_name: str = "Demo Company",
    ):
        self.ollama = ollama
        self.employees = employees
        self.attendance = attendance
        self.leave = leave
        self.reports = reports
        self.app_name = app_name
        self.company_name = company_name
        # True when Late is decided by this app's own rule (local demo data); False when the HR system decides it.
        self.late_rule_local = True
        # Live HR API look-ups (services.api_tools.ApiTools) when signed in to the HR API; None for demo data.
        self.api_tools = None

    # --- Understanding the question ------------------------------------------------
    @staticmethod
    def detect_departments(question: str) -> list[str]:
        q = question.lower()
        found = [d for d, patterns in DEPARTMENT_PATTERNS.items() if any(re.search(p, q) for p in patterns)]
        if "Information Technology" not in found and re.search(r"\bIT\b", question):
            found.append("Information Technology")
        if "Human Resources" not in found and re.search(r"\bHR\b\s+(department|dept|team|staff|employees)", question):
            found.append("Human Resources")
        return found

    def resolve_departments(self, question: str) -> list[str]:
        """Departments named in the question, spelled exactly as in the current HR data.

        The built-in patterns use the demo names; a data source (e.g. the HR API) may spell them differently
        ("Sales and Marketing") or have more departments ("Procurement"), which are matched by name.
        """
        actual = self.employees.departments()
        norm = {self._dept_key(d): d for d in actual}
        found: list[str] = []
        for d in self.detect_departments(question):
            name = norm.get(self._dept_key(d))
            if name and name not in found:
                found.append(name)
        q = self._dept_key(question)
        for d in actual:
            key = self._dept_key(d)
            # A one-word name ("Management") may be an ordinary word, so it needs department context.
            pattern = (rf"\b{re.escape(key)}\b" if " " in key else
                       rf"\b(in|from|of) (the )?{re.escape(key)}\b|\b{re.escape(key)} "
                       r"(department|dept|team|division|staff|employees|people)\b")
            if d not in found and re.search(pattern, q):
                found.append(d)
        return found

    @staticmethod
    def _dept_key(text: str) -> str:
        return re.sub(r"\s+", " ", text.lower().replace("&", " and ")).strip()

    @staticmethod
    def detect_intents(question: str) -> list[str]:
        q = question.lower()
        intents = [name for name, pattern in INTENT_PATTERNS.items() if re.search(pattern, q)]
        if "on_leave" not in intents and "leave" in intents and re.search(r"\b(today|currently|now|right now|at the moment)\b", q):
            intents.append("on_leave")
        # "How many employees are on leave / absent / late" is not a headcount question.
        if "headcount" in intents and {"on_leave", "absent", "late"} & set(intents):
            intents.remove("headcount")
        return intents

    def classify_intents(self, question: str) -> list[str]:
        """Fallback when the keyword rules match nothing: let the local model map the question to the
        known intents. It can only PICK from the existing intents (constrained output) - it never invents
        data or figures. Returns [] on any model/parse error, so the rules-only path still works offline."""
        allowed = list(INTENT_PATTERNS.keys()) + ["on_leave"]
        schema = {"type": "object", "properties": {
            "intents": {"type": "array", "items": {"type": "string", "enum": allowed}}}, "required": ["intents"]}
        try:
            result = self.ollama.chat_json(
                [{"role": "system", "content": "You label an HR officer's question with which HR data it needs. "
                  "Choose only from the allowed intent labels; pick none if truly unrelated to HR. "
                  "Do not answer the question and do not invent any data."},
                 {"role": "user", "content": question[:500]}],
                schema, max_tokens=80)
        except Exception:  # noqa: BLE001 - the model is optional; fall back to rules only
            logger.info("LLM intent fallback unavailable; using rules only")
            return []
        picked = result.get("intents") if isinstance(result, dict) else None
        return [i for i in picked if i in allowed] if isinstance(picked, list) else []

    # --- Fact builders --------------------------------------------------------------
    def _snapshot(self, ref: dt.date) -> str:
        head = self.employees.headcount()
        status_txt = ", ".join(f"{k} {v}" for k, v in head["by_status"].items() if k != "Resigned")
        dist = self.employees.department_distribution()
        dept_txt = "; ".join(f"{r.department} {r.employees}" for r in dist.itertuples())
        s = self.attendance.daily_summary(ref)
        start, end = self.attendance.date_range()
        lv = self.leave.summary()
        live = self.attendance.live_calendar
        if live:
            today_line = (f"Current date and time: {fmt_datetime(self.attendance.snapshot)}. \"Today\" is "
                          f"{fmt_date(ref, long=True)} (the real current date).")
            if ref.weekday() < 5 and self.attendance.records_today == 0 and self.attendance.last_record_date:
                today_line += (" The HR system has not received any attendance punches for today yet, so everyone "
                               "expected at work is 'Not Checked In'. The latest day with attendance records is "
                               f"{fmt_date(self.attendance.last_record_date, long=True)}.")
        else:
            today_line = (f"Current date and time: {fmt_datetime(self.attendance.snapshot)}. Reference date (\"today\"): "
                          f"{fmt_date(ref, long=True)} - the latest working day in the HR data."
                          + (" Today's attendance is live: it shows check-ins up to the current time."
                             if ref == self.attendance.snapshot.date() else ""))
        return "\n".join([
            today_line,
            f"Attendance data covers {fmt_date(start)} to {fmt_date(end)} (weekdays only).",
            f"Workforce: {head['current']} current employees ({status_txt}). "
            f"{head['resigned']} former employee(s) with status Resigned are NOT counted as current.",
            f"Current employees by department: {dept_txt}.",
            f"Today's attendance (all departments): {s.scheduled} scheduled; {s.attended} attended "
            f"({s.present} on time + {s.late} late); {s.absent} absent; {s.on_leave} on approved leave; "
            f"{self._not_in_text(s)}attendance rate {fmt_pct(s.rate)}.",
            f"Leave requests (all time): {lv['total']} total - {lv['pending']} pending, {lv['approved']} approved, "
            f"{lv['rejected']} rejected. Employees on approved leave today: {lv['on_leave_today']}.",
            (f"Rules: shift starts {fmt_time(SHIFT_START)}; check-in after {fmt_time(LATE_AFTER)} = Late. "
             if self.late_rule_local else
             "Rules: Present / Late / Absent / On Leave statuses come from the HR system (each employee's shift "
             "start plus grace time). ")
            + ATTENDANCE_RATE_DEFINITION,
        ])

    @staticmethod
    def _leaders(df, column: str, label: str) -> str:
        """A sentence naming everyone who shares the top value, so the model reports ties correctly."""
        top = df[column].max()
        names = df.loc[df[column] == top, "employee_name"].tolist()
        if len(names) < 2:
            return f"\nHighest: {names[0]} with {top} {label}." if names else ""
        # The list holds at most 5 rows, so a tie may continue beyond it.
        more = " (possibly more beyond this list)" if len(names) == len(df) else ""
        return f"\nHighest: TIE - {', '.join(names)}{more} each have {top} {label}. Name all of them."

    def _not_in_text(self, s) -> str:
        if not s.not_checked_in:
            return ""
        return (f"{s.not_checked_in} not checked in yet as of {fmt_time(self.attendance.snapshot.time())} "
                f"(they may still arrive; counted as Absent only after {fmt_time(ABSENT_CUTOFF)}); ")

    def _day_or_note(self, day: dt.date) -> tuple[bool, str]:
        start, end = self.attendance.date_range()
        if day.weekday() >= 5:
            return False, f"{fmt_date(day, long=True)} is a weekend day; no attendance is recorded on weekends."
        if not (start <= day <= end):
            return False, (f"No attendance data exists for {fmt_date(day, long=True)}. "
                           f"Data covers {fmt_date(start)} to {fmt_date(end)}.")
        return True, ""

    def _attendance_day(self, day: dt.date, dept: str | None, tables: list[DataTable]) -> str:
        ok, note = self._day_or_note(day)
        if not ok:
            return note
        s = self.attendance.daily_summary(day, dept)
        scope = dept or "all departments"
        lines = [f"ATTENDANCE on {fmt_date(day, long=True)} ({scope}): {s.scheduled} scheduled, "
                 f"{s.attended} attended ({s.present} on time, {s.late} late), {s.absent} absent, "
                 f"{s.on_leave} on approved leave, {self._not_in_text(s)}attendance rate {fmt_pct(s.rate)}."]
        if not dept:
            ds = self.attendance.department_summary(day, day)
            t = ds[["department", "Scheduled", "Present", "Late", "Absent", "On Leave", "Attendance %"]].rename(
                columns={"department": "Department"})
            tables.append(DataTable(f"Attendance by department - {fmt_date(day)}", t))
            lines.append("By department:\n" + table_text(t))
        return "\n".join(lines)

    def _attendance_detail(self, day: dt.date, dept: str | None, tables: list[DataTable]) -> str:
        """Per-employee breakdown for one day: status with check-in/out times and hours (not a summary)."""
        ok, note = self._day_or_note(day)
        if not ok:
            return note
        df = self.attendance.records(day, day, department=dept)
        scope = f" in {dept}" if dept else ""
        if df.empty:
            return f"ATTENDANCE DETAIL on {fmt_date(day, long=True)}{scope}: no attendance records."
        df = df.sort_values(["department", "employee_name"])
        t = pd.DataFrame({
            "Employee": df["employee_name"], "ID": df["employee_id"], "Department": df["department"],
            "Status": df["status"], "Check-in": df["check_in"].map(fmt_time),
            "Check-out": df["check_out"].map(fmt_time), "Hours": df["work_hours"],
        }).reset_index(drop=True)
        tables.append(DataTable(f"Attendance detail - {fmt_date(day)}{scope}", t))
        return (f"ATTENDANCE DETAIL on {fmt_date(day, long=True)}{scope}: {len(t)} employee(s), each with status, "
                "check-in and check-out times and hours worked.\n" + table_text(t))

    def _status_list(self, day: dt.date, dept: str | None, status: str, tables: list[DataTable]) -> str:
        ok, note = self._day_or_note(day)
        if not ok:
            return note
        df = self.attendance.records(day, day, department=dept, statuses=[status])
        scope = f" in {dept}" if dept else ""
        label = {"Absent": "ABSENT", "Late": "LATE ARRIVALS"}[status]
        if df.empty:
            return f"{label} on {fmt_date(day, long=True)}{scope}: none (0 employees)."
        if status == "Late":
            df = df.sort_values("check_in")
            t = pd.DataFrame({"Employee": df["employee_name"], "ID": df["employee_id"], "Department": df["department"],
                              "Check-in": df["check_in"].map(fmt_time), "Minutes late": df["minutes_late"]})
        else:
            t = pd.DataFrame({"Employee": df["employee_name"], "ID": df["employee_id"],
                              "Department": df["department"], "Designation": df["designation"]})
        t = t.reset_index(drop=True)
        tables.append(DataTable(f"{status} - {fmt_date(day)}{scope}", t))
        return f"{label} on {fmt_date(day, long=True)}{scope}: {len(t)} employee(s).\n" + table_text(t)

    def _on_leave(self, day: dt.date, dept: str | None, tables: list[DataTable]) -> str:
        df = self.leave.on_leave(day, dept)
        scope = f" in {dept}" if dept else ""
        if df.empty:
            return f"ON APPROVED LEAVE on {fmt_date(day, long=True)}{scope}: none (0 employees)."
        t = pd.DataFrame({"Employee": df["employee_name"], "ID": df["employee_id"], "Department": df["department"],
                          "Leave type": df["leave_type"], "From": df["start_date"], "To": df["end_date"],
                          "Days": df["days"]})
        tables.append(DataTable(f"On leave - {fmt_date(day)}{scope}", t))
        return f"ON APPROVED LEAVE on {fmt_date(day, long=True)}{scope}: {len(t)} employee(s).\n" + table_text(t)

    def _department(self, dept: str, ref: dt.date, tables: list[DataTable]) -> str:
        df = self.employees.by_department(dept)
        t = pd.DataFrame({"ID": df["employee_id"], "Employee": df["employee_name"], "Designation": df["designation"],
                          "Status": df["employment_status"], "Joined": df["joining_date"]})
        tables.append(DataTable(f"{dept} - current employees", t))
        s = self.attendance.daily_summary(ref, dept)
        return (f"DEPARTMENT {dept}: {len(t)} current employee(s). Today: {s.attended} attended "
                f"({s.late} late), {s.absent} absent, {s.on_leave} on leave.\n" + table_text(t))

    def _departments_overview(self, tables: list[DataTable]) -> str:
        dist = self.employees.department_distribution().rename(columns={"department": "Department",
                                                                        "employees": "Employees"})
        tables.append(DataTable("Employees by department", dist))
        return "DEPARTMENT HEADCOUNT (current employees):\n" + table_text(dist)

    def _headcount(self, tables: list[DataTable]) -> str:
        df = self.employees.current()
        pivot = pd.crosstab(df["department"], df["employment_status"])
        pivot["Total"] = pivot.sum(axis=1)
        pivot = pivot.reset_index().rename(columns={"department": "Department"})
        pivot.columns.name = None
        tables.append(DataTable("Current headcount by department and status", pivot))
        return "HEADCOUNT by department and employment status (current employees):\n" + table_text(pivot)

    def _month(self, year: int, month: int, dept: str | None, tables: list[DataTable]) -> str:
        start, end = month_bounds(year, month)
        dstart, dend = self.attendance.date_range()
        end = min(end, dend)
        if end < dstart or start > dend:
            return f"No attendance data exists for {fmt_month(year, month)}. Data covers {fmt_date(dstart)} to {fmt_date(dend)}."
        s = self.attendance.summary(start, end, dept)
        partial = " (month to date)" if end < month_bounds(year, month)[1] else ""
        scope = dept or "all departments"
        lines = [f"MONTHLY ATTENDANCE - {fmt_month(year, month)}{partial}, {scope}, {fmt_date(start)} to {fmt_date(end)}: "
                 f"{s.working_days} working days recorded; {s.scheduled} employee-days scheduled; "
                 f"{s.present} on time, {s.late} late, {s.absent} absent, {s.on_leave} on leave; "
                 f"overall attendance rate {fmt_pct(s.rate)}."]
        if not dept:
            ds = self.attendance.department_summary(start, end)
            t = ds[["department", "Employees", "Late", "Absent", "On Leave", "Attendance %"]].rename(
                columns={"department": "Department"})
            tables.append(DataTable(f"Department attendance - {fmt_month(year, month)}", t))
            lines.append("By department:\n" + table_text(t))
        late = self.attendance.top_late(start, end)
        if dept:
            late = self.attendance.records(start, end, department=dept, statuses=["Late"])
            late = (late.groupby(["employee_name", "department"]).size().reset_index(name="late_days")
                    .sort_values("late_days", ascending=False).head(5))
        if not late.empty:
            lt = late.rename(columns={"employee_name": "Employee", "department": "Department", "late_days": "Late days",
                                      "avg_minutes_late": "Avg minutes late"}).drop(columns=["employee_id"], errors="ignore")
            lines.append("Most frequent late arrivals:\n" + table_text(lt) + self._leaders(late, "late_days", "late days"))
        absent = self.attendance.top_absent(start, end)
        if dept:
            absent = absent[absent["department"] == dept]
        if not absent.empty:
            at = absent.rename(columns={"employee_name": "Employee", "department": "Department",
                                        "absent_days": "Absent days"}).drop(columns=["employee_id"])
            lines.append("Most absences:\n" + table_text(at) + self._leaders(absent, "absent_days", "absent days"))
        overview = self.attendance.monthly_overview(dept)
        if not overview.empty:
            ov = overview.assign(Month=overview["month"].dt.strftime("%B %Y"))[
                ["Month", "Working days", "Late", "Absent", "On Leave", "Attendance %"]]
            lines.append("All months in the data (for comparison):\n" + table_text(ov))
        return "\n".join(lines)

    def _leave_overview(self, dept: str | None, tables: list[DataTable]) -> str:
        df = self.leave.filter(departments=[dept] if dept else None)
        s = self.leave.summary(df)
        scope = dept or "all departments"
        dist = self.leave.type_distribution(df).rename(columns={"leave_type": "Leave type", "requests": "Requests",
                                                                "days": "Days requested"})
        pending = df[df["status"] == "Pending"].sort_values("start_date")
        pt = pd.DataFrame({"Leave ID": pending["leave_id"], "Employee": pending["employee_name"],
                           "Department": pending["department"], "Type": pending["leave_type"],
                           "From": pending["start_date"], "To": pending["end_date"], "Days": pending["days"]})
        if not pt.empty:
            tables.append(DataTable(f"Pending leave requests ({scope})", pt.reset_index(drop=True)))
        return (f"LEAVE REQUESTS ({scope}, all time): {s['total']} total; {s['pending']} pending; "
                f"{s['approved']} approved ({s['approved_days']:g} approved days); {s['rejected']} rejected.\n"
                f"By leave type:\n{table_text(dist)}\n"
                f"Pending requests awaiting review ({len(pt)}):\n{table_text(pt)}")

    def _employee(self, emp_id: str, ref: dt.date, tables: list[DataTable]) -> str:
        emp = self.employees.get(emp_id)
        if emp is None:
            return f"Employee {emp_id} was not found."
        manager = self.employees.get(emp.manager_id) if emp.manager_id else None
        start = ref.replace(day=1)
        s = self.attendance.summary(start, ref, employee_id=emp_id)
        recent = self.attendance.records(ref - dt.timedelta(days=14), ref, employee_id=emp_id)
        rt = pd.DataFrame({"Date": recent["date"], "Status": recent["status"],
                           "Check-in": recent["check_in"].map(fmt_time), "Check-out": recent["check_out"].map(fmt_time)})
        leaves = self.leave.filter(employee_id=emp_id)
        lt = pd.DataFrame({"Leave ID": leaves["leave_id"], "Type": leaves["leave_type"], "From": leaves["start_date"],
                           "To": leaves["end_date"], "Days": leaves["days"], "Status": leaves["status"]})
        tables.append(DataTable(f"{emp.full_name} - recent attendance", rt))
        if not lt.empty:
            tables.append(DataTable(f"{emp.full_name} - leave requests", lt))
        return "\n".join([
            f"EMPLOYEE {emp.full_name} ({emp.employee_id}): {emp.designation}, {emp.department}; status "
            f"{emp.employment_status.value}; joined {fmt_date(emp.joining_date)}; location {emp.work_location}; "
            f"email {emp.email}; phone {emp.phone}; reports to {manager.full_name if manager else 'n/a (department head)'}.",
            f"Attendance {fmt_date(start)} to {fmt_date(ref)}: {s.scheduled} days scheduled, {s.present} on time, "
            f"{s.late} late, {s.absent} absent, {s.on_leave} on leave, rate {fmt_pct(s.rate)}.",
            "Last two weeks:\n" + table_text(rt),
            "Leave requests:\n" + table_text(lt),
        ])

    def _report(self, q: str, ref: dt.date, day: dt.date | None, month: tuple[int, int] | None,
                depts: list[str], emp_ids: list[str]) -> tuple[str, GeneratedReport | None, bytes | None]:
        dept = depts[0] if len(depts) == 1 else None
        dstart, dend = self.attendance.date_range()
        if re.search(r"\bleaves?\b", q):
            if month:
                start, end = month_bounds(*month)
            else:
                start, end = dt.date(ref.year, 1, 1), dt.date(ref.year, 12, 31)
            req = ReportRequest(ReportType.LEAVE, start, end, department=dept)
        elif emp_ids:
            start, end = month_bounds(*month) if month else (ref - dt.timedelta(days=30), ref)
            req = ReportRequest(ReportType.EMPLOYEE, max(start, dstart), min(end, dend), employee_id=emp_ids[0])
        elif re.search(r"department[- ]?wise|by department|per department|departmental|department (summary|comparison)", q):
            start, end = month_bounds(*month) if month else (ref.replace(day=1), ref)
            req = ReportRequest(ReportType.DEPARTMENT, max(start, dstart), min(end, dend), department=dept)
        elif month or re.search(r"\bmonthly\b", q):
            y, m = month or (ref.year, ref.month)
            start, end = month_bounds(y, m)
            req = ReportRequest(ReportType.MONTHLY, max(start, dstart), min(end, dend), department=dept)
        else:
            d = day or ref
            req = ReportRequest(ReportType.DAILY, d, d, department=dept)
        try:
            if req.end_date < req.start_date:
                raise ReportError("The requested period is outside the available data range "
                                  f"({fmt_date(dstart)} to {fmt_date(dend)}).")
            report = self.reports.generate(req)
            content = self.reports.to_excel(report)
        except ReportError as exc:
            return f"ACTION RESULT: The report could NOT be generated. Reason: {exc}", None, None
        except Exception:  # noqa: BLE001 - never let report errors break the chat
            logger.exception("Report generation failed in chat")
            return "ACTION RESULT: The report could NOT be generated because of an internal error.", None, None
        summary = "; ".join(f"{k}: {v}" for k, v in report.summary.items())
        text = (f"ACTION RESULT: The application successfully GENERATED the '{report.title}' ({report.subtitle}) "
                f"with {report.row_count} data rows as an Excel file named '{report.filename}'. A download button "
                f"for this file is shown directly below the assistant's answer. Report summary: {summary}."
                + (f" Notes: {' '.join(report.notes)}" if report.notes else "")
                + " Other report types (daily, monthly, department-wise, employee, leave) are available on the "
                  "Reports & Analytics page.")
        return text, report, content

    def needs_clarification(self, question: str) -> Clarification | None:
        """Decide whether the request is too vague to answer well. Returns a follow-up question, or None.

        Currently targets downloadable reports with no period stated (e.g. "a downloadable attendance summary
        report of each department" - which month?). The question is asked once; after the user answers, the
        answer is merged with the original request and the report is generated."""
        q = question.lower()
        intents = self.detect_intents(question)
        if "report" not in intents:
            return None
        ref = self.attendance.reference_date()
        has_period = bool(parse_date(question, ref) or parse_month(question, ref)
                          or re.search(PERIOD_PATTERN, q))
        if has_period or re.search(r"\bleaves?\b", q):  # leave report defaults to the whole year
            return None
        return Clarification(
            question="Which period should the report cover?",
            options=["Today", "Yesterday", "This month", "Last month"])

    # --- Public API ---------------------------------------------------------------------
    def build_context(self, question: str) -> QueryContext:
        ref = self.attendance.reference_date()
        q = question.lower()
        intents = self.detect_intents(question)
        depts = self.resolve_departments(question)
        emp_matches = self.employees.find_in_text(question)
        day = parse_date(question, ref)
        month = parse_month(question, ref) if not day else None
        dept = depts[0] if len(depts) == 1 else None
        # Rules first; fall back to the local model only when the keywords matched nothing and there is no
        # employee or department to anchor the answer (keeps fast questions fast, offline still works).
        if not intents and not emp_matches and not depts:
            intents = self.classify_intents(question)
        wants_detail = bool(re.search(DETAIL_PATTERN, q))
        tables: list[DataTable] = []
        sections = ["COMPANY SNAPSHOT\n" + self._snapshot(ref)]
        report = report_bytes = None

        if emp_matches:
            intents.append("employee")
        if depts:
            intents.append("department")

        if "report" in intents:
            text, report, report_bytes = self._report(q, ref, day, month, depts, [e.employee_id for e in emp_matches])
            sections.append(text)
        else:
            sections.append("ACTION RESULT: No report or file was generated for this question.")

        target_day = day or ref
        attendance_focus = bool({"attendance", "absent", "late"} & set(intents))
        if ("monthly" in intents or month) and "report" not in intents:
            y, m = month or (ref.year, ref.month)
            sections.append(self._month(y, m, dept, tables))
        elif attendance_focus or (day and "leave" not in intents):
            if "attendance" in intents or not ({"absent", "late"} & set(intents)):
                if wants_detail:
                    sections.append(self._attendance_detail(target_day, dept, tables))
                else:
                    sections.append(self._attendance_day(target_day, dept, tables))
            if "absent" in intents:
                sections.append(self._status_list(target_day, dept, "Absent", tables))
            if "late" in intents:
                sections.append(self._status_list(target_day, dept, "Late", tables))
            if "attendance" in intents and "summary" in q:
                sections.append(self._on_leave(target_day, dept, []))
            if re.search(LOCATION_PATTERN, q):
                sections.append(
                    "LOCATION DATA: The HR system records each check-in and check-out TIME and the source "
                    "(Biometric / Mobile App / Manual), but NOT the physical location or GPS of a punch. "
                    "Tell the user that check-in/check-out locations are not available in the HR data; only the "
                    "times and the source are.")

        if "on_leave" in intents:
            sections.append(self._on_leave(target_day, dept, tables))
        elif "leave" in intents and "report" not in intents:
            sections.append(self._leave_overview(dept, tables))

        for emp in emp_matches[:3]:
            sections.append(self._employee(emp.employee_id, ref, tables))

        if depts and not emp_matches and ("list" in intents or "headcount" in intents or len(intents) <= 3):
            for d in depts[:2]:
                sections.append(self._department(d, ref, tables))
        elif "departments" in intents and not depts:
            sections.append(self._departments_overview(tables))

        if "headcount" in intents and not depts:
            sections.append(self._headcount(tables))

        if self.api_tools is not None:
            for result in self.api_tools.run(question, dept, [e.employee_id for e in emp_matches], month):
                sections.append(result.facts)
                if result.table is not None and not result.table.empty:
                    tables.append(DataTable(result.title, result.table))
                intents.append(f"api:{result.title}")

        sections.append(
            "CAPABILITIES: This assistant reads HR data (live from the HR system when signed in) and can generate "
            "Excel reports. It can add a manual attendance record after the user confirms it (ask e.g. 'Add "
            "attendance for EMP0012 today, in 08:30 out 17:30'). The HR system has no function to approve or reject "
            "leave, edit or delete records, or send emails/notifications, so the assistant cannot do those."
            if self.api_tools is not None else
            "CAPABILITIES: This assistant reads HR data and can generate Excel reports. It cannot approve or reject "
            "leave, edit employee records, or send emails/notifications."
        )
        facts = "\n\n".join(sections)
        logger.info("AI context built: intents=%s depts=%s employees=%s chars=%d",
                    intents, depts, [e.employee_id for e in emp_matches], len(facts))
        return QueryContext(question=question, reference_date=ref, intents=intents, facts=facts,
                            tables=tables, report=report, report_bytes=report_bytes)

    def system_prompt(self) -> str:
        return (
            f"You are {self.app_name}, a professional HR assistant for {self.company_name}. "
            "You help HR officers with questions about employees, attendance and leave.\n\n"
            "Rules you must always follow:\n"
            "1. Answer using ONLY the facts in the HR DATA CONTEXT. All numbers there were calculated by the "
            "application and are exact - use them as given; never recalculate, estimate or invent figures.\n"
            "2. Never invent employees, names, IDs, dates, figures or company policies. If the context does not "
            "contain what was asked, say clearly that the information is not available in the current HR data.\n"
            "3. 'Today' means the reference date stated in the context.\n"
            "4. Never claim that a report, approval, email or any other action was completed unless the context "
            "contains an ACTION RESULT saying it was. If a report was generated, tell the user to use the download "
            "button below your answer. If no report was generated, do not say one was. Never write download links, "
            "buttons, URLs or file paths yourself - the application displays the real download button.\n"
            "5. Be concise and professional: give the direct answer first, then a short summary of the key figures "
            "(totals and a few notable names). The application already displays the detailed data tables and any "
            "download button directly below your answer, so do NOT reproduce long lists or large tables row by row - "
            "summarise them and refer the user to the table shown below. Use short bullet points. A small markdown "
            "table (a handful of rows) is fine; never re-type dozens of rows. Do not dump the whole context.\n"
            "6. For general HR questions not about this company's data, you may give brief general guidance, clearly "
            "labelled as general guidance rather than company policy.\n"
            "7. The data is fictional demonstration data; mention this only if asked about data sources or real people."
        )

    def build_messages(self, context: QueryContext, history: list[dict] | None = None) -> list[dict]:
        messages = [{"role": "system", "content": self.system_prompt()}]
        for msg in (history or [])[-HISTORY_MESSAGES:]:
            if msg.get("role") in ("user", "assistant") and msg.get("content"):
                messages.append({"role": msg["role"], "content": str(msg["content"])})
        messages.append({
            "role": "user",
            "content": f"HR DATA CONTEXT (calculated by the application):\n{context.facts}\n\n"
                       f"QUESTION: {context.question}",
        })
        return messages

    def stream_answer(self, context: QueryContext, history: list[dict] | None = None) -> Iterator[str]:
        return strip_placeholders(self.ollama.chat_stream(self.build_messages(context, history)))

    def answer(self, context: QueryContext, history: list[dict] | None = None) -> str:
        return "".join(strip_placeholders([self.ollama.chat(self.build_messages(context, history))]))

    @staticmethod
    def fallback_answer(context: QueryContext) -> str:
        """Data-only answer used when the AI model is unavailable."""
        body = context.facts.replace("ACTION RESULT: No report or file was generated for this question.\n\n", "")
        out: list[str] = []
        prev_table = False
        for line in body.split("\n"):
            is_table = line.startswith("|")
            if is_table and not prev_table:
                out.append("")  # a markdown table must start after a blank line
            elif not is_table and prev_table and line:
                out.append("")
            out.append(line if is_table or not line else line + "  ")
            prev_table = is_table
        return ("The AI model is currently unavailable, so here are the figures calculated directly from the "
                "HR data:\n\n" + "\n".join(out))
