"""Employee domain model."""

from __future__ import annotations

import datetime as dt
from enum import Enum

from pydantic import Field

from models.base import DomainModel


class EmploymentStatus(str, Enum):
    ACTIVE = "Active"
    PROBATION = "Probation"
    CONTRACT = "Contract"
    RESIGNED = "Resigned"


class Employee(DomainModel):
    employee_id: str = Field(pattern=r"^EMP\d{3,}$")
    first_name: str = Field(min_length=1, max_length=60)
    last_name: str = Field(min_length=1, max_length=60)
    department: str = Field(min_length=1)
    designation: str = Field(min_length=1)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str = Field(min_length=7)
    employment_status: EmploymentStatus
    joining_date: dt.date
    manager_id: str | None = None
    work_location: str = "Head Office"

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"

    @property
    def is_current(self) -> bool:
        """True for employees currently on the payroll (not resigned)."""
        return self.employment_status != EmploymentStatus.RESIGNED
