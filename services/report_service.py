"""Report generation and professional Excel export (OpenPyXL)."""

from __future__ import annotations

import datetime as dt
import io
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from config.constants import ATTENDANCE_RATE_DEFINITION
from services.attendance_service import AttendanceService
from services.employee_service import EmployeeService
from services.leave_service import LeaveService
from utils.formatters import fmt_date, fmt_datetime, fmt_pct, fmt_time
from utils.helpers import slugify


class ReportType(str, Enum):
    DAILY = "Daily Attendance Report"
    MONTHLY = "Monthly Attendance Report"
    DEPARTMENT = "Department-wise Attendance Report"
    EMPLOYEE = "Employee Attendance Report"
    LEAVE = "Leave Summary Report"


REPORT_DESCRIPTIONS = {
    ReportType.DAILY: "Attendance status, check-in/out and hours for every scheduled employee on one day.",
    ReportType.MONTHLY: "Per-employee attendance totals and attendance rate for a calendar month.",
    ReportType.DEPARTMENT: "Attendance totals and rates aggregated by department for a date range.",
    ReportType.EMPLOYEE: "Day-by-day attendance history for a single employee over a date range.",
    ReportType.LEAVE: "Leave requests overlapping a date range, with status and type totals.",
}


class ReportError(Exception):
    """User-safe report generation error."""


@dataclass
class ReportRequest:
    report_type: ReportType
    start_date: dt.date
    end_date: dt.date
    department: str | None = None
    employee_id: str | None = None
    leave_statuses: list[str] | None = None


@dataclass
class GeneratedReport:
    request: ReportRequest
    title: str
    subtitle: str
    data: pd.DataFrame
    summary: dict[str, str]
    percent_columns: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    generated_at: dt.datetime = field(default_factory=dt.datetime.now)

    @property
    def row_count(self) -> int:
        return int(len(self.data))

    @property
    def filename(self) -> str:
        r = self.request
        period = r.start_date.isoformat() if r.start_date == r.end_date else f"{r.start_date}_to_{r.end_date}"
        parts = [slugify(r.report_type.value), period]
        if r.department:
            parts.append(slugify(r.department))
        if r.employee_id:
            parts.append(r.employee_id.lower())
        return "_".join(parts) + ".xlsx"


class ReportService:
    def __init__(self, employees: EmployeeService, attendance: AttendanceService, leave: LeaveService,
                 company_name: str = "Demo Company"):
        self.employees = employees
        self.attendance = attendance
        self.leave = leave
        self.company_name = company_name

    # --- Generation -------------------------------------------------------------
    def generate(self, request: ReportRequest) -> GeneratedReport:
        if request.end_date < request.start_date:
            raise ReportError("The end date must be on or after the start date.")
        if request.department and request.department not in self.employees.departments():
            raise ReportError(f"Unknown department '{request.department}'.")
        builders = {
            ReportType.DAILY: self._daily,
            ReportType.MONTHLY: self._period_by_employee,
            ReportType.DEPARTMENT: self._department,
            ReportType.EMPLOYEE: self._employee,
            ReportType.LEAVE: self._leave,
        }
        return builders[request.report_type](request)

    def _scope(self, r: ReportRequest) -> str:
        period = fmt_date(r.start_date) if r.start_date == r.end_date else f"{fmt_date(r.start_date)} - {fmt_date(r.end_date)}"
        return f"{period} · {r.department or 'All departments'}"

    def _daily(self, r: ReportRequest) -> GeneratedReport:
        day = r.start_date
        df = self.attendance.records(day, day, department=r.department)
        s = self.attendance.daily_summary(day, r.department)
        data = pd.DataFrame({
            "Employee ID": df["employee_id"],
            "Employee Name": df["employee_name"],
            "Department": df["department"],
            "Designation": df["designation"],
            "Status": df["status"],
            "Check-in": df["check_in"].map(lambda t: fmt_time(t) if t else ""),
            "Check-out": df["check_out"].map(lambda t: fmt_time(t) if t else ""),
            "Work Hours": df["work_hours"].astype(float),
            "Minutes Late": df["minutes_late"].astype(int),
        })
        notes = [] if s.scheduled else [f"No attendance records exist for {fmt_date(day)} (weekend or outside the data range)."]
        return GeneratedReport(
            request=r, title=ReportType.DAILY.value, subtitle=self._scope(r), data=data,
            summary={
                "Scheduled employees": str(s.scheduled), "Present (on time)": str(s.present),
                "Late": str(s.late), "Absent": str(s.absent), "On leave": str(s.on_leave),
                **({"Not checked in yet": str(s.not_checked_in)} if s.not_checked_in else {}),
                "Attendance rate": fmt_pct(s.rate),
            },
            notes=notes,
        )

    def _period_by_employee(self, r: ReportRequest) -> GeneratedReport:
        df = self.attendance.employee_summary(r.start_date, r.end_date, r.department)
        s = self.attendance.summary(r.start_date, r.end_date, r.department)
        data = df.rename(columns={
            "employee_id": "Employee ID", "employee_name": "Employee Name",
            "department": "Department", "designation": "Designation",
            "Scheduled": "Scheduled Days", "Attended": "Days Attended",
        })
        title = ReportType.MONTHLY.value
        notes = [] if s.scheduled else ["No attendance records exist for the selected period."]
        return GeneratedReport(
            request=r, title=title, subtitle=self._scope(r), data=data, percent_columns=["Attendance %"],
            summary={
                "Working days recorded": str(s.working_days), "Employees": str(data["Employee ID"].nunique()),
                "Late instances": str(s.late), "Absences": str(s.absent), "Leave days": str(s.on_leave),
                "Overall attendance rate": fmt_pct(s.rate),
            },
            notes=notes,
        )

    def _department(self, r: ReportRequest) -> GeneratedReport:
        df = self.attendance.department_summary(r.start_date, r.end_date)
        if r.department:
            df = df[df["department"] == r.department]
        s = self.attendance.summary(r.start_date, r.end_date, r.department)
        data = df.rename(columns={"department": "Department", "Scheduled": "Scheduled Days",
                                  "Attended": "Days Attended", "Avg minutes late": "Avg Minutes Late"})
        best = data.sort_values("Attendance %", ascending=False).iloc[0] if len(data) else None
        return GeneratedReport(
            request=r, title=ReportType.DEPARTMENT.value, subtitle=self._scope(r), data=data.reset_index(drop=True),
            percent_columns=["Attendance %"],
            summary={
                "Departments": str(len(data)), "Working days recorded": str(s.working_days),
                "Overall attendance rate": fmt_pct(s.rate),
                "Highest attendance": f"{best['Department']} ({fmt_pct(best['Attendance %'])})" if best is not None else "-",
            },
            notes=[] if s.scheduled else ["No attendance records exist for the selected period."],
        )

    def _employee(self, r: ReportRequest) -> GeneratedReport:
        if not r.employee_id:
            raise ReportError("Select an employee for the Employee Attendance Report.")
        emp = self.employees.get(r.employee_id)
        if emp is None:
            raise ReportError(f"Employee {r.employee_id} was not found.")
        df = self.attendance.records(r.start_date, r.end_date, employee_id=r.employee_id)
        s = self.attendance.summary(r.start_date, r.end_date, employee_id=r.employee_id)
        data = pd.DataFrame({
            "Date": df["date"].dt.date,
            "Day": df["date"].dt.strftime("%A"),
            "Status": df["status"],
            "Check-in": df["check_in"].map(lambda t: fmt_time(t) if t else ""),
            "Check-out": df["check_out"].map(lambda t: fmt_time(t) if t else ""),
            "Work Hours": df["work_hours"].astype(float),
            "Minutes Late": df["minutes_late"].astype(int),
        })
        return GeneratedReport(
            request=r, title=ReportType.EMPLOYEE.value,
            subtitle=f"{emp.full_name} ({emp.employee_id}) · {emp.designation}, {emp.department} · "
                     f"{fmt_date(r.start_date)} - {fmt_date(r.end_date)}",
            data=data,
            summary={
                "Days recorded": str(s.scheduled), "Present (on time)": str(s.present), "Late": str(s.late),
                "Absent": str(s.absent), "On leave": str(s.on_leave), "Attendance rate": fmt_pct(s.rate),
                "Total hours": f"{data['Work Hours'].sum():.1f}",
            },
            notes=[] if s.scheduled else ["No attendance records exist for this employee in the selected period."],
        )

    def _leave(self, r: ReportRequest) -> GeneratedReport:
        df = self.leave.filter(statuses=r.leave_statuses, departments=[r.department] if r.department else None,
                               start=r.start_date, end=r.end_date)
        s = self.leave.summary(df)
        data = pd.DataFrame({
            "Leave ID": df["leave_id"], "Employee ID": df["employee_id"], "Employee Name": df["employee_name"],
            "Department": df["department"], "Leave Type": df["leave_type"],
            "Start Date": df["start_date"].dt.date, "End Date": df["end_date"].dt.date, "Days": df["days"],
            "Status": df["status"], "Applied On": df["applied_on"].dt.date,
            "Reviewed On": df["reviewed_on"].map(lambda v: v.date() if pd.notna(v) else None),
            "Reason": df["reason"],
        })
        by_type = df.groupby("leave_type")["days"].sum()
        summary = {
            "Total requests": str(s["total"]), "Pending": str(s["pending"]), "Approved": str(s["approved"]),
            "Rejected": str(s["rejected"]), "Approved leave days": f"{s['approved_days']:g}",
        }
        summary.update({f"{t} (days requested)": f"{v:g}" for t, v in by_type.items()})
        return GeneratedReport(
            request=r, title=ReportType.LEAVE.value, subtitle=self._scope(r), data=data, summary=summary,
            notes=[] if len(df) else ["No leave requests overlap the selected period."],
        )

    # --- Customised view -----------------------------------------------------------
    def customize(self, report: GeneratedReport, columns: list[str] | None = None,
                  statuses: list[str] | None = None, search: str = "") -> GeneratedReport:
        """Return the report limited to the chosen columns and rows (what the preview table shows).

        ``columns`` keeps the report's own column order; unknown names are ignored. ``statuses`` keeps only
        rows whose Status is in the list (when the report has a Status column). ``search`` keeps rows where
        any text cell contains it (case-insensitive). The Excel export uses exactly this data.
        """
        data = report.data
        total_rows, total_cols = len(data), len(data.columns)
        if columns is not None:
            wanted = set(columns)
            keep = [c for c in data.columns if c in wanted]
            if not keep:
                raise ReportError("Select at least one column to include in the report.")
            data = data[keep]
        mask = pd.Series(True, index=report.data.index)
        filters = []
        if statuses is not None and "Status" in report.data.columns:
            mask &= report.data["Status"].isin(statuses)
            filters.append("Status: " + (", ".join(statuses) or "none"))
        term = search.strip().lower()
        if term:
            text = report.data.fillna("").astype(str).apply(lambda col: col.str.lower().str.contains(term, regex=False))
            mask &= text.any(axis=1)
            filters.append(f'search "{search.strip()}"')
        data = data[mask].reset_index(drop=True)

        if len(data.columns) == total_cols and len(data) == total_rows:
            return report
        parts = []
        if len(data) != total_rows:
            parts.append(f"{len(data)} of {total_rows} rows" + (f" ({'; '.join(filters)})" if filters else ""))
        if len(data.columns) != total_cols:
            parts.append(f"{len(data.columns)} of {total_cols} columns")
        note = "Customised view: " + ", ".join(parts) + "."
        if len(data) != total_rows:
            note += " Summary figures cover the full report."
        return replace(report, data=data, percent_columns=[c for c in report.percent_columns if c in data.columns],
                       notes=[*report.notes, note])

    # --- Excel export -------------------------------------------------------------
    def to_excel(self, report: GeneratedReport) -> bytes:
        wb = Workbook()
        ws = wb.active
        ws.title = "Report"
        ncols = max(len(report.data.columns), 4)
        last_col = get_column_letter(ncols)

        navy = "1F3A5F"
        thin = Side(style="thin", color="D5DBE3")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)

        ws.merge_cells(f"A1:{last_col}1")
        ws["A1"] = f"{self.company_name} - {report.title}"
        ws["A1"].font = Font(size=16, bold=True, color=navy)
        ws.row_dimensions[1].height = 26
        ws.merge_cells(f"A2:{last_col}2")
        ws["A2"] = report.subtitle
        ws["A2"].font = Font(size=11, color="4A5568")
        ws.merge_cells(f"A3:{last_col}3")
        ws["A3"] = (f"Generated {fmt_datetime(report.generated_at)} · DEMONSTRATION DATA - fictional employees, "
                    "not real company records")
        ws["A3"].font = Font(size=9, italic=True, color="B7791F")

        row = 5
        ws.cell(row=row, column=1, value="Summary").font = Font(size=12, bold=True, color=navy)
        row += 1
        for key, value in report.summary.items():
            k = ws.cell(row=row, column=1, value=key)
            k.font = Font(bold=True, color="2D3748")
            k.fill = PatternFill("solid", fgColor="EEF2F7")
            k.border = border
            v = ws.cell(row=row, column=2, value=value)
            v.border = border
            v.alignment = Alignment(horizontal="left")
            row += 1
        if report.percent_columns:
            ws.cell(row=row, column=1, value=ATTENDANCE_RATE_DEFINITION).font = Font(size=9, italic=True, color="718096")
            row += 1
        for note in report.notes:
            ws.cell(row=row, column=1, value=f"Note: {note}").font = Font(size=9, italic=True, color="C53030")
            row += 1

        row += 1
        header_row = row
        header_fill = PatternFill("solid", fgColor=navy)
        for c, name in enumerate(report.data.columns, start=1):
            cell = ws.cell(row=header_row, column=c, value=str(name))
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border
        ws.row_dimensions[header_row].height = 22

        zebra = PatternFill("solid", fgColor="F7F9FC")
        for r_idx, record in enumerate(report.data.itertuples(index=False), start=header_row + 1):
            for c_idx, (name, value) in enumerate(zip(report.data.columns, record), start=1):
                if value is None or (isinstance(value, float) and pd.isna(value)) or value is pd.NaT:
                    value = None
                elif isinstance(value, pd.Timestamp):
                    value = value.date()
                if name in report.percent_columns and value is not None:
                    value = float(value) / 100
                cell = ws.cell(row=r_idx, column=c_idx, value=value)
                cell.border = border
                if (r_idx - header_row) % 2 == 0:
                    cell.fill = zebra
                if name in report.percent_columns:
                    cell.number_format = "0.0%"
                elif isinstance(value, dt.date):
                    cell.number_format = "dd-mmm-yyyy"
                    cell.alignment = Alignment(horizontal="center")
                elif isinstance(value, float):
                    cell.number_format = "0.00" if "Hours" in str(name) else "0.##"

        # Column widths based on content.
        for c_idx, name in enumerate(report.data.columns, start=1):
            values = [str(name)] + [str(v) for v in report.data.iloc[:, c_idx - 1].head(500).tolist()]
            width = min(max(len(v) for v in values) + 3, 48)
            ws.column_dimensions[get_column_letter(c_idx)].width = max(width, 11)
        summary_width = max([len(k) for k in report.summary] + [12]) + 3
        ws.column_dimensions["A"].width = max(ws.column_dimensions["A"].width or 0, summary_width)

        if len(report.data):
            ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(report.data.columns))}{header_row + len(report.data)}"
        ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
        ws.sheet_view.showGridLines = False
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.print_title_rows = f"{header_row}:{header_row}"

        buffer = io.BytesIO()
        wb.save(buffer)
        return buffer.getvalue()

    def save(self, report: GeneratedReport, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / report.filename
        path.write_bytes(self.to_excel(report))
        return path
