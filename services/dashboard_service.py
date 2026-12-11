"""Aggregates figures for the dashboard from the other services."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pandas as pd

from services.attendance_service import AttendanceService, AttendanceSummary
from services.employee_service import EmployeeService
from services.leave_service import LeaveService


@dataclass(frozen=True)
class Activity:
    date: dt.date
    kind: str  # leave_applied | leave_approved | leave_rejected | joined
    title: str
    detail: str


class DashboardService:
    def __init__(self, employees: EmployeeService, attendance: AttendanceService, leave: LeaveService):
        self.employees = employees
        self.attendance = attendance
        self.leave = leave

    def today(self) -> dt.date:
        return self.attendance.reference_date()

    def kpis(self) -> dict:
        today = self.today()
        s: AttendanceSummary = self.attendance.daily_summary(today)
        head = self.employees.headcount()
        prev_days = [d for d in self.attendance.recorded_days(today - dt.timedelta(days=14), today) if d < today]
        prev = self.attendance.daily_summary(prev_days[-1]) if prev_days else None
        return {
            "date": today,
            "total_employees": head["current"],
            "present": s.attended,
            "present_on_time": s.present,
            "absent": s.absent,
            "late": s.late,
            "on_leave": s.on_leave,
            "not_checked_in": s.not_checked_in,
            "scheduled": s.scheduled,
            "attendance_rate": s.rate,
            "previous": prev,
            "pending_leave": self.leave.summary()["pending"],
        }

    def recent_activities(self, limit: int = 8) -> list[Activity]:
        today = pd.Timestamp(self.today())
        df = self.leave.dataframe()
        events: list[Activity] = []
        for _, r in df.iterrows():
            span = f"{r['leave_type']} · {r['start_date']:%d %b} - {r['end_date']:%d %b} ({r['days']:g}d)"
            if r["applied_on"] <= today:
                events.append(Activity(r["applied_on"].date(), "leave_applied",
                                       f"{r['employee_name']} applied for leave", span))
            if pd.notna(r["reviewed_on"]) and r["reviewed_on"] <= today and r["status"] != "Pending":
                kind = "leave_approved" if r["status"] == "Approved" else "leave_rejected"
                events.append(Activity(r["reviewed_on"].date(), kind,
                                       f"Leave {r['status'].lower()} for {r['employee_name']}", span))
        emp = self.employees.current()
        recent = emp[emp["joining_date"] >= today - pd.Timedelta(days=120)]
        for _, e in recent.iterrows():
            events.append(Activity(e["joining_date"].date(), "joined",
                                   f"{e['employee_name']} joined {e['department']}",
                                   f"{e['designation']} · {e['employment_status']}"))
        order = {"leave_approved": 0, "leave_rejected": 0, "joined": 1, "leave_applied": 2}
        events.sort(key=lambda a: (a.date, -order.get(a.kind, 3)), reverse=True)
        return events[:limit]
