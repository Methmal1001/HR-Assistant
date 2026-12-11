"""Repository interfaces.

The UI and services depend only on these abstractions. Phase 1 uses the JSON
implementations; Phase 2 can add API-backed implementations (e.g. calling the
ASP.NET Core HR API) without changing services or UI code.
"""

from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod
from dataclasses import dataclass

from models import AttendanceRecord, Employee, LeaveRequest, LeaveStatus


class DataLoadError(Exception):
    """Raised when HR data cannot be loaded or is invalid. Message is user-safe."""


class EmployeeRepository(ABC):
    @abstractmethod
    def get_all(self) -> list[Employee]: ...

    def get_by_id(self, employee_id: str) -> Employee | None:
        return next((e for e in self.get_all() if e.employee_id == employee_id), None)


class AttendanceRepository(ABC):
    @abstractmethod
    def get_all(self) -> list[AttendanceRecord]: ...

    def get_by_date_range(self, start: dt.date, end: dt.date) -> list[AttendanceRecord]:
        return [r for r in self.get_all() if start <= r.date <= end]

    def get_by_employee(self, employee_id: str) -> list[AttendanceRecord]:
        return [r for r in self.get_all() if r.employee_id == employee_id]


class LeaveRepository(ABC):
    @abstractmethod
    def get_all(self) -> list[LeaveRequest]: ...

    @abstractmethod
    def update_status(
        self, leave_id: str, status: LeaveStatus, reviewed_on: dt.date, note: str | None = None
    ) -> LeaveRequest: ...

    def get_by_id(self, leave_id: str) -> LeaveRequest | None:
        return next((l for l in self.get_all() if l.leave_id == leave_id), None)


@dataclass(frozen=True)
class RepositoryBundle:
    employees: EmployeeRepository
    attendance: AttendanceRepository
    leave: LeaveRepository
    source_name: str
    reference_date: dt.date | None = None
    # Live calendar (HR API): "today" is the real date; holidays are not working days.
    live_calendar: bool = False
    holidays: frozenset[dt.date] = frozenset()
