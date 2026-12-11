"""Leave management business logic."""

from __future__ import annotations

import datetime as dt
from typing import Callable

import pandas as pd

from config.constants import LEAVE_STATUS_ORDER
from models import LeaveRequest, LeaveStatus, LeaveType
from repositories.base import LeaveRepository
from services.employee_service import EmployeeService
from utils.helpers import working_days

LEAVE_COLUMNS = [
    "leave_id", "employee_id", "employee_name", "department", "leave_type", "start_date",
    "end_date", "days", "reason", "status", "applied_on", "reviewed_on", "reviewer_note",
]


class LeaveActionError(Exception):
    """User-safe error for invalid demo approve/reject actions."""


class LeaveService:
    def __init__(
        self,
        repository: LeaveRepository,
        employees: EmployeeService,
        reference_date: Callable[[], dt.date],
    ):
        self._repo = repository
        self._employees = employees
        self._reference_date = reference_date
        self._df = pd.DataFrame(columns=LEAVE_COLUMNS)
        self.refresh()

    def refresh(self) -> None:
        rows = []
        for l in self._repo.get_all():
            rows.append({
                "leave_id": l.leave_id,
                "employee_id": l.employee_id,
                "leave_type": l.leave_type.value,
                "start_date": pd.Timestamp(l.start_date),
                "end_date": pd.Timestamp(l.end_date),
                "days": l.days,
                "reason": l.reason,
                "status": l.status.value,
                "applied_on": pd.Timestamp(l.applied_on),
                "reviewed_on": pd.Timestamp(l.reviewed_on) if l.reviewed_on else pd.NaT,
                "reviewer_note": l.reviewer_note,
            })
        df = pd.DataFrame(rows)
        if df.empty:
            self._df = pd.DataFrame(columns=LEAVE_COLUMNS)
            return
        emp = self._employees.dataframe()[["employee_id", "employee_name", "department"]]
        df = df.merge(emp, on="employee_id", how="left")
        df["employee_name"] = df["employee_name"].fillna("Unknown employee")
        df["department"] = df["department"].fillna("Unassigned")
        self._df = df[LEAVE_COLUMNS].sort_values("leave_id", ascending=False, ignore_index=True)

    @property
    def reference_date(self) -> dt.date:
        return self._reference_date()

    # --- Queries ----------------------------------------------------------------
    def dataframe(self) -> pd.DataFrame:
        return self._df.copy()

    def get(self, leave_id: str) -> LeaveRequest | None:
        return self._repo.get_by_id(leave_id)

    def leave_types(self) -> list[str]:
        return [t.value for t in LeaveType]

    def filter(
        self,
        statuses: list[str] | None = None,
        leave_types: list[str] | None = None,
        departments: list[str] | None = None,
        start: dt.date | None = None,
        end: dt.date | None = None,
        employee_id: str | None = None,
        query: str = "",
    ) -> pd.DataFrame:
        """Filter requests; `start`/`end` keep requests whose leave period overlaps the range."""
        df = self._df
        if statuses:
            df = df[df["status"].isin(statuses)]
        if leave_types:
            df = df[df["leave_type"].isin(leave_types)]
        if departments:
            df = df[df["department"].isin(departments)]
        if start:
            df = df[df["end_date"] >= pd.Timestamp(start)]
        if end:
            df = df[df["start_date"] <= pd.Timestamp(end)]
        if employee_id:
            df = df[df["employee_id"] == employee_id]
        query = (query or "").strip().lower()
        if query:
            hay = (df["leave_id"] + " " + df["employee_id"] + " " + df["employee_name"] + " " + df["reason"]).str.lower()
            df = df[hay.str.contains(query, regex=False)]
        return df.reset_index(drop=True)

    def on_leave(self, day: dt.date | None = None, department: str | None = None) -> pd.DataFrame:
        """Employees with an APPROVED leave covering `day` (default: reference date)."""
        day = day or self.reference_date
        ts = pd.Timestamp(day)
        df = self._df[
            (self._df["status"] == LeaveStatus.APPROVED.value)
            & (self._df["start_date"] <= ts)
            & (self._df["end_date"] >= ts)
        ]
        if department:
            df = df[df["department"] == department]
        return df.sort_values("employee_name").reset_index(drop=True)

    def upcoming(self, days: int = 30) -> pd.DataFrame:
        ref = pd.Timestamp(self.reference_date)
        df = self._df[
            (self._df["status"].isin([LeaveStatus.APPROVED.value, LeaveStatus.PENDING.value]))
            & (self._df["start_date"] > ref)
            & (self._df["start_date"] <= ref + pd.Timedelta(days=days))
        ]
        return df.sort_values("start_date").reset_index(drop=True)

    def summary(self, df: pd.DataFrame | None = None) -> dict:
        df = self._df if df is None else df
        counts = df["status"].value_counts()
        approved = df[df["status"] == LeaveStatus.APPROVED.value]
        return {
            "total": int(len(df)),
            "pending": int(counts.get("Pending", 0)),
            "approved": int(counts.get("Approved", 0)),
            "rejected": int(counts.get("Rejected", 0)),
            "approved_days": float(approved["days"].sum()),
            "on_leave_today": int(len(self.on_leave())),
        }

    def type_distribution(self, df: pd.DataFrame | None = None) -> pd.DataFrame:
        df = self._df if df is None else df
        out = df.groupby("leave_type").agg(requests=("leave_id", "count"), days=("days", "sum")).reset_index()
        order = {t: i for i, t in enumerate(self.leave_types())}
        return out.sort_values("leave_type", key=lambda s: s.map(order), ignore_index=True)

    def status_by_department(self) -> pd.DataFrame:
        pivot = self._df.pivot_table(index="department", columns="status", values="leave_id",
                                     aggfunc="count", fill_value=0)
        for s in LEAVE_STATUS_ORDER:
            if s not in pivot.columns:
                pivot[s] = 0
        pivot = pivot[LEAVE_STATUS_ORDER].astype(int)
        pivot.columns.name = None
        return pivot.reset_index()

    def monthly_leave_days(self, statuses: tuple[str, ...] = ("Approved",)) -> pd.DataFrame:
        """Working leave days per calendar month and leave type (days split across months)."""
        rows = []
        for _, r in self._df[self._df["status"].isin(statuses)].iterrows():
            for d in working_days(r["start_date"].date(), r["end_date"].date()):
                rows.append({"month": pd.Timestamp(d.year, d.month, 1), "leave_type": r["leave_type"]})
        if not rows:
            return pd.DataFrame(columns=["month", "leave_type", "days"])
        out = pd.DataFrame(rows).groupby(["month", "leave_type"]).size().reset_index(name="days")
        return out.sort_values(["month", "leave_type"], ignore_index=True)

    # --- Demonstration actions (in-memory only) ---------------------------------
    def _review(self, leave_id: str, status: LeaveStatus, note: str | None) -> LeaveRequest:
        leave = self._repo.get_by_id(leave_id)
        if leave is None:
            raise LeaveActionError(f"Leave request {leave_id} was not found.")
        if leave.status != LeaveStatus.PENDING:
            raise LeaveActionError(
                f"Leave request {leave_id} is already {leave.status.value.lower()}; only pending requests can be reviewed."
            )
        updated = self._repo.update_status(leave_id, status, self.reference_date, note)
        self.refresh()
        return updated

    def demo_approve(self, leave_id: str, note: str | None = None) -> LeaveRequest:
        return self._review(leave_id, LeaveStatus.APPROVED, note or "Approved (demo action)")

    def demo_reject(self, leave_id: str, note: str | None = None) -> LeaveRequest:
        return self._review(leave_id, LeaveStatus.REJECTED, note or "Rejected (demo action)")
