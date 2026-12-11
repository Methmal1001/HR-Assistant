"""Leave request domain model."""

from __future__ import annotations

import datetime as dt
from enum import Enum

from pydantic import Field, model_validator

from models.base import DomainModel


class LeaveType(str, Enum):
    ANNUAL = "Annual Leave"
    SICK = "Sick Leave"
    CASUAL = "Casual Leave"
    STUDY = "Study Leave"
    NO_PAY = "No-Pay Leave"
    # Further types used by the HR API
    MEDICAL = "Medical Leave"
    MATERNITY = "Maternity Leave"
    PATERNITY = "Paternity Leave"
    OTHER = "Other Leave"


class LeaveStatus(str, Enum):
    PENDING = "Pending"
    APPROVED = "Approved"
    REJECTED = "Rejected"


class LeaveRequest(DomainModel):
    leave_id: str = Field(pattern=r"^LV\d{3,}$")
    employee_id: str = Field(pattern=r"^EMP\d{3,}$")
    leave_type: LeaveType
    start_date: dt.date
    end_date: dt.date
    days: float = Field(gt=0, le=365)
    reason: str = ""
    status: LeaveStatus
    applied_on: dt.date
    reviewed_on: dt.date | None = None
    reviewer_note: str | None = None

    @model_validator(mode="after")
    def _check_dates(self) -> "LeaveRequest":
        if self.end_date < self.start_date:
            raise ValueError(f"{self.leave_id}: end date is before start date")
        if self.status == LeaveStatus.PENDING and self.reviewed_on is not None:
            raise ValueError(f"{self.leave_id}: a pending request cannot have a review date")
        return self

    def covers(self, day: dt.date) -> bool:
        return self.start_date <= day <= self.end_date
