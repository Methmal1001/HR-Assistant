"""Attendance calculations (all numbers are computed here with pandas, never by the LLM)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import asdict, dataclass

import pandas as pd

from config.constants import ABSENT_CUTOFF, ATTENDANCE_STATUS_ORDER, NOT_CHECKED_IN, SHIFT_START
from repositories.base import AttendanceRepository
from services.employee_service import EmployeeService
from utils.helpers import time_to_minutes

ATTENDANCE_COLUMNS = [
    "record_id", "employee_id", "employee_name", "department", "designation", "date",
    "status", "check_in", "check_out", "work_hours", "minutes_late",
]


def attendance_rate(present: int, late: int, scheduled: int, on_leave: int) -> float:
    """(Present + Late) / (Scheduled - On leave) as a percentage; 0 when nobody was expected."""
    expected = scheduled - on_leave
    return round((present + late) / expected * 100, 1) if expected > 0 else 0.0


@dataclass(frozen=True)
class AttendanceSummary:
    start: dt.date
    end: dt.date
    working_days: int
    scheduled: int
    present: int
    late: int
    absent: int
    on_leave: int
    not_checked_in: int = 0

    @property
    def attended(self) -> int:
        return self.present + self.late

    @property
    def rate(self) -> float:
        return attendance_rate(self.present, self.late, self.scheduled, self.on_leave)

    def as_dict(self) -> dict:
        return {**asdict(self), "attended": self.attended, "attendance_rate": self.rate}


class AttendanceService:
    def __init__(self, repository: AttendanceRepository, employees: EmployeeService,
                 clock: Callable[[], dt.datetime] = dt.datetime.now,
                 expected_today: Callable[[dt.date], dict[str, str]] | None = None):
        """``expected_today`` switches on the *live calendar* (HR API source): "today" is always the real current
        date, and it returns {employee_id: status} for everyone expected at work on a day ("Not Checked In",
        or "On Leave" for approved leave). Employees without a record today are added with that status, so
        today's attendance is complete even before the HR system has received any punches.
        """
        self._repo = repository
        self._employees = employees
        self._clock = clock
        self._expected_today = expected_today
        self.last_record_date: dt.date | None = None  # latest date with a real record from the source
        self.records_today = 0  # real records for today (live calendar)
        self._df = pd.DataFrame(columns=ATTENDANCE_COLUMNS)
        self.snapshot: dt.datetime = clock()
        self.refresh()

    def refresh(self) -> None:
        """Rebuild the attendance table as of the current time (see `_apply_clock`)."""
        self.snapshot = self._clock().replace(second=0, microsecond=0)
        records = self._repo.get_all()
        shift_start = time_to_minutes(SHIFT_START)
        rows = [
            {
                "record_id": r.record_id,
                "employee_id": r.employee_id,
                "date": pd.Timestamp(r.date),
                "status": r.status.value,
                "check_in": r.check_in,
                "check_out": r.check_out,
                "work_hours": r.work_hours,
                "minutes_late": (
                    0 if r.status.value != "Late" or not r.check_in else
                    r.minutes_late if r.minutes_late is not None else
                    max(time_to_minutes(r.check_in) - shift_start, 0)
                ),
            }
            for r in records
        ]
        today = self.snapshot.date()
        self.last_record_date = max((r.date for r in records), default=None)
        self.records_today = sum(1 for r in records if r.date == today)
        if self._expected_today is not None:
            have = {r.employee_id for r in records if r.date == today}
            for emp_id, status in self._expected_today(today).items():
                if emp_id not in have:
                    rows.append({"record_id": f"NOREC-{emp_id}", "employee_id": emp_id, "date": pd.Timestamp(today),
                                 "status": status, "check_in": None, "check_out": None, "work_hours": None,
                                 "minutes_late": 0})
        df = pd.DataFrame(rows)
        if df.empty:
            self._df = pd.DataFrame(columns=ATTENDANCE_COLUMNS)
            return
        df = self._apply_clock(df)
        emp = self._employees.dataframe()[["employee_id", "employee_name", "department", "designation"]]
        df = df.merge(emp, on="employee_id", how="left")
        df["employee_name"] = df["employee_name"].fillna("Unknown employee")
        df["department"] = df["department"].fillna("Unassigned")
        df["designation"] = df["designation"].fillna("-")
        self._df = df[ATTENDANCE_COLUMNS].sort_values(["date", "employee_id"], ignore_index=True)

    def _apply_clock(self, df: pd.DataFrame) -> pd.DataFrame:
        """Show today's attendance as it stands right now.

        Records for today can contain times later than the current time (the demo data plans the
        whole day). Those have not happened yet: a check-in after now means the employee has not
        checked in yet, a check-out after now means they are still at work, and nobody counts as
        absent before ABSENT_CUTOFF. Past days are unchanged.
        """
        now = self.snapshot
        today = df["date"] == pd.Timestamp(now.date())
        if not today.any():
            return df
        df = df.copy()
        later = lambda col: df[col].map(lambda t: t is not None and not pd.isna(t) and t > now.time())  # noqa: E731
        not_in = today & (later("check_in") | ((df["status"] == "Absent") & (now.time() < ABSENT_CUTOFF)))
        df.loc[not_in, ["status"]] = NOT_CHECKED_IN
        df.loc[not_in, ["check_in", "check_out", "work_hours"]] = None
        df.loc[not_in, "minutes_late"] = 0
        still_working = today & ~not_in & later("check_out")
        df.loc[still_working, ["check_out", "work_hours"]] = None
        return df

    @property
    def live_calendar(self) -> bool:
        return self._expected_today is not None

    def as_of(self) -> dt.date | dt.datetime:
        """When the figures are valid: the current time when the data reaches today, else the last data date."""
        ref = self.reference_date()
        return self.snapshot if ref == self.snapshot.date() else ref

    # --- Basic accessors --------------------------------------------------------
    @property
    def has_data(self) -> bool:
        return not self._df.empty

    def reference_date(self) -> dt.date:
        """'Today' = the latest date with a full attendance sheet.

        A day counts when it has at least half as many records as the busiest day, so a day holding only a
        few manual entries (e.g. a source system before its daily sync) is not taken as "today".
        """
        if self._expected_today is not None:
            return self.snapshot.date()  # live calendar: today is today
        if self._df.empty:
            return dt.date.today()
        counts = self._df.groupby("date").size()
        return counts[counts >= counts.max() / 2].index.max().date()

    def date_range(self) -> tuple[dt.date, dt.date]:
        if self._df.empty:
            today = dt.date.today()
            return today, today
        return self._df["date"].min().date(), self._df["date"].max().date()

    def available_months(self) -> list[tuple[int, int]]:
        if self._df.empty:
            return []
        months = self._df["date"].dt.to_period("M").drop_duplicates().sort_values()
        return [(p.year, p.month) for p in months]

    def recorded_days(self, start: dt.date, end: dt.date) -> list[dt.date]:
        df = self.records(start, end)
        return sorted({d.date() for d in df["date"]})

    def records(
        self,
        start: dt.date | None = None,
        end: dt.date | None = None,
        department: str | None = None,
        statuses: list[str] | None = None,
        employee_id: str | None = None,
    ) -> pd.DataFrame:
        df = self._df
        if start:
            df = df[df["date"] >= pd.Timestamp(start)]
        if end:
            df = df[df["date"] <= pd.Timestamp(end)]
        if department:
            df = df[df["department"] == department]
        if statuses:
            df = df[df["status"].isin(statuses)]
        if employee_id:
            df = df[df["employee_id"] == employee_id]
        return df.reset_index(drop=True)

    # --- Summaries ----------------------------------------------------------------
    def summary(self, start: dt.date, end: dt.date, department: str | None = None,
                employee_id: str | None = None) -> AttendanceSummary:
        df = self.records(start, end, department=department, employee_id=employee_id)
        counts = df["status"].value_counts()
        return AttendanceSummary(
            start=start,
            end=end,
            working_days=int(df["date"].nunique()),
            scheduled=int(len(df)),
            present=int(counts.get("Present", 0)),
            late=int(counts.get("Late", 0)),
            absent=int(counts.get("Absent", 0)),
            on_leave=int(counts.get("On Leave", 0)),
            not_checked_in=int(counts.get(NOT_CHECKED_IN, 0)),
        )

    def daily_summary(self, day: dt.date, department: str | None = None) -> AttendanceSummary:
        return self.summary(day, day, department)

    def _status_pivot(self, df: pd.DataFrame, by: str | list[str]) -> pd.DataFrame:
        pivot = df.pivot_table(index=by, columns="status", values="record_id", aggfunc="count", fill_value=0)
        for status in ATTENDANCE_STATUS_ORDER:
            if status not in pivot.columns:
                pivot[status] = 0
        pivot = pivot[ATTENDANCE_STATUS_ORDER].astype(int)
        pivot.columns.name = None
        pivot["Scheduled"] = pivot[ATTENDANCE_STATUS_ORDER].sum(axis=1)
        pivot["Attended"] = pivot["Present"] + pivot["Late"]
        expected = pivot["Scheduled"] - pivot["On Leave"]
        pivot["Attendance %"] = (pivot["Attended"] / expected.where(expected > 0) * 100).fillna(0).round(1)
        return pivot.reset_index()

    def daily_trend(self, start: dt.date, end: dt.date, department: str | None = None) -> pd.DataFrame:
        df = self.records(start, end, department=department)
        if df.empty:
            return pd.DataFrame(columns=["date", *ATTENDANCE_STATUS_ORDER, "Scheduled", "Attended", "Attendance %"])
        return self._status_pivot(df, "date")

    def monthly_overview(self, department: str | None = None) -> pd.DataFrame:
        df = self.records(department=department)
        if df.empty:
            return pd.DataFrame()
        df = df.assign(month=df["date"].dt.to_period("M").dt.to_timestamp())
        out = self._status_pivot(df, "month")
        days = df.groupby("month")["date"].nunique().reset_index(name="Working days")
        return out.merge(days, on="month")

    def department_summary(self, start: dt.date, end: dt.date) -> pd.DataFrame:
        df = self.records(start, end)
        if df.empty:
            return pd.DataFrame(columns=["department", "Employees", *ATTENDANCE_STATUS_ORDER,
                                         "Scheduled", "Attended", "Attendance %", "Avg minutes late"])
        out = self._status_pivot(df, "department")
        heads = df.groupby("department")["employee_id"].nunique().reset_index(name="Employees")
        late = df[df["status"] == "Late"].groupby("department")["minutes_late"].mean().round(0)
        out = heads.merge(out, on="department")
        out["Avg minutes late"] = out["department"].map(late).fillna(0).astype(int)
        return out.sort_values("department", ignore_index=True)

    def employee_summary(self, start: dt.date, end: dt.date, department: str | None = None) -> pd.DataFrame:
        df = self.records(start, end, department=department)
        if df.empty:
            return pd.DataFrame(columns=["employee_id", "employee_name", "department", "designation",
                                         *ATTENDANCE_STATUS_ORDER, "Scheduled", "Attended", "Attendance %",
                                         "Avg check-in", "Total hours"])
        out = self._status_pivot(df, ["employee_id", "employee_name", "department", "designation"])
        attended = df[df["check_in"].notna()].copy()
        attended["ci_min"] = attended["check_in"].map(time_to_minutes)
        avg_ci = attended.groupby("employee_id")["ci_min"].mean()
        hours = attended.groupby("employee_id")["work_hours"].sum().round(1)
        out["Avg check-in"] = out["employee_id"].map(avg_ci).map(
            lambda m: f"{int(m) // 60:02d}:{int(m) % 60:02d}" if pd.notna(m) else "-"
        )
        out["Total hours"] = out["employee_id"].map(hours).fillna(0.0)
        return out.sort_values("employee_id", ignore_index=True)

    def top_late(self, start: dt.date, end: dt.date, limit: int = 5) -> pd.DataFrame:
        df = self.records(start, end, statuses=["Late"])
        if df.empty:
            return pd.DataFrame(columns=["employee_id", "employee_name", "department", "late_days", "avg_minutes_late"])
        out = df.groupby(["employee_id", "employee_name", "department"]).agg(
            late_days=("record_id", "count"), avg_minutes_late=("minutes_late", "mean")
        ).reset_index()
        out["avg_minutes_late"] = out["avg_minutes_late"].round(0).astype(int)
        return out.sort_values(["late_days", "avg_minutes_late"], ascending=False).head(limit).reset_index(drop=True)

    def top_absent(self, start: dt.date, end: dt.date, limit: int = 5) -> pd.DataFrame:
        df = self.records(start, end, statuses=["Absent"])
        if df.empty:
            return pd.DataFrame(columns=["employee_id", "employee_name", "department", "absent_days"])
        out = df.groupby(["employee_id", "employee_name", "department"]).size().reset_index(name="absent_days")
        return out.sort_values("absent_days", ascending=False).head(limit).reset_index(drop=True)
