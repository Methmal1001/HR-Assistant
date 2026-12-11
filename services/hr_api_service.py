"""Every HRManagement.API endpoint, called with the signed-in user's own session.

Reads: all GET endpoints of the API (organisation, attendance, leave, payroll, policies, performance, training,
disciplinary, documents, holidays, reports, and - for System Administrators - users, roles, audit log, settings).
Writes: the API's only write endpoint, a manual attendance entry (``POST /api/attendance``), always checked first
with ``POST /api/attendance/preview`` (same rules, nothing saved) and saved only after the user confirms.

The API enforces permissions; a 403 becomes ``PermissionDeniedError`` with a user-safe message.
(The API's own AI assistant endpoints, /api/ai/*, are not used: this app is the AI assistant.)
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Any

from repositories.api_repository import HRApiClient, HRApiError

logger = logging.getLogger(__name__)

MAX_ROWS = 500  # upper limit when reading paged lists for the UI / AI


class PermissionDeniedError(HRApiError):
    """The signed-in user's role may not use this endpoint."""


class ValidationFailedError(HRApiError):
    """The API refused a write because the data breaks its rules."""

    def __init__(self, message: str, errors: list[str]):
        super().__init__(message)
        self.errors = errors


@dataclass(frozen=True)
class Endpoint:
    key: str
    title: str
    path: str
    group: str
    admin_only: bool = False
    paged: bool = True
    description: str = ""


# The read endpoints shown on the "HR System" page and available to the AI.
ENDPOINTS: list[Endpoint] = [
    Endpoint("departments", "Departments", "/api/departments", "Organisation", paged=False),
    Endpoint("designations", "Designations", "/api/designations", "Organisation", paged=False),
    Endpoint("shifts", "Shifts", "/api/shifts", "Organisation", paged=False),
    Endpoint("holidays", "Holidays", "/api/holidays", "Organisation", paged=False),
    Endpoint("documents", "Employee documents", "/api/employee-documents", "Organisation"),
    Endpoint("leave_balances", "Leave balances", "/api/leave/balances", "Leave"),
    Endpoint("leave_types", "Leave types", "/api/leave/summary", "Leave", paged=False),
    Endpoint("payroll", "Payroll", "/api/payroll", "Payroll"),
    Endpoint("policies", "HR policies", "/api/policies", "Policies", paged=False),
    Endpoint("performance", "Performance reviews", "/api/performance-reviews", "People"),
    Endpoint("training", "Training", "/api/training", "People"),
    Endpoint("disciplinary", "Disciplinary cases", "/api/disciplinary", "People"),
    Endpoint("late_report", "Late arrivals report", "/api/reports/late-arrivals", "Reports", paged=False),
    Endpoint("leave_usage", "Leave usage report", "/api/reports/leave-usage", "Reports", paged=False),
    Endpoint("headcount", "Headcount report", "/api/reports/headcount", "Reports", paged=False),
    Endpoint("attendance_monthly", "Monthly attendance report", "/api/reports/attendance-monthly", "Reports",
             paged=False),
    Endpoint("users", "User accounts", "/api/users", "Administration", admin_only=True),
    Endpoint("roles", "Roles", "/api/roles", "Administration", admin_only=True, paged=False),
    Endpoint("audit", "Audit log", "/api/audit-logs", "Administration", admin_only=True),
    Endpoint("settings", "System settings", "/api/settings", "Administration", admin_only=True, paged=False),
]
ENDPOINT_BY_KEY = {e.key: e for e in ENDPOINTS}


@dataclass
class AttendanceEntry:
    """A manual attendance entry (the API's CreateAttendanceRequest)."""

    employee: str  # employee code (EMP0012) or a name matching exactly one employee
    attendance_date: dt.date
    in_time: dt.time | None = None
    out_time: dt.time | None = None
    remarks: str | None = None

    def payload(self) -> dict:
        return {
            "employee": self.employee,
            "attendanceDate": self.attendance_date.isoformat(),
            "inTime": self.in_time.strftime("%H:%M:%S") if self.in_time else None,
            "outTime": self.out_time.strftime("%H:%M:%S") if self.out_time else None,
            "remarks": (self.remarks or None),
        }


@dataclass
class AttendancePreview:
    """What the API would save (AttendancePreviewDto). ``errors`` non-empty = cannot be saved."""

    employee_code: str | None
    employee_name: str | None
    department: str | None
    attendance_date: dt.date
    in_time: str | None
    out_time: str | None
    work_minutes: int | None
    status: str | None
    shift: str | None
    remarks: str | None
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.employee_code)

    @classmethod
    def from_api(cls, d: dict) -> "AttendancePreview":
        emp = d.get("employee") or {}
        return cls(
            employee_code=emp.get("code"), employee_name=emp.get("name"), department=emp.get("department"),
            attendance_date=dt.date.fromisoformat(str(d.get("attendanceDate"))[:10]),
            in_time=(d.get("inTime") or None) and str(d["inTime"])[:5],
            out_time=(d.get("outTime") or None) and str(d["outTime"])[:5],
            work_minutes=d.get("workMinutes"), status=d.get("status"), shift=d.get("shift"),
            remarks=d.get("remarks"), errors=[str(e) for e in d.get("errors") or []],
        )

    def rows(self) -> list[tuple[str, str]]:
        work = (f"{self.work_minutes // 60}h {self.work_minutes % 60:02d}m" if self.work_minutes is not None else "-")
        return [
            ("Employee", f"{self.employee_name} ({self.employee_code})" if self.employee_code else "-"),
            ("Department", self.department or "-"),
            ("Date", self.attendance_date.strftime("%a, %d %b %Y")),
            ("Clock-in", _ampm(self.in_time)), ("Clock-out", _ampm(self.out_time)),
            ("Work time", work), ("Status", self.status or "-"), ("Shift", self.shift or "-"),
            ("Remarks", self.remarks or "-"),
        ]


def _ampm(hhmm: str | None) -> str:
    if not hhmm:
        return "-"
    return dt.datetime.strptime(hhmm, "%H:%M").strftime("%I:%M %p")


class HRApiGateway:
    def __init__(self, client: HRApiClient, roles: list[str] | None = None):
        self.client = client
        self.roles = list(roles or [])

    @property
    def is_admin(self) -> bool:
        return "System Administrator" in self.roles

    def available(self) -> list[Endpoint]:
        return [e for e in ENDPOINTS if self.is_admin or not e.admin_only]

    # --- reads ------------------------------------------------------------------------------
    def _get(self, path: str, **params: Any) -> Any:
        try:
            return self.client.get(path, **params)
        except HRApiError as exc:
            if "no permission" in str(exc):
                raise PermissionDeniedError(f"Your role cannot view this information ({path}).") from exc
            raise

    def _list(self, path: str, limit: int = MAX_ROWS, **params: Any) -> list[dict]:
        """All items of a paged endpoint (up to ``limit``)."""
        items: list[dict] = []
        page = 1
        while len(items) < limit:
            data = self._get(path, page=page, pageSize=100, **params)
            batch = data.get("items", []) if isinstance(data, dict) else []
            items.extend(batch)
            if not batch or len(items) >= int(data.get("totalCount") or 0):
                break
            page += 1
        return items[:limit]

    def read(self, key: str, **params: Any) -> list[dict]:
        """Rows of one endpoint from ENDPOINTS (flattened for tables)."""
        ep = ENDPOINT_BY_KEY[key]
        if ep.admin_only and not self.is_admin:
            raise PermissionDeniedError(f"{ep.title} is only available to System Administrators.")
        params = {k: v for k, v in params.items() if v not in (None, "")}
        if key == "leave_types":
            return self._get(ep.path).get("leaveTypes", [])
        if key == "attendance_monthly":
            data = self._get(ep.path, **params)
            return data.get("rows", []) if isinstance(data, dict) else []
        if key == "headcount":
            data = self._get(ep.path, **params)
            return data if isinstance(data, list) else data.get("rows", [])
        data = self._list(ep.path, **params) if ep.paged else self._get(ep.path, **params)
        return data if isinstance(data, list) else data.get("items", [])

    def report_periods(self) -> dict:
        return self._get("/api/reports/periods")

    def payroll_summary(self, year: int | None = None, month: int | None = None) -> dict:
        return self._get("/api/payroll/summary", year=year, month=month)

    def leave_summary(self) -> dict:
        return self._get("/api/leave/summary")

    def dashboard_summary(self) -> dict:
        return self._get("/api/dashboard/summary")

    def policy(self, policy_id: int) -> dict:
        return self._get(f"/api/policies/{int(policy_id)}")

    def audit_actions(self) -> list[str]:
        return self._get("/api/audit-logs/actions") if self.is_admin else []

    def health(self) -> dict:
        return self._get("/api/health")

    # --- write: manual attendance -------------------------------------------------------------
    def _post(self, path: str, body: dict) -> tuple[int, Any]:
        if not self.client.signed_in:
            from repositories.api_repository import SessionExpiredError

            raise SessionExpiredError("You are not signed in.")
        r = self.client._request("POST", path, json=body)
        if r.status_code == 401:
            from repositories.api_repository import SessionExpiredError

            self.client.signed_in = False
            raise SessionExpiredError("Your session has expired. Please sign in again.")
        if r.status_code == 403:
            raise PermissionDeniedError("Your role is not allowed to add attendance records.")
        try:
            data = r.json()
        except ValueError:
            data = None
        return r.status_code, data

    def preview_attendance(self, entry: AttendanceEntry) -> AttendancePreview:
        """POST /api/attendance/preview - the API's own checks; nothing is saved."""
        code, data = self._post("/api/attendance/preview", entry.payload())
        if code == 200 and isinstance(data, dict):
            return AttendancePreview.from_api(data)
        raise ValidationFailedError(_problem_text(data, code), _problem_errors(data))

    def create_attendance(self, entry: AttendanceEntry) -> dict:
        """POST /api/attendance - saves the record (the API checks everything again and writes an audit entry)."""
        code, data = self._post("/api/attendance", entry.payload())
        if code in (200, 201) and isinstance(data, dict):
            logger.info("Attendance record %s added for %s on %s", data.get("id"), entry.employee,
                        entry.attendance_date)
            return data
        errors = _problem_errors(data)
        raise ValidationFailedError(errors[0] if errors else _problem_text(data, code), errors)


def _problem_errors(data: Any) -> list[str]:
    if isinstance(data, dict) and isinstance(data.get("errors"), dict):
        return [str(m) for msgs in data["errors"].values() for m in (msgs if isinstance(msgs, list) else [msgs])]
    return []


def _problem_text(data: Any, code: int) -> str:
    errors = _problem_errors(data)
    if errors:
        return " ".join(errors)
    if isinstance(data, dict) and data.get("title"):
        return str(data["title"])
    return f"The HR API refused the request (HTTP {code})."
